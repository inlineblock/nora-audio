import {parse,plan,clock,basename,ruler} from './recipe.mjs';
import {header,linkFiles,readPeaks} from './audio.mjs';
import {icon} from './icon.js';
import {musicalTracks,effectRack} from './music.mjs';
import {noteName,parseResource,resourceName} from './resources.mjs';
import {openIndexedArchive} from './indexed-archive.mjs';
import {createNotesPanel,demoNoteMetadata} from './project-notes.mjs';
import {createLibrary} from './library-ui.mjs';
import {openIndexedSession} from './indexed-session.mjs';
import {makeNoteIndex,firstStartingAt,noteWindow,noteY,hitNote,endOf} from './note-view.mjs';
import {MIN_ZOOM,MAX_ZOOM,timelineZoom,wheelIntent,zoomedScroll} from './timeline-zoom.mjs';

const $=id=>document.getElementById(id);
const box=$('timeline'), inspector=$('inspector'), session=$('session'), overview=$('overview');
const compact=matchMedia('(max-width:940px)');
const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
const px=n=>n+'px';
const pretty=path=>basename(path).replace(/\.[^.]+$/,'').replace(/[_-]/g,' ');
const gainText=n=>n===0?'−∞ dB':(n<0?'Ø ':'')+(20*Math.log10(Math.abs(n)/1000)).toFixed(2)+' dB';
const panText=n=>n===0?'Center':Math.abs(n)/10+'% '+(n<0?'L':'R');
const kHz=n=>Number((n/1000).toFixed(3))+' kHz';
const lanes=[
  ['kick','#ffb275',/kick|kit|drum|body/i], ['snare','#ff8eac',/snare|rim|clap/i],
  ['hat','#f9d16d',/hat|bronze|cymbal|perc/i], ['bass','#b7a1ff',/bass|sub|808/i],
  ['keys','#67dacc',/key|motif|tine|piano/i], ['lead','#76baff',/lead|hook|vocal/i],
  ['wave','#e6a3fa',/air|tail|fx|texture/i], ['track','#9ed4bc',/ambient/i]
];
const lime='#d1fb73';
let mix,tracks,selection,zoom=1,position=0,looping=false,loading=0,allDemos=[],audio,raf,toastTimer;
let pendingArchive=null,pendingDemo=null;
let musicalLanes=[],noteFrame=0;
let labelWidth=0,width=0,follow=true,cursor,tab,issues=[],objectURL,racks=new Map();
const notesPanel=createNotesPanel();
const openProjectNotes=()=>{if(mix&&(mix.archive||mix.noteMetadata))return notesPanel.open({title:mix.title,archive:mix.archive,metadata:mix.noteMetadata});};
$('project-notes').onclick=openProjectNotes;
let autoNotes=new URLSearchParams(window.location.search).get('panel')==='notes';
const library=createLibrary({onNotes:archive=>notesPanel.open({title:archive.name,archive}),onRecipe:(file,files)=>openFiles([file,...files.filter(f=>f.name!==file.name&&!f.name.endsWith('.nora'))],'arrangement'),onArchiveRecipe:openArchiveArrangement,onChanged:()=>{if(mix){lastKey='';layout();}},onOpen:()=>audio?.pause(),onStatus:toast});
function el(tag,cls,text) {
  const node=document.createElement(tag);
  if(cls) node.className=cls;
  if(text!==undefined) node.textContent=text;
  return node;
}
function glyph(id) { const item=el('span','glyph');item.innerHTML=icon(id);return item; }
function btn(cls,title,fn) {
  const b=el('button',cls); b.title=title;b.setAttribute('aria-label',title);b.onclick=fn;return b;
}
function toast(text) {
  clearTimeout(toastTimer);$('toast').hidden=false;$('toast').textContent=text;
  toastTimer=setTimeout(()=>$('toast').hidden=true,7200);
}
function info(on) {
  inspector.hidden=!on;
  $('info').setAttribute('aria-pressed',String(on));
}
info(!compact.matches);
compact.addEventListener('change',()=>info(!compact.matches));
$('info').onclick=()=>info(inspector.hidden);
$('closeInfo').onclick=()=>{info(false);$('info').focus()};
if(!document.fullscreenEnabled) $('full').hidden=true;
$('full').onclick=async()=>{try{if(document.fullscreenElement) await document.exitFullscreen();else await document.documentElement.requestFullscreen()}catch{toast('This browser does not allow full screen.')}};
document.addEventListener('fullscreenchange',()=>{
  const active=!!document.fullscreenElement;
  $('full-glyph').innerHTML=icon(active?'exitFull':'full');
  const label=active?'Exit full screen':'Full screen';
  $('full-label').textContent=label;
  $('full').setAttribute('aria-label',$('full').title=label);
});

