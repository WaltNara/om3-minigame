// Research harness. The E147 recorder and playback UI run in OM-Emu. Python
// provides the JPEG codec and color resize. The legacy crop kernel runs on AM33.
// The 4/3 experiment calls the workstation backend after selecting a card photo.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

const [out, python, model, library, weights, wake, bridge, enhance] =
  process.argv.slice(2).map(arg => arg === '-' ? undefined : arg);
assert.equal(process.env.OM_EMU_MODEL, 'E147');
const emu = new URL('../work/om-emu/emu/', import.meta.url);
const load = file => import(new URL(file, emu));
const { loadImage, loadBlock } = await load('checks/lib/env.mjs');
const { Player } = await load('src/lab/player.mjs');
const { PLAYER_PARSER } = await load('scenarios/session_replay.mjs');
const { memoryCard } = await load('src/lab/sdcard.mjs');
const { openVolume } = await load('refs/volume.mjs');
const { disasm } = await load('src/lab/hle.mjs');
const { DRAW_TEXT } = await load('src/lab/text.mjs');
// The combined Games + ES sound image starts its own UI task. A replacement
// image can only run it when the lab knows the entry is intentional.
if (process.env.SR_IMAGE) (await load('src/lab/camapp.mjs')).CA_TASK_ENTRIES.push(0x50a6e603);
const installedMain = process.env.SR_IMAGE && fs.readFileSync(process.env.SR_IMAGE);
const player = new Player({ ...PLAYER_PARSER, no_browser: true, idle: 'off', a15: 'on',
  out: '<out>', no_wait_on_error: true, device: 'tft' }, {
  rom: installedMain
    ? (await load('src/fw/expand.mjs')).expandImage(installedMain)
    : loadImage(), resBlock: loadBlock(), createHash, card: memoryCard({}),
  deflate: (b, l) => zlib.deflateSync(b, { level: l }), inflate: b => zlib.inflateSync(b),
  wallClock: () => performance.now() / 1000,
});
player.open_session();
const session = player.session, { lab, storage, camapp } = session;
const file = name => path.join(out, name);
const host = step => execFileSync(python, [fileURLToPath(new URL('trial.py', import.meta.url)),
  step, '--model', model, '--out', out], { stdio: 'inherit' });
const idle = ms => session.idle_slice(lab.lab_time() + ms*1e6);
function press(key) {
  for (const [edge, ms] of [['down', 150], ['up', 1200]]) {
    session.key(key, edge); camapp.pump(); idle(ms);
  }
}
function readCard(photo) {
  const vol = openVolume((lba, n) => storage.card.read(lba, n));
  const entry = vol.find(photo.path.slice(3).replaceAll('\\', '/'));
  assert.equal(entry.size, photo.size);
  return Buffer.from(vol.data(entry));
}
function checkShown(photo) {
  assert.match(lab.state_names.get(lab.state()), /^SS_PLAY_SINGLE/);
  assert.equal(camapp.shown().folder, photo.folder);
  assert.equal(camapp.shown().number, photo.number);
}

function saveCopy(original, originalBytes, record, verify) {
  const enhanced = record(fs.readFileSync(file('enhanced.jpg')));
  assert.equal(camapp.card_images(), 2);
  assert.notEqual(enhanced.path, original.path);
  press('play'); press('play');
  checkShown(enhanced);
  assert.deepEqual(readCard(original), originalBytes);
  const cardCopy = readCard(enhanced);
  fs.writeFileSync(file('card-sr.jpg'), cardCopy);
  verify();
  return { camera: 'E147', original: original.path, copy: enhanced.path,
    playbackSelectedCopy: true, originalBytesPreserved: true, savedPixelsVerified: true,
    sha256: createHash('sha256').update(cardCopy).digest('hex') };
}

idle(1500);
assert(storage.mounted && storage.rec);
// Substitute a photographic scene for the lab's block-average sensor fixture.
// PROBE_SCENE selects another file for the menu probe (for example a real
// full-size camera JPEG) without changing the default replay.
const record = storage.write_picture.bind(storage);
const sceneName = process.env.PROBE_SCENE || 'scene.jpg';
storage.write_picture = () => record(fs.readFileSync(file(sceneName)));
try { press('s1'); press('s2'); } finally { storage.write_picture = record; }
assert.equal(camapp.card_images(), 1);
press('play');
const original = storage.files[0];
checkShown(original);
const originalBytes = readCard(original);
fs.writeFileSync(file('card-original.jpg'), originalBytes);

const enhanceConfig = enhance && JSON.parse(fs.readFileSync(enhance, 'utf8'));
const component = name => fs.readFileSync(path.join(path.dirname(enhance), name));
const prePatched = process.env.SR_IMAGE_PATCHED === '1';
const TRACE_BASE = 0xa0356060, TRACE_MAGIC = 0x4d355452, TRACE_RECORDS = 128;
const TRACE_NAMES = new Map(Object.entries({
  1: 'command', 2: 'adapter', 3: 'submit', 4: 'label', 5: 'rows', 6: 'availability',
  7: 'shift', 8: 'action-type', 9: 'open', 10: 'wizard', 11: 'gui', 12: 'paint',
  13: 'busy-close', 14: 'save-crop', 15: 'save-result',
  18: 'media preflight',
  48: 'save confirmation', 50: 'save task', 51: 'save operation',
  20: 'bridge', 21: 'reject', 22: 'dims', 23: 'power', 24: 'ready',
  25: 'job', 26: 'progress', 27: 'accepted', 28: 'cancelled', 30: 'passthrough',
  31: 'scale', 32: 'record', 33: 'busy-destroy', 34: 'playback', 35: 'card',
}).map(([code, name]) => [Number(code), name]));
function readTrace() {
  try {
    if (lab.sim.u32(TRACE_BASE) !== TRACE_MAGIC) return {count: 0, records: []};
    const count = lab.sim.u32(TRACE_BASE+4);
    const first = Math.max(0, count-TRACE_RECORDS);
    const records = [];
    for (let seq = first+1; seq <= count; seq++) {
      const at = TRACE_BASE+16+((seq-1) % TRACE_RECORDS)*16;
      records.push({seq: lab.sim.u32(at), code: lab.sim.u32(at+4),
        arg: lab.sim.u32(at+8), value: lab.sim.u32(at+12),
        name: TRACE_NAMES.get(lab.sim.u32(at+4)) ?? `code-${lab.sim.u32(at+4)}`});
    }
    return {count, records};
  } catch (error) {
    return {count: 0, records: [], error: String(error).slice(0, 120)};
  }
}
if (enhanceConfig) {
  if (!prePatched) {
    lab.sim.write(enhanceConfig.bridgeAddress, component(enhanceConfig.bridge));
    lab.sim.write(enhanceConfig.workerAddress, component(enhanceConfig.worker));
    lab.sim.write(enhanceConfig.uiAddress, component(enhanceConfig.ui));
    lab.sim.write(enhanceConfig.submitAddress, component(enhanceConfig.submit));
    lab.sim.write(enhanceConfig.adapterAddress, component(enhanceConfig.adapter));
    if (enhanceConfig.trace) lab.sim.write(enhanceConfig.traceAddress, component(enhanceConfig.trace));
    if (enhanceConfig.asyncSave) lab.sim.write(enhanceConfig.asyncSaveAddress, component(enhanceConfig.asyncSave));
  }
  // Diagnostic: retarget the inserted row's action id at run time. The row
  // label comes from the string id beside it, so the row stays visible while
  // its action id (and therefore any rule keyed on it) changes.
  if (process.env.ISO_ACTION) {
    const row = enhanceConfig.rowsAddress;
    const before = Buffer.from(lab.sim.read(row, 8)).toString('hex');
    lab.sim.write(row, Buffer.from(Uint32Array.of(Number(process.env.ISO_ACTION)).buffer));
    const after = Buffer.from(lab.sim.read(row, 8)).toString('hex');
    console.error(`ISO_ACTION ${before} -> ${after}`);
  }
  for (const patch of enhanceConfig.patches) {
    const code = Buffer.from(patch.bytes, 'hex');
    const current = Buffer.from(lab.sim.read(patch.address, code.length)).toString('hex');
    if (prePatched) {
      assert.equal(current, patch.bytes, `a pre-patched image must hold the built bytes at ${patch.address.toString(16)}`);
      continue;
    }
    assert.equal(current, patch.expected);
    lab.sim.write(patch.address, code);
  }
}
const pickerReplay = ['picker', 'ordinary-picker', 'cancel-picker', 'cancel-then-crop'].includes(model);
const report = pickerReplay ? runPicker() : model === 'isolation' ? runIsolation()
  : model === 'probe' ? runMenuProbe()
  : model === 'combined' ? runCombined()
  : model === 'logtest' ? runLogTest()
  : model === 'm5' ? runM5() : model === 'e2e' ? runM5(true)
  : model === 'detail' ? runEnhance() : runCrop();
if (enhanceConfig && !pickerReplay && !['probe', 'isolation', 'combined'].includes(model))
  Object.assign(report, verifyEnhanceSubmission(), verifyEnhanceUi());
if (prePatched && installedMain)
  report.mainSha256 = createHash('sha256').update(installedMain).digest('hex');
fs.writeFileSync(file(model === 'isolation'
  ? `isolation-${enhanceConfig ? 'patched' : 'stock'}.json`
  : pickerReplay ? model+'.json' : model === 'combined' ? 'combined.json' : 'emulator.json'),
  JSON.stringify(report, null, 2) + '\n');
console.log(JSON.stringify(report));

function runPicker() {
  const play = camapp.play_component.bind(camapp);
  camapp.play_component = (name, h, r) => name === 'get_img_type'
    ? h.finish(r, {d0: 1}) : play(name, h, r);
  // The lab's playback component has no JPEG Edit eligibility, trimming
  // capability or rectangle replies. Only the fixture supplies these.
  for (const [site, expected, bytes] of [[0x61271734, 'c82a', 'ca02'],
    [0x6125f2af, '6a', '3a'], [0x6125f2c5, '6a', '3a'], [0x612c87b1, 'f0f1', '8001']]) {
    assert.equal(Buffer.from(lab.sim.read(site, bytes.length/2)).toString('hex'), expected);
    lab.sim.write(site, Buffer.from(bytes, 'hex'));
  }
  const phase = () => lab.sim.u32(enhanceConfig.enhancePhaseAddress);
  const fixture = {cx: 112, cy: 102, moves: [], submitted: []};
  const wizardIds = [];
  lab.observe(disasm(0x6129d50b), (_, r) => wizardIds.push(r.d0 & 0xffff), 'wizard input');
  lab.observe(disasm(0x612c8c05), (_, r) => {
    lab.sim.write(r.d3+174+4, Buffer.alloc(2));
  }, 'eligible fixture JPEG');
  lab.observe(disasm(0x612c0f27), (_, r) => {
    assert.equal(r.d0, 4, 'move right');
    fixture.moves.push(r.d0);
    fixture.cx += 4;
  }, 'crop component move request');
  lab.observe(disasm(0x612c0fac), (_, r) => {
    const info = [320,240,fixture.cx,fixture.cy,160,120,320,240,0,0,0,0,160,120];
    lab.sim.write(r.a3, Buffer.from(Uint16Array.from(info).buffer));
  }, 'crop component geometry reply');
  const recordSave = () => {
    fixture.submitted.push({phase:phase(), crop:[fixture.cx-80,fixture.cy-60,160,120]});
  };
  if (model === 'picker') {
    // This test ends at the confirmed stock save request.
    lab.hook(disasm(0x60b986cc), (h, r) => {
      recordSave();
      h.return_here({...r, d0: 0}, [0xb0, 20]);
    }, 'playback application reply');
  } else lab.observe(disasm(0x60b986cc), recordSave, 'stock save API');
  press('ok');
  if (model !== 'ordinary-picker') press('down');
  press('ok');
  assert.equal(phase(), model === 'ordinary-picker' ? 0 : 1);
  press('right');
  assert.deepEqual(fixture.moves, [4]);
  if (model === 'picker' && enhanceConfig.patches.some(patch => patch.address === 0x60d6c0dc)) {
    const directions = [];
    lab.observe(disasm(0x612c0f63), (_, r) => directions.push(r.d0), 'crop component resize request');
    for (const dial of ['main', 'sub']) {
      const start = directions.length;
      for (const detent of [-1, 1]) {
        const input = session.dial_input(dial, detent);
        assert.equal(input.dial_unread, null);
        camapp.pump();
        idle(200);
      }
      assert.deepEqual(directions.slice(start).sort(), [0,1], dial);
    }
    fixture.resizeDirections = directions;
  }
  press('ok');
  assert(lab.draw_log.some(x => x.op === 'text' && x.text === 'Yes'));
  if (['cancel-picker', 'cancel-then-crop'].includes(model)) press('down');
  press('ok');
  if (['cancel-picker', 'cancel-then-crop'].includes(model)) {
    assert.deepEqual(fixture.submitted, []);
    assert.equal(phase(), 0, 'No must clear Enhance admission');
    if (model === 'cancel-then-crop') {
      assert.match(lab.state_names.get(lab.state()), /^SS_PLAY_SINGLE/);
      press('ok'); press('ok');
      assert.equal(phase(), 0, 'the next ordinary Crop must remain stock');
      press('ok'); press('ok');
      assert.deepEqual(fixture.submitted, [{phase:0, crop:[36,42,160,120]}]);
    }
  } else {
    assert.deepEqual(fixture.submitted, [{phase:model === 'ordinary-picker' ? 0 : 3, crop:[36,42,160,120]}]);
    assert(lab.draw_log.some(x => x.op === 'text' && x.text === 'Busy'));
  }
  return {model, wizardIds, ...fixture, phaseAfter:phase(), stateAfter:lab.state_names.get(lab.state()),
    scope:'simulated key presses through native save API with fixture image eligibility and crop geometry'};
}

