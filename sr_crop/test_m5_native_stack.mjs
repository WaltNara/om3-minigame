// Exercise the exact Enhance queue and task entry through the E147 kernel.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

assert.equal(process.env.OM_EMU_MODEL,'E147');
const directory = process.argv[2];
assert(directory,'usage: node sr_crop/test_m5_native_stack.mjs replay-directory');
const emu = file => import(new URL(`../work/om-emu/emu/${file}`,import.meta.url));
const {loadBlock} = await emu('checks/lib/env.mjs');
const {Player} = await emu('src/lab/player.mjs');
const {PLAYER_PARSER} = await emu('scenarios/session_replay.mjs');
const {expandImage} = await emu('src/fw/expand.mjs');
const {disasm} = await emu('src/lab/hle.mjs');

const raw = fs.readFileSync(path.join(directory,'image/main.bin'));
const config = JSON.parse(fs.readFileSync(path.join(directory,'enhance.json')));
if (config.dmlRelease) (await emu('src/lab/camapp.mjs')).CA_TASK_ENTRIES.push(0x50a6e603);
const player = new Player({
  ...PLAYER_PARSER, no_browser:true, idle:'off', a15:'on',
  out:'<out>', no_wait_on_error:true, device:'tft',
},{rom:expandImage(raw), resBlock:loadBlock(), createHash,
  wallClock:()=>performance.now()/1000});
player.open_session();
const {lab} = player.session;
assert(lab.nk && lab.lt);
const {nk,lt,sim} = lab;
const word = (address,value) => {
  const data = Buffer.alloc(4);
  data.writeUInt32LE(value);
  sim.write(address,data);
};
const heapAddress = 0x60023fe6;
const heapFixture = lab.hooks.get(heapAddress);
lab.hooks.delete(heapAddress);
let oldStack;
try {
  oldStack = lab.call(disasm(heapAddress),{d0:0xc000},null,[0,4]).a0;
} finally {
  if (heapFixture) lab.hooks.set(heapAddress,heapFixture);
}
assert.equal(oldStack,0,'the earlier object allocator must refuse a 48 KiB stack');
const owner = lab.alloc(Buffer.alloc(1516),4);
word(config.enhancePhaseAddress,3);
word(config.enhanceJobAddress,1);
lt.allow.add(disasm(config.asyncEntryAddress));
const previousTasks = new Set(nk.tasks().keys());
let operations = 0;
let runningTask = 0;
const finishedJobs = [];
lab.hook(disasm(0x60c6e6e2),(h,r) => {
  assert.equal(r.a0,owner);
  assert.equal(r.d1,25);
  assert.equal(r.a1,0x62b6c85c);
  assert.equal(sim.u32(r.sp+56),sim.u32(0x6036bb78));
  runningTask = findTask();
  assert.equal(nk.state(runningTask),1);
  operations += 1;
  h.return_here({...r,d0:0},[0xf0,52]);
},'stock operation boundary');
lab.hook(disasm(0x61296ccb),(h,r) => {
  assert.deepEqual([r.d0,r.d1],[0x7f0d,operations]);
  assert.equal(sim.u32(config.asyncSaveAddress),0);
  finishedJobs.push(r.d1);
  h.return_here({...r,d0:0},[0x20,64]);
},'GUI queue boundary');

function findTask() {
  const tasks = [...nk.tasks()].filter(([id,[entry]]) =>
    !previousTasks.has(id) && entry===disasm(config.asyncEntryAddress));
  assert.equal(tasks.length,1);
  return tasks[0][0];
}
function queue() {
  const response = lab.call(disasm(config.asyncQueueAddress),{a0:owner},null,[0xf0,48],200000);
  assert.equal(response.d0,0,'native task creation or activation failed');
}
queue();
const task = findTask();
assert.equal(nk.priority(task),56);
assert.equal(sim.u32(nk.tcb(task)+84),0xc000);
assert.notEqual(sim.u32(nk.tcb(task)+88),0,'the kernel must furnish the stack');
if (operations===0) lt.settle(()=>{},()=>false,500000);
assert.equal(runningTask,task);
assert.equal(operations,1);
assert.equal(nk.state(task),16,'the native task must return to dormant');
assert.equal(sim.u32(config.asyncSaveAddress),0);
word(config.enhanceJobAddress,2);
queue();
if (operations===1) lt.settle(()=>{},()=>false,500000);
assert.equal(runningTask,task);
assert.equal(operations,2);
assert.equal(nk.state(task),16);
assert.deepEqual(finishedJobs,[1,2]);
const report = {
  mainSha256:createHash('sha256').update(raw).digest('hex'),
  oldObjectAllocatorRefusedStack:true,
  nativeKernelAllocatedStack:true,
  nativeTaskActivatedAndReturned:true,
  nativeTaskReused:true,
  task, operations, finishedJobs,
};
fs.writeFileSync(path.join(directory,'native-stack.json'),JSON.stringify(report,null,2)+'\n');
console.log(JSON.stringify(report));
