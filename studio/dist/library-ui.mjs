import {loadResources,noteName} from './resources.mjs';
import {instrumentAudition} from './audition.mjs';
import {proceduralAudition} from './voice-preview.mjs';
import {readArchiveResource} from './indexed-session.mjs';
import {fnv1a64} from './pack.mjs';
const $=id=>document.getElementById(id);
const E=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
const B=(text,fn,primary=false)=>{const b=E('button','lib-action'+(primary?' primary':''),text);b.onclick=fn;return b;};
const size=n=>n>=1048576?(n/1048576).toFixed(1)+' MiB':n>=1024?(n/1024).toFixed(1)+' KiB':n+' B';
function download(file,name=file.name){const url=URL.createObjectURL(file);const a=E('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);}
export function createLibrary({onRecipe,onArchiveRecipe,onChanged,onOpen,onStatus,onNotes}){
 const dialog=$('libraryDialog'), list=$('libFiles'), detail=$('libDetail'), footer=$('libStatus');
 let resources=new Map(),files=new Map(),packs=new Map(),current=null,dispose=null,importTask=null,detailTask=null;
 const status=s=>{footer.textContent=s;};
 function clear(){detailTask?.abort();detailTask=null;dispose?.();dispose=null;detail.replaceChildren();}
 function task(){const ctrl=new AbortController();detailTask=ctrl;return ctrl.signal;}
 function table(headers,rows){const wrap=E('div','lib-table-wrap'),t=E('table','lib-table'),thead=E('thead'),tr=E('tr');for(const h of headers)tr.append(E('th','',h));thead.append(tr);const body=E('tbody');for(const row of rows){const tr=E('tr');for(const v of row){const td=E('td');if(v instanceof Node)td.append(v);else td.textContent=String(v??'—');tr.append(td);}body.append(tr);}t.append(thead,body);wrap.append(t);detail.append(wrap);}
 const button=(name,fn)=>{const b=E('button','',name);b.onclick=fn;return b;};
 function heading(name,summary){detail.append(E('h3','',name),E('p','lib-summary',summary));}
 function sub(text){detail.append(E('h4','',text));}
 function renderList(){list.replaceChildren(E('h3','','Local library'));const add=(id,name,kind,desc)=>{const item=E('button','lib-item');item.setAttribute('aria-current',String(current===id));item.append(E('span','type',kind),(()=>{const e=E('span');e.append(E('strong','',name),E('small','',desc));return e;})());item.onclick=()=>show(id);list.append(item);};
  for(const [key,p] of packs)add('pack:'+key,p.name,p.type==='project'?'song':'pack',(p.count??p.entries?.length??0)+' files');
  for(const [key,r] of resources)add(key,key,key.split('.').pop().slice(0,3),r.kind);
  for(const [key,f] of files)if(key.endsWith('.nora'))add(key,key,'song','Arrangement');
 }
 function show(id){current=id;clear();renderList();
  if(id?.startsWith('pack:')){const p=packs.get(id.slice(5));if(!p)return;
   if(p.format===2){showArchivePage(p,0);return;}
   heading(p.name,p.version+' · '+p.entries.length+' files · '+size(p.size)+' · checksum verified');
   detail.append(B('Download pack',()=>download(p.file)));
   if(p.demoMix){const audio=E('audio');audio.controls=true;audio.preload='none';audio.src=p.demoMix;audio.style.cssText='width:100%;margin-top:12px';detail.append(audio);}
   sub('Pack contents');table(['File','Type','License','Size'],p.entries.map(e=>[(resources.has(e.name)||e.kind==='recipe')?button(e.name,()=>show(e.name)):e.name,e.kind,e.license||'—',size(e.size)]));
   sub('Manifest and provenance');detail.append(E('pre','lib-source',p.manifest));return;
  }
  const r=resources.get(id),file=files.get(id);
  if(!r&&file?.name.endsWith('.nora')){heading(file.name,'Open its authored arrangement. Source audio stays in this browser.');detail.append(B('Open arrangement',()=>{dialog.close();onRecipe(file,[...files.values()]);},true),B('Download original',()=>download(file)));return;}
  if(!r){heading('Make some noise.','Choose a sound from the library, or load your own Nora files.');detail.append(E('p','','Play real recordings with your keyboard or mouse. Explore sample maps, effect racks, note patterns and complete packs. Your files stay on this device.'));return;}
  renderResource(r,files);
 }
 function renderResource(r,scope){
  heading(r.name,r.kind==='instrument'?(r.voice?'Procedural instrument · no recordings':r.zones.length+' sample zones · '+r.dynamics+' dynamics'):r.kind==='pattern'?r.notes.length+' notes · '+r.ppq+' ticks per beat':r.stages.length+' effects · '+r.macros.size+' controls');
  detail.append(B('Download source',()=>download(r.file)));
  if(r.kind==='instrument'){
   if(r.voice){sub('Play generated instrument');const a=proceduralAudition(r.voice,{onStatus:status});detail.append(a.element);dispose=a.dispose;sub('Voice parameters');table(['Parameter','Value'],Object.entries(r.voice));}
   else {sub('Play instrument');const a=instrumentAudition(r,scope,{onStatus:status});detail.append(a.element);dispose=a.dispose;
   sub('Sample map');table(['Notes','Root','Velocity','Recording'],r.zones.map(z=>[noteName(z.lo)+'–'+noteName(z.hi),noteName(z.root),z.vlo+'–'+z.vhi,z.path+(scope.has(z.path)?'':' (missing)')]));}
  }else if(r.kind==='effect'){
   sub('Controls');table(['Name','Default','Range'],[...r.macros].map(([k,v])=>[k,v.default,v.min+' – '+v.max]));sub('Signal chain');table(['Stage','Parameters'],r.stages.map(x=>[x.kind,x.args.join(' ')]));
  }else if(r.kind==='pattern'){
   sub('Piano roll');const roll=E('div','lib-piano'),keys=r.notes.map(n=>n.key),lo=Math.min(...keys),hi=Math.max(...keys),end=Math.max(...r.notes.map(n=>n.tick+n.duration));roll.setAttribute('aria-label','Authored pattern notes');
   for(const n of r.notes){const k=E('span','lib-note');k.style.left=100*n.tick/end+'%';k.style.width=100*n.duration/end+'%';k.style.top=4+88*(hi-n.key)/Math.max(1,hi-lo)+'%';k.style.opacity=.25+.75*n.velocity/127;k.title=noteName(n.key)+' · velocity '+n.velocity+' · tick '+n.tick;roll.append(k);}detail.append(roll);
   sub('Note events');table(['Tick','Pitch','Velocity','Length'],r.notes.map(n=>[n.tick,noteName(n.key),n.velocity,n.duration]));
  }
  sub('Source');detail.append(E('pre','lib-source',r.source));
 }
 function archiveId(p){return 'pack:'+p.file.name;}
 function keepArchive(p){packs.set(p.file.name,p);return p;}
 function pageError(err,signal){if(!signal.aborted)detail.append(E('p','lib-summary',err.message));}
 function localAudio(blob,name){
  const node=E('audio','lib-player');node.controls=true;node.preload='metadata';node.setAttribute('aria-label',name);
  const url=URL.createObjectURL(blob);node.src=url;
  dispose=()=>{node.pause();node.removeAttribute('src');node.load();URL.revokeObjectURL(url);};
  node.addEventListener('error',()=>status('This browser could not play '+name+'.'),{once:true});
  return node;
 }
 async function showArchivePage(p,offset){
  current=archiveId(p);clear();renderList();detail.scrollTop=0;
  const signal=task(), opts={signal}, project=p.type==='project';
  heading(p.name,(project?'Nora project':'Resource pack')+' v'+p.version+' · '+p.count.toLocaleString()+' members · '+size(p.size));
  const toolbar=E('div','lib-archive-actions');detail.append(toolbar);
  if(project)toolbar.append(B('Open arrangement',()=>{dialog.close();onArchiveRecipe(p,p.entry);},true));
  toolbar.append(B('Download '+(project?'project':'pack'),()=>download(p.file)),B('Download manifest',()=>download(p.manifestBlob(),p.name+'-manifest.txt')));
  if(p.master)toolbar.append(B('Open embedded mix',()=>showArchiveMember(p,p.master,offset)));
  if(onNotes)toolbar.append(B('Notes & credits',()=>onNotes(p)));
  detail.append(E('p','lib-source','The index and provenance are local. Selected source files are checked when opened. Playback uses the embedded recording, not a browser render.'));
  try{
   const result=await p.page(offset,opts);if(signal.aborted)return;
   const nav=E('div','lib-archive-pages');const prev=B('Previous',()=>showArchivePage(p,Math.max(0,offset-64))), next=B('Next',()=>showArchivePage(p,result.next));
   prev.disabled=offset===0;next.disabled=result.next===null;
   nav.append(prev,E('span','',(offset+1).toLocaleString()+'–'+(offset+result.entries.length).toLocaleString()+' of '+p.count.toLocaleString()),next);detail.append(nav);
   table(['Member','Role','License','Size'],result.entries.map(e=>[button(e.name,()=>showArchiveMember(p,e.name,offset)),e.role,e.license||'—',size(e.size)]));
  }catch(e){pageError(e,signal);}
 }
 async function showArchiveMember(p,name,offset=0){
  current=archiveId(p);clear();renderList();detail.scrollTop=0;
  const signal=task(),opts={signal};
  detail.append(B('Back to contents',()=>showArchivePage(p,offset)));
  try{
   const entry=await p.member(name,opts);if(signal.aborted)return;
   if(entry.kind==='notes'){
    heading(name,'Embedded Markdown · '+size(entry.size));
    if(onNotes)detail.append(B('Read notes & credits',()=>onNotes(p),true));
    detail.append(B('Download verified source',async()=>{try{await p.verify(entry,opts);if(!signal.aborted)download(p.fileFor(entry));}catch(e){pageError(e,signal);}}));
   }else if(entry.kind==='recipe'){
    heading(name,'Authored arrangement · '+size(entry.size));
    detail.append(B('Open arrangement',()=>{dialog.close();onArchiveRecipe(p,name);},true),
     B('Download verified source',async()=>{try{await p.verify(entry,opts);if(!signal.aborted)download(p.fileFor(entry));}catch(e){pageError(e,signal);}}));
   }else if(entry.kind==='audio'){
    await p.audioHeader(entry,opts);if(signal.aborted)return;
    heading(name,(entry.role==='master'?'Embedded rendered mix':entry.role)+' · '+size(entry.size));
    detail.append(localAudio(p.blob(entry),name));
    const label=E('p','lib-summary','Audio header checked. Full content has not been checked.');
    detail.append(label);
    const verify=B('Verify recording',async()=>{
     verify.disabled=true;label.textContent='Checking the selected recording…';
     try{await p.verify(entry,opts);if(!signal.aborted)label.textContent='Recording checksum verified.';}
     catch(e){if(!signal.aborted){label.textContent=e.message;verify.disabled=false;}}
    });
    detail.append(verify,B('Download recording',async()=>{try{await p.verify(entry,opts);if(!signal.aborted)download(p.fileFor(entry));}catch(e){pageError(e,signal);}}));
   }else{
    const resource=await readArchiveResource(p,entry,opts);if(signal.aborted)return;
    const scope=new Map();
    for(const path of new Set(resource.zones?.map(z=>z.path)||[])){
     if(signal.aborted)return;
     const member=await p.openMember(path,opts);
     if(member?.kind==='audio'){
      const file=p.fileFor(member);
      // Instrument audition keeps its preexisting per-note decoded RAM
      // budgets. Only the actually played recording receives a checksum pass.
      scope.set(path,{size:file.size,slice:(...args)=>file.slice(...args),
       arrayBuffer:async()=>{const data=await file.arrayBuffer();
        if(fnv1a64(data)!==member.revision)throw Error('Recording checksum mismatch.');return data;}});
     }
    }
    if(signal.aborted)return;
    renderResource(resource,scope);
   }
   if(entry.license){sub('Rights and origin');detail.append(E('p','lib-summary',entry.license+' · '+entry.origin));}
  }catch(e){pageError(e,signal);}
 }
 function cancelImport(){importTask?.abort();}
 async function add(input,{reveal=false}={}){
  cancelImport();
  const request=new AbortController();importTask=request;
  const signal=request.signal;
  try{const result=await loadResources(input,resources,files,{signal});
   if(signal.aborted)throw signal.reason;
   resources=result.resources;files=result.files;
   for(const p of result.packs)keepArchive(p);
   if(result.errors.length)status(result.errors.join(' · '));else status(resources.size+' resources · '+files.size+' loose files · '+packs.size+' archives · nothing uploaded');
   if(reveal){const first=result.packs[0];const preferred=[...input].find(f=>resources.has(f.name));open(preferred?.name||(first?'pack:'+first.file.name:null));}
   onChanged?.();return result;
  }finally{if(importTask===request)importTask=null;}
 }
 function open(id){if(!dialog.open){onOpen?.();dialog.showModal();}show(id||current||resources.keys().next().value||null);}
 $('library').onclick=()=>open();$('libClose').onclick=()=>dialog.close();
 $('libOpen').onclick=()=>$('libInput').click();$('libInput').onchange=async()=>{const input=$('libInput'),selected=[...input.files];if(!selected.length)return;input.value='';try{await add(selected,{reveal:true});}catch(e){if(e.name!=='AbortError')status(e.message);}};
 dialog.addEventListener('close',()=>{detailTask?.abort();detailTask=null;dispose?.();dispose=null;});
 return {add,open,keepArchive,cancelImport,openArchive(p,member){keepArchive(p);if(member){if(!dialog.open){onOpen?.();dialog.showModal();}showArchiveMember(p,member);}else open(archiveId(p));},get resources(){return resources},get files(){return files},get isOpen(){return dialog.open}};
}