function deferEnhanceTask() {
  // The lab lacks runtime scheduling in playback mode. Run actual task code
  // when the simulated scheduler dispatches it after the GUI has gone idle.
  const sites = [0x6003078f, 0x60030899];
  const previous = new Map(sites.map(addr => [addr, lab.hooks.get(addr)]));
  let queued = false;
  let createStatus = 0x10f0;
  let activateStatus = 0;
  lab.hook(disasm(sites[0]), (h, r) => {
    const request = Buffer.from(lab.sim.read(r.a0, 24));
    assert.deepEqual([...Array(6).keys()].map(i => request.readUInt32LE(i*4)),
      [0, 0, enhanceConfig.asyncEntryAddress, 56, 0xc000, 0]);
    h.finish(r, {d0:createStatus >>> 0});
  }, 'Enhance task creation');
  lab.hook(disasm(sites[1]), (h, r) => {
    assert.equal(r.d0, 0x10f0);
    assert(!queued);
    queued = activateStatus === 0;
    h.finish(r, {d0:activateStatus >>> 0});
  }, 'Enhance task activation');
  return {
    pending: () => queued,
    createStatus: value => { createStatus = value; },
    activateStatus: value => { activateStatus = value; },
    complete() {
      assert(queued);
      queued = false;
      assert.equal(lab.sim.u32(enhanceConfig.asyncSaveAddress), 1);
      lab.calls(disasm(enhanceConfig.asyncEntryAddress), {}, undefined, undefined, 200000);
      assert.equal(lab.sim.u32(enhanceConfig.asyncSaveAddress), 0);
    },
    restore() {
      for (const [addr, hook] of previous) {
        if (hook) lab.hooks.set(addr, hook);
        else lab.hooks.delete(addr);
      }
    },
  };
}

// Supply the missing component data and media service at their boundaries.
// E147's save_start, geometry selection, error branch, and our deferral all run.
function isDmlMarker(address) {
  const name = Buffer.from(lab.sim.read(address, 24)).toString().split('\0', 1)[0];
  return /^C:\\OM3MOD\\SR\\DML(?:ON|ZERO|FIX|SR|MAT)\.TXT$/.test(name);
}

function fixtureSaveStart() {
  const stock = new Map();
  function hook(address, callback) {
    stock.set(address, lab.hooks.get(address));
    lab.hook(disasm(address), callback, 'native Trim save-start fixture');
  }
  const geometryMethod = lab.alloc(Buffer.from('f0fc', 'hex'), 2);
  const vtable = Buffer.alloc(160);
  vtable.writeUInt32LE(geometryMethod, 156);
  const geometry = lab.alloc(Buffer.from(Uint32Array.of(lab.alloc(vtable, 4)).buffer), 4);
  const ownerData = Buffer.alloc(1516);
  ownerData.writeUInt32LE(geometry, 1068);
  ownerData.writeUInt16LE(160, 1478);
  ownerData.writeUInt16LE(120, 1480);
  const owner = lab.alloc(ownerData, 4);
  const checks = [], errors = [], operations = [], snapshots = [];
  const traceFile = 0x70000000;
  let mediaStatus = 0, operationStatus = 0;
  hook(geometryMethod, (h,r) => {
    lab.sim.write(r.a1+4, Buffer.from(Uint16Array.of(160,120).buffer));
    h.finish_calls(r);
  });
  for (const address of [0x60d6a25c,0x60d6a266,0x60d6a2c5,0x60d6a34e,0x60d6a359,
    0x60d6a362,0x60d6a3d5,0x60d6a3e0,0x60d6a3e9,0x60d6a3f9])
    hook(address, (h,r) => h.skip_call(r));
  hook(0x60bfdca5, (h,r) => h.finish(r, {d0:1}));
  hook(0x60bcfdde, (h,r) => h.finish(r, {d0:11}));
  hook(0x60bcf724, (h,r) => h.finish(r, {d0:12}));
  hook(0x60c724b3, (h,r) => {
    if (r.d1 === 47) errors.push(lab.sim.u32(lab.sim.u32(r.sp+32)));
    else assert.equal(r.d1, 39);
    h.finish(r, {});
  });
  for (const address of [0x60d6a330,0x60d6a3b7])
    hook(address, (h,r) => h.skip_call({...r, a0:0}));
  hook(0x60431b06, (h,r) => {
    checks.push([r.d0,r.d1,r.a0,r.a1,lab.sim.u32(r.sp+48)]);
    h.return_here({...r, d0:mediaStatus}, [0xf0,44]);
  });
  hook(0x60c6e6e2, (h,r) => {
    assert.deepEqual([r.a0,r.d0,r.d1,r.a1], [owner,0,25,0x62b6c85c]);
    assert.equal(lab.sim.u32(r.sp+56), lab.sim.u32(0x6036bb78));
    operations.push(r.a0);
    h.return_here({...r, d0:operationStatus}, [0xf0,52]);
  });
  hook(0x608d4d22,(h,r) => {
    if (isDmlMarker(r.a0)) return h.finish(r,{a0:0});
    const name = Buffer.from('C:\\OM3MOD\\SR\\M5SAVE.BIN\0');
    assert.deepEqual(Buffer.from(lab.sim.read(r.a0,name.length)),name);
    h.finish(r,{a0:traceFile});
  });
  hook(0x608d4da9,(h,r) => {
    assert.deepEqual([r.a0,r.d0,r.d1,r.a1],[TRACE_BASE,1,2064,traceFile]);
    const data = Buffer.from(lab.sim.read(r.a0,r.d1));
    assert.equal(data.readUInt32LE(),TRACE_MAGIC);
    const at = 16+((data.readUInt32LE(4)-1)&127)*16;
    snapshots.push([data.readUInt32LE(at+4),data.readUInt32LE(at+8),data.readUInt32LE(at+12)]);
    h.finish(r,{d0:r.d1});
  });
  hook(0x608d4d2b,(h,r) => {
    assert.equal(r.a0,traceFile);
    h.finish(r,{d0:0});
  });
  // Enter save_start by its stock CALL ABI inside the GUI transport fixture.
  // Preserve the CALLS return register across that nested call.
  const entry = lab.alloc(Buffer.alloc(24), 4);
  const setup = Buffer.from('f8fef8f2e04204dd00000000f0105804f2f2f8fe08de0000','hex');
  setup.writeInt32LE(0x60d6a23f-(entry+7),8);
  lab.sim.write(entry,setup);
  return {
    checks, errors, operations, snapshots, owner, entry,
    mediaStatus: value => { mediaStatus = value; },
    operationStatus: value => { operationStatus = value; },
    run: () => lab.call(disasm(0x60d6a23f), {a0:owner}, null, [0xf0,16], 200000),
    restore() {
      for (const [address, prior] of stock) {
        if (prior) lab.hooks.set(address, prior);
        else lab.hooks.delete(address);
      }
    },
  };
}

// The combined parent carries Games, ES sound and this Enhance build. Each
// feature reaches the menu through a different shared entry point, so a boot
// of the assembled main block has to show all three rather than just not crash.
function runCombined() {
  const texts = () => lab.draw_log.filter(item => item.op === 'text').map(item => item.text);
  const state = () => lab.state_names.get(lab.state());
  const result = {start: state(), trail: [], checks: {}};
  const mark = label => result.trail.push([label, state()]);

  // ES sound: MENU opens the Setup pages; RIGHT reaches page 2, where the
  // third row is the inserted setting. A half press returns from playback to
  // the shooting screen first.
  press('s1');
  idle(2500);
  mark('after-s1');
  lab.draw_log.length = 0;
  press('menu');
  result.checks.setupPanel = Buffer.from(lab.sim.read(0x6037e8cc, 2)).readUInt16LE(0);
  result.checks.menuText = texts().slice(-30);
  mark('after-menu');
  press('right');
  result.checks.page2Panel = Buffer.from(lab.sim.read(0x6037e8cc, 2)).readUInt16LE(0);
  result.checks.page2Text = texts().slice(-30);
  mark('after-right');
  for (let i = 0; i < 3; i++) press('down');
  const setupText = texts();
  result.checks.setupState = state();
  result.checks.setupText = setupText.slice(-24);
  result.checks.soundRow = setupText.includes('ES sound');
  press('ok');
  result.checks.soundEditing = state();
  result.checks.soundChoices = texts().slice(-24);
  press('menu');
  press('menu');
  mark('after-setup');

  // Games: the accepted r5 path is OK twice, thirteen rows down, then OK.
  lab.draw_log.length = 0;
  press('ok');
  press('ok');
  for (let i = 0; i < 13; i++) press('down');
  result.checks.gamesSelected = lab.sim.read(0x60f5a2d4, 1)[0];
  press('ok');
  result.checks.gamesState = state();
  result.checks.gamesText = texts().slice(-16);
  result.checks.gamesLauncher = lab.sim.read(0x60f5a2d4, 1)[0] === 1 && /^SS_MENU_LV/.test(state());
  press('menu');

  result.checks.pass = result.checks.soundRow && result.checks.gamesLauncher;
  return result;
}