const arrangementResources=()=>mix?.archiveResources??library.resources;
const demoPath=name=>'./examples/'+name;
function demoLink(id,name){
  const a=$(id);
  a.hidden=!name;
  if(name)a.href=demoPath(name);else a.removeAttribute('href');
}
async function openInstrument(current,path){
  try{
    if(!current.archive&&current.project){
      const pending=current.projectLoad??=fetch(demoPath(current.project)).then(async response=>{
        if(!response.ok)throw Error('Could not open the demo’s sources.');
        const file=new File([await response.blob()],current.project);
        return {...await openIndexedArchive(file),file};
      });
      try{current.archive=await pending;}
      finally{if(current.projectLoad===pending)current.projectLoad=null;}
    }
    if(current!==mix)return;
    if(current.archive)library.openArchive(current.archive,path);else library.open(path);
  }catch(e){if(current===mix)toast(e.message);}
}
function layout() {
  const map=new Map(), missing=new Set();
  issues=[];
  for(const l of mix.layers){
    l.asset=mix.assets.get(l.path);
    l.plan=plan(mix,l,l.asset);
    if (!l.asset) missing.add(l.path);
    if (l.plan.error) issues.push('Line '+l.line+': '+l.plan.error);
    const alias=mix.groups.get(l.path);
    const key=JSON.stringify([l.bus,alias||l.path]);
    if(!map.has(key)) {
      const title=alias||pretty(l.path);
      const [shape,color]=lanes.find(row=>row[2].test(title))||['track',lanes[map.size%lanes.length][1]];
      map.set(key,{title,shape,color,bus:l.bus,layers:[]});
    }
    const track=map.get(key);
    track.layers.push(l);l.track=track;
  }
  tracks=[...map.values()];
  try {
    for (const t of musicalTracks(mix,arrangementResources())) {
      const path=mix.instruments.get(t.alias)?.path;
      const title=(path?pretty(path):t.title)+' · '+t.alias;
      const [shape,color]=lanes.find(row=>row[2].test(title+' '+t.bus))||['keys',lanes[tracks.length%lanes.length][1]];
      const track={...t,title,path,bus:t.bus,shape,color,layers:[],musical:true,bands:1,noteIndex:makeNoteIndex(t.notes)};
      if(path&&!arrangementResources().has(path))missing.add(path);
      for(const item of t.missingPatterns)missing.add(item.path);
      tracks.push(track);
    }
  }catch(e){issues.push(e.message);}
  try{racks=effectRack(mix,arrangementResources());for(const effects of racks.values())for(const fx of effects)if(fx.missing)missing.add(fx.path);}
  catch(e){issues.push(e.message);racks=new Map([...mix.buses].map(([id,b])=>[id,b.effects]));}
  if(mix.groups.size>0) tracks.sort((a,b)=>lanes.findIndex(l=>l[0]===a.shape)-lanes.findIndex(l=>l[0]===b.shape));
  for(const t of tracks){
    if(t.musical)continue;
    // Preserve overlaps instead of clipping tails to the next block boundary.
    const ends=[];
    for(const l of t.layers.slice().sort((p,q)=>p.start-q.start)){
      let band=ends.findIndex(end=>end<=l.start);
      if(band<0) band=ends.length;
      ends[band]=l.plan.end??l.start+1;
      l.band=band;
    }
    t.bands=ends.length;
  }
  mix.missing=missing;
  $('tracks').textContent=tracks.length+' track'+(tracks.length===1?'':'s');
  $('rate').textContent=kHz(mix.rate);
  $('bpm').textContent=$('narrow-bpm').textContent=mix.bpm?mix.bpm+' BPM':'';
  $('duration').textContent=clock(mix.duration);
  $('recipe').disabled=false;
  $('source').disabled=false;
  $('audio').disabled=false;
  $('status').textContent=issues.length?issues.length+' timing issues':missing.size?missing.size+' missing':mix.preparingMix?'Loading mix…':mix.audio?(mix.id==='local'?'Read-only':compact.matches?'Demo':'Demo session'):'No mix';
  $('status').title=issues.join('\n')||[...missing].join('\n')||'Read-only. Files stay in this browser.';
  draw();inspect();
}

