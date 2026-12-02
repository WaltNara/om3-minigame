// Recover which request words the E147 stock driver writes to DML registers.
// The simulator captures register writes and fakes completion. It does not run convolution.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import {matrixReplay} from './dml_matrix_replay.mjs';

assert.equal(process.env.OM_EMU_MODEL, 'E147');
const [output, option, readbackPath, tileFolder] = process.argv.slice(2);
assert(output, 'usage: node sr_crop/dml_replay.mjs report.json [capture-build-dir [--zero|--fixed|--fixed-zero|--trained] | --stock [readback-plan.json] | --standalone job-build-dir [tile-folder]]');
const standalone = option === '--standalone';
const captureDirectory = option === '--stock' || standalone ? undefined : option;
const captureConfig = captureDirectory && JSON.parse(fs.readFileSync(`${captureDirectory}/capture.json`,'utf8'));
const denseProbe = captureConfig?.denseReadback;
const zeroProbe = denseProbe && ['--zero', '--fixed-zero'].includes(readbackPath);
const trainedProbe = captureConfig?.trainedTrial && readbackPath === '--trained';
const fixedProbe = trainedProbe || (captureConfig?.fixedInput && ['--fixed', '--fixed-zero'].includes(readbackPath));
assert(!readbackPath || option==='--stock' || standalone
  || (readbackPath==='--zero' && zeroProbe) || fixedProbe, 'unexpected replay option');
assert(!standalone || readbackPath, 'assemble the native job runner before standalone replay');
assert(!tileFolder || standalone, 'tile fixtures require standalone mode');
const emu = file => import(new URL(`../work/om-emu/emu/${file}`, import.meta.url));
const { loadImage, loadBlock } = await emu('checks/lib/env.mjs');
const { Player } = await emu('src/lab/player.mjs');
const { PLAYER_PARSER } = await emu('scenarios/session_replay.mjs');
const { disasm } = await emu('src/lab/hle.mjs');
const raw = captureDirectory && fs.readFileSync(`${captureDirectory}/image/main.bin`);
const rom = raw ? (await emu('src/fw/expand.mjs')).expandImage(raw) : loadImage();
const player = new Player({
  ...PLAYER_PARSER, no_browser: true, idle: 'off', a15: 'on',
  out: '<out>', no_wait_on_error: true, device: 'tft',
}, { rom, resBlock: loadBlock(), createHash, wallClock: () => performance.now() / 1000 });
player.open_session();
const { lab } = player.session;
const dml = lab.sim.m.devices.dml;
assert(dml, 'the E147 DML register model is required');

const wordCount = 1024;
const tag = 0xd1100000;
const request = Buffer.alloc(44);
for (let group = 0; group < 8; group++) {
  const data = Buffer.alloc(wordCount * 4);
  for (let word = 0; word < wordCount; word++) {
    data.writeUInt32LE(tag + group * wordCount + word, word * 4);
  }
  request.writeUInt32LE(lab.alloc(data, 4), group * 4);
}
const pointer = lab.alloc(request, 4);
const registerSource = new Map();
const write = dml.write.bind(dml);
const starts = [];
dml.write = (offset, value, size, debug) => {
  value >>>= 0;
  if (offset === 0x10) {
    starts.push(value);
    return;
  }
  const index = value - tag;
  if (index >= 0 && index < 8 * wordCount) {
    assert.equal(size, 4);
    registerSource.set(offset, [Math.floor(index / wordCount), index % wordCount * 4]);
  }
  return write(offset, value, size, debug);
};
const busy = 0xa3371150;
assert.equal(lab.sim.u32(busy), 0, 'stock DML already busy');
const { d0 } = lab.call(0x5080aaf7, { a0: pointer }, null, [0xe0, 20], 2000000);
assert.equal(d0, 0);
assert.deepEqual(starts, [1]);
assert.deepEqual(registerSource.get(0x24), [0, 0]);
assert.deepEqual(registerSource.get(0x1118), [1, 688]);
assert(registerSource.size >= 900);

