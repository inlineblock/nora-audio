// Read-only Nora native pack inspector; never extracts files, follows URLs, or executes code.
export const PACK_LIMITS = Object.freeze({pack:48*2**20, text:32*2**10, recipe:64*2**10, audio:16*2**20, members:128});
const MAGIC = new Uint8Array([78,79,82,65,45,80,65,67,75,45,49,10]); // NORA-PACK-1 LF
const WORD = /[^\p{White_Space}]+/gu;
const words = line => line.match(WORD) || [];
const controls = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/u;
const dec = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
const typeFor = Object.freeze({nori:'instrument',nore:'effect',norn:'pattern',nora:'recipe',wav:'audio',flac:'audio'});
const mimeFor = Object.freeze({wav:'audio/wav',flac:'audio/flac'});
const roles = Object.freeze({
 instrument:['instrument','preset'],effect:['effect','rack','preset'],pattern:['pattern','groove'],
 recipe:['template','song','clip'],audio:['sample','loop','stem','vocal','ir','oneshot']
});
const fail = msg => {throw new Error('Nora pack: '+msg);};
function bytesOf(input) {
 if (input instanceof ArrayBuffer) return new Uint8Array(input);
 if (input instanceof Uint8Array) return input;
 fail('Expected a binary ArrayBuffer or Uint8Array.');
}
// Multiplication by FNV's 0x100000001b3 prime with exact 32-bit halves.
// low*435 is < 2^41 and therefore represented exactly as Number.
export function fnvUpdate(input,state) {
 const b=bytesOf(input);
 let [lo,hi]=state||[0x84222325,0xcbf29ce4];
 for(let i=0;i<b.length;i++) {
  const x=(lo^b[i])>>>0, p=x*435;
  hi=(Math.imul(hi,435)+Math.imul(x,256)+Math.floor(p/4294967296))>>>0;
  lo=p>>>0;
 }
 return [lo,hi];
}
export function fnvDigest([lo,hi]) {return hi.toString(16).padStart(8,'0')+lo.toString(16).padStart(8,'0');}
export function fnv1a64(input) {return fnvDigest(fnvUpdate(input));}
function text(data,label) {
 let s;
 try {s=dec.decode(data);} catch {fail(label+': invalid UTF-8.');}
 if(controls.test(s))fail(label+': control character in source.');
 return s;
}
function kind(name) {
 const extension=name.slice(name.lastIndexOf('.')+1);
 if(!/^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(name)||!name.includes('.')||!Object.hasOwn(typeFor,extension))fail('Invalid scoped member basename: '+name.slice(0,96));
 return typeFor[extension];
}
function manifestRows(s) {
 const rows=s.split('\n'), head=words(rows.shift()||'');
 if(head.length!==4||head[0]!=='pack'||head[1]!=='1')fail('Expected pack 1 NAME MAJOR.MINOR.PATCH.');
 const [, ,name,version]=head;
 if(!/^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(name))fail('Invalid pack name.');
 const ver=version.split('.');
 if(ver.length!==3||ver.some(p=>!(/^(?:0|[1-9]\d{0,9})$/.test(p))||Number(p)>4294967295))fail('Expected canonical unsigned MAJOR.MINOR.PATCH.');
 const files=[], names=new Set();
 for(const row of rows) {
  const w=words(row);
  if(!w.length||w[0].startsWith('#'))continue;
  if(w.length<2||files.length>=PACK_LIMITS.members)fail('Invalid manifest row or more than 128 members.');
  const [role,name]=w,k=kind(name), audio=k==='audio';
  if(!roles[k].includes(role)||(audio?w.length<4:w.length!==2))fail('Resource kind/extension mismatch or missing audio LICENSE ORIGIN: '+name);
  if(names.has(name.toLowerCase()))fail('Duplicate or case-colliding member: '+name);
  names.add(name.toLowerCase());
  files.push({name,kind:k,role,...(audio?{license:w[2],origin:w.slice(3).join(' ')}:{})});
 }
 if(!files.length)fail('Empty pack.');
 return {name,version,files};
}
function extractDependencies(k,s) {
 const found=new Map();
 const add=(p,expected)=>{
  if(!p)fail('Missing referenced member.');
  if(kind(p)!==expected)fail('Invalid referenced member kind: '+p);
  if(found.has(p)&&found.get(p)!==expected)fail('Conflicting reference: '+p);
  found.set(p,expected);
 };
 for(const row of s.split('\n')) {
  const w=words(row);
  if(!w.length||w[0].startsWith('#'))continue;
  if(k==='instrument'&&w[0]==='zone')add(w[6],'audio');
  else if(k==='effect'&&w[0]==='reverb')add(w[1],'audio');
  else if(k==='recipe') {
   if(w[0]==='layer')add(w[1],'audio');
   else if(w[0]==='instrument')add(w[2],'instrument');
   else if(w[0]==='pattern')add(w[2],'pattern');
   else if(w[0]==='effect'&&w[2]==='preset')add(w[3],'effect');
   else if(w[0]==='effect'&&w[2]==='reverb')add(w[3],'audio');
  }
 }
 return found;
}
function audioSignature(name,b) {
 const eq=(offset,word)=>offset+word.length<=b.length&&[...word].every((c,i)=>b[offset+i]===c.charCodeAt(0));
 if(name.endsWith('.wav'))return eq(0,'RIFF')&&eq(8,'WAVE');
 return eq(0,'fLaC');
}
/**
 * Return manifest metadata and zero-copy member byte views into input.
 * This checks the exact binary format, content checksum and declared references.
 * It does not replace Nora's native full codec/recipe/effect/instrument validation.
 */