function lineCanvas(canvas,bins,color,begin=0,end=1,height=55,cap=1800,steps=2) {
  if(!bins?.length) return;
  const w=clamp(Math.ceil(canvas.offsetWidth||200),1,cap);
  canvas.width=w*2;canvas.height=height*2;
  const c=canvas.getContext('2d');
  c.scale(2,2);c.fillStyle=color;
  const base=begin*bins.length,factor=(end-begin)*bins.length/w;
  for(let x=0;x<w;x+=steps){
    let value=0;
    for(let k=Math.floor(base+x*factor),limit=Math.min(bins.length,Math.ceil(base+(x+steps)*factor));k<limit;k++) value=Math.max(value,bins[k]);
    const length=Math.max(.8,height*.96*Math.sqrt(value/255));
    c.fillRect(x,(height-length)/2,steps===1?1:1.42,length);
  }
}
function makeLabel(track,id,tip,fn,number) {
  const b=btn('lane-label',tip,fn);
  b.style.setProperty('--hue',track.color);
  if(number) b.append(el('span','lane-number',String(number).padStart(2,'0')));
  b.append(glyph(track.shape));
  const names=el('span','label-text');
  names.append(el('strong','',track.title),el('small','',track.bus));
  b.append(names);
  return b;
}
function timeAt(clientX,target) {
  const r=target.getBoundingClientRect();
  return r.width>0?clamp((clientX-r.left)/r.width,0,1)*mix.duration:position;
}
function seekAt(evt,target) { if(target&&mix) seek(timeAt(evt.clientX,target)); }
function scrubSurface(target) {
  let id=null,next=0,frame=0;
  // This surface handles pointing directly; leave nested cue/action buttons alone.
  target.onclick=null;
  target.addEventListener('pointerdown',e=>{
    if(!mix||id!==null||!e.isPrimary||e.button!==0||e.target.closest('button'))return;
    id=e.pointerId;target.setPointerCapture(id);
    if(e.pointerType==='mouse')e.preventDefault();
    seekAt(e,target);
  });
  target.addEventListener('pointermove',e=>{
    if(e.pointerId!==id)return;
    next=e.clientX;
    if(!frame)frame=requestAnimationFrame(()=>{frame=0;if(id!==null&&mix)seek(timeAt(next,target));});
  });
  function end(e,commit){
    if(e.pointerId!==id)return;
    id=null;
    if(frame){cancelAnimationFrame(frame);frame=0;}
    if(commit)seekAt(e,target);
  }
  target.addEventListener('pointerup',e=>end(e,true));
  target.addEventListener('pointercancel',e=>end(e,false));
  target.addEventListener('lostpointercapture',e=>end(e,false));
}
function pad(role,label) {
  const r=el('div','pad '+role);
  r.title=label||'Click to seek';
  r.onclick=e=>seekAt(e,r);
  return r;
}
function barRow(type,label,lane,height) {
  const row=el('div','row '+type);row.style.height=px(height);
  row.append(label,lane);
  return row;
}
function select(l,reveal=false){
  selection=l;
  document.querySelectorAll('.chosen').forEach(e=>e.classList.remove('chosen'));
  document.querySelectorAll('[data-line="'+(l?.line||0)+'"]').forEach(e=>e.classList.add('chosen'));
  if(reveal) info(true);
  paintMusicalSoon();inspect();
}
function draw(){
  if(!mix||!box.clientWidth) return;
  const oldX=box.scrollLeft,oldY=box.scrollTop;
  const probe=el('span');probe.style.cssText='width:var(--labelwidth);position:absolute;height:0';
  box.append(probe);labelWidth=probe.offsetWidth;probe.remove();
  width=Math.max(10,Math.floor((box.clientWidth-labelWidth)*zoom));
  const group=el('div','arrange');group.style.width=px(width+labelWidth);
  const rulerData=ruler(mix.duration,width,mix.bpm);
  group.style.setProperty('--step',px(rulerData.delta/mix.duration*width));
  const linear=f=>f*width/mix.frames;
  const label=el('div','lane-label top-label');
  label.append(el('strong','','Arrangement'),el('span','',mix.bpm?'Bars · 4/4':'Time · min:sec'));
  const top=pad('ruler');scrubSurface(top);
  for(let i=0;i<rulerData.count;i++){
    const x=i*rulerData.delta*width/mix.duration;
    if (width-x<(mix.bpm?15:47) && i) continue;
    const tick=el('span','tick',mix.bpm?String(1+i*rulerData.unit):clock(i*rulerData.delta,Math.max(0,-Math.floor(Math.log10(rulerData.delta)))));
    tick.style.left=px(x);top.append(tick);
  }
  const cues=[...mix.cues.entries()].sort((a,b)=>a[1]-b[1]);
  for(let i=0;i<cues.length;i++){
    const [name,frame]=cues[i];
    const flag=btn('cue',name+' · '+clock(frame/mix.rate),ev=>{ev.stopPropagation();seek(frame/mix.rate)});
    const cueSpan=Math.max(1,linear((cues[i+1]?.[1]??mix.frames)-frame));
    const caption=cueSpan<52 ? name.replace(/^bar(?=\d+$)/i,'') : name;
    flag.append(el('span','',caption));flag.style.left=px(linear(frame));
    flag.style.width=px(cueSpan);
    top.append(flag);
  }
  const headerHeight=cues.length?61:47;
  tab=el('div','pointer');top.append(tab);group.append(barRow('ticks',label,top,headerHeight));
  const paint=[];musicalLanes=[];
  const fxLines=Array.from(mix.buses.values()).flatMap(bus=>bus.effects.filter(f=>f.points).map(f=>[bus,f]));
  const units=tracks.reduce((n,t)=>n+(t.bands===1?1:1.48+Math.max(0,t.bands-2)*.58),0);
  const rowHeight=clamp(Math.floor((box.clientHeight-headerHeight-72-52*fxLines.length)/Math.max(1,units)),70,128);
  tracks.forEach((track,index)=>{
    const height=track.bands===1?rowHeight:Math.floor(rowHeight*1.48)+Math.max(0,track.bands-2)*Math.floor(.58*rowHeight);
    const lane=pad('clips');
    const b=makeLabel(track,index,track.title+' · Inspect track',()=>select(track.musical?{musical:true,track,bus:track.bus}:track.layers[0],true),index+1);
    const row=barRow('track',b,lane,height);
    row.style.setProperty('--hue',track.color);
    if(track.musical){
      setupMusicalLane(track,lane,row,height);
      group.append(row);return;
    }
    const bandHeight=(height-6)/track.bands;
    for(const l of track.layers) {
      const ok=l.plan.known, name=pretty(l.path);
      const region=btn('region'+(!ok?' unresolved':'')+(selection===l?' chosen':''),l.path+' · '+clock(l.start/mix.rate)+' · '+(ok?clock(l.plan.end/mix.rate):l.plan.error||'Add source audio for duration'),ev=>{
        ev.stopPropagation(); select(l,ev.detail===0||ev.detail===2||compact.matches);
        if (ev.detail>0) seekAt(ev,lane);
      });
      region.dataset.line=String(l.line);region.style.left=px(linear(l.start));region.style.top=px(l.band*bandHeight+3);
      const regionWidth=ok?Math.max(3,linear(l.plan.end-l.start)-1):Math.min(97,width-linear(l.start));
      region.style.width=px(Math.max(3,regionWidth));region.style.height=px(bandHeight-2);
      const caption=regionWidth<52 && name.length>6 && /\d+$/.test(name) ? '#'+name.match(/\d+$/)[0] : name;
      const title=el('span','clip-text',caption+(l.plays>1?' ×'+l.plays:''));
      if(regionWidth>33 && bandHeight>38) region.append(title);
      const wave=el('span','clip-area');
      region.append(wave);
      if(ok && l.asset?.peaks) {
        for(let j=0;j<l.plays;j++) {
          const c=el('canvas','ink');
          c.style.left=(100*j*l.plan.stride/(l.plan.end-l.start))+'%';
          c.style.width=(100*l.plan.length/(l.plan.end-l.start))+'%';
          if(j) c.style.borderLeft='1px solid #ffffff77';
          wave.append(c);
          paint.push(()=>lineCanvas(c,l.asset.peaks,track.color,l.in/l.asset.frames,l.plan.out/l.asset.frames));
        }
      } else {
        wave.classList.add('unknown');
        if (regionWidth>66) wave.textContent=ok?'No peaks':l.plan.error?'Check timing':'Start only';
      }
      if(ok){
        for (const [side,value] of [['in',l.fadeIn],['out',l.fadeOut]]) {
          const span=linear(value);if(span<2) continue;
          const overlay=el('span','fade fade-'+side);overlay.style.width=px(span);wave.append(overlay);
        }
      }
      lane.append(region);
    }
    group.append(row);
  });
  for(const [bus,fx] of fxLines) {
    const desc={shape:'tune',title:'Gain',bus:bus.name,color:lime};
    const b=makeLabel(desc,0,'Inspect '+bus.name+' automation',()=>select({...fx,bus:bus.name,automation:true},true));
    const lane=pad('automation');
    const points=fx.points,maxGain=Math.max(1000,...points.map(p=>p[1]))*1.1;
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 '+width+' 50');svg.setAttribute('preserveAspectRatio','none');
    const pos=([f,g])=>linear(f)+','+(46-42*g/maxGain);
    // Only numbers enter SVG, never strings from a recipe.
    const coords=[[0,points[0][1]],...points,[mix.frames,points.at(-1)[1]]].map(pos).join(' ');
    svg.innerHTML='<polygon points="0,50 '+coords+' '+width+',50" fill="#d1fb730a"/><polyline stroke="'+lime+'" fill="none" stroke-width="1.4" points="'+coords+'"/>'+
      (points.length<180?points.map(([f,g])=>'<circle cx="'+linear(f)+'" cy="'+(46-42*g/maxGain)+'" r="2.5" fill="'+lime+'"/>').join(''):'');
    lane.append(svg);lane.onclick=e=>{seekAt(e,lane);select({...fx,bus:bus.name,automation:true})};
    group.append(barRow('gain-lane',b,lane,52));
  }
  const master=pad('master');scrubSurface(master);
  const mb=makeLabel({title:'Master',bus:mix.audio?(compact.matches?'Mix':'Rendered mix'):'Attach audio',color:'#dbe0e9',shape:'wave'},0,'Inspect master mix',()=>select(null,true));
  if(mix.master?.peaks) {
    const c=el('canvas','mix-ink');master.append(c);paint.push(()=>lineCanvas(c,mix.master.peaks,'#b9c1ce',0,1,64,3500,1));
  } else {
    const note=mix.audio?'Rendered audio attached':'Attach a rendered mix to listen';
    const attach=btn('attach',note,ev=>{ev.stopPropagation();$('mixFile').click()});attach.textContent=note;master.append(attach);
  }
  group.append(barRow('master-row',mb,master,72));
  const rail=el('div','cursor-rail');cursor=el('div','cursor');rail.append(cursor);group.append(rail);
  box.replaceChildren(group);
  box.scrollLeft=oldX;box.scrollTop=oldY;
  for(const paintNow of paint) paintNow();
  paintMusicalLanes();
  $('zoom').textContent=Math.round(zoom*100)+'%';
  $('zoomIn').disabled=zoom>=MAX_ZOOM;$('zoomOut').disabled=zoom<=MIN_ZOOM;
  refresh();
}

