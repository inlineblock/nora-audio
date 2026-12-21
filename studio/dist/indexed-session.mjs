import {parse} from './recipe.mjs';
import {header} from './audio.mjs';
import {parseResource} from './resources.mjs';

export const RECIPE_VIEW_LIMIT=1024*1024;
const check=(ok,msg)=>{if(!ok)throw Error(msg);};
const fileError=(name,e)=>name+': '+e.message;
const option=signal=>({signal});

export async function readArchiveResource(archive,entry,{signal}={}){
 const s=option(signal), source=await archive.readText(entry,32768,s);
 return parseResource(entry.name,source,archive.fileFor(entry));
}
export async function openIndexedSession(archive,name=archive.entry,{includeMaster=name===archive.entry,signal}={}){
 const s=option(signal), recipe=await archive.member(name,s);
 check(recipe.kind==='recipe','Choose an authored .nora arrangement.');
 const source=await archive.readText(recipe,RECIPE_VIEW_LIMIT,s);
 const mix=parse(source), assets=new Map(), resources=new Map(), warnings=[];
 const names=new Set([...mix.instruments.values()].map(i=>i.path));
 for(const p of mix.patterns)names.add(p.path);
 for(const bus of mix.buses.values())for(const fx of bus.effects)if(fx.kind==='preset')names.add(fx.path);
 for(const path of names){
  try{
   const entry=await archive.member(path,s);
   resources.set(path,await readArchiveResource(archive,entry,s));
  }catch(e){if(signal?.aborted)throw e;warnings.push(fileError(path,e));}
 }
 // Do not decode every source: its header is enough for authentic timeline
 // timing; only a requested sample or the selected master is played.
 for(const path of new Set(mix.layers.map(l=>l.path))){
  try{
   const entry=await archive.member(path,s);
   let info=header((await archive.audioHeader(entry,{limit:4096,signal})).buffer);
   if(!info&&entry.size>4096)info=header((await archive.audioHeader(entry,{limit:262144,signal})).buffer);
   if(info)assets.set(path,info);
   else warnings.push(path+': Could not read its source clock.');
  }catch(e){if(signal?.aborted)throw e;warnings.push(fileError(path,e));}
 }
 let master;
 if(includeMaster&&archive.master){
  try{
   const entry=await archive.member(archive.master,s);
   await archive.audioHeader(entry,s);
   master={name:entry.name,blob:archive.blob(entry)};
  }catch(e){if(signal?.aborted)throw e;warnings.push(fileError(archive.master,e));}
 }
 return {mix,assets,resources,master,warnings};
}