// Differential probe. The same scripted input and the same observation points
// run on a stock image and on the patched image; compare_isolation.py decides
// whether the two traces agree outside the inserted row.
function runIsolation() {
  const u16 = (sim, address) => Buffer.from(sim.read(address >>> 0, 2)).readUInt16LE(0);
  const u32 = (sim, address) => Buffer.from(sim.read(address >>> 0, 4)).readUInt32LE(0);
  const states = [], menus = [], submissions = [];
  const state = () => lab.state_names.get(lab.state());
  const diag = {menuState: 0, hook: 0, copyLoop: 0, stringHook: 0, curve: []};

  // Diagnostic observers are opt-in: hooking this many firmware addresses is
  // itself enough to disturb the replay's menu, so the comparable run installs
  // none of them.
  if (process.env.ISO_DIAG) {
    lab.observe(disasm(0x612C2370), (l, r) => {
      diag.menuState++;
      const record = r.a0 >>> 0;
      let count = null, pointer = null, avail = null;
      try {
        count = u16(l.sim, record + 200);
        pointer = u32(l.sim, record + 1624);
        if (pointer) avail = Buffer.from(l.sim.read(pointer, 32)).toString('hex');
      } catch {}
      if (menus.length < 40) menus.push({count, pointer: pointer && `0x${pointer.toString(16)}`, avail});
    }, 'isolation-menu-state');
    lab.observe(disasm(enhanceConfig.menuStateAddress), () => { diag.hook++; }, 'isolation-hook');
    lab.observe(disasm(enhanceConfig.uiAddress+5), (l, r) => {
      diag.stringHook++;
      if (r.d0 === 0x7f0a) diag.enhanceLookups = (diag.enhanceLookups ?? 0) + 1;
    }, 'isolation-string');
    lab.observe(disasm(0x612C23A2), (l, r) => {
      diag.copyLoop++;
      if (diag.curve.length < 40) diag.curve.push([r.d0 & 0xffff, r.d1 & 0xffff]);
    }, 'isolation-copy-loop');
    lab.observe(disasm(0x60B08255), (l, r) => {
      submissions.push([r.d0, r.d1, r.a0, r.a1, r.a2]
        .map(v => v === undefined ? null : v >>> 0).join(','));
    }, 'isolation-submit');
  }

  states.push(state());
  // Both images get the same documented substitutions: the replay's image-type
  // reply and the three availability bytes the probe needed to list the group.
  // They are identical on both sides, so they cannot bias the comparison.
  const playComponent = camapp.play_component.bind(camapp);
  const fixture = [[0x61271734, 'c82a', 'ca02'], [0x6125f2af, '6a', '3a'],
    [0x6125f2c5, '6a', '3a']];
  let rows = [], rects = [], drawn = [], drawLog = [];
  try {
    const imgType = Number(process.env.ISO_TYPE ?? 1);
    camapp.play_component = (name, h, r) => name === 'get_img_type'
      ? h.finish(r, {d0: imgType}) : playComponent(name, h, r);
    for (const [address, stock, value] of fixture) {
      assert.equal(Buffer.from(lab.sim.read(address, stock.length/2)).toString('hex'), stock);
      lab.sim.write(address, Buffer.from(value, 'hex'));
    }
    lab.draw_log.length = 0;
    press('ok');
    states.push(state());
    drawn = lab.draw_log.filter(item => item.op === 'text').map(item => item.text);
    rows = drawn.slice(drawn.indexOf('JPEG Edit'));
    rects = lab.draw_log.filter(item => item.op === 'rect')
      .map(item => `${item.x},${item.y},${item.w},${item.h},${item.colour}`);
    // The whole paint pass is the strongest comparable record: text, geometry
    // and the colour that carries enabled/disabled state. Allocations differ
    // between runs, so the pointer-valued fields are dropped.
    const volatile = new Set(['record', 'data', 'gc', 'device', 'caller', 'src', 'dst']);
    drawLog = lab.draw_log.map(item => Object.fromEntries(
      Object.entries(item).filter(([key]) => !volatile.has(key))));
    press('play'); states.push(state());
    press('play'); states.push(state());
  } finally {
    camapp.play_component = playComponent;
    for (const [address, stock] of fixture) lab.sim.write(address, Buffer.from(stock, 'hex'));
  }

  return {
    model: 'isolation',
    image: enhanceConfig ? 'patched' : 'stock',
    substitutions: [`get_img_type=${process.env.ISO_TYPE ?? 1}`, ...fixture.map(([address, stock, value]) =>
      `${address.toString(16)}:${stock}->${value}`)],
    states,
    rows,
    rects,
    drawLog,
    menus,
    diag,
    submissions,
    cardImages: camapp.card_images(),
    originalSha256: createHash('sha256').update(readCard(original)).digest('hex'),
  };
}

function verifyEnhanceSubmission() {
  const saved = new Map();
  const hook = (addr, fn) => {
    saved.set(addr, lab.hooks.get(addr));
    lab.hook(disasm(addr), fn, 'image submission fixture');
  };
  const pool = lab.alloc(Buffer.alloc(120), 4);
  const geometry = Buffer.alloc(8);
  for (const [i, value] of [36, 42, 160, 120].entries()) geometry.writeUInt16LE(value, 2*i);
  const edit = Buffer.alloc(32); edit.writeUInt16LE(7, 12);
  const input = {a0: lab.alloc(Buffer.alloc(16), 4), a1: lab.alloc(geometry, 4),
    d0: 1, d1: lab.alloc(edit, 4)};
  const pass = (h, r) => h.finish(r, {d0: 0});
  const requests = [];
  const jpegRequests = [];
  let encoderSize;
  let token, notification, completion, waiter;
  let waits = 0;
  try {
    for (const target of [0x60ae7412, 0x6040d06f, 0x6040d4b7, 0x6040d51a, 0x6040d103, 0x6040d196])
      hook(target, pass);
    hook(0x60bcf724, (h, r) => h.finish(r, {d0: 2}));
    hook(0x60416784, (h, r) => h.finish(r, {d0: pool}));
    hook(0x60416878, (h, r) => {
      assert.equal(lab.sim.u32(r.a0+12), pool);
      const request = Buffer.from(lab.sim.read(pool, 28));
      if (request.readUInt16LE(6) === 144)
        jpegRequests.push({handle: request.readUInt32LE(8), size: encoderSize});
      else
        requests.push(request);
      h.finish(r, {d0: token});
    });
    // Let E147 construct, match, and read its own completion object. Supply
    // the event bus and semaphore in place of the asynchronous RTOS tasks.
    for (const target of [0x60ae7b35, 0x60ae7b5a, 0x60b2f809, 0x60b2f6f6,
      0x60af0dd8, 0x60aee352, 0x60ae7b96, 0x60ae7baa, 0x60af0eb3]) hook(target, pass);
    hook(0x60aee4b8, (h, r) => {
      assert.equal(r.d0, token);
      assert.equal(r.a1, 0x60431820);
      h.finish(r);
    });
    hook(0x60af0d0d, (h, r) => {
      waiter = r.a1;
      assert.equal(lab.sim.u32(waiter+24), token);
      h.finish(r, {d0: 0});
    });
    hook(0x60ae7bbf, (h, r) => {
      waits++;
      assert.equal(r.a0, waiter+28);
      assert.equal(r.d0, 0xffffffff);
      if (!notification) h.finish(r);
      else h.finish_after(r, disasm(0x60af0b8e), {a0: waiter, d0: notification, d1: completion});
    });
    for (const [address, target] of enhanceConfig.submitTrampolines) {
      const substitute = lab.hooks.get(target);
      if (substitute) hook(address, substitute[0]);
    }
    const results = {};
    const invoke = () => lab.call(disasm(enhanceConfig.cropEditAddress), input, null, [0xf0, 92], 100000).d0;
    const cases = [
      ['success', 0xf0030000, 0xf0030001, 0, 0, 1],
      ['worker-error', 0xf0040000, 0xf0040001, 0x3901, 0x3901, 1],
      ['other-transaction', 0xf0050000, 0xf0040001, 0, 0xffffffff, 1],
      ['no-completion', 0xf0060000, 0, 0, 0xffffffff, 1],
      ['no-token', 0, 0, 0, 0x3901, 0],
      ['malformed-token', 0xf0030001, 0, 0, 0x3901, 0],
    ];
    for (const [name, issued, event, payload, expected, expectedWaits] of cases) {
      token = issued; notification = event; completion = payload; waits = 0;
      const result = invoke();
      assert.equal(result, expected, name);
      assert.equal(waits, expectedWaits, name);
      results[name] = result;
    }
    edit.writeUInt16LE(22, 12);
    lab.sim.write(input.d1, edit);
    assert.equal(invoke(), 0x3901);
    assert.equal(requests.length, cases.length);
    for (const request of requests) {
      assert.equal(request.readUInt16LE(6), enhanceConfig.imageCommand);
      assert.equal(request.readUInt32LE(8), 1);
      assert.equal(request.readUInt32LE(12), 2);
      assert.deepEqual([...Array(6).keys()].map(i => request.readUInt16LE(16+2*i)),
        [160, 120, 36, 42, 160, 120]);
    }

    // The component's operation-25 callback owns the confirmed sensor rectangle.
    // Run its native request builders with fixture component and RTOS services.
    const area = Buffer.alloc(400);
    area.writeUInt32LE(3, 316); // Stock landscape preset table for large JPEGs.
    for (const [index, value] of [36, 42, 160, 120].entries())
      area.writeUInt16LE(value, 388+index*2);
    const trim = Buffer.alloc(8);
    trim.writeUInt32LE(0x60e995ec, 0);
    trim.writeUInt32LE(lab.alloc(area, 4), 4);
    const component = Buffer.alloc(1552);
    component.writeUInt32LE(0x60f020b0, 0);
    component.writeUInt32LE(lab.alloc(trim, 4), 1068);
    component.writeUInt16LE(5184, 1426);
    component.writeUInt16LE(3888, 1428);
    component.writeUInt32LE(71, 1512);
    for (const [index, value] of [36, 42, 160, 120].entries())
      component.writeUInt16LE(value, 1474+index*2);
    const owner = lab.alloc(component, 4);
    const failureSnapshots = [];
    const traceFile = 0x70000000;
    let traceOpen = false;
    hook(0x608d4d22, (h, r) => {
      if (isDmlMarker(r.a0)) return h.finish(r, {a0: 0});
      assert(!traceOpen);
      const path = 'C:\\OM3MOD\\SR\\M5SAVE.BIN\0';
      assert.equal(Buffer.from(lab.sim.read(r.a0, path.length)).toString(), path);
      assert.equal(Buffer.from(lab.sim.read(r.a1, 3)).toString(), 'wb\0');
      traceOpen = true;
      h.finish(r, {a0: traceFile});
    });
    hook(0x608d4da9, (h, r) => {
      assert(traceOpen);
      assert.deepEqual([r.a0, r.d0, r.d1, r.a1], [0xa0356060, 1, 2064, traceFile]);
      const data = Buffer.from(lab.sim.read(r.a0, r.d1));
      assert.equal(data.readUInt32LE(0), 0x4d355452);
      const seq = data.readUInt32LE(4);
      const offset = 16 + ((seq - 1) & 127) * 16;
      assert.equal(data.readUInt32LE(offset), seq);
      assert.equal(data.readUInt32LE(offset + 4), 15);
      failureSnapshots.push(data.readUInt32LE(offset + 8));
      fs.writeFileSync(file('M5SAVE.BIN'), data);
      h.finish(r, {d0: r.d1});
    });
    hook(0x608d4d2b, (h, r) => {
      assert(traceOpen);
      assert.equal(r.a0, traceFile);
      traceOpen = false;
      h.finish(r, {d0: 0});
    });
    for (const target of [0x60c00bb0, 0x60bfdca5, 0x60bfdf55, 0x60c74073,
      0x60c758d1, 0x60c72c3f, 0x60c722cf, 0x60c72303, 0x60bcf77d]) hook(target, pass);
    hook(0x60bcfdde, (h, r) => h.finish(r, {d0: 1}));
    hook(0x608b4b5a, (h, r) => h.finish(r, {a0: 0}));
    lab.observe(disasm(0x604291cb), (h, r) => {
      const size = Buffer.from(lab.sim.read(r.a1, 4));
      encoderSize = [size.readUInt16LE(), size.readUInt16LE(2)];
    }, 'native encoder size');
    const setPhase = phase => {
      const value = Buffer.alloc(4);
      value.writeUInt32LE(phase);
      lab.sim.write(enhanceConfig.enhancePhaseAddress, value);
    };
    const invokeSave = () => lab.calls(disasm(0x60c7031d), {a0: owner}, undefined, undefined, 300000);
    const preset = index => lab.call(disasm(0x60d68268), {a0:owner, d0:index}, null, [0xf0,60], 100000).d0;
    const nativeResize = [];
    let resizedCrop;
    const submittedBeforeSave = requests.length;
    try {
      token = 0xf0070000; notification = 0xf0070001;
      setPhase(0);
      assert.equal(preset(10), 0, 'ordinary Crop offers its 3200 × 2400 preset');
      invokeSave();
      assert.equal(requests.length, submittedBeforeSave);
      setPhase(1);
      assert.equal(preset(8), 0, 'Enhance offers 2560 × 1920 on a full-size image');
      assert.equal(preset(10), 1, 'Enhance skips 3200 × 2400');
      setPhase(3);
      completion = 0;
      invokeSave();
      const request = requests.at(-1);
      assert.equal(request.readUInt16LE(6), enhanceConfig.imageCommand);
      assert.deepEqual([request.readUInt32LE(8), request.readUInt32LE(12)], [1, 2]);
      assert.deepEqual([...Array(6).keys()].map(i => request.readUInt16LE(16+2*i)),
        [160,120,36,42,160,120]);
      completion = 0x3901;
      invokeSave();
      assert.equal(requests.length, submittedBeforeSave+2);
      assert.deepEqual(jpegRequests, [{handle:2, size:[160,120]}, {handle:2, size:[320,240]}]);
      assert.deepEqual(failureSnapshots, enhanceConfig.dmlRelease ? [] : [0x3901]);
      const search = enhanceConfig.patches.find(patch => patch.address === 0x60d6c0dc);
      if (search) {
        const resize = verifyEnhanceResize({search, owner, hook, setPhase});
        nativeResize.push(...resize.steps);
        resizedCrop = resize.crop;
        const [left, top, width, height] = resizedCrop;
        setPhase(3);
        completion = 0;
        invokeSave();
        const resized = requests.at(-1);
        assert.deepEqual([...Array(6).keys()].map(i => resized.readUInt16LE(16+2*i)),
          [width,height,left,top,width,height]);
        assert.deepEqual(jpegRequests.at(-1), {handle:2, size:[640,480]});
        assert.equal(requests.length, submittedBeforeSave+3);
      }
      assert(!traceOpen);
    } finally {
      setPhase(0);
    }
    return {nativeEnhanceCommand: enhanceConfig.imageCommand, nativeCompletionResults: results,
      confirmedSaveEncoderRequests: jpegRequests, nativeResize, resizedCrop,
      confirmedSaveFailureSnapshots: failureSnapshots};
  } finally {
    for (const [address, prior] of saved) {
      if (prior) lab.hooks.set(address, prior);
      else lab.hooks.delete(address);
    }
  }
}