const registers = [...registerSource].sort((a, b) => a[0] - b[0]);
const groupLengths = Array(8).fill(0);
for (const [, [group, offset]] of registers) {
  groupLengths[group] = Math.max(groupLengths[group], offset + 4);
}
const report = {
  kind: 'E147 stock DML driver register map',
  arithmeticEmulated: false,
  driver: '0x5080aaf7',
  groupLengths,
  registers,
};
if (option === '--stock' || standalone || denseProbe) {
  const inputAddress = 0xa5400000;
  const sizes = groupLengths.map(size => Math.ceil(size/4)*4);
  const groups = sizes.map(size => lab.alloc(Buffer.alloc(size),4));
  const stockRequest = Buffer.alloc(44);
  for (let group = 0; group < groups.length - 1; group++) {
    stockRequest.writeUInt32LE(groups[group], group*4);
  }
  const stockRequestAddress = 0xa33a1d18;
  lab.sim.write(stockRequestAddress,stockRequest);
  const frame = Buffer.alloc(16);
  frame.writeUInt16LE(1,4);
  frame.writeUInt16LE(640,6);
  frame.writeUInt16LE(480,8);
  const frameAddress = lab.alloc(frame,4);
  lab.hook(0x50521145, (h,r) => {
    assert.equal(r.d0,1);
    h.finish(r,{d0:inputAddress});
  }, 'DML stock input buffer fixture');
  const emitted = new Map();
  const encodeAddress = (address, base, offset) => {
    const group = groups.findIndex((start,i) => address >= start && address < start + sizes[i]);
    assert(group >= 0,'DML builder address outside descriptor groups');
    emitted.set(`${group}:${address-groups[group]}`,{base,offset});
  };
  lab.observe(0x50822283, (_,r) => {
    if (r.d0 !== 0xffffffff) encodeAddress(r.a0,r.d1,r.d0);
  }, 'DML descriptor address provenance');
  // Kind table index 5 is Human. Zero is the normal frame mode in this fixture.
  lab.call(0x5082211c,{a0:frameAddress,a1:stockRequestAddress,d0:0,d1:5},null,[0xf0,40],1000000);
  dml.status = 0x4000;
  lab.calls(0x5080abeb);
  assert.equal(lab.sim.u32(busy),0);
  dml.written.clear();
  const submitted = new Map();
  dml.write = (offset,value,size,debug) => {
    assert.equal(size,4);
    submitted.set(offset,value >>> 0);
    if (offset !== 0x10) return write(offset,value,size,debug);
  };
  const descriptorValues = lab.call(0x5080aaf7,{a0:stockRequestAddress},null,[0xe0,20],2000000).d0;
  assert.equal(descriptorValues,0);
  assert.equal(submitted.get(0x10),1);
  assert.equal(submitted.get(0x24),inputAddress >>> 4);
  assert.equal(submitted.get(0x1118),0xb64ef78);
  const pointers = [];
  for (const [register,[group,offset]] of registers) {
    const entry = emitted.get(`${group}:${offset}`);
    if (!entry || !submitted.has(register)) continue;
    const encoded = submitted.get(register);
    assert.equal(encoded,(entry.base>>>7)*8+entry.offset);
    pointers.push({register, group, offset, ...entry, address:encoded*16});
  }
  assert(pointers.some(p=>p.base===0x94a12a00));
  assert(pointers.some(p=>p.base===0x9511ca00));
  report.stockTemplate = {
    inputAddress, width:640, height:480, kind:'Human', source:'E147 native table builder',
    registers:[...submitted].sort((a,b)=>a[0]-b[0]),
    pointers,
  };
  if (denseProbe) {
    report.denseProbe = verifyDenseProbe(stockRequestAddress, groups[1], submitted);
  }
  if (standalone) {
    report.standalone = verifyPrivateRequest(groups.slice(0, 7), submitted, pointers, inputAddress);
  }
  if (readbackPath && option==='--stock') {
    const plan = JSON.parse(fs.readFileSync(readbackPath,'utf8'));
    assert.equal(plan.kind,'offline DML readback plan');
    assert.equal(plan.estimated_bytes,211200);
    const updates = plan.request_word_updates;
    const changed = updates.map(update=>Number(update.register));
    assert.deepEqual(changed,[0xC44,0xD20,0x1104]);
    const baseline = new Map(submitted);
    for (const update of updates) {
      const register = Number(update.register);
      const [group,offset] = registerSource.get(register);
      assert.deepEqual([group,offset],[update.request_group,update.request_byte_offset]);
      const address = groups[group]+offset;
      assert.equal(lab.sim.u32(address),Number(update.before));
      const replacement = Buffer.alloc(4);
      replacement.writeUInt32LE(Number(update.after));
      lab.sim.write(address,replacement);
    }
    dml.status = 0x4000;
    lab.calls(0x5080abeb);
    assert.equal(lab.sim.u32(busy),0);
    submitted.clear();
    const result = lab.call(0x5080aaf7,{a0:stockRequestAddress},null,[0xe0,20],2000000).d0;
    assert.equal(result,0);
    assert.equal(submitted.get(0x10),1);
    assert.equal(submitted.get(0x1118),baseline.get(0x1118));
    const changedDescriptors = registers.map(([address])=>address)
      .filter(address=>submitted.get(address)!==baseline.get(address));
    assert.deepEqual(changedDescriptors,changed);
    for (const update of updates) assert.equal(submitted.get(Number(update.register)),Number(update.after));
    dml.status = 0x4000;
    lab.calls(0x5080abeb);
    assert.equal(dml.status,0);
    assert.equal(lab.sim.u32(busy),0);
    report.readbackPlan = {
      plannedDescriptorChanges: updates,
      nativeDriverAccepted: true,
      detectorOutputPreserved: true,
      simulatedCompletionAcknowledged: true,
    };
  }
}

