// Candidate terminal-stage arithmetic for OM-Emu. All DMA uses the addresses
// programmed by the native driver. Bias and shift are simulator parameters.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';

const side = 128, area = side*side, positions = 225, activationScale = 1024;
const dmaIndex = (position, channel, groups) =>
  (Math.floor(position/15)*groups + (channel >> 5))*704 + (position%15)*32 + channel%32;
const clamp = x => Math.max(-32768, Math.min(32767,x));
const roundEven = x => {
  const floor = Math.floor(x);
  return x-floor === 0.5 ? floor+(floor & 1) : Math.round(x);
};
const digest = b => createHash('sha256').update(b).digest('hex');
const bytes = a => Buffer.from(a.buffer,a.byteOffset,a.byteLength);

export function matrixReplay(folder, lab, dml, setPointer, runClocked) {
  const input = 0xa9700000, weights = 0xa9800000, output = 0xa9900080;
  const files = name => path.join(folder, name);
  const layers = JSON.parse(fs.readFileSync(files('matrix.json')));
  assert.equal(layers.length,8);
  const tiles = JSON.parse(fs.readFileSync(files('tiles.json')));
  const guard = Buffer.alloc(128,0xa5);
  const packed = new Int16Array(15*16*704);
  const dense = new Int16Array(15*10*704);
  lab.sim.write(output-128,guard);
  lab.sim.write(output+dense.byteLength,guard);
  setPointer(1,416,input);
  setPointer(1,436,weights);
  for (const offset of [444,468,676]) setPointer(1,offset,output);
  let submissions = 0;
  function layer(index, source) {
    const {bank,bias,shift,kernel,channels} = layers[index];
    const outputs = bias.length, sourceChannels = channels/(kernel*kernel);
    assert.equal(source.length,sourceChannels*area);
    const rawBank = fs.readFileSync(files(bank));
    assert.equal(rawBank.length,0x50000);
    lab.sim.write(weights,rawBank);
    const result = new Int16Array(outputs*area);
    const radius = kernel >> 1;
    for (let first = 0; first < area; first += positions) {
      const count = Math.min(positions,area-first);
      packed.fill(0);
      for (let p=0;p<count;p++) {
        const x=(first+p)%side, y=Math.floor((first+p)/side);
        for (let c=0;c<sourceChannels;c++) for(let ky=0;ky<kernel;ky++) for(let kx=0;kx<kernel;kx++) {
          const xx=x+kx-radius, yy=y+ky-radius;
          if(xx>=0 && xx<side && yy>=0 && yy<side)
            packed[dmaIndex(p,(c*kernel+ky)*kernel+kx,16)] = source[(c*side+yy)*side+xx];
        }
      }
      lab.sim.write(input,bytes(packed));
      const complete = dml.complete;
      dml.complete = at => {
        const reg = offset => dml.regs[offset/4]*16;
        assert.deepEqual([reg(0xc20),reg(0xc34),reg(0xc44)], [input,weights,output]);
        const samples = new Int16Array(packed.length), coeff = new Int16Array(rawBank.length/2);
        dml.bus.read(reg(0xc20),bytes(samples));
        dml.bus.read(reg(0xc34),bytes(coeff));
        dense.fill(0);
        for(let p=0;p<count;p++) for(let o=0;o<outputs;o++) {
          let acc=bias[o];
          for(let c=0;c<channels;c++)
            acc+=samples[dmaIndex(p,c,16)]*coeff[(c>>4)*512+o*16+(c&15)];
          dense[dmaIndex(p,o,10)]=clamp(roundEven(acc/2**shift));
        }
        dml.bus.write(reg(0xc44),bytes(dense));
        complete.call(dml,at);
      };
      try { runClocked(); } finally { dml.complete=complete; }
      submissions++;
      const block = Buffer.from(lab.sim.read(output,dense.byteLength));
      for(let p=0;p<count;p++) for(let o=0;o<outputs;o++)
        result[o*area+first+p]=block.readInt16LE(2*dmaIndex(p,o,10));
    }
    return result;
  }
  const relu = data => data.map(x => Math.max(x,0));
  for(const {id,inputSha256,outputSha256} of tiles) {
    const raw = fs.readFileSync(files(`input-${id}.bin`));
    assert.equal(digest(raw),inputSha256);
    const src = Int16Array.from(new Float32Array(raw.buffer,raw.byteOffset,3*area),x=>clamp(roundEven(x*activationScale)));
    const skip=layer(0,src), stem=relu(layer(1,src));
    let body=stem;
    for(let index=2;index<7;index++) body=relu(layer(index,body));
    const projection=layer(7,body.map((v,i)=>clamp(v+stem[i])));
    const rgb=new Float32Array(12*area);
    for(let c=0;c<12;c++) for(let i=0;i<area;i++) {
      const y=2*Math.floor(i/side)+(c%4>>1), x=2*(i%side)+(c&1);
      rgb[((c>>2)*256+y)*256+x]=clamp(projection[c*area+i]+skip[c*area+i])/activationScale;
    }
    assert.equal(digest(bytes(rgb)),outputSha256);
    fs.writeFileSync(files(`readback-${id}.bin`),bytes(rgb));
  }
  for(const address of [output-128,output+dense.byteLength])
    assert.deepEqual(Buffer.from(lab.sim.read(address,128)),guard);
  return {tiles, submissions};
}