function verifyEnhanceResize({search, owner, hook, setPhase}) {
  const requestSlot = 0x6036bb78;
  const oldRequest = Buffer.from(lab.sim.read(requestSlot, 4));
  const oldCode = Buffer.from(lab.sim.read(search.address, 5));
  const dialRequest = lab.alloc(Buffer.alloc(20), 4);
  const pointer = Buffer.alloc(4);
  pointer.writeUInt32LE(dialRequest);
  const steps = [];
  for (const target of [0x60c7284f, 0x60c727b2, 0x60d68e38, 0x60dd7ddb,
    0x60dbd132, 0x60dd7dec]) hook(target, (h, r) => h.finish(r, {d0:0}));
  hook(0x60dd92d6, (h, r) => h.finish(r, {a0:0}));
  const writeHalfwords = (address, values) => {
    const bytes = Buffer.alloc(2*values.length);
    values.forEach((value, index) => bytes.writeUInt16LE(value, 2*index));
    lab.sim.write(address, bytes);
  };
  const halfwords = (address, count) => {
    const bytes = Buffer.from(lab.sim.read(address, 2*count));
    return Array.from({length:count}, (_, idx) => bytes.readUInt16LE(2*idx));
  };
  const turn = (direction, index, width, height) => {
    writeHalfwords(dialRequest+16, [direction]);
    lab.call(disasm(0x60d6c07e), {a0:owner}, null, [0xf0,16], 300000);
    const picked = [lab.sim.u32(owner+1432), ...halfwords(owner+1486, 2)];
    assert.deepEqual(picked, [index,width,height], `native dial direction ${direction}`);
    assert.deepEqual(halfwords(owner+1478, 2), [width,height], 'native sensor extent follows the dial');
    steps.push(picked);
  };
  lab.sim.write(requestSlot, pointer);
  try {
    writeHalfwords(owner+1432, [8,0]);
    writeHalfwords(owner+1448, [2592,1944]);
    writeHalfwords(owner+1456, [5184,3888]); // Fixture preview uses sensor coordinates.
    writeHalfwords(owner+1460, [0,0,5184]);
    writeHalfwords(owner+1474, [1332,1004,2560,1920]);
    writeHalfwords(owner+1486, [2560,1920]);
    setPhase(0);
    turn(0, 10, 3200, 2400); // Ordinary Crop retains the stock size table.
    writeHalfwords(owner+1432, [8,0]);
    setPhase(1);
    // The earlier build searched the stock source-size table and wrapped back
    // to the only permitted size after a shrink detent on this JPEG.
    lab.sim.write(search.address, Buffer.from(search.expected, 'hex'));
    turn(1, 8, 2560, 1920);
    lab.sim.write(search.address, oldCode);
    const sizes = [[6,1920,1440],[5,1600,1200],[4,1280,960],
      [3,1024,768],[2,640,480],[1,320,240]];
    for (const size of sizes) turn(1, ...size);
    turn(1, 1, 320, 240);
    const crop = halfwords(owner+1474, 4);
    for (const size of sizes.slice(0, -1).reverse()) turn(0, ...size);
    turn(0, 8, 2560, 1920);
    turn(0, 8, 2560, 1920);
    writeHalfwords(owner+1426, [1600,1200]);
    writeHalfwords(owner+1432, [2,0]);
    writeHalfwords(owner+1478, [640,480]);
    writeHalfwords(owner+1486, [640,480]);
    turn(0, 2, 640, 480); // A smaller original imposes a lower ceiling.
    writeHalfwords(owner+1426, [5184,3888]);
    writeHalfwords(owner+1474, crop);
    assert(crop[0] + crop[2] <= 5184 && crop[1] + crop[3] <= 3888);
    return {steps, crop};
  } finally {
    lab.sim.write(search.address, oldCode);
    lab.sim.write(requestSlot, oldRequest);
  }
}

function verifyEnhanceUi() {
  // Supply the fixture JPEG type and enter the same native wizard group that
  // playback's JPEG Edit row selects. OM-Emu lacks the JPEG-edit capability reply.
  const playComponent = camapp.play_component.bind(camapp);
  camapp.play_component = (name, h, r) => name === 'get_img_type'
    ? h.finish(r, {d0: 1}) : playComponent(name, h, r);
  const fixture = [[0x61271734, 'c82a', 'ca02'], [0x6125f2af, '6a', '3a'], [0x6125f2c5, '6a', '3a']];
  for (const [address, stock, value] of fixture) {
    assert.equal(Buffer.from(lab.sim.read(address, stock.length/2)).toString('hex'), stock);
    lab.sim.write(address, Buffer.from(value, 'hex'));
  }
  try {
    lab.draw_log.length = 0;
    press('ok');
    const text = lab.draw_log.filter(item => item.op === 'text').map(item => item.text);
    const crop = text.indexOf('@A01E@');
    assert(crop > text.indexOf('JPEG Edit'));
    assert.equal(text[crop+1], 'Enhance 2×');
    const rows = text.slice(text.indexOf('JPEG Edit'), crop+3);
    press('play'); press('play');
    assert.match(lab.state_names.get(lab.state()), /^SS_PLAY_SINGLE/);
    // Enter the stock Busy wizard and route its application request to the
    // real save_start routine. The operation fixture stands in at operation 25.
    for (const address of [0x6125f2af, 0x6125f2c5]) lab.sim.write(address, Buffer.from([81]));
    const saveEntry = 0x612d489b;
    const save = lab.hooks.get(saveEntry);
    const scheduler = deferEnhanceTask();
    const saveStart = fixtureSaveStart();
    const wantedSnapshots = records => enhanceConfig.dmlRelease ? [] : records;
    lab.hook(disasm(saveEntry), (h, r) => {
      h.finish_after(r, disasm(saveStart.entry), {a0:saveStart.owner});
    }, 'Busy screen playback application transport');
    const write = (address, value) => {
      const word = Buffer.alloc(4); word.writeUInt32LE(value); lab.sim.write(address, word);
    };
    const slot = 0xa0355000;
    try {
      write(enhanceConfig.enhancePhaseAddress, 0);
      saveStart.run();
      assert.deepEqual(saveStart.operations, [saveStart.owner]);
      assert(!scheduler.pending(), 'ordinary Crop must submit operation 25 inline');
      saveStart.mediaStatus(0x3903);
      write(enhanceConfig.enhancePhaseAddress, 3);
      saveStart.run();
      assert.deepEqual(saveStart.errors, [0xf000004f]);
      assert.deepEqual(saveStart.snapshots, wantedSnapshots([[18,1,0x3903]]));
      assert(!scheduler.pending(), 'failed preflight must not start Enhance work');
      assert.deepEqual(saveStart.operations, [saveStart.owner]);
      saveStart.mediaStatus(0);
      scheduler.createStatus(-33);
      saveStart.run();
      assert(!scheduler.pending(),'a rejected create must leave the task idle');
      scheduler.createStatus(0x10f0);
      scheduler.activateStatus(-25);
      saveStart.run();
      assert(!scheduler.pending(),'a rejected activation must clear the pending job');
      assert.equal(lab.sim.u32(enhanceConfig.asyncSaveAddress),0);
      assert.deepEqual(saveStart.snapshots, wantedSnapshots([[18,1,0x3903], [50,1,0xffffffdf], [50,2,0xffffffe7]]));
      scheduler.activateStatus(0);
      saveStart.operationStatus(0);
      write(enhanceConfig.enhancePhaseAddress, 2);
      lab.draw_log.length = 0;
      press('ok');
      assert(lab.draw_log.some(item => item.op === 'text' && item.text === 'Busy'),
        JSON.stringify({checks:saveStart.checks, errors:saveStart.errors,
          pending:scheduler.pending(), phase:lab.sim.u32(enhanceConfig.enhancePhaseAddress),
          state:lab.state_names.get(lab.state()),
          text:lab.draw_log.filter(item => item.op === 'text').map(item => item.text)}));
      assert.equal(saveStart.operations.length, 1, 'Busy draws before Enhance operation 25');
      assert(scheduler.pending());
      assert.equal(lab.sim.u32(enhanceConfig.enhancePhaseAddress), 3);
      assert.deepEqual(saveStart.checks, [[11,12,120,160,1], ...Array.from({length:4},()=>[11,12,320,240,1])]);
      const job = lab.sim.u32(enhanceConfig.enhanceJobAddress);
      assert.equal(job, lab.sim.u32(slot+4)+1);
      write(slot+4, job);
      write(slot+12, 0);
      write(slot+40, 4);
      const widths = [];
      const assertErased = at => {
        const rects = lab.draw_log.slice(at).filter(item =>
          item.op === 'rect' && item.layer === 1 && item.x === 300 && item.y === 326
          && item.colour === 255 && item.w === 300 && item.h === 14);
        assert.deepEqual(rects.map(item => item.record), [0x62b77c74, 0x62b77c84]);
      };
      const barPainted = at => lab.draw_log.slice(at).some(item =>
        item.op === 'rect' && item.layer === 1 && item.x === 300 && item.y === 326
        && item.colour === 13 && item.w === 300 && item.h === 14);
      const beforeWrongJob = lab.draw_log.length;
      write(slot+36, 2);
      lab.call(disasm(enhanceConfig.postProgressAddress), {d0: job+1}, null, [0, 4]);
      idle(220);
      assert(!barPainted(beforeWrongJob), 'events addressed to another job must not paint the bar');
      for (const [count, expected] of [[0, 0], [1, 71], [3, 219], [4, 293]]) {
        const at = lab.draw_log.length;
        const eventStart = lab.events.length;
        write(slot+36, count);
        lab.call(disasm(enhanceConfig.postProgressAddress), {d0: job}, null, [0, 4], 100000);
        idle(220);
        const rects = lab.draw_log.slice(at).filter(item => item.op === 'rect' && item.layer === 1);
        if (count) assert(rects.some(item => item.colour === 33 && item.w === 296),
          `Busy update ${count}: ${JSON.stringify(lab.events.slice(eventStart).filter(event => event[1] !== '0x0001').slice(-16))}`);
        const width = rects.find(item => item.colour === 16)?.w ?? 0;
        assert.equal(width, expected);
        widths.push(width);
      }
      const end = lab.draw_log.length;
      assert.equal(saveStart.operations.length, 1);
      scheduler.complete();
      idle(220);
      assert.equal(saveStart.operations.length, 2);
      assert.deepEqual(saveStart.errors, [0xf000004f,0xf0000001,0xf0000001]);
      assert.deepEqual(saveStart.snapshots,
        wantedSnapshots([[18,1,0x3903], [50,1,0xffffffdf], [50,2,0xffffffe7]]));
      assertErased(end);
      assert.equal(lab.sim.u32(enhanceConfig.enhancePhaseAddress), 0);
      assert.equal(lab.sim.u32(enhanceConfig.enhanceJobAddress), 0);
      const afterSuccess = lab.draw_log.length;
      lab.call(disasm(enhanceConfig.postProgressAddress), {d0: job}, null, [0, 4]);
      idle(220);
      assert(!barPainted(afterSuccess), 'a late progress event must not repaint a completed job');

      // Reuse the cached stock Busy wizard to test its independent dismissal event.
      write(enhanceConfig.enhancePhaseAddress, 3);
      write(enhanceConfig.enhanceJobAddress, job);
      write(slot+36, 1);
      lab.call(disasm(enhanceConfig.postProgressAddress), {d0: job}, null, [0, 4]);
      idle(220);
      const atDismiss = lab.draw_log.length;
      lab.call(disasm(0x61296ccb), {d0:0x9abb,d1:0}, null, [0x20,64]);
      idle(220);
      assertErased(atDismiss);
      assert.equal(lab.sim.u32(enhanceConfig.enhancePhaseAddress), 0);
      assert.equal(lab.sim.u32(enhanceConfig.enhanceJobAddress), 0);
      assert(!barPainted(atDismiss));

      // Exercise the deferred operation's own error and native log path.
      saveStart.operationStatus(1);
      write(enhanceConfig.enhancePhaseAddress, 3);
      saveStart.run();
      scheduler.complete();
      assert.deepEqual(saveStart.errors, [0xf000004f,0xf0000001,0xf0000001,0xf0000001]);
      assert.deepEqual(saveStart.snapshots,
        wantedSnapshots([[18,1,0x3903], [50,1,0xffffffdf], [50,2,0xffffffe7], [51,1,1]]));
      if (enhanceConfig.dmlRelease) assert.deepEqual(readTrace().records, []);
      write(enhanceConfig.enhancePhaseAddress, 0);
      return {nativeJpegEditRows: rows, nativeBarWidths: widths, nativeBarClearedOnError: true,
        nativeBarClearedOnSuccess: true, lateProgressIgnored: true,
        nativeSaveRejection: '0xf0000001', nativeBusyBeforeSave: true,
        confirmedSaveMediaChecks: saveStart.checks, mediaPreflightRejectedBeforeOperation: true,
        earlySaveSnapshots: saveStart.snapshots,
        ...(enhanceConfig.dmlRelease && {nativeDiagnosticWritesAbsent: true})};
    } finally {
      saveStart.restore();
      scheduler.restore();
      if (save) lab.hooks.set(saveEntry, save);
      else lab.hooks.delete(saveEntry);
    }
  } finally {
    camapp.play_component = playComponent;
    for (const [address, stock] of fixture) lab.sim.write(address, Buffer.from(stock, 'hex'));
  }
}