function verifyPrivateRequest(stockGroups, submitted, pointers, inputAddress) {
  const job = JSON.parse(fs.readFileSync(`${readbackPath}/job.json`));
  const blob = fs.readFileSync(`${readbackPath}/${job.blob}`);
  assert.equal(createHash('sha256').update(blob).digest('hex'), job.sha256);
  assert(Buffer.from(lab.sim.read(job.address, blob.length)).every(byte => byte === 255));
  lab.sim.write(job.address, blob);
  const {dml_job_submit: submit, dml_job_poll: poll, dml_job_abandon: abandon,
    dml_job_complete: callback} = job.entries;
  const frame = Buffer.alloc(640*480*2, 128);
  for (let y = 0; y < 480; y++) for (let x = 0; x < 640; x++)
    frame[y*640+x] = ((x ^ y) & 127) + 32;
  lab.sim.write(inputAddress, frame);
  const inputSha256 = createHash('sha256').update(frame).digest('hex');
  const originalGroups = stockGroups.map((address, i) =>
    Buffer.from(lab.sim.read(address, groupLengths[i])));
  const privateGroups = originalGroups.map(bytes => lab.alloc(bytes, 4));
  const privateWork = 0xa9000000;
  const boxOutput = 0xa9600000;
  const zeroBank = 0xa5600000;
  lab.sim.write(zeroBank, Buffer.alloc(0x50080));
  const context = lab.alloc(Buffer.alloc(job.contextBytes), 4);
  const otherContext = lab.alloc(Buffer.alloc(job.contextBytes), 4);
  const callbacks = [];
  lab.observe(disasm(callback), (_,r) => {
    assert.equal(r.a0, context);
    assert.equal(r.d0, 0);
    assert.equal(lab.sim.u32(busy), 1, 'completion runs before the driver releases its busy bit');
    callbacks.push(r.a0);
  }, 'private DML completion callback');

  const descriptor = Buffer.alloc(44);
  for (const [index,address] of privateGroups.entries()) descriptor.writeUInt32LE(address,index*4);
  const address = lab.alloc(descriptor, 4);
  const complete = status => {
    dml.status = status;
    lab.calls(0x5080abeb);
    assert.equal(dml.status, 0);
  };
  const start = (a0 = context) => lab.call(disasm(submit),{a0,a1:address},null,[0x20,8],2000000).d0;
  const readStatus = (entry = poll, a0 = context) => lab.call(disasm(entry),{a0},null,[0,4]).d0;
  const setPointer = (group, offset, busAddress) => {
    const value = Buffer.alloc(4);
    value.writeUInt32LE(busAddress >>> 4);
    lab.sim.write(privateGroups[group]+offset,value);
  };
  const baseline = new Map(submitted);
  complete(0x4000);
  assert.equal(lab.sim.u32(busy), 0);
  const expected = new Map(baseline);
  const workBase = 0x94a12a00;
  const work = pointers.filter(pointer => pointer.base === workBase);
  for (const p of work) {
    const target = privateWork+p.address-workBase;
    assert(target >= privateWork && target < privateWork+0x500000);
    const [group,offset] = registerSource.get(p.register);
    assert.equal(group,p.group);
    setPointer(group,offset,target);
    expected.set(p.register,target >>> 4);
  }
  const output = privateWork+0x94e7b600-workBase;
  for (const register of [0xc44, 0xd20, 0x1104])
    assert.equal(expected.get(register), output >>> 4);
  setPointer(1,688,boxOutput);
  expected.set(0x1118,boxOutput >>> 4);
  const changed = registers.map(([register])=>register)
    .filter(register=>expected.get(register)!==baseline.get(register));

  const passes = [];
  for (const mode of ['stock', 'zero', 'stock', 'cancel']) {
    const weights = mode === 'zero' ? zeroBank : 0x959be200;
    setPointer(1,436,weights);
    expected.set(0xc34,weights >>> 4);
    submitted.clear();
    assert.equal(readStatus(), 3);
    assert.equal(start(), 0);
    assert.deepEqual(submitted,expected);
    assert.deepEqual(Buffer.from(lab.sim.read(address,descriptor.length)), descriptor);
    assert.equal(readStatus(), 1);
    submitted.clear();
    assert.equal(start(), 4, 'the context must remain live while DML works');
    assert.equal(start(otherContext), 4, 'the native driver must refuse a concurrent request');
    assert.equal(readStatus(poll, otherContext), 3);
    assert.equal(submitted.size, 0, 'a refused request must leave registers untouched');
    if (mode === 'cancel') {
      assert.equal(readStatus(abandon), 1);
      assert.equal(readStatus(), 1, 'cancellation must wait for engine completion');
      assert.equal(start(), 4, 'cancelled job retains its buffers until completion');
    }
    complete(1);
    assert.equal(callbacks.length, passes.length);
    assert.equal(lab.sim.u32(busy), 1);
    assert.equal(readStatus(), 1);
    complete(0x4000);
    assert.equal(lab.sim.u32(busy), 0);
    assert.equal(callbacks.length, passes.length+1);
    assert.equal(start(), 4, 'a completed result belongs to the caller until consumed');
    const status = readStatus();
    assert.equal(status, mode === 'cancel' ? 2 : 0);
    assert.equal(readStatus(), 3);
    assert.equal(createHash('sha256').update(lab.sim.read(inputAddress,frame.length)).digest('hex'), inputSha256);
    passes.push({mode, status});
  }
  for (const [i, group] of stockGroups.entries())
    assert.deepEqual(Buffer.from(lab.sim.read(group,groupLengths[i])), originalGroups[i]);

  // Use OM-Emu's clocked device for one complete run. The earlier passes
  // explicitly control IRQ order to exercise refusal and delayed completion.
  lab.call(0x5080a9d6, {}, null, [0,4]);
  assert.equal(dml.powered, false);
  lab.call(0x5080a9f5, {}, null, [0x80,12]);
  assert.equal(dml.powered, true);
  lab.kernel.add_source(dml.cfg.irq, () => dml.pending());
  const guard = Buffer.alloc(128,0xa5);
  const boxBytes = 9*32*16;
  lab.sim.write(boxOutput-guard.length, Buffer.concat([guard,Buffer.alloc(boxBytes,0x77),guard]));
  dml.write = write;
  const runClocked = () => {
    const before = callbacks.length;
    assert.equal(start(), 0);
    assert.deepEqual(dml.last().out, [boxOutput,boxBytes]);
    assert.equal(readStatus(), 1);
    assert.equal(dml.busy(), true);
    assert.equal(callbacks.length, before);
    lab.advance(dml.due-lab.lab_time(), 'standalone DML model completion');
    if (dml.pending()) lab.kernel.deliver();
    assert.equal(dml.pending(), false);
    assert.equal(callbacks.length, before+1);
    assert.equal(readStatus(), 0);
  };
  runClocked();
  assert.deepEqual(Buffer.from(lab.sim.read(boxOutput-guard.length,boxBytes+2*guard.length)),
    Buffer.concat([guard,Buffer.alloc(boxBytes),guard]));
  const matrix = tileFolder && fs.existsSync(`${tileFolder}/matrix.json`)
    ? matrixReplay(tileFolder,lab,dml,setPointer,runClocked) : null;
  const tiles = matrix ? matrix.tiles : tileFolder ? replayTiles(runClocked, guard) : [];
  lab.call(0x5080aa77, {}, null, [0x80,12]);
  assert.equal(dml.powered, false);
  return {inputSha256, passes, relocatedRegisters: changed, jobSha256: job.sha256,
    busyRequestRefused: true, privateCallbackObserved: true, cancelDrained: true,
    stockGroupsPreserved: true, clockedDeviceIrq: true, guardedDeviceOutput: true, tiles,
    completionInterruptSimulated: true, arithmeticEmulated: !!matrix,
    matrixSubmissions: matrix?.submissions ?? 0};
}