export function parsePack(input) {
 const data=bytesOf(input);
 if(data.length<MAGIC.length+12||data.length>PACK_LIMITS.pack||!MAGIC.every((b,i)=>data[i]===b))fail('Not a Nora pack, or exceeds 48 MiB.');
 const end=data.length-8,v=new DataView(data.buffer,data.byteOffset,data.byteLength);
 const expected=v.getUint32(end+4,true).toString(16).padStart(8,'0')+v.getUint32(end,true).toString(16).padStart(8,'0');
 const checksum=fnv1a64(data.subarray(0,end));
 if(checksum!==expected)fail('Checksum mismatch.');
 let at=MAGIC.length;
 function record(cap,label) {
  if(end-at<4)fail(label+': missing record length.');
  const len=v.getUint32(at,true);at+=4;
  if(!len||len>cap||len>end-at)fail(label+': invalid or oversized record length.');
  const b=data.subarray(at,at+len);at+=len;return b;
 }
 const manifest=text(record(PACK_LIMITS.text,'Manifest'),'Manifest');
 const {name,version,files}=manifestRows(manifest), entries=[];
 const kinds=new Map(files.map(f=>[f.name,f.kind]));
 for(const row of files) {
  const b=record(PACK_LIMITS[row.kind]||PACK_LIMITS.text,row.name);
  const entry={...row,size:b.length,bytes:b,revision:fnv1a64(b),dependencies:[]};
  if(row.kind==='audio') {
   if(!audioSignature(row.name,b))fail(row.name+': wrong audio container signature.');
  } else {
   entry.text=text(b,row.name);
   const refs=extractDependencies(row.kind,entry.text);
   for(const [p,k] of refs)if(kinds.get(p)!==k)fail(row.name+': undeclared or invalid dependency '+p);
   entry.dependencies=[...refs.keys()].sort();
  }
  entries.push(entry);
 }
 if(at!==end)fail('Extra pack data.');
 return {name,version,manifest,checksum,checksumVerified:true,entries,size:data.length,
         requiresNativeValidation:true};
}
export async function readPack(file) {
 if(!file||!Number.isInteger(file.size)||file.size>PACK_LIMITS.pack||file.size<MAGIC.length+12||typeof file.arrayBuffer!=='function')fail('Expected a Nora pack file of at most 48 MiB.');
 return parsePack(await file.arrayBuffer());
}
// Turn into ordinary in-memory File objects for a read-only player's asset lookup.
// Nothing is written to disk; caller controls which resources, if any, are decoded.
export function packFiles(pack) {
 return pack.entries.map(e=>new File([e.bytes],e.name,{type:mimeFor[e.name.slice(e.name.lastIndexOf('.')+1)]||'text/plain'}));
}