function runEnhance() {
  const hostEnhance = step => execFileSync(python, [
    fileURLToPath(new URL('enhance.py', import.meta.url)), step, out], { stdio: 'inherit' });
  const start = performance.now();
  hostEnhance('process-card');
  const result = JSON.parse(fs.readFileSync(file('enhance-result.json')));
  let playbackSeconds;
  const saved = saveCopy(original, originalBytes, record, () => {
    playbackSeconds = (performance.now() - start)/1000;
    hostEnhance('verify-card');
  });
  const inference = {
    lanczos: 'none', 'arm-neon-simulator': 'arm-neon-simulator',
    cpu: 'host', cuda: 'host',
  }[result.engine];
  assert(inference);
  return { ...saved, ...result, trigger: 'replay', jpegCodec: 'host',
    inference, playbackSeconds };
}

function runM5(fromPool = false) {
  const useImagePools = bridge || enhance;
  // Replay the stock landscape Trim request for a 320 × 240 fixture.
  // Substitute the image pools and decoder metadata. Capture the
  // descriptors before crossing into the camera's hardware scaler.
  const trim = Buffer.alloc(44);
  const fields = [[8, 1], [12, 2], [16, 160], [18, 120],
    [20, 36], [22, 42], [24, 160], [26, 120]];
  for (const [offset, value] of fields) {
    if (offset < 16) trim.writeUInt32LE(value, offset);
    else trim.writeUInt16LE(value, offset);
  }
  const dimensions = Buffer.alloc(4);
  dimensions.writeUInt16LE(320, 0); dimensions.writeUInt16LE(240, 2);
  const dims = lab.alloc(dimensions, 4), editedDims = lab.alloc(Buffer.alloc(4), 4);
  const metadata = lab.alloc(Buffer.alloc(24), 4);
  const previous = new Map();
  const pools = [0, 0xa5350000, 0xa5450000, 0xa5550000];
  let descriptors;
  let scalerArgs;
  let requests = 0, calls = 0, response = 0;
  function hook(addr, fn) {
    if (!previous.has(addr)) previous.set(addr, lab.hooks.get(addr));
    lab.hook(disasm(addr), fn, 'SESR-M5 Trim fixture');
  }
  function restoreHooks() {
    for (const [addr, prior] of previous) {
      if (prior) lab.hooks.set(addr, prior);
      else lab.hooks.delete(addr);
    }
    previous.clear();
  }
  const noOp = (h, r) => h.finish(r);
  hook(0x618e0126, noOp);
  hook(0x618e013a, noOp);
  hook(0x50002a15, (h, r) => {
    assert.equal(r.d0, 0); assert.equal(r.d1, 24);
    lab.sim.write(r.a0, Buffer.alloc(24));
    h.finish(r);
  });
  hook(0x60023fe6, (h, r) => { assert.equal(r.d0, 24); h.finish(r, {a0: metadata}); });
  hook(0x60024018, noOp);
  hook(0x618f7459, (h, r) => h.finish(r, {d0: useImagePools ? 3 : 2}));
  hook(0x618f73db, (h, r) => h.finish(r, {d0: r.d0}));
  hook(0x618eb8db, (h, r) => h.finish(r, {d0: useImagePools ? pools[r.d0] : 0x70000000 + r.d0 * 0x1000}));
  hook(0x618f7529, (h, r) => h.finish(r, {a0: useImagePools && r.d0 === 2 ? editedDims : dims}));
  hook(0x618ddc6c, (h, r) => h.finish(r, {a0: 0}));
  hook(0x618e9a8b, (h, r) => {
    const args = enhanceConfig ? [r.d0, r.d1, r.a1-r.a0] : [r.d0, r.d1, r.a0, r.a1];
    if (scalerArgs) assert.deepEqual(args, scalerArgs);
    scalerArgs = args;
    const seen = Buffer.concat([Buffer.from(lab.sim.read(r.a0, 24)),
      Buffer.from(lab.sim.read(r.a1, 24))]);
    if (descriptors) assert.deepEqual(seen, descriptors);
    descriptors = seen;
    calls++;
    h.finish(r, {d0: 40658});
  });
  const trimPtr = lab.alloc(trim, 4);
  function invokeTrim(expected = 40658, command) {
    lab.sim.write(trimPtr, trim);
    lab.sim.write(editedDims, Buffer.alloc(4));
    let result;
    if (command === undefined) {
      result = lab.call(disasm(0x618f692b), {a0: trimPtr}, null, [0xf0, 160]);
    } else {
      const wire = Buffer.alloc(2); wire.writeUInt16LE(command);
      lab.sim.write(trimPtr+6, wire);
      result = lab.call(disasm(0x618e21ec), {a0: trimPtr}, null, [0xa0, 12]);
    }
    if (result.d0 !== expected)
      console.error('trace:', JSON.stringify(readTrace().records.map(r => [r.seq, r.name, r.arg, r.value])));
    assert.equal(result.d0, expected);
  }
  const render = step => execFileSync(python, [fileURLToPath(new URL('m5_playback_fixture.py', import.meta.url)),
    step, out, library, weights,
    ...(step === 'render' && process.env.SR_DML_JOB ? ['--dml-job', process.env.SR_DML_JOB] : []),
  ], {stdio: 'inherit'});
  let wakeEvidence;
  try {
    invokeTrim();
    if (wake) {
      const code = fs.readFileSync(wake);
      const site = 0x618f6a9a, entry = 0x60f93400, queue = 0x60043552, running = 0xa32a8748;
      const before = Buffer.from(lab.sim.read(site, 7));
      assert.equal(before.toString('hex'), 'ddf12ffffff054');
      const branch = Buffer.from(before);
      branch.writeInt32LE(entry-site, 1);
      const oldQueue = Buffer.from(lab.sim.read(queue, 2));
      assert.equal(oldQueue.readUInt16LE(), 0x1017);
      lab.sim.write(entry, code);
      lab.sim.write(site, branch);
      calls = 0;
      let request;
      hook(0x60318c80, (h, r) => {
        assert.equal(r.d0, 0x1017);
        assert.equal(r.d1, 16);
        assert.equal(r.a1, 0);
        const expected = Buffer.alloc(16);
        expected.writeUInt32LE(1, 8);
        request = Buffer.from(lab.sim.read(r.a0, 16));
        assert.deepEqual(request, expected);
        requests++;
        lab.sim.write(r.a0, Buffer.alloc(16, 0xff));
        h.finish(r, { d0: response, d1: 0x7777, a0: 0, a1: 0 });
      });
      const oldRunning = Buffer.from(lab.sim.read(running, 1));
      const owners = 0xa32a874c;
      const oldOwners = Buffer.from(lab.sim.read(owners, 8));
      const powerCalls = [];
      try {
        lab.sim.write(running, Buffer.from([0]));
        invokeTrim();
        response = -50;
        invokeTrim();
        lab.sim.write(running, Buffer.from([1]));
        invokeTrim();
        lab.sim.write(running, Buffer.from([0]));
        lab.sim.write(queue, Buffer.alloc(2));
        invokeTrim();
        assert.equal(requests, 2);
        assert.equal(calls, 4);
        // For the tested request, run the stock command-1 handler with
        // the two hardware calls replaced. Confirm the cold-path order.
        const command = request.readUInt32LE(8);
        assert.equal(command & 0xffff, 1);
        lab.sim.write(owners, Buffer.alloc(8));
        hook(0x6005d3be, (h, r) => { powerCalls.push('load'); h.finish(r); });
        hook(0x6005d938, (h, r) => { powerCalls.push('start'); h.finish(r); });
        const reply = lab.call(disasm(0x6005e592), {d0: command & 0xffff0000}, null, [0x80, 20]);
        assert.equal(reply.d0, 1);
        assert.deepEqual(powerCalls, ['load', 'start']);
        assert.equal(lab.sim.u32(owners), 1);
      } finally {
        lab.sim.write(site, before);
        lab.sim.write(queue, oldQueue);
        lab.sim.write(running, oldRunning);
        lab.sim.write(owners, oldOwners);
      }
      wakeEvidence = {wakeBinarySha256: createHash('sha256').update(code).digest('hex'),
        wakeRequests: requests, scalerCalls: calls, wakeQueue: 'stubbed', powerCalls};
    }
    assert(descriptors);
    assert.equal(descriptors.readUInt16LE(14), 116);
    assert.equal(descriptors.readUInt16LE(16), 102);
    fs.writeFileSync(file('trim-descriptors.bin'), descriptors);
    render('render');
    const bridgeEvidence = useImagePools && runBridge();
    restoreHooks();
    const saved = fromPool
      ? saveFromPool(bridgeEvidence && bridgeEvidence.encoderPool)
      : saveCopy(original, originalBytes, record, () => render('verify'));
    return {...saved, ...wakeEvidence, ...bridgeEvidence, crop: [36, 42, 160, 120], output: [320, 240],
      trimDescriptor: 'native E147 with fixture image pools',
      inference: process.env.SR_DML_WORKER ? 'ARM firmware worker with modeled DML arithmetic'
        : process.env.SR_DML_JOB ? 'software M5 via native DML job replay' : 'host M5',
      ...(process.env.SR_DML_WORKER && {armDml: JSON.parse(fs.readFileSync(file('arm-dml.json')))}),
      ...(process.env.SR_DML_JOB && {dmlCrop: JSON.parse(fs.readFileSync(file('dml-crop.json')))}),
      jpegCodec: 'host', trigger: enhance ? 'native play-image command in replay' : 'direct Trim call in replay'};
  } finally {
    restoreHooks();
  }

  // The doubled pixels are already in the pool the native encoder request
  // names. The encoder IP is the one stage the replay cannot execute, so the
  // workstation codec fills it; from the resulting bytes the camera's own
  // recorder names, writes and registers the file, and the DCF number follows.
  function saveFromPool(pool) {
    assert(pool, 'the enhancement must publish an output pool');
    const bytes = Buffer.from(lab.sim.read(pool.address, pool.length));
    fs.writeFileSync(file('pool-output.bin'), bytes);
    execFileSync(python, [fileURLToPath(new URL('m5_playback_fixture.py', import.meta.url)),
      'encode', out, '--size', `${pool.width}x${pool.height}`], {stdio: 'inherit'});
    const jpeg = fs.readFileSync(file('pool-encoded.jpg'));
    assert.deepEqual(jpeg, fs.readFileSync(file('enhanced.jpg')),
      'the pool bytes must encode to the same image the fixture rendered');
    const before = camapp.card_images();
    const created = record(jpeg);
    assert.equal(camapp.card_images(), before + 1, 'the camera recorder must add exactly one picture');
    assert.notEqual(created.path, original.path);
    // The recorder's fnode size is the EXIF header plus the encoder stream, so
    // the file on the card is larger than the stream the codec produced.
    assert(created.size > jpeg.length);
    const cardCopy = readCard(created);
    assert.equal(cardCopy.length, created.size);
    assert.equal(cardCopy.readUInt16BE(0), 0xffd8, 'the card file must be a JPEG');
    assert.deepEqual(readCard(original), originalBytes, 'the source must stay untouched');
    fs.writeFileSync(file('card-sr.jpg'), cardCopy);
    // A second edit in the same session takes the next DCF number, same folder.
    const second = record(jpeg);
    assert.equal(camapp.card_images(), before + 2);
    assert.notEqual(second.path, created.path);
    assert.equal(second.number, created.number + 1);
    assert.equal(second.folder, created.folder);
    press('play'); press('play');
    checkShown(second);
    // The Busy screen's destroy method clears the phase and job words so the
    // next edit starts idle. The stock half of that method needs the screen the
    // replay is not standing on, so it is held while the clear is observed.
    const prior = new Set(lab.hooks.keys());
    lab.hook(disasm(0x612d46c8), (h, r) => h.return_here(r, [0, 4]), 'stock Busy destroy');
    const installed = [...lab.hooks.keys()].filter(key => !prior.has(key));
    try {
      const write = (address, value) => {
        const word = Buffer.alloc(4); word.writeUInt32LE(value); lab.sim.write(address, word);
      };
      write(enhanceConfig.enhancePhaseAddress, 3);
      write(enhanceConfig.enhanceJobAddress, 9);
      lab.call(disasm(enhanceConfig.closeBusyAddress), {}, null, [0, 4]);
      assert.equal(lab.sim.u32(enhanceConfig.enhancePhaseAddress), 0, 'Busy destroy must clear the phase');
      assert.equal(lab.sim.u32(enhanceConfig.enhanceJobAddress), 0, 'Busy destroy must clear the job');
    } finally {
      for (const key of installed) lab.hooks.delete(key);
    }
    render('verify');
    return {camera: 'E147', original: original.path, copy: second.path,
      playbackSelectedCopy: true, originalBytesPreserved: true,
      recorderWroteFile: true, dcfNumberAdvanced: true, busyClosed: true,
      copySha256: createHash('sha256').update(jpeg).digest('hex'),
      cardFiles: camapp.card_images(),
      encoderBoundary: 'workstation JPEG codec in place of the camera encoder'};
  }

  function runBridge() {
    const entryPoints = enhanceConfig;
    const code = entryPoints ? component(entryPoints.bridge) : fs.readFileSync(bridge);
    const src = fs.readFileSync(file('bridge-input.bin'));
    const dst = fs.readFileSync(file('bridge-output.bin'));
    const trace = JSON.parse(fs.readFileSync(file('bridge-trace.json'), 'utf8'));
    const site = 0x618f6a9a, entry = 0x60f93300, slot = 0xa0355000, halfPress = 0xa32da075;
    const before = Buffer.from(lab.sim.read(site, 7));
    const branch = Buffer.from(before);
    assert.equal(before.toString('hex'), 'ddf12ffffff054');
    branch.writeInt32LE(entry-site, 1);
    const write = (addr, value) => {
      const b = Buffer.alloc(4); b.writeUInt32LE(value); lab.sim.write(addr, b);
    };
    lab.sim.write(entry, code);
    const worker = entryPoints && component(entryPoints.worker);
    if (entryPoints) {
      assert.equal(entryPoints.bridgeAddress, entry);
      lab.sim.write(entryPoints.workerAddress, worker);
    } else lab.sim.write(site, branch);
    const origin = pools[1], result = pools[2], header = pools[3];
    lab.sim.write(origin, src);
    lab.sim.write(result, Buffer.alloc(dst.length + 4, 0xa7));
    lab.sim.write(header, Buffer.alloc(9000));
    const dcf = lab.alloc(Buffer.alloc(16), 4);
    let savedDesc, seq, mode, enabled, enough;
    // E147's fixed playback banks from the 0x6054124c and 0x60541784 constructors.
    const busBases = [0, 0xd2b44480, 0xbf7b8480];
    const bankIds = [0, 0x2201, 0x5101];
    const bankSlot = i => 0x606e21a4 + 8 * (bankIds[i] >>> 8);
    const savedBanks = [0, lab.sim.u32(bankSlot(1)), lab.sim.u32(bankSlot(2))];
    const fixedBanks = [0, ...[1, 2].map(i => {
      const record = Buffer.alloc(64);
      record.writeUInt32LE(0x606e282c); // Native fixed bank, including reverse lookup and live-bit methods.
      record.writeUInt32LE(1, 4);
      record.writeUInt32LE(busBases[i], 8);
      record.writeUInt32LE(i === 1 ? src.length : dst.length, 12);
      record.writeUInt16LE(1, 24);
      return lab.alloc(record, 4);
    })];
    let busJob = false;
    let busCopies = 0;
    hook(0x618f73db, (h, r) => h.finish(r, {d0: busJob ? bankIds[r.d0] : r.d0}));
    hook(0x618eb8db, (h, r) => {
      const index = bankIds.indexOf(r.d0);
      h.finish(r, {d0: index > 0 ? busBases[index] : pools[r.d0]});
    });
    hook(0x604b0d0b, (h, r) => {
      assert(busJob);
      const source = lab.sim.u32(r.sp + 68), target = r.a0, n = r.d0;
      assert.equal(r.a1, 0);
      assert.equal(lab.sim.u32(r.sp + 72), 0);
      assert(n > 0 && n <= 4064);
      ++busCopies;
      if (mode === 'bus-copy-error' && source === slot+128 && target !== busBases[2])
        return h.finish(r, {d0: 0x9ec3});
      if (target === slot+128) {
        assert(source >= busBases[1] && source+n <= busBases[1]+src.length);
        lab.sim.write(target, lab.sim.read(origin+(source-busBases[1]), n));
      } else {
        assert.equal(source, slot+128);
        assert(target >= busBases[2] && target+n <= busBases[2]+dst.length);
        lab.sim.write(result+(target-busBases[2]), lab.sim.read(source,n));
      }
      h.finish(r, {d0: 0});
    });
    // The bridge must publish the layout the ARM worker was built against and
    // clear whatever an earlier boot left behind, before the A53 is powered.
    const signature = '4f4d334d35504c41592d5631a9531470';
    let claimed = 0;
    hook(0x605426c1, (h, r) => {
      if (busJob) {
        assert(bankIds.includes(r.d0));
        return h.finish(r, {d0: 0x9b06});
      }
      assert([1, 2].includes(r.d0));
      write(r.a0, 320);
      write(r.a1, 240);
      write(r.d1, r.d0 === 1 ? src.length : dst.length - (enough ? 0 : 4));
      h.finish(r, {d0: 0});
    });
    if (!entryPoints) {
      hook(0x608d4d22, (h, r) => {
        assert.equal(Buffer.from(lab.sim.read(r.a0, 24)).toString().split('\0')[0], 'C:\\OM3MOD\\SR\\M5ON.TXT');
        h.finish(r, {a0: enabled ? metadata : 0});
      });
      hook(0x608d4d2b, noOp);
    }
    hook(0x60318c80, (h, r) => {
      assert.deepEqual(Buffer.from(lab.sim.read(r.a0, 16)), Buffer.from([0,0,0,0,0,0,0,0,1,0,0,0,0,0,0,0]));
      h.finish(r, {d0: 0});
    });
    hook(0x50002909, (h, r) => {
      assert(r.d0 > 0 && r.d0 <= 4064);
      const data = lab.sim.read(r.a1, r.d0);
      lab.sim.write(r.a0, data);
      h.finish(r);
    });
    hook(0x618e29fe, (h, r) => {
      savedDesc = Buffer.from(lab.sim.read(r.a0, 24));
      h.finish(r);
    });
    hook(0x618f776c, (h, r) => h.finish(r, {d0: dcf}));
    hook(0x618ddf50, (h, r) => h.finish(r, {d0: 480001}));
    hook(0x60031581, (h, r) => {
      assert.equal(r.d0, 1);
      if (!claimed++) {
        assert.equal(Buffer.from(lab.sim.read(slot+112, 16)).toString('hex'), signature,
          'the firmware must claim the mailbox before the worker starts');
        // The claim cleared the request an earlier session left, so the body is
        // still waiting for the worker with an empty request slot.
        assert.equal(lab.sim.u32(slot+4), 0, 'the claim must clear the stale request');
        assert.equal(lab.sim.u32(slot+12), 0, 'the claim must clear the stale cancel word');
      }
      write(slot, 0x4d355032);
      const request = lab.sim.u32(slot+4);
      if (!request) {
        h.finish(r); return;
      }
      if (seq === 0) {
        const wire = Buffer.from(descriptors);
        wire.fill(0, 0, 8); wire.fill(0, 24, 32);
        assert.deepEqual(Buffer.from(lab.sim.read(slot+60, 48)), wire);
        assert.equal(lab.sim.u32(slot+52), src.length);
        assert.equal(lab.sim.u32(slot+56), dst.length);
        write(slot+8, request);
      } else {
        assert.equal(lab.sim.u32(slot+20), seq);
        const [previousAction, offset, count] = trace[seq-1];
        if (previousAction === 1)
          assert.deepEqual(Buffer.from(lab.sim.read(slot+128, count)), src.subarray(offset, offset+count));
      }
      const [action, offset, count] = trace[seq];
      if (action === 2) lab.sim.write(slot+128, dst.subarray(offset, offset+count));
      if (mode === 'half-press' && action === 2 && offset) lab.sim.write(halfPress, Buffer.from([1]));
      write(slot+24, action);
      write(slot+28, offset + (mode === 'bad-output' && action === 2 && offset ? 4 : 0));
      write(slot+32, count);
      write(slot+16, ++seq);
      h.finish(r);
    });
    const cases = [entryPoints ? 'wrong-layout' : 'disabled', 'short-pool',
      ...(entryPoints ? ['unowned-bus-buffer', 'short-bus-bank', 'overlapping-bus-buffers',
        'bus-copy-error', 'full-bus-admission', 'bus-success'] : []),
      'bad-output', 'half-press', 'success'];
    const progressSamples = [];
    const busyBarEvents = [];
    try {
      if (entryPoints) {
        hook(0x61a4e584, noOp);
        // HLE's finish() requires a direct CALL. The body uses the long tail jumps.
        for (const [address, target] of entryPoints.trampolines) {
          const substitute = lab.hooks.get(target);
          if (substitute) hook(address, substitute[0]);
        }
        // The claim routine on its own, against a region an earlier boot left
        // dirty: it must publish the signature and clear the control words.
        lab.sim.write(slot, Buffer.alloc(8192, 0xff));
        write(slot+4, 0x7f000001);
        write(slot+8, 0x7f000001);
        lab.call(disasm(entryPoints.claimAddress), {}, null, [0, 4]);
        assert.equal(Buffer.from(lab.sim.read(slot+112, 16)).toString('hex'), signature);
        assert.equal(lab.sim.u32(slot), 0);
        assert.equal(lab.sim.u32(slot+4), 0);
        assert.equal(lab.sim.u32(slot+8), 0);
      }
      for (mode of cases) {
        busCopies = 0;
        const success = mode === 'success' || mode === 'bus-success';
        const fullAdmission = mode === 'full-bus-admission';
        seq = 0;
        enabled = mode !== 'disabled';
        enough = mode !== 'short-pool';
        savedDesc = null;
        lab.sim.write(slot, Buffer.alloc(8192, 0xff));
        claimed = 0;
        if (mode === 'wrong-layout') {
          // A worker that already announced itself, built against another
          // layout: the claim must not run and the body must refuse it.
          write(slot, 0x4d355032);
          lab.sim.write(slot+112, Buffer.alloc(16, 0x5a));
          write(slot+12, 0x77);
        }
        lab.sim.write(halfPress, Buffer.from([0]));
        lab.sim.write(result, Buffer.alloc(dst.length + 4, 0xa7));
        const nativeCalls = calls;
        if (entryPoints) {
          const untouched = lab.sim.u32(slot+4);
          invokeTrim(40658, 7);
          assert.equal(calls, nativeCalls+1);
          assert.equal(lab.sim.u32(slot+4), untouched);
          // Leave what an earlier session would have left: the claim must
          // recover the region rather than inherit it.
          write(slot+4, 0x7f000001);
          write(slot+8, 0x7f000001);
          try {
            busJob = mode.includes('bus');
            if (busJob) {
              for (const i of [1, 2]) write(bankSlot(i), fixedBanks[i]);
              busBases[2] = mode === 'overlapping-bus-buffers' ? busBases[1] : 0xbf7b8480;
              write(fixedBanks[2]+4, mode === 'unowned-bus-buffer' ? 0 : 1);
              write(fixedBanks[2]+8, busBases[2]);
              write(fixedBanks[2]+12, dst.length - (mode === 'short-bus-bank' ? 4 : 0));
            }
            const priorTrim = Buffer.from(trim);
            if (fullAdmission) {
              // The physical rejection on 11736. Verify native admission before
              // any transfer, using the actual bank capacities and addresses.
              for (const [i, n] of [2560, 1920, 1332, 1069, 2560, 1920].entries()) {
                trim.writeUInt16LE(n, 16 + 2*i);
              }
              lab.sim.write(dims, Buffer.from(Uint16Array.of(5184, 3888).buffer));
              for (const i of [1, 2]) {
                write(fixedBanks[i]+12, 0x099c6000);
                lab.sim.write(fixedBanks[i]+26, Buffer.from(
                  Uint16Array.from(i === 1 ? [5184, 3888] : [10368, 7776]).buffer));
              }
              lab.sim.write(halfPress, Buffer.from([1]));
            }
            const poolInfoHook = lab.hooks.get(0x605426c1);
            if (fullAdmission) lab.hooks.delete(0x605426c1);
            try {
              invokeTrim(success ? 0 : 0x3901, entryPoints.imageCommand);
            } finally {
              if (fullAdmission) lab.hooks.set(0x605426c1, poolInfoHook);
              priorTrim.copy(trim);
              lab.sim.write(dims, dimensions);
              write(fixedBanks[1]+12, src.length);
            }
            if (busJob) {
              const transfers = trace.length - 1;
              if (mode === 'bus-copy-error') {
                assert(busCopies > 2 && busCopies < transfers);
                assert.deepEqual(Buffer.from(lab.sim.read(result, 4064)), dst.subarray(0,4064));
              } else {
                assert.equal(busCopies, success ? transfers : 0);
              }
              const last = readTrace().records;
              if (entryPoints.dmlRelease) {
                assert.deepEqual(last, []);
              } else if (mode === 'short-bus-bank' || mode === 'unowned-bus-buffer') {
                const failure = mode === 'short-bus-bank' ? 4 : 6;
                assert(last.some(record => record.code === 44 && record.arg === 1 && record.value === failure));
              } else if (mode === 'overlapping-bus-buffers') {
                assert(last.some(record => record.code === 45));
              } else if (mode === 'bus-copy-error') {
                assert(last.some(record => record.code === 46 && record.arg === 2 && record.value === 0x9ec3));
              } else if (fullAdmission) {
                assert(last.some(record => record.code === 22 && record.arg === 5120 && record.value === 3840));
                assert.deepEqual(last.filter(record => record.code === 42).map(record =>
                  [record.arg, record.value]), [[0, 0x099c6000], [0, 0x099c6000]]);
                assert(last.some(record => record.code === 23));
                assert(last.some(record => record.code === 21 && record.arg === 4));
                assert(0xbf7b8480 + 39321600 > 0xc0000000);
              }
            }
          } catch (error) {
            error.message = `case ${mode}: ${error.message}`;
            throw error;
          } finally {
            busJob = false;
            for (const i of [1, 2]) write(bankSlot(i), savedBanks[i]);
          }
          assert.equal(calls, nativeCalls+1);
        } else invokeTrim(mode === 'success' ? 0 : 40658);
        assert.deepEqual(Buffer.from(lab.sim.read(origin, src.length)), src);
        assert.deepEqual(Buffer.from(lab.sim.read(result+dst.length, 4)), Buffer.alloc(4, 0xa7));
        if (success) {
          assert(savedDesc);
          assert.equal(savedDesc.readUInt32LE(8), 1); // EXIF group, not the packed output pool.
          assert.equal(savedDesc.readUInt16LE(12), 320);
          assert.equal(savedDesc.readUInt16LE(14), 240);
          assert.deepEqual(Buffer.from(lab.sim.read(editedDims, 4)), dimensions);
          assert.deepEqual(Buffer.from(lab.sim.read(result, dst.length)), dst);
          assert.equal(lab.sim.u32(slot+20), seq);
        } else {
          assert.equal(savedDesc, null);
          // A request refused before admission must not disturb a mailbox the
          // firmware never claimed; once claimed, only an aborted job cancels.
          const cancelWord = lab.sim.u32(slot+12);
          if (claimed) assert.equal(cancelWord, ['bad-output', 'half-press', 'bus-copy-error'].includes(mode) ? 1 : 0);
          else assert.equal(cancelWord, fullAdmission ? 0 : mode === 'wrong-layout' ? 0x77 : 0xffffffff,
            `${mode} touched a mailbox it had not claimed`);
          if (!fullAdmission)
            assert.deepEqual(Buffer.from(lab.sim.read(trimPtr+24, 4)), trim.subarray(24, 28));
        }
      }
      if (entryPoints) {
        hook(0x61296ccb, (h, r) => {
          assert.equal(r.d0, 0x7f0c);
          busyBarEvents.push(r.d1);
          h.finish(r, {d0: 0});
        });
        for (const [id, done, total, expected] of [
          [1, 0, 0, 0], [1, 1, 4, 24], [1, 3, 4, 74], [1, 4, 4, 99],
          [2, 4, 4, -1], [1, 5, 4, -1], [1, 0, 433, -1],
        ]) {
          write(slot+36, done);
          write(slot+40, total);
          const value = lab.call(disasm(entryPoints.percentAddress), {d0: id}, null, [0, 4]).d0 | 0;
          assert.equal(value, expected);
          progressSamples.push(value);
          if (value >= 0) lab.call(disasm(entryPoints.postProgressAddress), {d0: id}, null, [0, 4]);
        }
        write(slot+12, 1);
        assert.equal(lab.call(disasm(entryPoints.percentAddress), {d0: 1}, null, [0, 4]).d0 | 0, -1);
        assert.deepEqual(busyBarEvents, [1, 1, 1, 1]);
        assert.deepEqual(Buffer.from(lab.sim.read(site, 7)), before);
      }
      let encoded = false;
      const req = Buffer.alloc(44);
      req.writeUInt32LE(2, 8); // The edited image group supplied to Make Primary.
      hook(0x618f2efd, noOp);
      hook(0x50002a15, (h, r) => {
        assert.equal(r.d0, 0);
        lab.sim.write(r.a0, Buffer.alloc(r.d1));
        h.finish(r);
      });
      hook(0x605434a9, (h, r) => h.finish(r, {d0: 0xa5650000}));
      hook(0x60543624, noOp);
      hook(0x604b0d41, (h, r) => h.finish(r, {d0: 0}));
      hook(0x61a4fc8a, noOp);
      hook(0x618eb0b7, (h, r) => {
        const request = Buffer.from(lab.sim.read(r.a0, 44));
        const packed = Buffer.from(lab.sim.read(request.readUInt32LE(0), 24));
        assert.equal(packed.readUInt32LE(0), result);
        assert.equal(packed.readUInt16LE(10), 320);
        assert.equal(packed.readUInt16LE(12), 240);
        assert.equal(request.readUInt16LE(28), 320);
        assert.equal(request.readUInt16LE(30), 240);
        encoded = true;
        h.finish(r, {d0: 40658}); // Stop before hardware encoding and file writes.
      });
      const finish = lab.call(disasm(0x618f5719), {a0: lab.alloc(req, 4)}, null, [0xf0, 16]);
      assert.equal(finish.d0, 40658);
      assert(encoded);
    } finally {
      if (!entryPoints) lab.sim.write(site, before);
    }
    return {bridgeBinarySha256: createHash('sha256').update(code).digest('hex'),
      exchangeValidated: true, imagePoolCommit: true, encoderDescriptor: 'native Make Primary',
      mailboxClaimedByFirmware: true, bridgeCases: cases,
      encoderPool: {address: result, length: dst.length,
        width: lab.sim.u32(editedDims) & 0xffff, height: lab.sim.u32(editedDims) >>> 16},
      trace: readTrace(),
      ...(entryPoints && {stockTrimUsesStockScaler: true, progressSamples, busyBarEvents,
        enhanceWorkerSha256: createHash('sha256').update(worker).digest('hex')})};
  }
}

