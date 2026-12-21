import {fnvUpdate,fnvDigest} from './pack.mjs';

const HEADER='NORAIDX2', FOOTER='NORAEND2', NO_ENTRY=(1n<<64n)-1n;
const RECORD=128, TAIL=48, WIDTH=65536, STRIDE=64, LINE=4096, HASH_WIDTH=256*1024;
const dec=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
const words=s=>s.match(/[^\p{White_Space}]+/gu)||[];
const types={nora:'recipe',nori:'instrument',nore:'effect',norn:'pattern',wav:'audio',flac:'audio',md:'notes'};
const roles={audio:['sample','loop','stem','vocal','ir','oneshot','master'],recipe:['recipe','template','song','clip'],instrument:['instrument','preset'],effect:['rack','effect','preset'],pattern:['pattern','groove'],notes:['notes']};
const ext=name=>name.slice(name.lastIndexOf('.')+1);
const kind=name=>/^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(name)&&name.includes('.')&&Object.hasOwn(types,ext(name))?types[ext(name)]:null;
const mime=e=>e.kind==='audio'?(ext(e.name)==='wav'?'audio/wav':'audio/flac'):'text/plain;charset=utf-8';
const text=(b,label)=>{try{return dec.decode(b)}catch{throw Error(label+': invalid UTF-8.')}};
const assert=(ok,msg)=>{if(!ok)throw Error('Nora archive: '+msg)};
const magic=(b,s)=>b.length>=s.length&&[...s].every((c,i)=>b[i]===c.charCodeAt(0));
const cancelled=signal=>{if(signal?.aborted)throw signal.reason||new DOMException('Cancelled','AbortError')};
export const isArchiveName=name=>/\.(norp|norie)$/i.test(name);
export async function isIndexedArchive(file) {
 return Number.isSafeInteger(file?.size)&&file.size>=8&&magic(new Uint8Array(await file.slice(0,8).arrayBuffer()),HEADER);
}
function header(raw){
 const [type,version,name,release,...fields]=words(raw);
 const project=type==='project';
 const entry=project?fields.shift():null;
 const master=project&&fields[0]?.startsWith('master=')?fields.shift().slice(7):null;
 const notes=fields[0]?.startsWith('notes=')?fields.shift().slice(6):null;
 assert((type==='pack'||project)&&version==='2'&&/^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(name||'')&&
  typeof release==='string'&&release.split('.').length===3&&release.split('.').every(s=>/^(?:0|[1-9]\d{0,9})$/.test(s)&&Number(s)<=4294967295),'Invalid manifest header.');
 assert(!fields.length&&(!project||entry&&kind(entry)==='recipe')&&(master===null||kind(master)==='audio')&&
  (notes===null||kind(notes)==='notes'),'Invalid project entry, playback or notes name.');
 const normalized=type+' 2 '+name+' '+release+(project?' '+entry:'')+(master?' master='+master:'')+(notes?' notes='+notes:'');
 assert(raw===normalized,'Manifest header is not canonical.');
 return {type,name,version:release,entry,master,...(notes?{notes}:{})};
}
function row(raw){
 const [role,name,license,...originParts]=words(raw),k=kind(name||'');
 assert(k&&roles[k].includes(role)&&(k==='audio'?originParts.length>0:!license||originParts.length>0),'Invalid manifest role, name or rights.');
 const origin=originParts.join(' ');
 assert(raw===role+' '+name+(license?' '+license+' '+origin:''),'Manifest row is not canonical.');
 return {name,kind:k,role,license,origin:origin||undefined};
}
// Manifest and index are never materialized whole; keep one offset per UI page.
// Offsets and lengths remain BigInts until compared with actual, safe Blob bounds.
export async function openIndexedArchive(file,{signal}={}){
 assert(Number.isSafeInteger(file?.size)&&file.size>=8+TAIL&&typeof file.slice==='function','Invalid file size.');
 const size=file.size, footer=size-TAIL;
 async function bytes(start,end,s){
  cancelled(s);
  assert(Number.isSafeInteger(start)&&Number.isSafeInteger(end)&&start>=0&&end>=start&&end<=size,'Invalid file bounds.');
  const b=new Uint8Array(await file.slice(start,end).arrayBuffer());
  cancelled(s);assert(b.length===end-start,'Incomplete local read.');return b;
 }
 assert(magic(await bytes(0,8,signal),HEADER),'Expected indexed v2 header.');
 const t=await bytes(footer,size,signal);
 assert(magic(t,FOOTER),'Missing indexed v2 footer.');
 const v=new DataView(t.buffer,t.byteOffset,t.byteLength), u=i=>v.getBigUint64(i,true);
 const ix=u(8), nc=u(16), ms=u(24), ml=u(32), ei=u(40);
 assert(nc>0n&&ms>=8n&&ml>0n&&ms+ml===ix&&ix+nc*BigInt(RECORD)===BigInt(footer)&&(ei===NO_ENTRY||ei<nc),
  'Invalid indexed directory bounds.');
 const index=Number(ix), count=Number(nc), manifestStart=Number(ms), manifestSize=Number(ml);
 async function* lines(start,end,s){
  let pending=new Uint8Array(LINE), used=0, next=start;
  for(let at=start;at<end;at+=WIDTH){
   const data=await bytes(at,Math.min(at+WIDTH,end),s);
   for(let i=0;i<data.length;i++){
    if(data[i]===10){yield [next,text(pending.subarray(0,used),'Manifest')];next=at+i+1;used=0;}
    else {assert(used<LINE-1,'Manifest line exceeds 4 KiB.');pending[used++]=data[i];}
   }
  }
  assert(used===0,'Manifest must end with a newline.');
 }
 let title=null, ordinal=0, prior='', entryOrdinal=-1, masterOrdinal=-1,notesOrdinal=-1;
 const pages=[];
 for await(const [at,line] of lines(manifestStart,index,signal)){
  if(!title){title=header(line);continue;}
  assert(ordinal<count,'Extra manifest rows.');
  const r=row(line), lower=r.name.toLowerCase();
  assert(lower>prior,'Manifest names are unsorted or case-colliding.');prior=lower;
  assert((r.role==='master')===(r.name===title.master),'Declared master does not match manifest.');
  assert((r.role==='notes')===(r.name===title.notes),'Declared notes do not match manifest.');
  if(r.name===title.notes)notesOrdinal=ordinal;
  if(r.name===title.entry)entryOrdinal=ordinal;
  if(r.name===title.master)masterOrdinal=ordinal;
  if(ordinal%STRIDE===0)pages.push(at);
  ordinal++;
 }
 assert(title&&ordinal===count,'Incomplete manifest.');
 assert((ei===NO_ENTRY?title.type==='pack':title.type==='project'&&entryOrdinal===Number(ei))&&
  (!title.master||masterOrdinal>=0)&&(!title.notes||notesOrdinal>=0),'Project entry, master or notes are missing.');
 assert(!file.name||!isArchiveName(file.name)||(file.name.toLowerCase().endsWith('.norie')===(title.type==='project')),
  'Project and pack extensions do not match the manifest.');

 function record(b,i){
  const nameField=b.subarray(0,96), found=nameField.indexOf(0), n=found<0?96:found;
  assert(!nameField.subarray(n).some(Boolean)&&!b.subarray(120).some(Boolean),'Invalid directory padding.');
  const name=text(nameField.subarray(0,n),'Index name'), k=kind(name);
  const q=new DataView(b.buffer,b.byteOffset,b.byteLength);
  const offset=q.getBigUint64(96,true), len=q.getBigUint64(104,true), hash=q.getBigUint64(112,true);
  assert(k&&len>0n&&offset>=8n&&offset+len<=ms,'Invalid member name or payload bounds.');
  assert((i!==0||offset===8n)&&(i!==count-1||offset+len===ms),'Member directory does not meet the payload edge.');
  return {i,name,kind:k,offset:Number(offset),size:Number(len),revision:hash.toString(16).padStart(16,'0')};
 }
 async function dir(start,end,s){
  const begin=Math.max(0,start-1), stop=Math.min(count,end+1);
  const raw=await bytes(index+begin*RECORD,index+stop*RECORD,s), rows=[];
  for(let i=begin;i<stop;i++){
   const r=record(raw.subarray((i-begin)*RECORD,(i-begin+1)*RECORD),i), p=rows.at(-1);
   assert(!p||(p.name.toLowerCase()<r.name.toLowerCase()&&p.offset+p.size===r.offset),'Unsorted or noncontiguous directory.');
   rows.push(r);
  }
  return rows.slice(start-begin,end-begin);
 }
 const pageCache=new Map();
 function rememberPage(offset,value){
  pageCache.delete(offset);pageCache.set(offset,value);
  if(pageCache.size>4)pageCache.delete(pageCache.keys().next().value);
  return value;
 }
 async function page(offset=0,{signal:s}={}){
  cancelled(s);
  assert(Number.isSafeInteger(offset)&&offset>=0&&offset<count&&offset%STRIDE===0,'Invalid member page.');
  if(pageCache.has(offset))return rememberPage(offset,pageCache.get(offset));
  const end=Math.min(count,offset+STRIDE), segment=Math.floor(offset/STRIDE);
  const records=await dir(offset,end,s), entries=[];
  for await(const [,line] of lines(pages[segment],pages[segment+1]??index,s)){
   const r=row(line), e=records[entries.length];
   assert(e&&r.name===e.name,'Manifest and index disagree.');entries.push(Object.freeze({...r,...e}));
  }
  assert(entries.length===records.length,'Missing directory rows.');
  return rememberPage(offset,Object.freeze({entries:Object.freeze(entries),next:end<count?end:null}));
 }
 async function find(name,{signal:s}={}){
  cancelled(s);
  assert(kind(name||''),'Expected an exact scoped member name.');
  let lo=0,hi=count;const k=name.toLowerCase();
  for(const [offset,hit] of pageCache){
   if(k<hit.entries[0].name.toLowerCase()||k>hit.entries.at(-1).name.toLowerCase())continue;
   rememberPage(offset,hit);
   return hit.entries.find(e=>e.name===name)||null;
  }
  while(lo<hi){
   const mid=lo+Math.floor((hi-lo)/2), [r]=await dir(mid,mid+1,s), key=r.name.toLowerCase();
   if(key<k)lo=mid+1;
   else if(key>k)hi=mid;
   else{
    if(r.name!==name)return null;
    const start=Math.floor(mid/STRIDE)*STRIDE;
    const {entries}=await page(start,{signal:s});
    return entries[mid-start];
   }
  }
  return null;
 }
 async function member(name,{signal:s}={}){
  const r=await find(name,{signal:s});
  assert(r,'Missing or wrongly cased member: '+name);return r;
 }
 // Only entries resolved through this reader can be sliced into local File/Blob.
 const authorized=new WeakSet();
 async function optional(name,{signal:s}={}){const r=await find(name,{signal:s});if(r)authorized.add(r);return r;}
 async function selected(name,{signal:s}={}){
  const r=await member(name,{signal:s});authorized.add(r);return r;
 }
 function checked(r){assert(authorized.has(r),'Member must be selected from this archive.');return r;}
 async function* chunks(r,s){checked(r);for(let at=0;at<r.size;at+=HASH_WIDTH)yield await bytes(r.offset+at,r.offset+Math.min(at+HASH_WIDTH,r.size),s);}
 async function verify(r,{signal:s}={}){
  let state;
  for await(const b of chunks(r,s))state=fnvUpdate(b,state);
  assert(fnvDigest(state)===r.revision,'Checksum mismatch: '+r.name);
  if(r.kind==='audio')await audioHeader(r,{signal:s});
 }
 async function readText(r,max,{signal:s}={}){
  checked(r);assert(r.kind!=='audio'&&r.size<=max,r.name+' exceeds its Studio text reader limit.');
  const d=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
  let state,source='';
  for await(const b of chunks(r,s)){state=fnvUpdate(b,state);source+=d.decode(b,{stream:true});}
  source+=d.decode();
  assert(fnvDigest(state)===r.revision,'Checksum mismatch: '+r.name);
  return source;
 }
 async function audioHeader(r,{limit=12,signal:s}={}){
  checked(r);assert(r.kind==='audio','Expected a WAV or FLAC member.');
  assert(Number.isSafeInteger(limit)&&limit>=12&&limit<=HASH_WIDTH,'Invalid header read size.');
  const b=await bytes(r.offset,r.offset+Math.min(limit,r.size),s);
  const wav=ext(r.name)==='wav';
  assert(wav?magic(b,'RIFF')&&magic(b.subarray(8),'WAVE'):magic(b,'fLaC'),'Wrong audio signature: '+r.name);
  // Check the WAV's declared framing against the selected member, not
  // the short metadata read. Full content integrity still needs verify().
  if(wav)assert(new DataView(b.buffer,b.byteOffset,b.byteLength).getUint32(4,true)+8<=r.size,
    'Truncated WAV container: '+r.name);
  // A FLAC needs its complete initial STREAMINFO block even before decode.
  else assert(r.size>=42,'Truncated FLAC header: '+r.name);
  return b;
 }
 function blob(r){checked(r);return file.slice(r.offset,r.offset+r.size,mime(r));}
 function fileFor(r){return new File([blob(r)],r.name,{type:mime(r)});}
 async function entryAt(i){const {entries}=await page(Math.floor(i/STRIDE)*STRIDE,{signal});return entries[i%STRIDE];}
 // Bind entry and master to their exact index rows before exposing a project.
 // Notes remain lazy; their own index row and checksum are checked on open.
 // If both are on the same page, reuse its bounded read.
 if(entryOrdinal>=0){
  const p=Math.floor(entryOrdinal/STRIDE)*STRIDE, selectedPage=await page(p,{signal});
  assert(selectedPage.entries[entryOrdinal-p].name===title.entry,'Wrong project entry.');
  if(masterOrdinal>=0){
   const r=masterOrdinal>=p&&masterOrdinal<p+STRIDE?selectedPage.entries[masterOrdinal-p]:await entryAt(masterOrdinal);
   assert(r.name===title.master,'Wrong playback master.');
  }
 }
 return {...title,format:2,count,size,page,find,member:selected,openMember:optional,readText,verify,audioHeader,blob,fileFor,
  manifestBlob:()=>file.slice(manifestStart,manifestStart+manifestSize,'text/plain;charset=utf-8')};
}
