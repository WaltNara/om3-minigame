// Run the built MN bridge and DML mailbox service through every projection.
// A small test producer replaces ARM packing and acknowledges simulated DMA.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {Simulator} from '../work/om-emu/emu/src/lab/sim.mjs';
import {expandImage} from '../work/om-emu/emu/src/fw/expand.mjs';

const [directory, control] = process.argv.slice(2);
assert(directory && process.env.OM_EMU_MODEL === 'E147');
const here = path.dirname(fileURLToPath(import.meta.url));
function tool(name,args) {
  const output = path.join(directory,'watchdog-symbols.tmp');
  const fd = fs.openSync(output,'w');
  try {
    execFileSync(path.join(here,'../work/toolchain',name),args,{stdio:['ignore',fd,'inherit']});
    return fs.readFileSync(output,'utf8');
  } finally {
    fs.closeSync(fd);
    fs.unlinkSync(output);
  }
}
function symbols(elf) {
  return Object.fromEntries([...tool('binutils/nm-new.exe',[elf]).matchAll(/^([\da-f]+) \w (\S+)$/gm)]
    .map(([,value,name]) => [name,parseInt(value,16)]));
}
const bridge = symbols(path.join(directory,'enhance-bridge.elf'));
const config = JSON.parse(fs.readFileSync(path.join(directory,'enhance.json')));
const perTile = config.dmlAdaptive ? 9 : config.dmlChain ? config.dmlChainRequests : config.dmlSpatial ? 30 : 584;
const calibration = config.dmlAdaptive && !config.dmlRelease ? 26 :
  config.dmlChain ? config.dmlChainQualification : config.dmlSpatial ? 5 : 8;
const fixture = path.join(directory,'watchdog-fixture');
const code = 0xa2210000, slot = 0xa0355000, ctl = 0xa0f98000;
const state = 0xa2208000, sp = 0xa2200000;
tool('gas/as-new.exe',['--defsym','requests_per_tile='+perTile,
  '-o',fixture+'.o',path.join(here,'test_m5_watchdog_worker.s')]);
tool('ld/ld-new.exe',['-Ttext','0x'+code.toString(16),'-e','offer','--defsym',
  'dml_tick='+bridge.dml_tick,'-o',fixture+'.elf',fixture+'.o']);
tool('binutils/objcopy.exe',['-O','binary','-j','.text',fixture+'.elf',fixture+'.bin']);
const f = symbols(fixture+'.elf');
const raw = fs.readFileSync(path.join(directory,'image/main.bin'));
const sim = new Simulator({rom:expandImage(raw)},150000000);
const word = (addr,v) => { const b=Buffer.alloc(4); b.writeUInt32LE(v); sim.write(addr,b); };
function jump(from,to) {
  const b = Buffer.alloc(5,0xdc);
  b.writeInt32LE((to-from)|0,1);
  sim.write(from,b);
}
sim.write(code,fs.readFileSync(fixture+'.bin'));
// Redirect just the caller to the producer, which tail-calls the real service.
const poll = Buffer.from(sim.read(bridge.poll,16));
const call = poll.indexOf(0xdd);
assert(call >= 0 && bridge.poll+call+poll.readInt32LE(call+1) === bridge.dml_tick);
word(bridge.poll+call+1,(f.offer-bridge.poll-call)>>>0);
jump(0x6082bb1e,f.complete);
jump(bridge.task_delay,f.delay);
jump(bridge.copy_bytes,f.no_copy);
jump(bridge.m5_trace,f.no_trace);
jump(bridge.m5_enhance_post_progress,f.no_trace);
function run(name, tiles, clockStep, expected, shutter=false) {
  const jobs = tiles ? calibration + tiles*perTile : 0;
  sim.write(slot,Buffer.alloc(128));
  sim.write(sp,Buffer.alloc(256));
  sim.write(state,Buffer.alloc(16));
  sim.write(ctl+4,Buffer.alloc(36));
  word(ctl,config.dmlSignature ?? 0x4d35444c);
  if (config.dmlChain) word(ctl+48,5);
  word(ctl+20,1); // already admitted, driver ownership has a separate replay
  word(state,jobs);
  word(state+4,calibration+perTile);
  word(sp+bridge.original,state+32);
  word(0xa3371150,0);
  sim.write(0xa32da075,Buffer.from([Number(shutter)]));
  // Cross the down-counter wrap shortly after the edit starts.
  let elapsed = 0;
  sim.m.devices.timer.usCount = () => 0x7ffff000 + (elapsed += clockStep);
  sim.reset({pc:bridge.begin,sp,a2:slot});
  const r = sim.run([bridge.stock,bridge.dml_release]);
  assert.equal(r.fault,0,JSON.stringify(r));
  assert.equal(r.pc,expected === 'success' ? bridge.dml_release : bridge.stock,name);
  const acknowledged = sim.u32(ctl+8), yields = sim.u32(state+8);
  const reason = sim.u32(state+12);
  assert.equal(reason,{'success':0,'poll-budget':7,'cancel':7,'stall':11,'deadline':12}[expected]);
  assert.equal(sim.u32(slot+12),expected === 'success' ? 0 : 1,name);
  assert.equal(sim.u32(slot+20),expected === 'success' ? 1 : 0,name);
  if (expected === 'success') {
    assert.equal(acknowledged,jobs);
    assert.equal(sim.u32(slot+36),tiles);
    assert(yields > 0 && yields <= Math.ceil(2*jobs/32));
  } else if (expected === 'poll-budget') {
    assert.equal(acknowledged,120000);
  } else if (expected === 'stall') {
    assert(elapsed >= 30000000 && elapsed < 31000000);
  } else if (expected === 'deadline') {
    assert(elapsed >= 900000000 && elapsed < 901000000 && acknowledged > calibration+perTile);
  }
  return {name,expected,acknowledged,yields,reason};
}
const cases = control === '--old' ? [run('large',432,1,'poll-budget')] : [
  run('small',9,1,'success'),run('large',432,1,'success'),
  run('unresponsive worker',0,100000,'stall'),run('slow continuing edit',432,config.dmlChain ? 250000 : 50000,'deadline'),
  run('shutter',9,1,'cancel',true),run('next edit',9,1,'success')];
const report = {mainSha256:createHash('sha256').update(raw).digest('hex'),cases,
  scope:'Native scheduling and mailbox acknowledgements with synthetic producer, clock, completion and empty output pool.'};
fs.writeFileSync(path.join(directory,'watchdog.json'),JSON.stringify(report,null,2)+'\n');
console.log(JSON.stringify(report));
