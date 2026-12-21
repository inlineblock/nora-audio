import test from 'node:test';
import assert from 'node:assert/strict';
import {openIndexedArchive,isIndexedArchive} from '../dist/indexed-archive.mjs';
import {fnv1a64} from '../dist/pack.mjs';
import {loadResources} from '../dist/resources.mjs';
import {openIndexedSession} from '../dist/indexed-session.mjs';
import {musicalTracks} from '../dist/music.mjs';
import {archiveNotes} from '../dist/project-notes.mjs';
import {legacySynthetic} from './synthetic.mjs';

const placement=Buffer.from('mix 48000 2400\ninstrument pad Lead.nori\npattern pad Grid.norn 0 120\neffect master preset Trim.nore\n');
function wav(){
 const b=Buffer.alloc(44+4800);b.write('RIFF',0);b.writeUInt32LE(b.length-8,4);b.write('WAVEfmt ',8);
 b.writeUInt32LE(16,16);b.writeUInt16LE(1,20);b.writeUInt16LE(1,22);b.writeUInt32LE(48000,24);
 b.writeUInt32LE(96000,28);b.writeUInt16LE(2,32);b.writeUInt16LE(16,34);b.write('data',36);b.writeUInt32LE(4800,40);
 for(let i=44;i<b.length;i+=2)b.writeInt16LE(Math.round(1300*Math.sin(i/16)),i);
 return b;
}
const licensed=(name,data=wav(),size=data.length,role='sample')=>({name,role,data,size,rights:'CC0-1.0 Generated test tone'});
function assemble(input,{pack=false,name='Test-Project',master,notes}={}){
 const members=[...input].sort((a,b)=>a.name.toLowerCase().localeCompare(b.name.toLowerCase(),'en'));
 const manifest=Buffer.from((pack?'pack 2 '+name+' 1.0.0':'project 2 '+name+' 1.0.0 Session.nora'+(master?' master='+master:''))+(notes?' notes='+notes:'')+'\n'+members.map(x=>x.role+' '+x.name+(x.rights?' '+x.rights:'')+'\n').join(''));
 const ranges=[], add=(start,b)=>ranges.push([start,b]);
 add(0,Buffer.from('NORAIDX2'));
 const index=Buffer.alloc(members.length*128);
 let at=8, ei=-1;
 for(let i=0;i<members.length;i++){
  const m=members[i], pos=i*128, n=m.size??m.data.length;
  if(m.name==='Session.nora')ei=i;
  add(at,m.data);
  index.write(m.name,pos);index.writeBigUInt64LE(BigInt(at),pos+96);index.writeBigUInt64LE(BigInt(n),pos+104);
  index.writeBigUInt64LE(BigInt('0x'+fnv1a64(m.data)),pos+112);
  at+=n;
 }
 const manifestStart=at,indexStart=at+manifest.length,tailStart=indexStart+index.length;
 add(at,manifest);add(indexStart,index);
 const tail=Buffer.alloc(48);tail.write('NORAEND2',0);
 [indexStart,members.length,manifestStart,manifest.length,pack?(1n<<64n)-1n:ei].forEach((n,i)=>tail.writeBigUInt64LE(BigInt(n),8+i*8));
 add(tailStart,tail);
 return {ranges,index,manifest,members,tail,manifestStart,indexStart,tailStart,
  file:makeRanges(name+(pack?'.norp':'.norie'),tailStart+48,ranges)};
}
function makeRanges(name,bytes,ranges){
 let requested=[], full=0;
 return {name,size:bytes,requested,get full(){return full},async arrayBuffer(){full++;throw Error('Full file read forbidden');},
  slice(start=0,end=bytes,type=''){
   assert(end-start<=4*1024*1024,'Unbounded browser read');
   requested.push([start,end,type]);
   const data=Buffer.alloc(end-start);
   for(const [at,b] of ranges){const a=Math.max(at,start),z=Math.min(at+b.length,end);if(a<z)b.copy(data,a-start,a-at,z-at);}
   return new Blob([data],{type});
  }};
}
const clip=(name,role,source)=>({name,role,data:Buffer.from(source)});
const score=clip('Session.nora','song',placement);
const instrument=clip('Lead.nori','instrument','instrument 1\nvoice pluck low=24 high=84 seed=9\n');
const pattern=clip('Grid.norn','pattern','pattern 1 480\nnote 0 36 92 15\n');
const effect=clip('Trim.nore','rack','effect 1\ngain 0:800\n');
const master=licensed('Print.wav',wav(),undefined,'master');
test('indexed project opens editable score, pattern, instrument and rack; master is seekable local Blob',async()=>{
 const a=assemble([score,instrument,pattern,effect,master],{master:master.name});
 const p=await openIndexedArchive(a.file);
 assert.equal(p.name,'Test-Project');assert.equal(p.entry,'Session.nora');assert.equal(p.count,5);
 const out=await openIndexedSession(p);
 assert.deepEqual(out.warnings,[]);
 assert.equal(out.resources.get('Lead.nori').voice.kind,'pluck');
 assert.equal(out.resources.get('Trim.nore').kind,'effect');
 assert.equal(musicalTracks(out.mix,out.resources)[0].notes[0].key,36);
 assert.equal(out.master.blob.type,'audio/wav');
 assert.equal(p.manifestBlob().type,'text/plain;charset=utf-8');
 assert.deepEqual(new Uint8Array(await out.master.blob.slice(0,12).arrayBuffer()),new Uint8Array(master.data.subarray(0,12)));
 await p.verify(await p.member(master.name));
 assert.equal(a.file.full,0);
});
test('archive over 4 GiB, 256 files and 16 MiB recording limits reads only bounded manifest/index/header ranges',async(t)=>{
 const audio=licensed('A-Huge.wav',wav(),2**32+5);
 const more=Array.from({length:300},(_,i)=>licensed('m'+String(i).padStart(4,'0')+'.wav'));
 const a=assemble([audio,score,instrument,pattern,effect,...more]);
 const {packs,resources,files,errors}=await loadResources([a.file]);
 assert.deepEqual(errors,[]);const [p]=packs;
 assert.equal(p.count,305);assert.ok(p.size>2**32);assert.equal(resources.size,0);assert.equal(files.size,0);
 const early=a.file.requested.reduce((n,[a,b])=>n+b-a,0);
 assert.ok(early<40000);
 const second=await p.page(64);
 assert.equal(second.entries.length,64);assert.equal(second.next,128);
 assert.ok(second.entries[0].offset>2**32);
 assert.equal(await p.find('M0010.wav'),null);
 const far=await p.member('m0299.wav');assert.ok(far.offset>2**32);
 assert.equal((await p.audioHeader(far)).length,12);
 const requested=a.file.requested.reduce((n,[a,b])=>n+b-a,0);
 assert.ok(requested<65000);assert.equal(a.file.full,0);
 t.diagnostic('Logical archive '+a.file.size+' bytes; '+early+' bytes requested for metadata; '+requested+' bytes after one page and selected WAV header.');
});
test('v2 standalone pack uses indexed reader while generated v1 pack still lists its embedded members',async()=>{
 const {file}=assemble([score,instrument,pattern,effect],{pack:true,name:'Indexed-Pack'});
 const v1=legacySynthetic();
 assert.equal(await isIndexedArchive(v1),false);
 const out=await loadResources([file,v1]);assert.deepEqual(out.errors,[]);
 assert.equal(out.packs[0].type,'pack');assert.equal(out.packs[0].entry,null);assert.equal(out.packs[0].count,4);
 assert.equal(out.packs[1].name,'Aperture');
 assert.ok(out.resources.size>0);assert.equal(file.full,0);
});
test('bad footer math, wrong indexes or case, corrupted source and untrusted member selections fail closed',async()=>{
 let a=assemble([score,instrument,pattern,effect]);
 a.tail.writeBigUInt64LE((1n<<64n)-2n,24);
 await assert.rejects(openIndexedArchive(a.file),/directory bounds/);
 a=assemble([score,instrument,pattern,effect]);a.index[127]=1;
 await assert.rejects(openIndexedArchive(a.file),/padding/);
 a=assemble([score,instrument,pattern,effect]);a.index.writeBigUInt64LE(9n,96);
 await assert.rejects(openIndexedArchive(a.file),/payload edge|noncontiguous/);
 a=assemble([score,instrument,pattern,effect]);a.tail.writeBigUInt64LE(0n,40);
 await assert.rejects(openIndexedArchive(a.file),/entry/);
 a=assemble([score,instrument,pattern,effect]);a.manifest[a.manifest.length-1]=0;
 await assert.rejects(openIndexedArchive(a.file),/must end/);
 a=assemble([score,instrument,pattern,effect]);
 const p=await openIndexedArchive(a.file);
 assert.equal(await p.find('lead.nori'),null);
 assert.throws(()=>p.blob({name:'Lead.nori',offset:0,size:p.size}),/must be selected/);
 const e=await p.member('Session.nora');
 a.ranges.find(([at])=>at===e.offset)[1][0]^=8;
 await assert.rejects(p.readText(e,1024),/Checksum mismatch/);
 await assert.rejects(p.readText(e,10),/text reader limit/);
 const ctrl=new AbortController();ctrl.abort();
 await assert.rejects(p.page(0,{signal:ctrl.signal}),{name:'AbortError'});
});


