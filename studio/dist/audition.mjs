// Local browser instrument audition. Exact samples, not a native Nora render.
import {header} from './audio.mjs';
export const AUDITION_LIMITS=Object.freeze({encoded:16*2**20,decoded:32*2**20,sampleSeconds:30,voices:24});
export const pitchRate=(key,root)=>2**((key-root)/12);
export const auditionGain=(zone,dynamics,velocity)=>0.55*(zone.gain??1000)/1000*(dynamics==='recorded'?1:velocity/127);
export function takePicker(zones){
 const counter=new Map();
 return (key,velocity)=>{
  const matches=zones.filter(z=>key>=z.lo&&key<=z.hi&&velocity>=z.vlo&&velocity<=z.vhi);
  if(!matches.length)return null;
  const z=matches[0], id=[z.lo,z.hi,z.root,z.vlo,z.vhi,z.choke??0].join(':');
  const takes=matches.filter(t=>[t.lo,t.hi,t.root,t.vlo,t.vhi,t.choke??0].join(':')===id);
  const n=counter.get(id)??0;counter.set(id,(n+1)%takes.length);
  return takes[n];
 };
}
const scoped=name=>typeof name==='string'&&/^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/.test(name)&&/\.(?:wav|flac)$/.test(name);
async function decodeLocal(file,ctx){
 if(!file||!Number.isInteger(file.size)||file.size<42||file.size>AUDITION_LIMITS.encoded)throw Error('Recording missing or larger than 16 MiB.');
 const meta=header(await file.slice(0,262144).arrayBuffer());
 if(!meta||!Number.isFinite(meta.rate)||meta.rate<8000||meta.rate>96000||meta.frames<1||
    meta.frames/meta.rate>AUDITION_LIMITS.sampleSeconds||Math.ceil(meta.frames/meta.rate*ctx.sampleRate)*8>AUDITION_LIMITS.decoded)
    throw Error('Recording header is invalid or exceeds the audition size limit.');
 const buffer=await ctx.decodeAudioData(await file.arrayBuffer());
 if(buffer.numberOfChannels<1||buffer.numberOfChannels>2||buffer.length<1||
    buffer.duration>AUDITION_LIMITS.sampleSeconds+.01||buffer.length*buffer.numberOfChannels*4>AUDITION_LIMITS.decoded)
    throw Error('Audition supports bounded mono or stereo recordings only.');
 return buffer;
}
export function createAuditionEngine(resource,files,{onStatus=()=>{},makeContext=()=>new (globalThis.AudioContext??globalThis.webkitAudioContext)(),decode=decodeLocal}={}){
 const pick=takePicker(resource.zones), cache=new Map(), inFlight=new Map(), active=new Map(), pending=new Map();
 let context, master, loadedBytes=0, disposed=false, decodeQueue=Promise.resolve(), clock=0;
 const status=text=>{if(!disposed)onStatus(text);};
 function releaseVoice(voice,fade){
  if(voice.released)return;
  voice.released=true;
  const now=context.currentTime, gain=voice.gain.gain;
  try{
   if(gain.cancelAndHoldAtTime)gain.cancelAndHoldAtTime(now);
   else{gain.cancelScheduledValues(now);gain.setValueAtTime(gain.value,now);}
   gain.linearRampToValueAtTime(0,now+fade);voice.source.stop(now+fade+.001);
  }catch{}
 }
 function release(token,cut=null){
  pending.delete(token);
  const voice=active.get(token);if(voice)releaseVoice(voice,cut??(voice.zone.release??240)/48000);
 }
 function stop(){
  pending.clear();
  for(const v of active.values())releaseVoice(v,.003);
 }
 function load(path,ctx){
  const hit=cache.get(path);
  if(hit){hit.used=++clock;return Promise.resolve(hit.buffer);}
  if(inFlight.has(path))return inFlight.get(path);
  const job=decodeQueue.then(async()=>{
   if(disposed||![...pending.values()].some(v=>v.path===path))throw Error('Audition stopped.');
   const file=files.get(path);
   if(!file)throw Error('Add the local recording '+path+' to hear this note.');
   const buffer=await decode(file,ctx), bytes=buffer.length*buffer.numberOfChannels*4;
   if(disposed||bytes>AUDITION_LIMITS.decoded)throw Error('Recording exceeds audition cache limit.');
   while(loadedBytes+bytes>AUDITION_LIMITS.decoded&&cache.size){
    const playing=new Set([...active.values()].map(v=>v.source.buffer));
    const unused=[...cache].filter(([,item])=>!playing.has(item.buffer));
    if(!unused.length)throw Error('Audition cache is full of playing samples. Stop all, then try again.');
    const [key,item]=unused.reduce((a,b)=>a[1].used<b[1].used?a:b);
    cache.delete(key);loadedBytes-=item.bytes;
   }
   cache.set(path,{buffer,bytes,used:++clock});loadedBytes+=bytes;return buffer;
  });
  decodeQueue=job.catch(()=>{});
  inFlight.set(path,job);
  job.then(()=>inFlight.delete(path),()=>inFlight.delete(path));
  return job;
 }
 async function play(key,velocity,token=Symbol()){
  if(disposed)return false;
  if(!Number.isInteger(key)||key<0||key>127||!Number.isInteger(velocity)||velocity<1||velocity>127)return false;
  if(active.size+pending.size>=AUDITION_LIMITS.voices){status('Too many notes playing. Use Stop all to reset.');return false;}
  release(token,.003);
  const zone=pick(key,velocity);
  if(!zone){status('No recording matches this key and velocity.');return false;}
  if(!scoped(zone.path)){status('Unsupported recording name.');return false;}
  const request={path:zone.path};
  pending.set(token,request);
  try{
   if(!context){
    context=makeContext();master=context.createDynamicsCompressor();
    master.threshold.value=-4;master.knee.value=0;master.ratio.value=16;master.attack.value=.002;master.release.value=.09;
    master.connect(context.destination);
   }
   if(context.state==='suspended')await context.resume();
   if(pending.get(token)!==request||disposed)return false;
   const buffer=await load(zone.path,context);
   if(pending.get(token)!==request||disposed)return false;
   const now=context.currentTime, gain=context.createGain(),source=context.createBufferSource();
   if(zone.choke)for(const v of active.values())if(v.zone.choke===zone.choke)releaseVoice(v,.003);
   source.buffer=buffer;
   source.playbackRate.setValueAtTime(pitchRate(key,zone.root),now);
   gain.gain.setValueAtTime(Math.max(0,Math.min(2.2,auditionGain(zone,resource.dynamics,velocity))),now);
   source.connect(gain);gain.connect(master);
   const voice={source,gain,zone,released:false};
   active.set(token,voice);pending.delete(token);
   source.onended=()=>{
    if(active.get(token)===voice)active.delete(token);
    source.disconnect();gain.disconnect();
   };
   source.start(now);status('Playing '+zone.path);return true;
  }catch(e){
   if(pending.get(token)===request){pending.delete(token);status(e?.message||'Recording could not play.');}
   return false;
  }
 }
 function dispose(){
  if(disposed)return;stop();disposed=true;cache.clear();loadedBytes=0;
  if(context){try{context.close().catch(()=>{});}catch{}}
 }
 return {play,release,stop,dispose};
}
const names=['C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B'];
const label=k=>names[k%12]+(Math.floor(k/12)-1);
const keyCodes=['KeyA','KeyW','KeyS','KeyE','KeyD','KeyF','KeyT','KeyG','KeyY','KeyH','KeyU','KeyJ','KeyK','KeyO','KeyL','KeyP'];
export function instrumentAudition(resource,files,{onStatus=()=>{}}={}){
 const el=document.createElement('section');el.className='aud-shell';
 el.setAttribute('aria-label','Local instrument audition');
 function node(tag,cls,value){const n=document.createElement(tag);if(cls)n.className=cls;if(value)n.textContent=value;return n;}
 const line=node('div','aud-top'), legend=node('span','aud-label','BROWSER AUDITION'), stop=node('button','aud-stop','Stop all');stop.type='button';
 const velocityLabel=node('label','aud-velocity','Velocity'), slider=node('input'), out=node('output',null,'100');
 slider.type='range';slider.min='1';slider.max='127';slider.value='100';velocityLabel.append(slider,out);
 line.append(legend,velocityLabel,stop);el.append(line);
 const status=node('div','aud-status');status.setAttribute('role','status');
 function setStatus(s){status.textContent=s;onStatus(s);}
 const eng=createAuditionEngine(resource,files,{onStatus:setStatus});
 const keys=[...new Set(resource.zones.flatMap(z=>Array.from({length:Math.max(0,Math.min(z.hi,127)-Math.max(z.lo,0)+1)},(_,i)=>Math.max(z.lo,0)+i)))].sort((a,b)=>a-b);
 const pad=resource.zones.length>0&&resource.zones.every(z=>z.lo===z.hi);
 const list=node('div',pad?'aud-keys aud-pads':'aud-keys aud-piano'), nav=node('div','aud-nav');
 const prev=node('button','aud-page','◀'), next=node('button','aud-page','▶'), span=node('span','aud-range');
 prev.type=next.type='button';prev.setAttribute('aria-label','Previous keys');next.setAttribute('aria-label','Next keys');nav.append(prev,span,next);
 const note=node('p','aud-help',pad?'Tap a pad or use its displayed shortcut.':'Click and hold a key, or use its displayed shortcut.');
 el.append(nav,list,note,status);
 const state=new Map(), nodes=new Map();let view=[], page=0;const size=pad?16:12;
 const startKey=Math.floor((keys[0]??0)/12)*12;
 const pages=pad?Math.ceil(keys.length/size):Math.ceil(((keys.at(-1)??0)-startKey+1)/size);
 function end(id,cancel=false){
  const entry=state.get(id);if(!entry)return;
  state.delete(id);entry.button.classList.remove('aud-pressed');
  if(cancel)eng.release(entry.token,.003);
  else if(!pad){
   if(entry.ready)eng.release(entry.token);
   // A quick tap on a cold sample still plays a short attack after decode.
   // A panic/close invalidates the pending engine token before it can start.
   else entry.play.then(played=>{if(played)setTimeout(()=>eng.release(entry.token),85);});
  }
 }
 function all(){eng.stop();state.forEach(entry=>entry.button.classList.remove('aud-pressed'));state.clear();}
 function down(id,k,b){
  if(state.has(id)||b.disabled)return;
  const entry={button:b,token:Symbol(),ready:false};
  state.set(id,entry);b.classList.add('aud-pressed');
  entry.play=eng.play(k,Number(slider.value),entry.token).then(played=>{entry.ready=played;return played;});
 }
 function updateAvailability(){
  const vel=Number(slider.value);out.value=slider.value;
  for(const [m,b] of nodes){const banks=resource.zones.filter(z=>m>=z.lo&&m<=z.hi&&vel>=z.vlo&&vel<=z.vhi);
    b.disabled=!banks.some(z=>files.has(z.path));b.title=b.disabled?(banks.length?'Add the linked local recording to play.':'No sample at this velocity.'):'MIDI '+m;}
 }
 function draw(){
  all();nodes.clear();list.replaceChildren();
  view=pad?keys.slice(page*size,(page+1)*size):Array.from({length:Math.min(size,128-startKey-page*size)},(_,i)=>startKey+page*size+i);
  span.textContent=view.length?label(view[0])+' – '+label(view.at(-1)):'No playable keys';
  prev.disabled=page===0;next.disabled=page>=pages-1;
  view.forEach((k,i)=>{
   const b=node('button','aud-key'+(!pad&&names[k%12].includes('♯')?' aud-black':''));b.type='button';
   b.setAttribute('aria-label',label(k)+' MIDI '+k);b.append(node('span',null,label(k)),node('kbd',null,keyCodes[i].slice(3)));
   b.addEventListener('pointerdown',e=>{if(e.button!==0)return;e.preventDefault();b.focus();b.setPointerCapture?.(e.pointerId);down('p'+e.pointerId,k,b);});
   for(const ev of ['pointerup','pointercancel','lostpointercapture'])b.addEventListener(ev,e=>end('p'+e.pointerId,ev!=='pointerup'));
   b.addEventListener('click',e=>{if(e.detail===0&&!b.disabled)eng.play(k,Number(slider.value));});
   list.append(b);nodes.set(k,b);
  });
  updateAvailability();
 }
 draw();setStatus('Local samples only. This is not a native render.');
 prev.addEventListener('click',()=>{if(page>0){page--;draw();}});
 next.addEventListener('click',()=>{if(page<pages-1){page++;draw();}});
 slider.addEventListener('input',updateAvailability);
 stop.addEventListener('click',()=>{all();setStatus('Stopped.');});
 // Bind to this section only. Closing the host dialog must call dispose().
 el.addEventListener('keydown',e=>{
  if(e.altKey||e.ctrlKey||e.metaKey||e.repeat||e.target===slider)return;
  const i=keyCodes.indexOf(e.code),m=view[i],b=nodes.get(m);
  if(i<0||!b||b.disabled)return;
  e.preventDefault();down('k'+e.code,m,b);
 });
 el.addEventListener('keyup',e=>end('k'+e.code));
 el.addEventListener('focusout',e=>{if(!el.contains(e.relatedTarget))all();});
 return {element:el,dispose(){all();eng.dispose();}};
}
