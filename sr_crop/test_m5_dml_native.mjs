// Execute the same E147 projection service called by the Enhance bridge.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createHash} from 'node:crypto';

const directory = process.argv[2];
assert(directory && process.env.OM_EMU_MODEL === 'E147');
const emu = file => import(new URL(`../work/om-emu/emu/${file}`,import.meta.url));
const {loadBlock} = await emu('checks/lib/env.mjs');
const {Player} = await emu('src/lab/player.mjs');
const {PLAYER_PARSER} = await emu('scenarios/session_replay.mjs');
const {expandImage} = await emu('src/fw/expand.mjs');
const {disasm} = await emu('src/lab/hle.mjs');
const raw = fs.readFileSync(`${directory}/image/main.bin`);
const config = JSON.parse(fs.readFileSync(`${directory}/enhance.json`));
const build = JSON.parse(fs.readFileSync(`${directory}/dml-build.json`));
if (config.chain) (await emu('src/lab/camapp.mjs')).CA_TASK_ENTRIES.push(0x50a6e603);
const player = new Player({...PLAYER_PARSER,no_browser:true,idle:'off',a15:'on',
  out:'<out>',no_wait_on_error:true,device:'tft'},
  {rom:expandImage(raw),resBlock:loadBlock(),createHash,wallClock:()=>performance.now()/1000});