function setupMusicalLane(track,lane,row,height){
  lane.classList.add('lib-musical');
  lane.tabIndex=0;
  lane.setAttribute('role','group');
  const instructions=track.title+' notes. Left and right select notes. Enter inspects a note.';
  lane.setAttribute('aria-label',track.title+', '+track.notes.length+' notes'+(track.missingPatterns.length?', '+track.missingPatterns.length+' missing patterns':'')+'. '+instructions);
  const canvas=el('canvas','note-canvas');
  canvas.width=1;canvas.height=1;canvas.hidden=true;
  canvas.setAttribute('aria-hidden','true');lane.append(canvas);
  const view={track,canvas,row,height,last:''};musicalLanes.push(view);
  function take(index,reveal,snap=true){
    const n=track.notes[index];if(!n)return;
    select({...n,viewIndex:index,musical:true,track,bus:track.bus},reveal);
    if(snap)seek(n.start/mix.rate);
  }
  lane.onclick=e=>{
    const r=lane.getBoundingClientRect(),frame=timeAt(e.clientX,lane)*mix.rate;
    const close=10*mix.frames/Math.max(1,r.width);
    const hit=hitNote(track.noteIndex,frame,e.clientY-r.top,height,close);
    if(hit>=0){seekAt(e,lane);take(hit,true,false);return;}
    const i=firstStartingAt(track.missingPatterns,frame-close);
    const p=track.missingPatterns[i];
    if(p&&p.start<=frame+close){select({...p,musical:true,track,bus:track.bus},true);return;}
    seekAt(e,lane);
  };
  lane.onkeydown=e=>{
    if(!['ArrowLeft','ArrowRight','Enter'].includes(e.key)||!track.notes.length)return;
    e.preventDefault();e.stopPropagation();
    const same=selection?.track===track&&Number.isInteger(selection.viewIndex);
    const from=same?selection.viewIndex:firstStartingAt(track.notes,position*mix.rate);
    const next=same?(e.key==='ArrowLeft'?from-1:e.key==='ArrowRight'?from+1:from)
      :e.key==='ArrowLeft'?from-1:from;
    take(clamp(next,0,track.notes.length-1),true);
  };
}
function paintMusicalSoon(){
  if(!musicalLanes.length||noteFrame)return;
  noteFrame=requestAnimationFrame(()=>{noteFrame=0;paintMusicalLanes()});
}
function paintMusicalLanes(){
  if(!mix||!musicalLanes.length||!width)return;
  const visible=Math.max(1,box.clientWidth-labelWidth), x=box.scrollLeft, y=box.scrollTop;
  // Horizontal and vertical overscan keep interaction fluid without allocating
  // canvases proportional to either the full score or zoomed arrangement.
  const left=Math.max(0,Math.floor((x-32)/32)*32);
  const right=Math.min(width,Math.ceil((x+visible+32)/32)*32);
  const wide=Math.max(1,right-left), unit=width/mix.frames;
  const start=Math.floor(left/unit),end=Math.ceil(right/unit);
  const scale=Math.min(2,window.devicePixelRatio||1,4096/wide);
  for(const v of musicalLanes){
    const {track,canvas,row,height}=v;
    if(row.offsetTop+height<y-128||row.offsetTop>y+box.clientHeight+128){
      if(v.last){v.last='';canvas.width=1;canvas.height=1;canvas.hidden=true;}
      continue;
    }
    const chosen=selection?.track===track?selection.viewIndex:undefined;
    const key=[left,right,height,scale,chosen].join(':');
    if(v.last===key)continue;
    v.last=key;canvas.hidden=false;
    canvas.style.left=px(left);canvas.style.width=px(wide);canvas.style.height=px(height);
    canvas.width=Math.ceil(wide*scale);canvas.height=Math.ceil(height*scale);
    const c=canvas.getContext('2d');c.setTransform(scale,0,0,scale,0,0);
    const idx=track.noteIndex;
    const [lo,hi]=noteWindow(idx,start,end+1);
    c.fillStyle=track.color;
    for(let i=lo;i<hi;i++){
      const n=idx.notes[i];
      if(endOf(n)<=start)continue;
      const w=Math.max(3,(n.duration||1)*unit);
      const xpos=n.start*unit-left,ypos=noteY(n,idx,height);
      c.globalAlpha=.25+.75*n.velocity/127;
      c.fillRect(xpos,ypos,w,6);
      if(i===chosen){
        c.globalAlpha=1;c.strokeStyle='#f5f6fb';
        c.strokeRect(xpos-.5,ypos-.5,w+1,7);
      }
    }
    c.globalAlpha=.75;c.strokeStyle=track.color;c.setLineDash([3,3]);
    for(let i=firstStartingAt(track.missingPatterns,start);i<track.missingPatterns.length;i++){
      const p=track.missingPatterns[i];if(p.start>end)break;
      c.strokeRect(p.start*unit-left+.5,14.5,12,20);
    }
  }
}