function runMenuProbe() {
  // Drive the real JPEG Edit menu and vary the substituted image-type reply.
  // The stock route must work before any private action can be judged.
  const playComponent = camapp.play_component.bind(camapp);
  const setType = value => {
    camapp.play_component = (name, h, r) => name === 'get_img_type'
      ? h.finish(r, {d0: value}) : playComponent(name, h, r);
  };
  const fixture = [[0x61271734, 'c82a', 'ca02'], [0x6125f2af, '6a', '3a'],
    [0x6125f2c5, '6a', '3a']];
  for (const [address, stock, value] of fixture) {
    assert.equal(Buffer.from(lab.sim.read(address, stock.length/2)).toString('hex'), stock);
    lab.sim.write(address, Buffer.from(value, 'hex'));
  }
  const state = () => lab.state_names.get(lab.state());
  const snapshot = () => ({
    state: state(),
    text: lab.draw_log.filter(item => item.op === 'text').map(item => item.text).slice(-16),
  });
  const single = () => /^SS_PLAY_SINGLE/.test(state());
  const result = { attempts: [] };
  try {
    setType(1);
    lab.draw_log.length = 0;
    press('ok');
    const rows = lab.draw_log.filter(item => item.op === 'text').map(item => item.text);
    result.rows = rows.slice(rows.indexOf('JPEG Edit'));
    result.openState = state();
    if (enhanceConfig) {
      result.rowsPointer = lab.sim.u32(0x6164173C).toString(16);
      result.rowsData = Buffer.from(lab.sim.read(enhanceConfig.rowsAddress, 80)).toString('hex');
    }

    for (const imgType of [1]) {
      for (const nav of [0, 1, 2, 3, 4, 5]) {
        setType(imgType);
        for (let i = 0; i < 4 && !single(); i++) press('play');
        assert(single());
        press('ok');
        lab.draw_log.length = 0;
        for (let i = 0; i < nav; i++) press('down');
        press('ok');
        result.attempts.push({imgType, nav, ...snapshot()});
      }
    }
    result.guiLog = (lab.gui_log ?? []).slice(-24);

    // Capture the draw call that emits the error dialog, with its return
    // address, so the rejecting check can be located in the firmware.
    const hits = [], seen = new Set();
    lab.wrap(DRAW_TEXT, previous => (h, r) => {
      let t = null;
      try { t = lab.read_utf16(r.d1, 200); } catch {}
      if (t && /Cannot|Edit|Enhance|Rating/.test(t)) {
        const key = `${r.mdr}|${t}`;
        if (!seen.has(key) && hits.length < 60) {
          seen.add(key);
          hits.push({ret: r.mdr === undefined ? null : `0x${(r.mdr >>> 0).toString(16)}`,
            id: r.d0, text: t});
        }
      }
      return previous(h, r);
    }, 'probe-draw-text');
    // The row renderer receives the menu record at d0-132; dump that record
    // when it carries the rejection text.
    const rowRecords = [];
    lab.observe(disasm(0x610E7818), (m, r) => {
      const base = (r.d0 - 132) >>> 0;
      let t = null;
      try { t = m.read_utf16(m.sim.u32(base + 132), 120); } catch { return; }
      if (t && /Cannot/.test(t) && rowRecords.length < 6) {
        rowRecords.push({base: `0x${base.toString(16)}`,
          head: Buffer.from(m.sim.read(base, 48)).toString('hex'), text: t});
      }
    }, 'probe-row-record');
    setType(1);
    for (let i = 0; i < 4 && !single(); i++) press('play');
    press('ok');
    // Does a direction key redraw the selection at all? Compare the rect
    // signature of each redraw while stepping down the group.
    const navTrace = [], keys = [];
    lab.observe(disasm(0x612C296A), (m, r) => { keys.push(r.d0 & 0xFFFF); }, 'probe-key-dispatch');
    result.afterOkState = state();
    for (let step = 0; step < 6; step++) {
      lab.draw_log.length = 0;
      press('down');   // js_down gives the same empty trace
      navTrace.push({step, state: state(),
        rects: lab.draw_log.filter(x => x.op === 'rect')
          .map(x => `${x.x},${x.y},${x.w},${x.h},${x.colour}`).slice(-10),
        text: lab.draw_log.filter(x => x.op === 'text').map(x => x.text).slice(-8)});
    }
    result.navTrace = navTrace;
    result.keyCodes = keys;
    press('ok');
    result.drawHits = hits;
    result.rowRecords = rowRecords;
    result.drawTail = lab.draw_log.filter(i => i.op === 'text')
      .map(i => i.text).slice(-12);
    result.playcompLog = (camapp.log ?? []).filter(item => item[0] === 'playcomp').slice(-40);
  } finally {
    camapp.play_component = playComponent;
    for (const [address, stock] of fixture) lab.sim.write(address, Buffer.from(stock, 'hex'));
  }
  fs.writeFileSync(file('menu-probe.json'), JSON.stringify(result, null, 2) + '\n');
  return result;
}

