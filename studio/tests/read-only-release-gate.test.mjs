/* Local format and UI contract checks using original, tiny synthetic assets.
   This suite uses no executable notes, external sites, or user recordings. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {openIndexedArchive} from '../dist/indexed-archive.mjs';
import {openIndexedSession} from '../dist/indexed-session.mjs';
import {archiveNotes} from '../dist/project-notes.mjs';
import {renderNotes} from '../dist/markdown.mjs';
import {fnv1a64} from '../dist/pack.mjs';
import {musicalTracks} from '../dist/music.mjs';
import {makeNoteIndex,noteWindow} from '../dist/note-view.mjs';
import {createLibrary} from '../dist/library-ui.mjs';

const wav=(frames=2400)=>{ // Original, small PCM16 sample, not recorded material.
 const b=Buffer.alloc(44+frames*2);b.write('RIFF');b.writeUInt32LE(b.length-8,4);b.write('WAVEfmt ',8);
 b.writeUInt32LE(16,16);b.writeUInt16LE(1,20);b.writeUInt16LE(1,22);
 b.writeUInt32LE(48000,24);b.writeUInt32LE(96000,28);b.writeUInt16LE(2,32);b.writeUInt16LE(16,34);
 b.write('data',36);b.writeUInt32LE(frames*2,40);
 for(let i=0;i<frames;i++)b.writeInt16LE((i*73%801-400)*Math.min(i,frames-i,32)/32,44+2*i);
 return b;
};
const row=(name,role,source,rights='')=>({name,role,data:Buffer.from(source),rights});
const score=row('Score.nora','song','mix 48000 2400\ninstrument lead Voice.nori\npattern lead Notes.norn 0 120\n');
const voice=row('Voice.nori','instrument','instrument 1\nvoice pluck low=40 high=90 seed=3\n');
const grid=row('Notes.norn','pattern','pattern 1 480\nnote 0 60 90 20\nnote 24 63 95 10\n');
const audio=row('Master.wav','master',wav(),'CC0-1.0 Generated local test signal');
const notes=row('Notes.md','notes','# Local project\n\n**Author notes**: local waveform only.\n');
function build(members,{name='Quiet-Waves',entry='Score.nora',master,doc,pack=false}={}){
 const sorted=[...members].sort((a,b)=>a.name.toLowerCase()<b.name.toLowerCase()?-1:1);
 const manifest=Buffer.from((pack?'pack 2 '+name+' 1.0.0':'project 2 '+name+' 1.0.0 '+entry+(master?' master='+master:''))+
  (doc?' notes='+doc:'')+'\n'+sorted.map(m=>m.role+' '+m.name+(m.rights?' '+m.rights:'')+'\n').join(''));
 const index=Buffer.alloc(sorted.length*128);
 let at=8,ent=-1;const membersByName={};
 for(const [i,m] of sorted.entries()){
  const start=i*128;
  membersByName[m.name]={offset:at,size:m.data.length,index:i};
  if(m.name===entry)ent=i;
  index.write(m.name,start);index.writeBigUInt64LE(BigInt(at),start+96);
  index.writeBigUInt64LE(BigInt(m.data.length),start+104);
  index.writeBigUInt64LE(BigInt('0x'+fnv1a64(m.data)),start+112);at+=m.data.length;
 }
 const footer=Buffer.alloc(48);footer.write('NORAEND2',0);
 [at+manifest.length,sorted.length,at,manifest.length,pack?(1n<<64n)-1n:ent]
  .forEach((x,i)=>footer.writeBigUInt64LE(BigInt(x),8+i*8));
 const bytes=Buffer.concat([Buffer.from('NORAIDX2'),...sorted.map(m=>m.data),manifest,index,footer]);
 return {bytes,name:name+(pack?'.norp':'.norie'),membersByName,manifestBytes:manifest.length,indexBytes:index.length};
}
const file=(b)=>new File([b.bytes],b.name);
const basic=()=>build([score,voice,grid,audio,notes],{master:audio.name,doc:notes.name});
function watched(b,{beforeSlice}={}){
 const reads=[];
 return {name:b.name,size:b.bytes.length,reads,
  async arrayBuffer(){throw Error('Whole archive read');},
  slice(start=0,end=b.bytes.length,type=''){
   return {async arrayBuffer(){
    reads.push([start,end]); await beforeSlice?.(start,end);
    assert(end-start<=262144,'Expected bounded metadata or integrity read');
    return new Uint8Array(b.bytes.subarray(start,end)).buffer;
   }};
  }};
}

test('missing declared member and truncated outer container reject; old local selection stays parseable',async()=>{
 const missing=build([score,voice,grid],{master:'Missing.wav'});
 await assert.rejects(openIndexedArchive(file(missing)),/master or notes are missing/);
 const normal=basic();
 await assert.rejects(openIndexedArchive(file({...normal,bytes:normal.bytes.subarray(0,-1)})),/footer|directory bounds/);
 const old=await openIndexedArchive(file(normal));
 assert.equal((await openIndexedSession(old)).mix.frames,2400);
 assert.equal(await archiveNotes(old),notes.data.toString());
});

test('optional missing pattern or corrupt notes stays separate from playable score and mix',async()=>{
 const missing=build([score,voice,audio,notes],{master:audio.name,doc:notes.name});
 const open=await openIndexedArchive(file(missing));const s=await openIndexedSession(open);
 assert(s.master);assert.equal(s.warnings.length,1);assert.match(s.warnings[0],/Missing.*member/);
 assert.equal(musicalTracks(s.mix,s.resources)[0].missingPatterns.length,1);
 const b=basic();b.bytes[b.membersByName[notes.name].offset]^=1;
 const corrupt=await openIndexedArchive(file(b));assert((await openIndexedSession(corrupt)).master);
 await assert.rejects(archiveNotes(corrupt),/Checksum mismatch/);
 const invalid=row(notes.name,'notes',Uint8Array.of(0xc3,0x28));
 const wrong=await openIndexedArchive(file(build([score,voice,grid,audio,invalid],{master:audio.name,doc:notes.name})));
 await assert.rejects(archiveNotes(wrong),/UTF-8|encoded data/i);
});

test('optional selected master checksum uses all bytes even when simple playback header is valid',async()=>{
 const b=basic();b.bytes[b.membersByName[audio.name].offset+76]^=1;
 const ar=await openIndexedArchive(file(b));const master=await ar.member(audio.name);
 assert.equal((await ar.audioHeader(master)).length,12);
 await assert.rejects(ar.verify(master),/Checksum mismatch/);
});

test('truncated embedded PCM is not offered for playback',async()=>{
 const short=row(audio.name,'master',audio.data.subarray(0,44),'CC0-1.0 Generated local test signal');
 const b=build([score,voice,grid,short,notes],{master:short.name,doc:notes.name});
 const s=await openIndexedSession(await openIndexedArchive(file(b)));
 assert.equal(s.master,undefined);assert.match(s.warnings.join(' '),/Truncated WAV/);
});

test('valid large archive metadata and maximum authored schedule use bounded reads while keeping exact last note',async(t)=>{
 const pageCount=4096;
 const extra=Array.from({length:pageCount},(_,i)=>row('Stem'+String(i).padStart(5,'0')+'.wav','stem',wav(3),'CC0-1.0 Synthetic original fixture'));
 const pattern=row('Notes.norn','pattern','pattern 1 480\n'+Array.from({length:512},(_,i)=>'note '+(i*8)+' 65 90 3\n').join(''));
 const arrangement=row('Score.nora','song',
  'mix 48000 7000000\nclock 480\ntempo 0 120\ninstrument lead Voice.nori\n'+
  Array.from({length:32},(_,i)=>'pattern lead Notes.norn tick='+(i*4096)+'\n').join(''));
 const f=build([arrangement,voice,pattern,notes,...extra],{name:'Large-Stage',doc:notes.name});
 const wf=watched(f), a=await openIndexedArchive(wf);
 assert.equal(a.count,pageCount+4);
 const m=await openIndexedSession(a), [lane]=musicalTracks(m.mix,m.resources);assert.equal(lane.notes.length,16384);
 const index=makeNoteIndex(lane.notes), end=lane.notes.at(-1).start;
 assert.deepEqual(noteWindow(index,end,end+200),[16383,16384]);
 const selected=await a.member('Stem04095.wav');
 assert.equal((await a.audioHeader(selected)).length,12);
 const accessed=wf.reads.reduce((n,[a,b])=>n+b-a,0);
 assert(wf.reads.every(([from,to])=>to-from<=65536));
 assert(accessed<f.bytes.length);
 t.diagnostic(a.count+' members; 16,384 notes; '+accessed+' of '+f.bytes.length+' bytes read, max single read '+Math.max(...wf.reads.map(([a,b])=>b-a))+' bytes.');
});

test('cancel in-flight local read and incomplete slice fail cleanly; a new project still opens',async()=>{
 const b=basic();
 let enter, release;
 const entered=new Promise(r=>enter=r), gate=new Promise(r=>release=r);
 const ctrl=new AbortController(), f=watched(b,{beforeSlice:(a,z)=>a===0?((enter(),gate)):undefined});
 const lookup=openIndexedArchive(f,{signal:ctrl.signal});
 await entered;ctrl.abort();release();await assert.rejects(lookup,{name:'AbortError'});
 assert.equal(f.reads.length,1);
 const short={...file(b),name:b.name,size:b.bytes.length,slice:(l,h)=>new Blob([b.bytes.subarray(l,Math.max(l,h-1))])};
 await assert.rejects(openIndexedArchive(short),/Incomplete local read/);
 assert((await openIndexedSession(await openIndexedArchive(file(b)))).master);
});

test('notes create inert text and explicit links only; no image, external fetch or script elements',()=>{
 const node=(name,text='')=>({name,text,children:[],append(...args){this.children.push(...args);}});
 const doc={createDocumentFragment:()=>node('fragment'),createElement:tag=>node(tag),createTextNode:text=>node('#text',text)};
 const body=renderNotes('# Notes\n\n<em>literal tag</em> ![image label](https://example.invalid/image.png) [unsupported](data:,plain) [link](https://example.invalid/credits) [no scheme allowed](file:///local)\n',doc);
 const flatten=n=>[n,...n.children.flatMap(flatten)];
 const all=flatten(body);
 assert(all.every(n=>!['img','iframe','form','script','style','em'].includes(n.name)));
 assert(all.some(n=>n.name==='#text'&&n.text.includes('<em>literal tag</em>')));
 assert.deepEqual(all.filter(n=>n.name==='a').map(n=>[n.href,n.rel,n.target]),
                  [['https://example.invalid/credits','noopener noreferrer','_blank']]);
});

test('overlapping legitimate local selections abort the earlier one and admit the latest',async()=>{
 const previous=globalThis.document;
 const memo=new Map();
 globalThis.document={getElementById(id){
  if(!memo.has(id))memo.set(id,{textContent:'',addEventListener(){}});return memo.get(id);
 }};
 try {
  const b=basic(), second=build([score,voice,grid,audio],{name:'Newest-Mix',master:audio.name});
  let enter,release;const entered=new Promise(r=>enter=r),gate=new Promise(r=>release=r);
  const delayed={name:b.name,size:b.bytes.length,slice(l,h,type=''){
   if(l===0&&h===8)return {async arrayBuffer(){enter();await gate;return new Uint8Array(b.bytes.subarray(l,h)).buffer;}};
   return new Blob([b.bytes.subarray(l,h)],{type});
  }};
  const lib=createLibrary({});
  const first=lib.add([delayed]).then(v=>({value:v}),error=>({error}));
  await entered;
  const next=await lib.add([file(second)]).then(v=>({value:v}),error=>({error}));
  release();const finished=await first;
  assert.equal(finished.error?.name,'AbortError');assert.equal(next.value?.packs[0]?.name,'Newest-Mix');
 }finally{globalThis.document=previous;}
});

// Browser fixtures are generated outside the served code directory.
if(process.env.NORA_STUDIO_WITNESSES){
 const dir=process.env.NORA_STUDIO_WITNESSES;
 const expected=basic(), broken=build([score,voice,row(grid.name,'pattern','not a valid pattern\n'),audio,notes],{name:'Partial-Mix',master:audio.name,doc:notes.name});
 const noRecipe=build([row(score.name,'song','invalid mix content\n'),voice,grid,audio,notes],{name:'Broken-Score',master:audio.name,doc:notes.name});
 const short=build([score,voice,grid,row(audio.name,'master',audio.data.subarray(0,44),'CC0-1.0 Solo synthetic audio'),notes],{name:'Short-Master',master:audio.name,doc:notes.name});
 const noteLiteral=build([score,voice,grid,audio,row(notes.name,'notes','# Local notes safety\n\n<em>Inert markup</em> ![local preview label](https://example.invalid/image.png) [blocked scheme](data:,plain) [local credits](https://example.invalid/source)\n')],{name:'Notes-Guard',master:audio.name,doc:notes.name});
 for(const b of [expected,broken,noRecipe,short,noteLiteral])await writeFile(join(dir,b.name),b.bytes,{flag:'wx'});
 await writeFile(join(dir,'Truncated.norie'),expected.bytes.subarray(0,-1),{flag:'wx'});
}