function inspect() {
  const l=selection;
  inspector.replaceChildren();
  const add=(tag,cls,text)=>{const n=el(tag,cls,text);inspector.append(n);return n};
  function values(pairs) {
    const dl=add('dl','pairs');
    for(const [k,v] of pairs) dl.append(el('dt','',k),el('dd','',v));
  }
  const cover=add('div','object');
  cover.style.setProperty('--hue',l?.track?.color||lime);
  const names=el('div');
  names.append(el('strong','',l?.musical?l.track.title:l?.automation?'Gain automation':l?pretty(l.path):'Master'),el('small','',l?.musical?'Instrument · '+l.track.alias:l?'Line '+l.line+' · '+(l.automation?'Effect':'Layer'):mix.title));
  cover.append(glyph(l?.track?.shape||'tune'),names);
  if(l?.musical){
    values([['Instrument',l.track.alias],['Notes',l.track.notes.length],['Missing patterns',l.track.missingPatterns.length]]);
    if(l.key!==undefined)values([['Pitch',noteName(l.key)],['Velocity',l.velocity],['Start',clock(l.start/mix.rate,3)],['Gate',l.duration===undefined?'Sample duration':clock(l.duration/mix.rate,3)]]);
    if(l.path)add('p','warning','Pattern not loaded: '+l.path);
    if(l.track.path){add('p','path',l.track.path);const b=btn('local','Open instrument',()=>openInstrument(mix,l.track.path));b.textContent='Open instrument';inspector.append(b);}
  }else if (l && !l.automation){
    if(l.plan.error) add('p','warning',l.plan.error);
    else if(!l.asset) add('p','warning',l.plan.known?'Source not loaded. Timing uses the recipe.':'Add the source to see duration and waveform.');
    else if(!l.asset.peaks) add('p','warning','Timing loaded. No waveform available.');
    const pairs=[['Start',clock(l.start/mix.rate,3)],['End',l.plan.known?clock(l.plan.end/mix.rate,3):'Unknown'],['Gain',gainText(l.gain)],['Pan',panText(l.pan)]];
    if(l.position[0]==='@') pairs.push(['Cue',l.position.slice(1)]);
    if(l.plays>1) pairs.push(['Plays',l.plays],['Seam',l.seam+' fr']);
    if(l.xfade) pairs.push(['Crossfade',l.xfade+' fr']);
    values(pairs);
    add('h3','','Source');
    add('p','path',l.path);
    values([['In / out',l.in+' / '+(l.plan.out??l.out??'EOF')],['Fade in / out',l.fadeIn+' / '+l.fadeOut+' fr'],['Rate',l.asset?kHz(l.asset.rate):l.resample?'Resampled':'As mix']]);
  } else if(l?.automation) {
    const dl=add('dl','pairs automation-points');
    for(const [frame,gain] of l.points) dl.append(el('dt','',clock(frame/mix.rate,3)),el('dd','',gainText(gain)));
  } else {
    const notes=tracks.reduce((n,t)=>n+(t.musical?t.notes.length:0),0);
    values([['Layers',mix.layers.length],...(notes?[['Notes',notes]]:[]),['Buses',mix.buses.size],['Cues',mix.cues.size],['Frames',mix.frames]]);
    add('p','path',mix.audioName||'No rendered mix attached.');
    if(mix.archive||mix.noteMetadata){const b=btn('notes-button','Notes and credits',openProjectNotes);b.textContent='Notes & credits';b.setAttribute('aria-haspopup','dialog');inspector.append(b);}
    if(mix.missing.size) add('p','warning','Missing sources: '+[...mix.missing].join(', '));
    if(issues.length) add('p','warning',issues.join(' '));
  }
  add('h3','','Signal path');
  for(let b=mix.buses.get(l?.bus||'master');b;b=mix.buses.get(b.output)) {
    const path=add('section','chain');
    const h=el('strong','');h.append(glyph('bus'),document.createTextNode(b.name));path.append(h);
    for(const effect of racks.get(b.name)||b.effects) {
      const entry=el('div','effect');
      const title=({lowpass:'Low-pass',highpass:'High-pass',eq:'EQ',gain_curve:'Gain curve'})[effect.kind]||effect.kind[0].toUpperCase()+effect.kind.slice(1);
      entry.append(el('span','',title),el('small','',effect.missing?'Missing '+effect.path:effect.kind==='gain'&&effect.points?.length>1?effect.points.length+' points':(effect.args||[]).join(' ')));
      path.append(entry);
    }
  }
  if(l?.line){
    add('h3','','Recipe');
    add('pre','code',l.text||mix.source.split('\n')[l.line-1]);
  }
  if((!mix.audio&&!mix.preparingMix)||mix.missing.size) {
    const b=btn('local',!mix.audio?'Attach a mix':'Add source audio',()=>$(mix.audio?'sourceFiles':'mixFile').click());
    b.textContent=b.title;inspector.append(b);
  }
  inspector.scrollTop=0;
}
function refresh(){
  if(!mix || !cursor) return;
  const ratio=position/mix.duration,x=ratio*width;
  cursor.style.transform='translateX('+x+'px)';
  tab.style.transform='translateX('+x+'px)';
  $('time').textContent=clock(position);
  overview.setAttribute('aria-valuenow',String(Math.round(ratio*100)));
  overview.setAttribute('aria-valuetext',clock(position));
  if(follow && audio && !audio.paused && zoom>1){
    const visible=box.clientWidth-labelWidth;
    if(x<box.scrollLeft || x>box.scrollLeft+visible-4) box.scrollLeft=Math.max(0,x-visible*.1);
  }
  paintOverview();
}
const overviewImage=document.createElement('canvas');
let lastKey='';
function paintOverview(){
  if(!mix || !overview.offsetWidth) return;
  const w=overview.offsetWidth,h=overview.offsetHeight;
  const key=[w,h,loading,!!mix.master?.peaks,mix.audioName,tracks.length].join(':');
  if(key!==lastKey){
    lastKey=key;
    overviewImage.width=overview.width=w*2; overviewImage.height=overview.height=h*2;
    const ctx=overviewImage.getContext('2d');ctx.scale(2,2);
    const bins=mix.master?.peaks;
    if (bins?.length) {
      ctx.fillStyle='#b1b9c8';
      for(let x=0;x<w;x+=2) {
        let p=0;
        for(let j=Math.floor(x*bins.length/w);j<Math.min(bins.length,Math.ceil((x+2)*bins.length/w));j++) p=Math.max(p,bins[j]);
        const len=Math.max(.7,(h-4)*Math.sqrt(p/255));
        ctx.fillRect(x,(h-len)/2,1.4,len);
      }
    } else {for(const l of mix.layers){
      ctx.fillStyle=l.track.color+'9c';
      ctx.fillRect(l.start*w/mix.frames,tracks.indexOf(l.track)*h/tracks.length,Math.max(1,((l.plan.end??l.start)-l.start)*w/mix.frames),Math.max(1,h/tracks.length-1));
    }
    tracks.forEach((t,i)=>{if(!t.musical)return;ctx.fillStyle=t.color;for(const n of t.notes)ctx.fillRect(n.start*w/mix.frames,i*h/tracks.length,Math.max(1,(n.duration||1)*w/mix.frames),Math.max(1,h/tracks.length-1));});
    }
  }
  const c=overview.getContext('2d'); c.setTransform(2,0,0,2,0,0);
  c.clearRect(0,0,w,h); c.drawImage(overviewImage,0,0,w,h);
  const pos=position/mix.duration*w;
  c.fillStyle='#d1fb732c'; c.fillRect(0,0,pos,h);
  if(zoom>1) {
    c.strokeStyle=lime; c.lineWidth=1;
    const left=box.scrollLeft/width*w, win=w/zoom;
    c.fillStyle='#10121599';c.fillRect(0,0,left,h);c.fillRect(left+win,0,w,h);
    c.strokeRect(left+.5,.5,Math.max(.5,win-1),h-1);
  }
  c.fillStyle=lime;c.fillRect(Math.min(w-2,pos),0,2,h);
}
function seek(value){
  if (!mix) return;
  position=clamp(value,0,mix.duration);
  if(audio && audio.readyState>=1) audio.currentTime=Math.min(position,audio.duration);
  if (position>=mix.duration && audio && !audio.paused) audio.pause();
  const x=width*position/mix.duration,visible=box.clientWidth-labelWidth;
  if(x<box.scrollLeft||x>box.scrollLeft+visible) box.scrollLeft=x-visible/2;
  refresh();
}
function updatePlay(){
  const playing=audio && !audio.paused;
  const preparing=!!mix?.preparingMix,attachNeeded=!!mix&&!audio&&!preparing;
  const label=playing?'Pause':preparing?'Loading rendered mix':attachNeeded?'Attach a rendered mix to listen':'Play';
  $('play').dataset.mode=audio?'transport':attachNeeded||preparing?'attach':'idle';
  $('play-glyph').innerHTML=icon(playing?'pause':attachNeeded||preparing?'wave':'play');
  $('play-label').hidden=!attachNeeded&&!preparing;
  $('play-label').textContent=preparing?'Loading…':attachNeeded?'Attach mix':'';
  $('play').setAttribute('aria-busy',String(preparing));
  $('play').title=label;$('play').setAttribute('aria-label',label);
  for(const id of ['play','loop','restart','end'])$(id).disabled=!mix||(id==='play'&&preparing);
}
function tick(){
  if(!audio||audio.paused||!mix) return;
  if(audio.seeking){raf=requestAnimationFrame(tick);return;}
  position=Math.min(mix.duration,audio.currentTime);
  if(position>=mix.duration) {
    if(looping) {audio.currentTime=position=0}
    else {audio.pause();refresh();return;}
  }
  refresh();raf=requestAnimationFrame(tick);
}
function clearAudio(){
  cancelAnimationFrame(raf);
  if(audio){const old=audio;audio=null;old.pause();old.removeAttribute('src');old.load()}
  if(objectURL){URL.revokeObjectURL(objectURL);objectURL=null;}
  updatePlay();
}
function attach(url,name,isLocal=false){
  clearAudio();
  mix.audio=!!url;mix.audioName=name;
  if (!url){updatePlay();return;}
  if(isLocal) objectURL=url;
  const sound=audio=new Audio();sound.preload='metadata';sound.loop=looping;
  function on(event,handler){sound.addEventListener(event,()=>{if(sound===audio)handler()})}
  on('error',()=>{mix.audio=false;mix.audioName='Unsupported audio';clearAudio();layout();toast('Cannot play this mix in this browser. Try a WAV or MP3.')});
  on('loadedmetadata',()=>{
    if(!Number.isFinite(sound.duration)||Math.abs(sound.duration-mix.duration)>.15){
      mix.audio=false;mix.audioName=undefined;mix.master=undefined;
      clearAudio();layout();toast('Mix length differs from this session. Attach its '+clock(mix.duration)+' render.');return;
    }
    if(position) sound.currentTime=Math.min(sound.duration,position);
  });
  on('play',()=>{follow=true;updatePlay();cancelAnimationFrame(raf);tick()});
  on('pause',()=>{updatePlay();cancelAnimationFrame(raf)});
  on('ended',()=>{position=mix.duration;refresh()});
  sound.src=url;updatePlay();
}
async function playPause(){
  if(!mix||mix.preparingMix) return;
  if(!audio) {$('mixFile').click();return}
  if(!audio.paused){audio.pause();return}
  if(position>=mix.duration-.004) seek(0);
  try{await audio.play()}catch(e){if(e.name!=='AbortError') toast('Playback failed. Attach a browser-compatible, rendered mix.')}
}
function scale(z,clientX){
  if(!mix)return;
  const visible=box.clientWidth-labelWidth;
  const pointer=Number.isFinite(clientX)?clientX-box.getBoundingClientRect().left-labelWidth:undefined;
  const anchor=timelineZoom({zoom,requested:z,width,visible,scroll:box.scrollLeft,positionFraction:position/mix.duration,anchorX:pointer});
  if(!anchor)return;
  if(pointer!==undefined)follow=false;
  zoom=anchor.next;draw();
  box.scrollLeft=zoomedScroll(anchor,width,visible);
  paintOverview();paintMusicalSoon();
}
$('play').onclick=playPause;
$('restart').onclick=()=>seek(0);
$('end').onclick=()=>seek(mix?.duration??0);
$('loop').onclick=()=>{
  looping=!looping;
  if(audio) audio.loop=looping;
  $('loop').setAttribute('aria-pressed',String(looping));
};
$('fit').onclick=()=>scale(1);
$('zoomIn').onclick=()=>scale(zoom*2);
$('zoomOut').onclick=()=>scale(zoom/2);
overview.tabIndex=0;
overview.setAttribute('role','slider');overview.setAttribute('aria-valuemin','0');overview.setAttribute('aria-valuemax','100');
scrubSurface(overview);
box.addEventListener('scroll',()=>{paintOverview();paintMusicalSoon()},{passive:true});
let wheelFrame=0,wheelScale=0,wheelX=null,wheelMix=null;
box.addEventListener('wheel',e=>{
  if(!mix)return;
  const action=wheelIntent(e,box.clientHeight);
  if(action.kind==='zoom'){
    // Browser trackpad pinch arrives as Ctrl+wheel. Leave browser zoom alone
    // everywhere except this explicitly zoomable timeline.
    if(!e.cancelable)return;
    e.preventDefault();
    if(wheelMix!==mix)wheelScale=0;
    wheelMix=mix;wheelScale+=action.scale;wheelX=e.clientX;
    if(!wheelFrame)wheelFrame=requestAnimationFrame(()=>{
      wheelFrame=0;const impulse=wheelScale;wheelScale=0;
      if(mix===wheelMix&&impulse)scale(zoom*2**clamp(impulse,-2,2),wheelX);
    });
    return;
  }
  if(action.kind==='pan'){
    const next=clamp(box.scrollLeft+action.pixels,0,Math.max(0,box.scrollWidth-box.clientWidth));
    if(e.cancelable&&next!==box.scrollLeft){e.preventDefault();follow=false;box.scrollLeft=next;}
    return;
  }
  if(action.horizontal)follow=false; // native horizontal tracks and wheel devices
},{passive:false});
box.addEventListener('touchstart',()=>{follow=false},{passive:true});
document.addEventListener('keydown',e=>{
  if(library.isOpen||notesPanel.isOpen||e.altKey||e.metaKey||e.ctrlKey||e.target.closest('input,select,textarea,summary,.nr-more'))return;
  if(e.key==='Escape' && !inspector.hidden){$('closeInfo').click();return}
  if(!mix) return;
  const action=({' ':playPause,'Home':()=>seek(0),'End':()=>seek(mix.duration),'ArrowLeft':()=>seek(position-(e.shiftKey?5:1)),'ArrowRight':()=>seek(position+(e.shiftKey?5:1)),'+':()=>scale(zoom*2),'=':()=>scale(zoom*2),'-':()=>scale(zoom/2),'0':()=>scale(1)})[e.key];
  if(typeof action==='function' && !(e.key===' '&&e.target.closest('button')&&e.target.matches(':focus-visible'))){
    e.preventDefault();if(!e.repeat || e.key!==' ')action();
  }
});
const sizeObserver=new ResizeObserver(()=>{if(mix)draw()});
sizeObserver.observe(box);sizeObserver.observe(overview);