player.open_session();
const {lab} = player.session;
const dml = lab.sim.m.devices.dml;
assert(dml);
const ctl = 0xa0f98000, busy = 0xa3371150, input = config.dmlChain ? 0xa0f99080 : 0xa0f99000;
const weights = 0xa0fec000, output = config.dmlChain ? 0xa0ffa680 : 0xa0a90080;
const word = (address,value) => {
  const bytes = Buffer.alloc(4);
  bytes.writeUInt32LE(value);
  lab.sim.write(address,bytes);
};
const get = offset => lab.sim.u32(ctl+offset);
const native = (address,frame,args) => lab.call(disasm(address),args,null,frame,2000000);
const tick = job => native(config.dmlEntries.dml_tick,[0xf0,32],{d0:job});
const release = () => native(config.dmlEntries.dml_release,[0xf0,32],{});
const stock = address => native(0x6082bb17,[0xe0,20],{a0:address}).d0;
assert.equal(get(0),config.dmlSignature ?? 0x4d35444c);
if (config.dmlBootEntries) {
  // The playback lab preloads the image and skips the hardware overlay loader.
  const initializedStages = 0xa32de58c;
  word(initializedStages,lab.sim.u32(initializedStages)|0x20);
}
word(input,16);
word(weights,1024);
if (config.dmlChain) word(ctl+48,5);
const complete = dml.complete;
dml.complete = at => {
  const address = offset => dml.regs[offset/4]*16;
  const stage = config.dmlSpatial ? 0x400 : 0xc00;
  if ((config.dmlExperiment && get(48) !== 0) || (config.dmlAdaptive && get(52) !== 0)) {
    complete.call(dml,at);
    return;
  }
  assert.deepEqual([address(stage+0x20),address(stage+0x34),address(stage+0x44)], [input,weights,output]);
  const a = Buffer.alloc(4), b = Buffer.alloc(4), data = Buffer.alloc(4);
  dml.bus.read(input,a);
  dml.bus.read(weights,b);
  data.writeInt32LE(a.readInt16LE()*b.readInt16LE()/1024);
  dml.bus.write(output,data);
  complete.call(dml,at);
};
const offer = (job, serial) => { word(ctl+12,job); word(ctl+4,serial); };
offer(41,1);
tick(40);
assert.equal(dml.busy(),false,'a stale exchange ID cannot submit');
word(busy,1);
tick(41);
assert.deepEqual([get(8),get(16),get(20)],[1,1,0],'an active detector is not preempted');
word(busy,0);
offer(41,2);
tick(41);
assert.deepEqual([get(8),get(20),get(28)],[1,41,2]);
assert(dml.busy());
assert.equal(dml.last().regs[8],0);
if (config.dmlSpatial) {
  const regs = dml.last().regs;
  for (const [offset, value] of Object.entries(build.submitted_registers || build.register_updates))
    assert.equal(regs[Number(offset)],value,`register ${Number(offset).toString(16)}`);
  assert.equal(regs[0x46c],config.dmlChain ? 0x200080 : 0x180080);
  assert.equal(regs[0x44c]*16,8704);
  assert.equal(regs[0x494],0x10033);
  if (config.dmlChain) {
    assert.equal(regs[0x20],5);
    for (let i=1;i<5;i++) {
      const base=0x400+i*256;
      assert.equal(regs[base+0x20],regs[base-256+0x44]);
      assert.equal(regs[base+0x34]*16,weights+i*0x3000);
    }
  }
}
assert.equal(stock(0xa3e00000),1,'stock driver sees a busy lease before dereferencing its request');
const finish = () => {
  lab.advance(dml.due-lab.lab_time(),'finish playback projection');
  assert(dml.pending());
};
finish();
assert.equal(lab.sim.u32(output),16);
const irq = dml.status;
tick(41);
assert.deepEqual([get(8),get(16),get(28)],[2,0,0]);
if (config.dmlSpatial && build.submitted_registers) assert.equal(get(44),irq);
release();
assert.equal(get(20),0);
assert.equal(dml.powered,false);
offer(42,3);
tick(42);
finish();
tick(42);
release();
assert.deepEqual([get(8),get(16),get(20)],[3,0,0]);
offer(43,4);
tick(43);
assert(dml.busy());
// Suppress the device's completion. The bridge still clocks its deadline.
dml.due = Infinity;
if (config.dmlChain) {
  lab.advance(150000000,'five-stage request still within its deadline');
  tick(43);
  assert.deepEqual([get(20),get(28)],[43,4]);
}
lab.advance(101000000,'playback DML timeout');
tick(43);
assert.deepEqual([get(8),get(16),get(20),get(28)],[4,1,0,0]);
assert.equal(lab.sim.u32(busy),0);
assert.equal(dml.powered,false);
offer(44,5);
tick(44);
finish();
tick(44);
release();
assert.deepEqual([get(8),get(16),get(20)],[5,0,0]);
if (config.dmlSpatial) {
  offer(45,6);
  tick(45);
  finish();
  tick(45);
  word(ctl+40,1);
  offer(45,7);
  tick(45);
  assert.deepEqual([get(8),get(16),get(20)],[7,0,0]);
  assert.equal(dml.busy(),false);
  assert.equal(dml.powered,false);
}
if (config.dmlChain) {
  for (const count of [1,2,3,4,5,0,6]) {
    word(ctl+40,0);
    word(ctl+48,count);
    offer(46,get(8)+1);
    tick(46);
    if (count>=1 && count<=5) {
      assert.equal(dml.last().regs[0x20],count);
      finish(); tick(46); release();
    } else {
      assert(!dml.busy());
      assert.equal(get(16),1);
      assert.equal(get(20),0);
    }
  }
  word(ctl+48,1);
  offer(47,get(8)+1);
  tick(47);
  dml.due = Infinity;
  lab.advance(101000000,'single-stage qualification timeout');
  tick(47);
  assert.equal(get(16),1);
  assert.equal(get(20),0);
}
if (config.dmlAdaptive) {
  word(ctl+48,5);
  for (const mode of [0,1,3,2,0]) {
    word(ctl+52,mode);
    offer(48,get(8)+1);
    tick(48);
    const regs=dml.last().regs;
    for (const [offset,value] of Object.entries(build.adaptive_layouts[mode].regs))
      assert.equal(regs[Number(offset)],value,`layout ${mode} register ${offset}`);
    finish(); tick(48);
    assert.equal(get(16),0);
  }
  release();
  word(ctl+52,build.adaptive_layouts.length);
  offer(48,get(8)+1);
  tick(48);
  assert.equal(get(16),1);
  assert.equal(get(20),0);
  assert(!dml.busy());
}
if (config.dmlExperiment) {
  word(ctl+40,0);
  for (const mode of [...build.experiments.keys(),0]) {
    word(ctl+48,mode);
    offer(46,get(8)+1);
    tick(46);
    const regs=dml.last().regs;
    for (const [offset,value] of Object.entries(build.experiments[mode].regs))
      assert.equal(regs[Number(offset)],value,`${build.experiments[mode].name} register ${offset}`);
    finish();
    tick(46);
    assert.equal(get(16),0);
  }
  release();
  word(ctl+48,build.experiments.length);
  offer(46,get(8)+1);
  tick(46);
  assert.equal(get(16),1);
  assert.equal(get(20),0);
  assert(!dml.busy());
}
const report = {mainSha256:createHash('sha256').update(raw).digest('hex'),
  nativeDriverUsed:true, clockedCompletion:true, completionPolledWithoutStockIrq:true,
  staleJobIgnored:true, existingOwnerPreserved:true,
  stockRequestRefusedDuringLease:true, secondEditCompleted:true, timeoutReleasedEngine:true,
  spatialRegistersVerified: Boolean(config.dmlSpatial),
  spatialReleaseVerified: Boolean(config.dmlSpatial),
  chainCountsVerified: Boolean(config.dmlChain),
  experimentDescriptorsVerified: Boolean(config.dmlExperiment),
  adaptiveDescriptorsVerified: Boolean(config.dmlAdaptive),
  arithmetic:'one software projection at the modeled DML completion'};
fs.writeFileSync(`${directory}/dml-native.json`,JSON.stringify(report,null,2)+'\n');
console.log(JSON.stringify(report));