function runCrop() {
  host('prepare');

  const layout = JSON.parse(fs.readFileSync(file('layout.json')));
  const { width, height, halo, tile } = layout;
  const input = fs.readFileSync(file('input.y'));
  const srcStride = width + 2*halo, tileStride = tile + 2*halo;
  assert.equal(input.length, srcStride*(height + 2*halo));
  const kernel = fs.readFileSync(file('kernel.bin'));
  const entry = lab.alloc(kernel, 16);
  const strip = Buffer.alloc(tileStride*(1+2*halo));
  const source = lab.alloc(strip, 16);
  const output = Buffer.alloc(4*width*height);
  const fence = Buffer.alloc(8, 0xb7);
  const rowBuf = Buffer.alloc(2*tile+2*fence.length, 0xb7);
  const rows = [lab.alloc(rowBuf, 16), lab.alloc(rowBuf, 16)];
  const { packed } = JSON.parse(fs.readFileSync(file('scene.json')));
  const packedInput = packed ? fs.readFileSync(file('input.ycc')) : null;
  const packedOutput = packed ? Buffer.alloc(8*width*height) : null;
  const packedStrip = packed ? Buffer.alloc(2*strip.length) : null;
  const packedSource = packed ? lab.alloc(packedStrip, 16) : null;
  const packedWork = packed ? lab.alloc(Buffer.alloc(8+1108+8, 0xb7), 16) : null;
  const packedEntry = packed ? disasm(entry + Number(fs.readFileSync(file('ycc-entry.txt'), 'utf8'))) : null;
  let stockCropSize;
  if (packed) {
    assert.equal(packedInput.length, layout.source_width*layout.source_height*2);
    const before = lab.sim.read(packedWork, 1124);
    for (const count of [0, 1, 65, 66, 0xffffffff]) {
      const result = lab.call(packedEntry, { a0: packedSource, d0: count, a1: packedWork+8 }, null, [0, 4]);
      assert.equal(result.d0, 0);
      assert.deepEqual(lab.sim.read(packedWork, 1124), before);
    }
    // Stock E147 Trimming's size conversion, given a half-size box in a
    // displayed image. Stand in only for the firmware's trace output.
    const fields = Buffer.alloc(32);
    [800, 600, 5184, 3888, 400, 300].forEach((v, i) => fields.writeUInt16LE(v, 2*i));
    const args = lab.alloc(fields, 4);
    const trace = disasm(0x618e0126);
    const prior = lab.hooks.get(0x618e0126);
    lab.hook(trace, (h, r) => h.finish(r, {}), 'SR stock size trace');
    try {
      lab.call(disasm(0x618f6db1), { a0: args }, null, [0xa0, 12]);
      const result = Buffer.from(lab.sim.read(args+16, 4));
      stockCropSize = [result.readUInt16LE(0), result.readUInt16LE(2)];
      assert.deepEqual(stockCropSize, [2592, 1944]);
    } finally {
      if (prior) lab.hooks.set(0x618e0126, prior);
      else lab.hooks.delete(0x618e0126);
    }
  }
  let instructions = 0;
  if (packed) {
    const rowBytes = 4*width, srcPitch = rowBytes+8, dstPitch = rowBytes+12;
    const srcImage = Buffer.alloc(2*height*srcPitch, 0x6d);
    for (let y = 0; y < 2*height; y++) {
      packedInput.copy(srcImage, y*srcPitch, y*rowBytes, (y+1)*rowBytes);
    }
    const blank = Buffer.alloc(2*height*dstPitch+16, 0xb7);
    const srcPtr = lab.alloc(srcImage, 16), dstGuard = lab.alloc(blank, 16);
    const scratch = lab.alloc(Buffer.alloc(1788+16, 0xb7), 16);
    const job = lab.alloc(Buffer.alloc(52), 4);
    const jobEntry = disasm(entry + Number(fs.readFileSync(file('job-entry.txt'), 'utf8')));
    const jobWords = [srcPtr, srcImage.length, srcPitch, dstGuard+8, blank.length-16,
      dstPitch, 2*width, 2*height, layout.x, layout.y, 0, 0, 0];
    function putJob(words) {
      const b = Buffer.alloc(4*words.length);
      words.forEach((v, i) => b.writeUInt32LE(v, i*4));
      lab.sim.write(job, b);
    }
    const step = () => lab.call(jobEntry, { a0: job, a1: scratch+8 }, null, [0, 4]);
    for (const [word, value, code] of [[4, blank.length-17, 0], [3, srcPtr, 0],
                                      [5, dstPitch-2, 0], [8, 3, 0], [12, 1, 3]]) {
      const bad = [...jobWords];
      bad[word] = value;
      putJob(bad);
      assert.equal(step().d0, code);
      assert.deepEqual(Buffer.from(lab.sim.read(dstGuard, blank.length)), blank);
    }
    putJob(jobWords);
    const steps = height*Math.ceil(width/tile);
    for (let i = 0; i < steps; i++) {
      const result = step();
      instructions += result.insns;
      assert.equal(result.d0, i === steps-1 ? 2 : 1);
      if (i === 0) {
        const pos = Buffer.from(lab.sim.read(job+40, 8));
        lab.sim.write(job+48, Buffer.from([1, 0, 0, 0]));
        assert.equal(step().d0, 3);
        assert.deepEqual(Buffer.from(lab.sim.read(job+40, 8)), pos);
        lab.sim.write(job+48, Buffer.alloc(4));
      }
    }
    assert.equal(step().d0, 2);
    assert.deepEqual(Buffer.from(lab.sim.read(srcPtr, srcImage.length)), srcImage);
    const data = Buffer.from(lab.sim.read(dstGuard, blank.length));
    const scratchBytes = Buffer.from(lab.sim.read(scratch, 1788+16));
    assert(scratchBytes.subarray(0, 8).equals(fence) && scratchBytes.subarray(-8).equals(fence));
    assert(data.subarray(0, 8).equals(fence) && data.subarray(-8).equals(fence));
    for (let y = 0; y < 2*height; y++) {
      const start = 8+y*dstPitch;
      assert(data.subarray(start+rowBytes, start+dstPitch).every(v => v === 0xb7));
      data.copy(packedOutput, y*rowBytes, start, start+rowBytes);
    }
    for (let i = 0; i < output.length; i++) output[i] = packedOutput[2*i];
  } else {
    for (let y = 0; y < height; y++) {
      if (height > 256 && y%256 === 0) console.log(`AM33 processed ${y} / ${height} input rows`);
      for (let x = 0; x < width; x += tile) {
        const count = Math.min(tile, width-x);
        for (let k = 0; k < 2*halo+1; k++) {
          const start = (y+k)*srcStride+x;
          input.copy(strip, k*tileStride, start, start+count+2*halo);
        }
        lab.sim.write(source, strip);
        const result = lab.call(disasm(entry), { a0: source, d0: count,
          a1: rows[0]+8, d1: rows[1]+8 }, null, [0, 4]);
        instructions += result.insns;
        for (let i = 0; i < rows.length; i++) {
          const result = Buffer.from(lab.sim.read(rows[i], rowBuf.length));
          assert(result.subarray(0, 8).equals(fence) && result.subarray(-8).equals(fence));
          result.copy(output, (2*y+i)*2*width+2*x, 8, 8+2*count);
        }
      }
    }
  }
  assert(instructions > width*height);
  fs.writeFileSync(file('guest.y'), output);
  if (packed) fs.writeFileSync(file('guest.ycc'), packedOutput);
  host('finish');  // checks every guest luma byte before recording the copy
  return { ...saveCopy(original, originalBytes, record, () => host('verify-card')), model, input: [width,height],
    cropOrigin: [layout.x, layout.y], nativePackedTiles: Boolean(packed), stockCropSize,
    output: [2*width,2*height], instructions, instructionsPerInputPixel: instructions/(width*height),
    kernelBytes: kernel.length, inputStripBytes: packed ? packedStrip.length : strip.length,
    outputStripBytes: (packed ? 8 : 4)*tile, workspaceBytes: packed ? 1108 : strip.length+4*tile };
}
