// Execute the E147 stage loader against the updater's decoded flash bytes.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';

const directory = process.argv[2];
assert(directory && process.env.OM_EMU_MODEL === 'E147');
const emu = file => import(new URL(`../work/om-emu/emu/${file}`, import.meta.url));
const {loadBlock} = await emu('checks/lib/env.mjs');
const {Player} = await emu('src/lab/player.mjs');
const {PLAYER_PARSER} = await emu('scenarios/session_replay.mjs');
const {disasm} = await emu('src/lab/hle.mjs');
(await emu('src/lab/camapp.mjs')).CA_TASK_ENTRIES.push(0x50a6e603);

const read = name => fs.readFileSync(path.join(directory, name));
const audit = JSON.parse(read('boot-layout.json'));
const parent = read('parent.bin');
const base = 0x60021020;
const uncached = 0x40000000;
const loader = 0x60045ed5;
const flashRead = 0x600232d1;
const log = 0x60023f80;
const ready = 0xa32de590;
const initialized = 0xa32de58c;
const cpu3Startup = 0x602188f1;
const afterDmlInit = 0x60218aeb;
const control = 0xa0f98000;
const dmlInit = 0x6082e1b9;
const dmlOpen = 0x6082ba15;
const dmlClose = 0x6082ba97;
const word = n => {
  const data = Buffer.alloc(4);
  data.writeUInt32LE(n);
  return data;
};
const digest = data => createHash('sha256').update(data).digest('hex');

const player = new Player({...PLAYER_PARSER,no_browser:true,idle:'off',a15:'on',
  out:'<out>',no_wait_on_error:true,device:'tft'},
  {rom:parent,resBlock:loadBlock(),createHash,wallClock:()=>performance.now()/1000});
player.open_session();
const {lab} = player.session;
const dml = lab.sim.m.devices.dml;
const call = (address, regs, frame) => lab.call(disasm(address),regs,null,frame,50000);
let image, stages, stageUnderTest, transfer, logs;
let failFlash = false;
lab.hook(disasm(flashRead),(h,r)=>{
  assert.equal(transfer, null, 'one transfer per loader call');
  const spec = stages[stageUnderTest-1];
  assert.deepEqual([r.a0,r.a1,r.d0,r.d1], [spec.target+uncached,spec.flash,spec.bytes,0x10200]);
  const source = r.a1-0x50000020;
  const bytes = image.subarray(source,source+r.d0);
  if (!failFlash) lab.sim.write(r.a0,bytes);
  transfer = {stage:spec.id,target:r.a0,source:r.a1,bytes:r.d0,sha256:digest(bytes)};
  h.finish(r,{d0:failFlash ? 0x3107 : 0});
},'decoded image in place of physical flash transport');
lab.hook(disasm(log),(h,r)=>{
  logs.push(r.d0);
  h.finish(r,{d0:0});
}, 'capture the native boot loader error report');

function loadStage(id) {
  stageUnderTest = id;
  transfer = null;
  logs = [];
  call(loader,{d0:id},[0xf0,20]);
  assert(transfer);
  const bit = 1 << (id-1);
  assert(lab.sim.u32(ready) & bit,'native loader did not publish its ready bit');
  if (!failFlash) {
    assert.equal(logs.length,0);
    const spec = stages[id-1];
    assert.equal(digest(Buffer.from(lab.sim.read(spec.target,spec.bytes))),transfer.sha256);
  }
  return transfer;
}

function replayCpu3(shouldFail, stage6Initialized) {
  lab.sim.write(initialized,word(0x0c|(stage6Initialized ? 0x20 : 0)));
  const old = new Map();
  const hook = (addr, fn) => {
    old.set(addr,lab.hooks.get(addr));
    lab.hook(disasm(addr),fn,'CPU 3 startup audit');
  };
  const waits = [];
  for (const addr of [0x6021891f,0x60218935]) hook(addr,(h,r)=>{
    waits.push(r.d0);
    h.passthrough(r);
  });
  const target = dmlOpen + image.readInt32LE(dmlOpen-base+1);
  const powerCalls = [];
  for (const [addr,name] of [[0x6082ba1b,'open'],[0x6082ba9d,'close']]) hook(addr,(h,r)=>{
    powerCalls.push(name);
    h.passthrough(r);
  });
  const unready = new Error('CPU 3 executed a jump into unloaded stage 6');
  const returned = new Error('CPU 3 reached the service immediately after DML initialization');
  for (const addr of [0x60023d68,0x60024a01,0x60181a38,0x6004d566,0x6004ddd7,
                      0x605629cd,0x608fe1b0,0x609001ec,0x609df7e4])
    hook(addr,(h,r)=>h.finish(r,{d0:0}));
  hook(afterDmlInit,()=>{throw returned;});
  if (shouldFail) hook(target,()=>{
    assert.equal(Buffer.from(lab.sim.read(target,2)).toString('hex'),'ffff');
    throw unready;
  });
  try {
    assert.throws(()=>lab.calls(disasm(cpu3Startup),{},undefined,undefined,50000),
                  cause=>cause===(shouldFail ? unready : returned));
    assert.deepEqual(waits,[3,4]);
    assert.deepEqual(powerCalls,shouldFail ? [] : ['open','close']);
    return {waitedFor:waits, jumpedToUnloadedStage6:shouldFail,
            continuedPastDmlInit:!shouldFail, stockPowerSequence:powerCalls};
  } finally {
    for (const [addr, previous] of old) {
      if (previous) lab.hooks.set(addr,previous);
      else lab.hooks.delete(addr);
    }
  }
}