function replayTiles(runClocked, guard) {
  // The portable SR tile memory is a simulator-only extension. The native
  // driver still submits the verified detector descriptor. Swap the
  // device-produced SR data at the completion boundary in DRAM.
  const input = 0xa9700000, output = 0xa9800080;
  const entries = JSON.parse(fs.readFileSync(`${tileFolder}/tiles.json`));
  assert(Array.isArray(entries) && entries.length > 0);
  const digest = bytes => createHash('sha256').update(bytes).digest('hex');
  for (const [index, entry] of entries.entries()) {
    const id = index+1;
    assert.equal(entry.id,id);
    const source = fs.readFileSync(`${tileFolder}/input-${id}.bin`);
    const result = fs.readFileSync(`${tileFolder}/software-${id}.bin`);
    assert.equal(source.length,3*128*128*4);
    assert.equal(result.length,3*256*256*4);
    assert.equal(digest(source),entry.inputSha256);
    assert.equal(digest(result),entry.outputSha256);
    lab.sim.write(input, source);
    lab.sim.write(output-guard.length, Buffer.concat([guard,Buffer.alloc(result.length,0xa5),guard]));
    const clockCompletion = dml.complete;
    dml.complete = at => {
      const checked = Buffer.alloc(source.length);
      dml.bus.read(input, checked);
      assert.equal(digest(checked),entry.inputSha256);
      dml.bus.write(output, result);
      clockCompletion.call(dml,at);
    };
    try {
      runClocked();
    } finally {
      dml.complete = clockCompletion;
    }
    const returned = Buffer.from(lab.sim.read(output-guard.length,result.length+2*guard.length));
    assert.deepEqual(returned.subarray(0,guard.length),guard);
    assert.deepEqual(returned.subarray(-guard.length),guard);
    const pixels = returned.subarray(guard.length,-guard.length);
    assert.equal(digest(pixels),entry.outputSha256);
    fs.writeFileSync(`${tileFolder}/readback-${id}.bin`,pixels);
  }
  return entries;
}
if (captureDirectory && !denseProbe) {
  const { entries, enhancePhaseAddress } = captureConfig;
  const data = (entries.dml_capture_data + 0x40000000) >>> 0;
  assert.equal(lab.sim.u32(data + 4), 1, 'request must be copied before DML starts');
  assert.equal(lab.sim.u32(data + 8), 255);
  assert.equal(lab.sim.u32(data + 12), 0);
  let groupOffset = data + 48;
  for (const [group, length] of groupLengths.entries()) {
    for (let offset = 0; offset < length; offset += 4) {
      assert.equal(lab.sim.u32(groupOffset + offset), tag + group * wordCount + offset / 4);
    }
    groupOffset += length;
  }
  dml.status = 0x4000;
  lab.calls(0x5080abeb);
  assert.equal(dml.status, 0, 'the native IRQ handler must acknowledge completion');
  assert.equal(lab.sim.u32(busy), 0, 'the native IRQ handler must clear the busy state');
  assert.equal(lab.sim.u32(data + 4), 2);
  assert.equal(lab.sim.u32(data + 12), 0x4000);

  let payload, writes = 0, saves = 0;
  const hook = (address, callback) => lab.hook(disasm(address), callback, 'DML snapshot test fixture');
  hook(0x608d4d22, (h, r) => {
    const name = Buffer.from('C:\\OM3MOD\\SR\\M5DML.BIN\0');
    assert.deepEqual(Buffer.from(lab.sim.read(r.a0, name.length)), name);
    h.return_here({ ...r, a0: 0x1234 }, [0, 4]);
  });
  hook(0x608d4da9, (h, r) => {
    assert.deepEqual([r.a0, r.a1, r.d0, r.d1], [data, 0x1234, 1, groupOffset - data]);
    writes += 1;
    payload = Buffer.from(lab.sim.read(r.a0, r.d1));
    h.return_here({ ...r, d0: writes === 1 ? r.d1 - 1 : r.d1 }, [0xf0, 24]);
  });
  hook(0x608d4d2b, (h, r) => {
    assert.equal(r.a0, 0x1234);
    h.return_here({ ...r, d0: 0 }, [0xb0, 16]);
  });
  const saveInputs = { a0: 0x12345678, a1: 0x76543210, d0: 0, d1: 25 };
  const fifth = Buffer.alloc(4);
  fifth.writeUInt32LE(0x17236300);
  hook(0x60c6e6e2, (h, r) => {
    for (const name of Object.keys(saveInputs)) assert.equal(r[name] >>> 0, saveInputs[name]);
    assert.equal(lab.sim.u32(r.sp+56),fifth.readUInt32LE());
    saves += 1;
    h.return_here({ ...r, d0: 0x3901 }, [0xf0, 52]);
  });
  const save = () => lab.call(disasm(entries.dml_capture_save), saveInputs, fifth, [0xf0, 52]).d0;
  assert.equal(save(), 0x3901);
  assert.equal(writes,0,'ordinary Crop must not dump a DML snapshot');
  lab.sim.write(enhancePhaseAddress,Buffer.from([3,0,0,0]));
  assert.equal(save(), 0x3901);
  assert.equal(lab.sim.u32(data + 4), 2, 'a short write must remain retryable');
  assert.equal(save(), 0x3901);
  assert.equal(lab.sim.u32(data + 4), 3);
  assert.equal(save(), 0x3901);
  assert.deepEqual([writes, saves], [2, 4]);
  fs.writeFileSync(`${captureDirectory}/simulated-M5DML.BIN`, payload);
  report.capture = {
    mainSha256: createHash('sha256').update(raw).digest('hex'),
    nativeStartAndIrq: true,
    descriptorsPreserved: true,
    shortWriteRetried: true,
    dumpOnce: true,
    nativeSaveArgumentsPreserved: true,
    ordinaryCropNoDump: true,
  };
}
fs.writeFileSync(output, JSON.stringify(report, null, 2) + '\n');
console.log(JSON.stringify({ output, groupLengths, mappedRegisters: registerSource.size }));

