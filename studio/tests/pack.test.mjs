import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {parsePack,readPack,packFiles,fnv1a64,PACK_LIMITS} from '../dist/pack.mjs';

const enc=new TextEncoder();
const B=s=>typeof s==='string'?enc.encode(s):s;
function refFNV(bytes){
 let h=14695981039346656037n;
 for(const byte of bytes)h=BigInt.asUintN(64,(h^BigInt(byte))*1099511628211n);
 return h;
}
function signed(body){
 const footer=Buffer.alloc(8);footer.writeBigUInt64LE(refFNV(body));
 return Buffer.concat([body,footer]);
}
function rec(item){
 const data=B(item), len=Buffer.alloc(4);len.writeUInt32LE(data.length);return Buffer.concat([len,data]);
}
function build(manifest,entries,extra=Buffer.alloc(0)){
 return signed(Buffer.concat([B('NORA-PACK-1\n'),rec(manifest),...entries.map(rec),extra]));
}
function wave(){
 const out=Buffer.alloc(48);
 out.write('RIFF');out.writeUInt32LE(40,4);out.write('WAVEfmt ',8);
 out.writeUInt32LE(16,16);out.writeUInt16LE(1,20);out.writeUInt16LE(1,22);out.writeUInt32LE(48000,24);
 out.writeUInt32LE(96000,28);out.writeUInt16LE(2,32);out.writeUInt16LE(16,34);
 out.write('data',36);out.writeUInt32LE(4,40);return out;
}
const source='pack 1 Backbeat_1 1.2.3\n# comment\noneshot hit.wav CC0-1.0 https://example.invalid/recording sample provenance\npreset kit.nori\nrack fx.nore\ngroove notes.norn\nsong Session.nora\n';
const members=[wave(),'instrument 1\nzone 36 36 36 1 127 hit.wav\n','effect 1\nreverb hit.wav .5 .5\n','pattern 1 480\nnote 0 36 100 120\n','mix 48000 48000\ninstrument d kit.nori\npattern d notes.norn 0 100\neffect master preset fx.nore\n'];
test('fast FNV-1a is exact against uint64 reference and standard golden hash',()=>{
 assert.equal(fnv1a64(B('hello')),'a430d84680aabd0b');
 for(const n of [0,1,2,7,32,127,1024,8193]){
  const x=Uint8Array.from({length:n},(_,i)=>(i*97+i*i)%256);
  assert.equal(fnv1a64(x),refFNV(x).toString(16).padStart(16,'0'));
 }
});
test('read every supported member kind, metadata, dependency, exact embedded bytes',async()=>{
 const x=build(source,members), p=parsePack(x);
 assert.equal(p.name,'Backbeat_1');assert.equal(p.version,'1.2.3');
 assert.equal(p.checksumVerified,true);assert.equal(p.requiresNativeValidation,true);
 assert.equal(p.manifest,source);assert.equal(p.entries.length,5);
 assert.deepEqual(p.entries.map(e=>e.kind),['audio','instrument','effect','pattern','recipe']);
 assert.equal(p.entries[0].license,'CC0-1.0');
 assert.equal(p.entries[0].origin,'https://example.invalid/recording sample provenance');
 assert.deepEqual(p.entries[1].dependencies,['hit.wav']);assert.deepEqual(p.entries[2].dependencies,['hit.wav']);
 assert.deepEqual(p.entries[4].dependencies,['fx.nore','kit.nori','notes.norn']);
 p.entries.forEach((e,i)=>assert.deepEqual(Buffer.from(e.bytes),Buffer.from(B(members[i]))));
 assert.equal(p.entries[3].text,members[3]);
 const f=packFiles(p);assert.equal(f[0].type,'audio/wav');assert.equal(f[4].name,'Session.nora');
 assert.equal(await f[4].text(),members[4]);
 const p2=await readPack(new File([x],'fixture.norp'));assert.equal(p2.checksum,p.checksum);
});
test('verify checksum and reject malformed structural boundaries and oversized read before I/O',async()=>{
 const orig=build(source,members), tampered=Buffer.from(orig);
 tampered[30]^=0xff;assert.throws(()=>parsePack(tampered),/checksum/i);
 assert.throws(()=>parsePack(orig.subarray(0,10)),/not a Nora pack/i);
 assert.throws(()=>parsePack(build(source,members,Buffer.from([1]))),/extra pack data/i);
 const short=Buffer.alloc(4);short.writeUInt32LE(2**30);
 const bad=signed(Buffer.concat([B('NORA-PACK-1\n'),short]));
 assert.throws(()=>parsePack(bad),/record length/i);
 assert.throws(()=>parsePack(build(source,members.slice(0,4))),/missing record/i);
 assert.throws(()=>parsePack(build(source,[...members.slice(0,4),''])),/record length/i);
 await assert.rejects(()=>readPack({size:PACK_LIMITS.pack+1,arrayBuffer(){throw Error('must not read');}}),/48 MiB/);
});
test('strict native manifest limits, canonical paths/license and case collisions',()=>{
 const p=(text,files=[])=>parsePack(build(text,files));
 for(const bad of ['../r.wav','a/b.wav','a\\b.wav','.x.wav','x.WAV','x.norp','x'.repeat(96)+'.wav','http://example.invalid/x.wav'])assert.throws(()=>p('pack 1 Test 1.0.0\nsample '+bad+' C origin\n',[wave()]),/basename/i);
 for(const ver of ['01.0.0','1.0','1.0.0.0','-1.0.0','1.4294967296.0','+1.0.0'])assert.throws(()=>p('pack 1 Test '+ver+'\nsample r.wav C origin\n',[wave()]),/version|MAJOR/);
 assert.throws(()=>p('pack 1 ../x 1.0.0\nsample r.wav C origin\n',[wave()]),/name/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\nsample r.wav CC0\n',[wave()]),/LICENSE ORIGIN/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\nsample r.wav C s\nsample R.wav C s\n',[wave(),wave()]),/duplicate|colliding/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\nsample r.nori C s\n',[wave()]),/kind\/extension/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\n'),/empty/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\n'+Array.from({length:129},(_,i)=>'sample x'+i+'.wav C s').join('\n')),/128/);
 assert.throws(()=>p('pack 1 Test 1.0.0\n#'+'a'.repeat(32768)),/record length/i);
});
test('bad UTF8, control characters, audio signature, undeclared or unsafe referenced dependencies',()=>{
 const p=(m,b)=>parsePack(build(m,b));
 const k='pack 1 Test 1.0.0\ninstrument kit.nori\n';
 assert.throws(()=>p(k,[new Uint8Array([0xc0,0x80])]),/UTF-8/);
 assert.throws(()=>p(k,['instrument 1\n\u0000']),/control/i);
 assert.throws(()=>p(k,['instrument 1\nzone 36 36 36 1 127 missing.wav']),/undeclared/i);
 assert.throws(()=>p(k,['instrument 1\nzone 36 36 36 1 127 ../outside.wav']),/basename/i);
 assert.throws(()=>p('pack 1 Test 1.0.0\nsample hit.wav C s\n',[B('<html>not audio</html>')]),/signature/i);
 assert.throws(()=>p(k,['x'.repeat(PACK_LIMITS.text+1)]),/record length/i);
});
test('optional native-created .norp integration fixture', {skip:!process.env.NORA_NATIVE_PACK}, async()=>{
 const raw=fs.readFileSync(process.env.NORA_NATIVE_PACK), pack=parsePack(raw);
 assert.ok(pack.entries.some(e=>e.kind==='recipe'));
 assert.ok(pack.entries.some(e=>e.kind==='instrument'));
 assert.ok(pack.entries.some(e=>e.kind==='audio'));
 assert.equal(pack.checksum,refFNV(raw.subarray(0,-8)).toString(16).padStart(16,'0'));
});