// Run the stage-4/6 instruction path on each authenticated image. The player
// itself has already brought up the kernel. Clear the relevant late image data
// to exercise boot availability independently of its preloaded memory.
const report = {};
for (const [name, entry] of Object.entries(audit.images)) {
  image = read(`${name}.bin`);
  stages = entry.stages;
  assert.equal(digest(image),entry.sha256);
  lab.sim.write(0x60045e94,image.subarray(0x60045e94-base,0x60045e98-base));
  lab.sim.write(0x60045e9c,image.subarray(0x60045e9c-base,0x60045ea0-base));
  lab.sim.write(ready,word(0));
  lab.sim.write(0x60f96800,Buffer.alloc(0xa8000,0xff));
  lab.sim.write(0x60a90000,Buffer.alloc(0x34000,0xff));
  const fourth = loadStage(4);
  const beforeSix = Buffer.from(lab.sim.read(0x60f96800,2)).toString('hex');
  const cold = replayCpu3(['failed','layout-and-hooks'].includes(name),false);
  const gated = name === 'boot-gates' || name === 'spatial';
  // Some boot paths acknowledge a flash failure. The gate also checks
  // the signature before trusting an asserted late-overlay bit.
  const coldWithReadyBit = gated ? replayCpu3(false,true) : undefined;
  let coldWithStaleSignature;
  if (gated) {
    lab.sim.write(control,word(image.readUInt32LE(0x60f98000-base)));
    coldWithStaleSignature = replayCpu3(false,false);
    lab.sim.write(control,word(0xffffffff));
  }
  const sixth = loadStage(6);
  const stagesReady = lab.sim.u32(ready);

  report[name] = {main_sha256:entry.sha256, transfers:[fourth,sixth],
                  stage6_entry_before_load:beforeSix, simulated_ready_bits:stagesReady,
                  cpu3_before_stage6:cold, cpu3_missing_stage6_with_ready_bit:coldWithReadyBit,
                  cpu3_uninitialized_stage6_with_stale_signature:coldWithStaleSignature};
  if (name !== 'diagnostic') {
    // Reach the stock DML initialization entry, which attaches IRQ 285 and
    // calls the real open and close routines in sequence.
    lab.sim.write(initialized,word(0x2c));
    call(dmlInit,{},[0,4]);
    assert.equal(dml.powered,false);
    call(dmlOpen,{},[0x80,12]);
    assert.equal(dml.powered,true);
    if (gated)
      assert.equal(lab.sim.u32(control+24),1,'after stage 6 the hook updates playback ownership state');
    call(dmlClose,{},[0x80,12]);
    assert.equal(dml.powered,false);
    report[name].stock_dml_init_and_power_cycle_after_stage6 = true;
  }
}

// Inject a failed stage-6 transfer with the original updater and inspect the
// loader's error reporting separately from the CPU 3 startup interleaving.
image = read('failed.bin');
stages = audit.images.failed.stages;
assert.equal(digest(image),audit.images.failed.sha256);
const openJump = image.subarray(dmlOpen-base,dmlOpen-base+5);
assert.equal(openJump[0],0xdc);
const openTarget = dmlOpen + openJump.readInt32LE(1);
lab.sim.write(0x60f96800,Buffer.alloc(0xa8000,0xff));

lab.sim.write(ready,word(0));
failFlash = true;
loadStage(6);
assert.deepEqual(logs,[0x3107,6]);

const results = {images:report, crossStageDmlOpenTarget:openTarget,
  flashFailureStillPublishedReadyBit:true,
  limits:'Native E147 loader, selected CPU 3 startup path and DML routines. Unrelated services and physical flash transports are modeled. No full cold-boot or inter-core cache simulation.'};
fs.writeFileSync(path.join(directory,'boot-native.json'),JSON.stringify(results,null,2)+'\n');
console.log(JSON.stringify(results));