function verifyDenseProbe(requestAddress, group1, submitted) {
  const {entries,enhancePhaseAddress}=captureConfig;
  const shared = address => (address+0x40000000)>>>0;
  const data=shared(entries.dml_capture_data);
  const armed=shared(entries.dml_readback_armed);
  const buffer=shared(entries.dml_dense_data);
  const zeroWeights=shared(entries.dml_zero_weights);
  const fixedPlane=zeroWeights+(captureConfig.fixedPlaneOffset || 0);
  const status=entries.dml_probe_status && shared(entries.dml_probe_status);
  const guard=128, row=14080, rows=15;
  const bufferSize=guard*2+row*rows;
  const initial=Buffer.alloc(bufferSize,0xa5);
  const baseline=new Map(submitted);
  const addresses=[0xc44,0xd20,0x1104];
  const allocated=(buffer+guard)>>>4;
  const matrixTrial=trainedProbe && captureConfig.matrixPlane;
  const tensorFilename=matrixTrial?'M5MAT.BIN':trainedProbe?'M5SR.BIN':zeroProbe?'M5ZERO.BIN':'M5DENSE.BIN';
  const markerFilename=matrixTrial?'DMLMAT.TXT':trainedProbe?'DMLSR.TXT':zeroProbe?'DMLZERO.TXT':'DMLON.TXT';
  const replacement=zeroProbe||trainedProbe;
  const mode=matrixTrial?20:trainedProbe?12:(zeroProbe?2:1)+(fixedProbe?4:0);
  const changesExpected=[...(fixedProbe ? [0x24,0x30] : []), ...(matrixTrial ? [0xc20] : []),
    ...(replacement ? [0xc34] : []), ...addresses];
  const group0=lab.sim.u32(requestAddress);
  assert.deepEqual(Buffer.from(lab.sim.read(buffer,bufferSize)),initial);
  assert.deepEqual(Buffer.from(lab.sim.read(zeroWeights,0x50080)),Buffer.alloc(0x50080));
  assert.equal(lab.sim.u32(data+4),0);
  let marker=false, openPath, markerAttempts=0, saves=0;
  const writes=[];
  const statuses=[];
  let snapshot, dense;
  const hook=(addr,body)=>lab.hook(disasm(addr),body,'DML dense probe I/O fixture');
  const saveArgs={a0:0x12345678,a1:0x76543210,d0:0,d1:25};
  const fifth=Buffer.from([0xa8,0x04,0x12,0x17]);
  hook(0x60c6e6e2,(h,r)=>{
    for(const name of Object.keys(saveArgs)) assert.equal(r[name],saveArgs[name]);
    assert.equal(lab.sim.u32(r.sp+56),fifth.readUInt32LE());
    saves++;
    h.return_here({...r,d0:0},[0xf0,52]);
  });
  hook(0x608d4d22,(h,r)=>{
    assert.equal(openPath,undefined);
    const raw=Buffer.from(lab.sim.read(r.a0,32));
    const name=raw.subarray(0,raw.indexOf(0)).toString();
    const mode=Buffer.from(lab.sim.read(r.a1,2)).toString();
    if(name.endsWith('.TXT')){
      assert.equal(mode,'rb');
      markerAttempts++;
      if(!marker || ![markerFilename, ...(fixedProbe ? ['DMLFIX.TXT'] : [])]
        .some(suffix=>name.endsWith(suffix))) return h.finish(r,{a0:0});
    }else{
      assert.equal(mode,'wb');
      assert(['M5DML.BIN',tensorFilename,...(status?['M5DMLST.BIN']:[])]
        .some(file=>name===`C:\\OM3MOD\\SR\\${file}`));
    }
    openPath=name;
    h.finish(r,{a0:0x1234});
  });
  hook(0x608d4da9,(h,r)=>{
    assert.deepEqual([r.a1,r.d0],[0x1234,1]);
    assert(openPath?.endsWith('.BIN'));
    if(openPath.endsWith('M5DMLST.BIN')){
      assert.deepEqual([r.a0,r.d1],[status,captureConfig.statusBytes ?? 36]);
      statuses.push(Buffer.from(lab.sim.read(r.a0,r.d1)));
      return h.finish(r,{d0:r.d1});
    }
    const isDense=openPath.endsWith(tensorFilename);
    assert.deepEqual([r.a0,r.d1],isDense?[buffer,bufferSize]:[data,3840]);
    const bytes=Buffer.from(lab.sim.read(r.a0,r.d1));
    writes.push(isDense?'tensor':'request');
    if(isDense) dense=bytes;
    else snapshot=bytes;
    const short=isDense && writes.length===2;
    h.finish(r,{d0:short?r.d1-1:r.d1});
  });
  hook(0x608d4d2b,(h,r)=>{
    assert.equal(r.a0,0x1234);
    assert(openPath);
    openPath=undefined;
    h.finish(r,{d0:0});
  });
  const save=()=>assert.equal(lab.call(disasm(entries.dml_capture_save),saveArgs,fifth,[0xf0,52]).d0,0);
  const complete=(status=0x4000)=>{
    dml.status=status;
    lab.calls(0x5080abeb);
    assert.equal(dml.status,0);
  };
  const start=()=>{
    submitted.clear();
    const result=lab.call(0x5080aaf7,{a0:requestAddress},null,[0xe0,20],2000000).d0;
    assert.equal(result,0);
    assert.equal(submitted.get(0x10),1);
  };
  function word(address,value){
    const bytes=Buffer.alloc(4);
    bytes.writeUInt32LE(value);
    lab.sim.write(address,bytes);
  }
  complete();
  save();
  assert.equal(markerAttempts,0,'ordinary Crop must not open the DML marker');
  word(enhancePhaseAddress,3);
  save();
  assert.equal(lab.sim.u32(armed),0);
  marker=true;
  save();
  assert.equal(lab.sim.u32(armed),mode);
  if(trainedProbe){
    const bytes=Buffer.from(lab.sim.read(zeroWeights,matrixTrial?9216:2304));
    assert.equal(createHash('sha256').update(bytes).digest('hex'),captureConfig.trainedTrial.sha256);
    assert.deepEqual(Buffer.from(lab.sim.read(fixedPlane,640*480)),Buffer.alloc(640*480));
    if(matrixTrial){
      const input=lab.sim.read(captureConfig.matrixPlane,15*22528);
      assert.equal(createHash('sha256').update(input).digest('hex'),captureConfig.trainedTrial.inputSha256);
    }
  }
  word(group1+452,0x37f);
  start();
  assert.equal(lab.sim.u32(data+4),0,'unknown geometry must never redirect the stock job');
  if(status){
    save();
    assert.deepEqual([statuses.at(-1).readUInt32LE(12),statuses.at(-1).readUInt32LE(24)],[0,2]);
  }
  for (const reg of [0x24,0x30,0xc34,...addresses])
    assert.equal(submitted.get(reg),baseline.get(reg));
  complete();
  word(group1+452,0x370);
  if (fixedProbe) {
    word(group0+48, 320);
    start();
    assert.equal(lab.sim.u32(data+4),0,'fixed input requires the stock plane geometry');
    for (const reg of [0x24,0x30,0xc34,...addresses])
      assert.equal(submitted.get(reg),baseline.get(reg));
    complete();
    word(group0+48, 640);
  }
  start();
  assert.equal(lab.sim.u32(data+4),1);
  const changes=registers.map(([reg])=>reg).filter(reg=>submitted.get(reg)!==baseline.get(reg));
  assert.deepEqual(changes,changesExpected);
  if(matrixTrial) assert.equal(submitted.get(0xc20),captureConfig.matrixPlane>>>4);
  for(const address of addresses) assert.equal(submitted.get(address),allocated);
  assert.equal(submitted.get(0xc34),replacement?zeroWeights>>>4:0x0959be20);
  assert.equal(submitted.get(0xc38),0x095a0f08);
  for (const [reg,offset] of [[0x24,0], [0x30,12]]) {
    assert.equal(submitted.get(reg),fixedProbe?fixedPlane>>>4:baseline.get(reg));
    assert.equal(lab.sim.u32(group0+offset),baseline.get(reg));
  }
  assert.equal(lab.sim.u32(group1+436),0x0959be20);
  for(const offset of [444,468,676]) assert.equal(lab.sim.u32(group1+offset),0x094e7b60);
  save();
  assert.deepEqual(writes,[],'the snapshot must wait for stock completion');
  if(status) assert.equal(statuses.at(-1).readUInt32LE(12),1);
  complete(1);
  assert.equal(lab.sim.u32(data+4),1);
  const synthetic=Buffer.alloc(row*rows,trainedProbe?0x46:0x42);
  lab.sim.write(buffer+guard,synthetic);
  complete();
  assert.equal(lab.sim.u32(data+4),2);
  save();
  assert.equal(lab.sim.u32(data+4),2,'a short dense dump must remain retryable');
  save();
  assert.equal(lab.sim.u32(data+4),3);
  save();
  assert.equal(saves,status?8:7);
  assert.deepEqual(writes,['request','tensor','request','tensor']);
  assert.deepEqual(dense,Buffer.concat([initial.subarray(0,guard),synthetic,initial.subarray(-guard)]));
  assert.equal(snapshot.readUInt32LE(48+520+444),0x094e7b60);
  assert.equal(snapshot.readUInt32LE(48+520+436),fixedProbe && replacement?zeroWeights>>>4:0x0959be20);
  for (const [reg,offset] of [[0x24,0], [0x30,12]])
    assert.equal(snapshot.readUInt32LE(48+offset),submitted.get(reg));
  const prefix = `simulated-${fixedProbe?'fixed-':''}`;
  const modePrefix = trainedProbe?'sr-':zeroProbe?'zero-':'';
  fs.writeFileSync(`${captureDirectory}/${prefix}${modePrefix}M5DML.BIN`,snapshot);
  fs.writeFileSync(`${captureDirectory}/${prefix}${tensorFilename}`,dense);
  if (status) {
    assert.deepEqual(statuses.map(bytes=>bytes.readUInt32LE(12)),[0,0,1,2,3]);
    assert.deepEqual(statuses.map(bytes=>bytes.readUInt32LE(32)),[0,0,0,1,3]);
    assert.equal(statuses.at(-1).readUInt32LE(8),mode);
    fs.writeFileSync(`${captureDirectory}/${prefix}${modePrefix}M5DMLST.BIN`,statuses.at(-1));
  }
  return {mainSha256:createHash('sha256').update(raw).digest('hex'), alteredRegisters:changes,
    ordinaryCropDidNotArm:true, markerRequired:true, unsupportedGeometryPassedThrough:true,
    completionRequired:true, stockRequestPreserved:true, guardedDumpRetried:true,
    syntheticTensor:true, zeroWeightsSelected:!!zeroProbe, fixedInputSelected:!!fixedProbe,
    trainedWeightsSelected:!!trainedProbe, statusSnapshotsVerified:!!status};
}
