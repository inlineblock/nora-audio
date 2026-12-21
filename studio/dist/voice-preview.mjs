// Browser listening model using the authored Nora parameters and additive voice envelope.
// Not a bit-exact native render. No network access or sample files.
export function voicePreview(voice,key,velocity,ordinal,rate=48000){
 if(key<voice.low||key>voice.high||velocity<1||velocity>127)throw Error('Note outside voice range.');
 const attack=Math.max(1,Math.round(rate*voice.attack_ms/1000)), decay=Math.round(rate*voice.decay_ms/1000),frames=attack+decay;
 const pcm=new Float32Array(frames), f=440*2**((key-69)/12), steps=[],amps=[],phases=[],ends=[];
 const count=Math.min(voice.kind==='pluck'?8:2,Math.floor((rate/2-1)/f));
 const touch=Math.round(velocity*1000/127),bright=Math.floor(voice.brightness*(500+Math.floor(touch/2))/1000);
 let entropy=(voice.seed^Math.imul(key,747796405)^Math.imul(ordinal,2891336453))>>>0;
 for(let k=0;k<count;k++){
  const h=k+1;entropy=(Math.imul(entropy,1664525)+1013904223)>>>0;
  const jitter=(entropy>>>24)-128,level=k===0?6300:voice.kind==='sub'?bright:bright*4/(h*h);
  steps[k]=2*Math.PI*f*h/rate;phases[k]=jitter*voice.variation*8192/4294967296*Math.PI*2;
  amps[k]=(level+level*jitter*voice.variation/1280000)/32768;ends[k]=attack+Math.floor(decay*1000/(1000+k*(1700-bright)));
 }
 for(let i=0;i<frames;i++){let sum=0;for(let k=0;k<count;k++){if(i>=ends[k])continue;const env=(ends[k]-Math.max(i,attack))/(ends[k]-attack);sum+=Math.sin(phases[k]+i*steps[k])*amps[k]*env*env;}
 pcm[i]=sum*Math.min(i/attack,1)*velocity/127;}
 return pcm;
}
export function proceduralAudition(voice,{onStatus=()=>{}}={}){
 const root=document.createElement('section');root.className='aud-shell';
 const label=document.createElement('p');label.className='aud-help';label.textContent='Generated voice preview · browser synthesis, not a native render';
 const head=document.createElement('div');head.className='aud-top';
 const vel=document.createElement('input');vel.type='range';vel.min='1';vel.max='127';vel.value='96';vel.setAttribute('aria-label','Velocity');
 const display=document.createElement('span');display.textContent='Velocity 96';vel.oninput=()=>display.textContent='Velocity '+vel.value;
 const stop=document.createElement('button');stop.className='aud-stop';stop.textContent='Stop all';
 const keys=document.createElement('div');keys.className='aud-keys';
 head.append(display,vel,stop);root.append(label,head,keys);
 let ctx,ordinal=0,dead=false;const sources=new Set();
 const panic=()=>{for(const s of sources){try{s.stop();}catch{}}sources.clear();};
 stop.onclick=panic;
 async function play(key){if(dead||sources.size>=12)return;try{ctx??=new (globalThis.AudioContext??globalThis.webkitAudioContext)();await ctx.resume();if(dead)return;const samples=voicePreview(voice,key,+vel.value,ordinal++,ctx.sampleRate),buffer=ctx.createBuffer(1,samples.length,ctx.sampleRate);buffer.copyToChannel(samples,0);const source=ctx.createBufferSource();source.buffer=buffer;source.connect(ctx.destination);sources.add(source);source.onended=()=>{sources.delete(source);source.disconnect()};source.start();onStatus('Generated '+voice.kind+' · MIDI '+key);}catch(e){onStatus(e.message);}}
 const nav=document.createElement('div');nav.className='aud-nav';const previous=document.createElement('button'),next=document.createElement('button'),range=document.createElement('span');
 previous.className=next.className='aud-page';previous.textContent='◀';next.textContent='▶';range.className='aud-range';nav.append(previous,range,next);root.insertBefore(nav,keys);
 const name=k=>['C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B'][k%12]+(Math.floor(k/12)-1);
 const shortcuts=['KeyA','KeyW','KeyS','KeyE','KeyD','KeyF','KeyT','KeyG','KeyY','KeyH','KeyU','KeyJ'];
 let base=Math.floor(voice.low/12)*12,view=[];
 function draw(){keys.replaceChildren();view=[];range.textContent=name(Math.max(base,voice.low))+' – '+name(Math.min(voice.high,base+11));previous.disabled=base<=voice.low;next.disabled=base+11>=voice.high;
 for(let n=base;n<=base+11;n++){const b=document.createElement('button');b.type='button';b.className='aud-key'+(name(n).includes('♯')?' aud-black':'');b.disabled=n<voice.low||n>voice.high;b.textContent=name(n);const k=document.createElement('kbd');k.textContent=shortcuts[n-base].slice(3);b.append(k);b.onclick=()=>play(n);keys.append(b);view.push(b);}}
 previous.onclick=()=>{base-=12;draw()};next.onclick=()=>{base+=12;draw()};draw();
 root.onkeydown=e=>{const i=shortcuts.indexOf(e.code);if(i>=0&&!e.repeat&&!view[i].disabled&&!e.ctrlKey&&!e.altKey&&!e.metaKey){e.preventDefault();view[i].click();}};
 return {element:root,dispose(){dead=true;panic();ctx?.close().catch(()=>{});}};
}