function activate(data,url,localMaster){
  clearAudio();
  mix=data;selection=mix.layers[0]||null;zoom=1;position=0;
  if(compact.matches)info(false);
  box.scrollLeft=box.scrollTop=0;
  session.value=data.id;
  $('session-kind').textContent=data.id==='local'?'Local':'Demo';
  $('session-privacy').textContent=data.id==='local'?'Read-only':'';
  document.title=data.title+' · Nora';
  $('project-notes').hidden=!(data.archive||data.noteMetadata);
  demoLink('demo-project',data.project);
  const location=new URL(window.location.href);
  if(data.project)location.searchParams.set('demo',data.id);
  else {location.searchParams.delete('demo');location.searchParams.delete('panel');}
  if(location.searchParams.has('panel')&&location.searchParams.get('demo')!==data.id)location.searchParams.delete('panel');
  if(location.href!==window.location.href)history.replaceState(history.state,'',location);
  attach(localMaster?URL.createObjectURL(localMaster.blob):url,localMaster?.name||(url?'Rendered mix · '+data.title:''),!!localMaster);
  layout();
}
async function read(path,json=false,signal){
  const r=await fetch(demoPath(path),{signal});
  if(!r.ok) throw Error('Could not load '+path+'. You can still open a local file.');
  return json?r.json():r.text();
}
async function demo(id){
  const d=allDemos.find(x=>x.slug===id);
  if(!d || !/^[a-z0-9-]+$/.test(id)) return;
  pendingArchive?.abort();pendingDemo?.abort();library.cancelImport();
  const ticket=++loading,ctrl=new AbortController();pendingDemo=ctrl;
  try{
    let data,url;
    if(d.kind==='indexed-demo'){
      for(const [name,ext] of [[d.audio,'.wav'],[d.project,'.norie']]){
        if(!resourceName.test(name)||!name.endsWith(ext))throw Error('Invalid demo file.');
      }
      const meta=await read(id+'-session.json',true,ctrl.signal);
      const archiveResources=new Map();
      for(const [name,src] of Object.entries(meta.resources)){
        if(!resourceName.test(name))throw Error('Invalid demo resource name.');
        archiveResources.set(name,parseResource(name,src));
      }
      data={...parse(meta.source),...d,id,assets:new Map(),groups:new Map(),master:meta.master,archiveResources,preparingMix:true,
        noteMetadata:meta.projectNotes?demoNoteMetadata(meta.projectNotes):null};
      url=demoPath(d.audio);
    }else{
      const [source,meta]=await Promise.all([read(id+'.nora',false,ctrl.signal),read(id+'.json',true,ctrl.signal)]);
      data={...parse(source),...d,id,assets:new Map(Object.entries(meta.assets)),groups:new Map(Object.entries(meta.groups)),master:meta.master};
      url=demoPath(id+'.mp3');
    }
    if(ticket!==loading)return;
    session.querySelector('[value="local"]')?.remove();
    if(!data.preparingMix){activate(data,url);return;}
    // A static host may serve WAVs without byte range support. Loading the one
    // selected lossless master as a Blob keeps media seeking reliable without
    // opening, decoding or downloading the rest of the project.
    activate(data);
    if(autoNotes){autoNotes=false;void openProjectNotes();}
    try{
      const response=await fetch(url,{signal:ctrl.signal});
      if(!response.ok)throw Error('Could not load the rendered mix.');
      const body=await response.blob();
      if(ticket!==loading||mix!==data)return;
      const pcm=header(await body.slice(0,4096).arrayBuffer());
      if(!pcm||pcm.rate!==data.rate||pcm.frames!==data.frames)throw Error('The rendered master does not match the arrangement.');
      if(ticket!==loading||mix!==data)return;
      data.preparingMix=false;
      attach(URL.createObjectURL(new Blob([body],{type:'audio/wav'})),'Rendered mix · '+data.title,true);
      layout();
    }catch(e){
      if(ticket===loading&&mix===data){
        data.preparingMix=false;updatePlay();layout();toast(e.message);
      }
    }
  }catch(e){if(ticket===loading){session.value=mix?.id||'';toast(e.message)}}
  finally{if(pendingDemo===ctrl)pendingDemo=null;}
}
async function openArchiveArrangement(archive,entry=archive.entry) {
  const ticket=++loading;
  pendingArchive?.abort();pendingDemo?.abort();library.cancelImport();
  const ctrl=new AbortController();pendingArchive=ctrl;
  try{
    const project=await openIndexedSession(archive,entry,{signal:ctrl.signal});
    if(ticket!==loading)return;
    const title=entry===archive.entry?archive.name:pretty(entry);
    const data={...project.mix,title,filename:entry,id:'local',assets:project.assets,groups:new Map(),
      archive,archiveResources:project.resources};
    session.querySelector('[value="local"]')?.remove();
    session.add(new Option(title,'local'));
    activate(data,undefined,project.master);
    if(project.warnings.length)toast(project.warnings.slice(0,2).join(' '));
  }catch(e){
    if(ticket===loading){
      library.openArchive(archive,entry===archive.entry&&archive.master?archive.master:null);
      toast('Arrangement could not open: '+e.message);
    }
  }finally{if(pendingArchive===ctrl)pendingArchive=null;}
}
async function openFiles(list,mode='auto'){
  let files=Array.from(list);
  if(!files.length) return;
  pendingArchive?.abort();pendingDemo?.abort();library.cancelImport();
  const ticket=++loading;
  try{
    const resourceInput=mode!=='mix'&&files.some(f=>/\.(nori|norn|nore|norp|norie)$/i.test(f.name));
    const rawRecipes=files.filter(f=>f.name.toLowerCase().endsWith('.nora'));
    if(mode!=='mix'&&(resourceInput||mode==='arrangement'||files.some(f=>[...library.resources.values()].some(r=>r.kind==='instrument'&&r.zones?.some(z=>z.path===f.name))))){
      const isProject=mode==='auto'&&files.length===1&&/\.norie$/i.test(files[0].name);
      const result=await library.add(files,{reveal:!isProject&&resourceInput&&!rawRecipes.length&&mode!=='arrangement'});
      if(ticket!==loading)return;
      const project=isProject&&result.packs.find(p=>p.type==='project');
      if(project){await openArchiveArrangement(project);return;}
      if(result.errors.length)toast(result.errors[0]);
      if(resourceInput&&!rawRecipes.length&&mode!=='arrangement'){if(mix)layout();return;}
      files=[...new Map([...files,...result.packs.flatMap(p=>(p.entries||[]).map(e=>library.files.get(e.name)).filter(Boolean))].map(f=>[f.name,f])).values()];
      files=files.filter(f=>!f.name.endsWith('.nora')||rawRecipes.some(r=>r.name===f.name));
    }
    const recipes=files.filter(f=>f.name.toLowerCase().endsWith('.nora'));
    if(recipes.length>1)throw Error('Choose only one .nora recipe at a time.');
    if(recipes.length===1){
      const file=recipes[0];
      if(file.size>2**20)throw Error('Recipe exceeds the 1 MiB viewer limit.');
      const source=await file.text();
      if(ticket!==loading)return;
      const data={...parse(source),title:pretty(file.name),filename:file.name,id:'local',assets:new Map(),groups:new Map()};
      session.querySelector('[value="local"]')?.remove();
      session.add(new Option(data.title,'local'));activate(data);
    } else if(!mix) throw Error('Choose a .nora recipe to get started.');
    const paths=new Set(mix.layers.map(l=>l.path));
    const samples=new Set([...library.resources.values()].flatMap(r=>r.zones?.map(z=>z.path)||[]));
    const audioFiles=files.filter(f=>/\.(wav|mp3|m4a|aac|ogg|opus|flac|aiff|webm)$/i.test(f.name)&&(!samples.has(f.name)||paths.has(f.name)||mode==='mix'));
    const {matches,others,ambiguous}=mode==='mix'?{matches:new Map(),others:audioFiles,ambiguous:0}:linkFiles(audioFiles,paths,mode==='source');
    const notices=[];
    if(others.length===1){
      const file=others[0];
      if(!/\.(wav|mp3|m4a|aac|ogg|opus|flac|aiff|webm)$/i.test(file.name)) throw Error('Choose a rendered WAV, MP3, AAC, Opus, OGG, WebM or FLAC mix.');
      mix.master=undefined;attach(URL.createObjectURL(file),file.name,true);
      const expected=audio;layout();
      if (mix.duration<210 && file.size<48*2**20) {
        const meta=await readPeaks(file,true);if(ticket!==loading)return;
        if(expected===audio) mix.master=meta;
      }
    } else if(others.length>1)notices.push('Use Attach a mix to choose the rendered audio.');
    if(ambiguous) notices.push('Skipped ambiguous source names.');
    const bytes=[...matches.values()].reduce((n,f)=>n+f.size,0);
    if(bytes>256*2**20)notices.push('Add sources in batches under 256 MiB.');
    else for(const [path,file] of matches){
      try {
        const meta=await readPeaks(file);if(ticket!==loading)return;
        if(meta)mix.assets.set(path,meta);
      } catch {notices.push('Could not read '+file.name.slice(0,80)+'.')}
    }
    if(ticket!==loading)return;
    if(!recipes.length&&!matches.size&&!others.length&&!ambiguous&&!resourceInput) notices.push('No matching source files found.');
    if(recipes.length && !mix.audio) notices.push('Opened locally. Use the menu to attach a rendered mix or add source WAVs.');
    lastKey='';layout();if(notices.length)toast(notices.join(' '));
  } catch(e){if(ticket===loading&&e.name!=='AbortError')toast(e.message)}
}
$('open-empty').onclick=()=>$('file').click();
$('recipe').onclick=()=>{
  if(!mix)return;
  const url=URL.createObjectURL(new Blob([mix.source],{type:'text/plain'}));
  const a=el('a');a.href=url;a.download=mix.filename||mix.id+'.nora';a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
};
for(const [id,fileId,mode] of [['open','file','auto'],['audio','mixFile','mix'],['source','sourceFiles','source']]){
  const input=$(fileId);
  $(id).onclick=()=>input.click();
  input.onchange=()=>{openFiles(input.files,mode);input.value=''};
}
let depth=0;
document.addEventListener('dragenter',e=>{if(e.dataTransfer.types.includes('Files')){depth++;$('drop').hidden=false}});
document.addEventListener('dragleave',()=>{depth=Math.max(0,depth-1);if(!depth)$('drop').hidden=true});
document.addEventListener('dragover',e=>{e.preventDefault();e.dataTransfer.dropEffect='copy'});
document.addEventListener('drop',e=>{e.preventDefault();depth=0;$('drop').hidden=true;openFiles(e.dataTransfer.files)});
session.onchange=()=>demo(session.value);
async function init() {
  $('recipe').disabled=$('source').disabled=$('audio').disabled=true;
  try{
    allDemos=await read('sessions.json',true);
    for(const d of allDemos) session.add(new Option(d.title,d.slug));
    const requested=new URLSearchParams(window.location.search).get('demo');
    if(!mix && !loading && allDemos.length) await demo(allDemos.find(d=>d.slug===requested)?.slug??allDemos[0].slug);
  }catch{toast('Open a local .nora file to start. Demo sessions could not be loaded.')}
}
init();
