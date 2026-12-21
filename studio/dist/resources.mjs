/* Read-only Nora resource loader. All paths are flat, local file names. */
import {readPack,packFiles} from './pack.mjs';
import {isIndexedArchive,openIndexedArchive} from './indexed-archive.mjs';
import {parsePattern,parseEffectPreset} from './music.mjs';
export const resourceName=/^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/;
const textLimit=32*1024, MAX_FILES=256, MAX_BYTES=256*1024*1024;
const check=(v,m)=>{if(!v)throw Error(m);};
const integer=(v,min,max)=>{check(/^\d+$/.test(v)&&Number.isSafeInteger(+v)&&+v>=min&&+v<=max,'Integer outside allowed range');return +v;};
const rows=s=>s.split(/\r?\n/).map(x=>x.trim()).filter(x=>x&&!x.startsWith('#')).map(x=>x.split(/\s+/));
export function parseInstrument(source) {
 const lines=rows(source), h=lines.shift()||[];
 check(h[0]==='instrument'&&h[1]==='1'&&(h.length===2||(h.length===3&&/^dynamics=(linear|recorded)$/.test(h[2]))),'Expected instrument 1 [dynamics=linear|recorded]');
 check(lines.length>0&&lines.length<=256,'Expected 1–256 sample zones');
 if(lines[0]?.[0]==='voice'){
  check(lines.length===1&&h.length===2,'A generated instrument cannot mix sample zones.');
  const [,kind,...opts]=lines[0];
  check(['pluck','sub'].includes(kind),'Expected pluck or sub voice.');
  const voice={kind,low:24,high:84,attack_ms:3,decay_ms:750,release_ms:20,brightness:500,variation:120,seed:1};
  const limits={low:[12,96],high:[12,96],attack_ms:[1,160],decay_ms:[20,3800],release_ms:[2,240],brightness:[0,1000],variation:[0,1000],seed:[0,4294967295]};
  const used=new Set();
  for(const opt of opts){const [k,v,...extra]=opt.split('=');check(Object.hasOwn(limits,k)&&!extra.length&&!used.has(k),'Invalid voice parameter');used.add(k);voice[k]=integer(v,...limits[k]);}
  check(voice.low<=voice.high,'Voice range is reversed.');
  return {kind:'instrument',voice,zones:[]};
 }
 const zones=[];
 for(const [cmd,lo_,hi_,root_,vlo_,vhi_,path,...opts] of lines) {
  check(cmd==='zone'&&resourceName.test(path)&&/\.(wav|flac)$/.test(path),'Expected a sample zone and local WAV or FLAC name');
  const lo=integer(lo_,0,127),hi=integer(hi_,lo,127),root=integer(root_,0,127),vlo=integer(vlo_,1,127),vhi=integer(vhi_,vlo,127);
  check(Math.abs(lo-root)<=12&&Math.abs(hi-root)<=12,'Zone extends more than an octave from its root');
  const z={lo,hi,root,vlo,vhi,path,gain:1000,release:null,choke:null};
  const used=new Set();
  for(const s of opts){const [k,v,...extra]=s.split('=');check(!extra.length&&!used.has(k)&&['gain','release','choke'].includes(k),'Unknown or duplicate zone option');used.add(k);z[k]=integer(v,k==='choke'?1:0,k==='gain'?4000:k==='choke'?127:28800000);}
  for(const p of zones)if(lo<=p.hi&&hi>=p.lo&&vlo<=p.vhi&&vhi>=p.vlo) check(lo===p.lo&&hi===p.hi&&root===p.root&&vlo===p.vlo&&vhi===p.vhi&&z.choke===p.choke,'Overlapping instrument zones');
  zones.push(z);
 }
 return {kind:'instrument',dynamics:h[2]?.split('=')[1]||'linear',zones};
}
export async function readResource(file) {
 check(resourceName.test(file.name),'Choose a flat, safe file name');
 check(file.size<=textLimit,'Resource exceeds 32 KiB');
 const source=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
 return parseResource(file.name,source,file);
}
export function parseResource(name,source,file) {
 const ext=name.split('.').at(-1);
 let r;if(ext==='nori')r=parseInstrument(source);
 else if(ext==='norn')r={...parsePattern(source),kind:'pattern'};
 else if(ext==='nore')r={...parseEffectPreset(source),kind:'effect'};
 else throw Error('Unsupported Nora resource: '+name);
 return {...r,source,name,file};
}
export async function loadResources(input,previous=new Map(),priorFiles=new Map(),{signal}={}){
 const live=()=>{if(signal?.aborted)throw signal.reason||new DOMException('Cancelled','AbortError');};
 live();
 const list=Array.from(input), files=new Map(priorFiles), resources=new Map(previous), packs=[], errors=[], candidates=[];
 const loose=list.filter(f=>!/\.(norp|norie)$/i.test(f.name));
 if(list.length>MAX_FILES||loose.reduce((n,f)=>n+f.size,0)>MAX_BYTES)throw Error('Choose at most 256 loose files / 256 MiB per batch.');
 for(const file of list) {
  live();
  if(/\.(norp|norie)$/i.test(file.name)){
   try{
    const indexed=await isIndexedArchive(file);live();
    if(indexed)packs.push({...await openIndexedArchive(file,{signal}),file});
    else if(file.name.toLowerCase().endsWith('.norie'))throw Error('Expected an indexed v2 Nora project.');
    else {const pack=await readPack(file);live();packs.push({...pack,file});candidates.push(...packFiles(pack));}
   }catch(e){live();errors.push(file.name+': '+e.message);}
  }else candidates.push(file);
 }
 const counts=new Map();for(const f of candidates)counts.set(f.name,(counts.get(f.name)||0)+1);
 let total=[...files.values()].reduce((n,f)=>n+f.size,0);
 for(const f of candidates){
  live();
  if(!resourceName.test(f.name)){errors.push(f.name+': Unsafe local name');continue;}
  if(counts.get(f.name)>1){errors.push(f.name+': Ambiguous name');continue;}
  if(!/\.(nori|nore|norn|wav|flac|nora|mp3|m4a|aac|ogg|opus|aiff|webm)$/i.test(f.name))continue;
  if(total-(files.get(f.name)?.size||0)+f.size>MAX_BYTES||(!files.has(f.name)&&files.size>=MAX_FILES)){errors.push(f.name+': Local library limit reached');continue;}
  if(/\.(nori|nore|norn)$/.test(f.name)){
   try{const resource=await readResource(f);live();resources.set(f.name,resource);}catch(e){live();errors.push(f.name+': '+e.message);continue;}
  }
  total+=f.size-(files.get(f.name)?.size||0);files.set(f.name,f);
 }
 live();return {resources,files,packs,errors};
}
export function noteName(key){const name=['C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B'][key%12];return name+(Math.floor(key/12)-1);}