test('both indexed packs and projects lazily read only their declared Markdown member',async()=>{
 const n=clip('Notes.md','notes','# Session notes\n\n**Credit** and source.');
 for(const pack of [false,true]){
  const a=assemble(pack?[instrument,n]:[score,instrument,pattern,effect,master,n],{pack,master:pack?null:master.name,notes:n.name});
  const archive=await openIndexedArchive(a.file);
  assert.equal(archive.notes,n.name);
  const entry=await archive.member(n.name);
  assert.equal(entry.kind,'notes');
  assert.ok(!a.file.requested.some(([l,r])=>l<=entry.offset&&r>=entry.offset+entry.size));
  assert.equal(await archiveNotes(archive),n.data.toString());
  assert.equal(a.file.full,0);
  a.ranges.find(([at])=>at===entry.offset)[1][0]^=16;
  await assert.rejects(archiveNotes(archive),/Checksum mismatch/);
  n.data[0]^=16;
 }
 const a=assemble([score,instrument,pattern,effect]);
 assert.equal(await archiveNotes(await openIndexedArchive(a.file)),null);
});

test('reject mismatched notes, duplicate note roles, wrong kind and oversized or invalid document body',async()=>{
 const note=clip('Notes.md','notes','hi'),other=clip('Later.md','notes','hi');
 await assert.rejects(openIndexedArchive(assemble([score,note],{notes:'Wrong.md'}).file),/Declared notes/);
 await assert.rejects(openIndexedArchive(assemble([score,note,other],{notes:note.name}).file),/Declared notes/);
 await assert.rejects(openIndexedArchive(assemble([score,note],{notes:'Session.nora'}).file),/notes name/);
 await assert.rejects(openIndexedArchive(assemble([score,note]).file),/Declared notes/);
 const large=clip('Notes.md','notes','m'.repeat(32769));
 await assert.rejects(archiveNotes(await openIndexedArchive(assemble([score,large],{notes:large.name}).file)),/text reader limit/);
 const invalid=clip('Notes.md','notes',Buffer.from([255]));
 await assert.rejects(archiveNotes(await openIndexedArchive(assemble([score,invalid],{notes:invalid.name}).file)),/UTF-8/i);
});
