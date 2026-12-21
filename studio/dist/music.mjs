// Read-only Nora musical resource planning. No audio rendering or file access.
// Matches the native streaming plan's 16-MiB / 1-KiB per-event admission.
export const SCHEDULE_CAPACITY=16*1024;
const real=/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;
const id=/^[a-z0-9_-]{1,32}$/i;
export const scopedResource=(name,extension)=>typeof name==='string' &&
  /^[a-z0-9][a-z0-9._-]{0,95}$/i.test(name) && name.endsWith(extension);
export const scalar=s=>typeof s==='string' && s.length<=32 && real.test(s) && Number.isFinite(+s);
const number=(s,lo,hi)=>typeof s==='string' && /^\+?\d+$/.test(s) && +s>=lo && +s<=hi;
const fail=(line,msg)=>{throw Error('Line '+line+': '+msg);};
const resourceLines=source=>{
  if(typeof source!=='string'||new TextEncoder().encode(source).length>32768)throw Error('Nora resource exceeds 32 KiB.');
  const rows=[];
  for(const [index,raw] of source.split('\n').entries()) {
    const text=raw.trim();
    if(text&&!text.startsWith('#'))rows.push([index+1,text.split(/\s+/)]);
  }
  return rows;
};

export function parsePattern(source) {
  let ppq, previous=-1;
  const notes=[];
  for(const [line,w] of resourceLines(source)) {
    const [cmd,at,key,velocity,duration]=w;
    if(ppq===undefined) {
      if(w.length!==3||cmd!=='pattern'||at!=='1'||!number(key,1,9600))fail(line,'Expected pattern 1 TICKS_PER_BEAT (1–9600).');
      ppq=+key; continue;
    }
    if(w.length!==5||cmd!=='note'||!number(at,0,100000000)||!number(key,0,127)||
       !number(velocity,1,127)||!number(duration,1,100000000)||+at<previous||notes.length>=512) {
      fail(line,'Expected sorted note TICK KEY VELOCITY DURATION_TICKS, up to 512 notes.');
    }
    previous=+at;
    notes.push({tick:+at,key:+key,velocity:+velocity,duration:+duration});
  }
  if(!notes.length)throw Error('Pattern needs at least one note.');
  return {kind:'pattern',ppq,notes};
}

export function tempoPeriod(value) {
  if(typeof value!=='string')return undefined;
  if(value.endsWith('us')) {
    const n=value.slice(0,-2);
    return number(n,150000,3000000)?+n:undefined;
  }
  if(!/^\d{1,3}(?:\.\d{1,3})?$/.test(value))return undefined;
  const [whole,fraction='']=value.split('.');
  const bpm=+whole*1000+ +fraction.padEnd(3,'0');
  if(bpm<20000||bpm>400000)return undefined;
  return Math.floor((60000000000+Math.floor(bpm/2))/bpm);
}

export function clockFrame(clock,rate,position,offset=0,resolution=1) {
  const res=BigInt(resolution), ppq=BigInt(clock.ppq);
  const ticks=BigInt(position)*res+BigInt(offset)*ppq;
  let lo=0,hi=clock.points.length;
  while(lo+1<hi) {
    const mid=(lo+hi)>>1;
    if(BigInt(clock.points[mid].tick)*res<=ticks)lo=mid;
    else hi=mid;
  }
  const point=clock.points[lo];
  const elapsed=point.elapsed*res+(ticks-BigInt(point.tick)*res)*BigInt(point.period);
  const denominator=ppq*res*1000000n;
  return Number((elapsed*BigInt(rate)+denominator/2n)/denominator);
}

// Visual group by instrument alias AND bus. Don't invent notes for resources
// the user didn't supply. Durations are authored gates, not sampled releases.
export function musicalTracks(mix,resources=new Map()) {
  const tracks=new Map();
  const get=(alias,bus)=>{
    const tag=alias+'\u0000'+bus;
    if(!tracks.has(tag))tracks.set(tag,{title:alias,bus,alias,notes:[],missingPatterns:[]});
    return tracks.get(tag);
  };
  let total=mix.layers.reduce((n,l)=>n+l.plays,0)+mix.notes.length;
  for(const n of mix.notes) {
    const note={start:n.start,key:n.key,velocity:n.velocity,line:n.line};
    if(n.duration!==undefined)note.duration=Math.min(n.duration,mix.frames-n.start);
    if(n.gain!==undefined)note.gain=n.gain;
    if(n.pan!==undefined)note.pan=n.pan;
    get(n.alias,n.bus).notes.push(note);
  }
  for(const p of mix.patterns) {
    const track=get(p.alias,p.bus);
    const resource=resources.get(p.path);
    if(!resource||resource.kind!=='pattern') {
      track.missingPatterns.push({start:p.start,path:p.path,line:p.line});
      continue;
    }
    total+=resource.notes.length;
    if(total>SCHEDULE_CAPACITY)fail(p.line,'Resolved arrangement exceeds the native streaming schedule limit.');
    const frame=p.tick!==undefined
      ? t=>clockFrame(mix.songClock,mix.rate,p.tick,t,resource.ppq)
      : t=>p.start+Math.floor((t*mix.rate*60+Math.floor(p.bpm*resource.ppq/2))/(p.bpm*resource.ppq));
    for(const row of resource.notes) {
      const start=frame(row.tick), end=frame(row.tick+row.duration);
      if(start>=mix.frames)fail(p.line,'Pattern note starts outside this mix.');
      track.notes.push({start,key:row.key,velocity:row.velocity,duration:Math.min(mix.frames-start,Math.max(1,end-start)),line:p.line});
    }
  }
  for(const track of tracks.values()) {
    // Stable order keeps same-time rows within each authored placement.
    track.notes.sort((a,b)=>a.start-b.start||a.line-b.line);
    track.missingPatterns.sort((a,b)=>a.start-b.start||a.line-b.line);
  }
  return [...tracks.values()];
}

const stagesAllowed=new Set(['lowpass','highpass','eq','gain','gain_curve','compressor','limiter','reverb','delay','spatial']);

function rackSignature(kind,args,macros) {
  const concrete=args.map(word=>{
    const pos=word.indexOf('$');
    return pos<0?word:word.slice(0,pos)+macros.get(word.slice(pos+1)).default;
  });
  const [a,b,c,d,e,key]=concrete;
  if(kind==='gain')return concrete.length>=1&&concrete.length<=1024&&concrete.every(v=>/^\+?\d+:\+?\d+$/.test(v));
  if(kind==='gain_curve')return id.test(a||'')&&(concrete.length===1||
    concrete.length===4&&['rise','fall'].includes(b)&&number(c,0,28800000)&&number(d,0,28800000)&&+c<+d);
  if(kind==='reverb')return (scopedResource(a,'.wav')||scopedResource(a,'.flac'))&&scalar(b)&&scalar(c)&&
    (concrete.length===3||concrete.length===4&&d.startsWith('out=')&&number(d.slice(4),1,28800000));
  if(kind==='spatial')return scalar(a)&&scalar(b)&&(concrete.length===2||concrete.length===3&&c==='propagation');
  if(kind==='compressor')return (concrete.length===5||concrete.length===6&&key.startsWith('key=')&&id.test(key.slice(4)))&&
    scalar(a)&&scalar(b)&&number(c,0,28800000)&&number(d,0,28800000)&&scalar(e);
  if(kind==='limiter')return concrete.length===2&&scalar(a)&&number(b,0,28800000);
  return concrete.length===(kind==='eq'?3:2)&&concrete.every(scalar);
}

// Inspector parser for .nore source. DSP parameter ranges, actual bus/effect
// binding and real impulse response validation remain in the native engine.
export function parseEffectPreset(source) {
  let header=false;
  const macros=new Map(), stages=[], used=new Set();
  for(const [line,w] of resourceLines(source)) {
    const [cmd,key,defaultValue,min,max]=w;
    if(!header) {
      if(w.length!==2||cmd!=='effect'||key!=='1')fail(line,'Expected effect 1.');
      header=true; continue;
    }
    if(cmd==='macro') {
      if(w.length!==5||stages.length||macros.size>=16||!id.test(key)||macros.has(key)||
         ![defaultValue,min,max].every(scalar)||+min>=+max||+defaultValue<+min||+defaultValue>+max) {
        fail(line,'Invalid, duplicate or misplaced effect macro.');
      }
      macros.set(key,{default:defaultValue,min:+min,max:+max});
      continue;
    }
    if(!stagesAllowed.has(cmd)||stages.length>=16)fail(line,'Unknown effect stage or more than 16 stages.');
    const args=w.slice(1);
    for(const [i,word] of args.entries()) {
      if(!word.includes('$'))continue;
      const index=word.indexOf('$'), prefix=word.slice(0,index), key=word.slice(index+1);
      const field=prefix===''&&!(i===0&&['reverb','gain_curve'].includes(cmd)) ||
        cmd==='gain'&&prefix.endsWith(':') || cmd==='reverb'&&i===3&&prefix==='out=';
      if(!field||!macros.has(key))fail(line,'Effect macro must name a declared numeric field.');
      used.add(key);
    }
    if(!rackSignature(cmd,args,macros))fail(line,'Invalid '+cmd+' stage arguments.');
    stages.push({kind:cmd,args,line});
  }
  if(!stages.length||used.size!==macros.size)throw Error('Effect preset needs stages and must use every macro.');
  return {kind:'effect',macros,stages};
}

export function effectRack(mix,resources=new Map()) {
  const result=new Map();
  for(const [bus,entry] of mix.buses) {
    const effects=[];
    for(const item of entry.effects) {
      if(item.kind!=='preset'){effects.push(item);continue;}
      const preset=resources.get(item.path);
      if(preset?.kind!=='effect') {effects.push({...item,missing:true});continue;}
      const values=new Map([...preset.macros].map(([key,x])=>[key,x.default]));
      for(const [k,v] of item.overrides) {
        const macro=preset.macros.get(k);
        if(!macro||+v<macro.min||+v>macro.max)fail(item.line,'Invalid macro override: '+k+'.');
        values.set(k,v);
      }
      for(const stage of preset.stages) {
        if(effects.length>=16)fail(item.line,'Effect rack expands beyond 16 effects on this bus.');
        const args=stage.args.map(word=>{
          const pos=word.indexOf('$');
          return pos<0?word:word.slice(0,pos)+values.get(word.slice(pos+1));
        });
        effects.push({...stage,args,path:item.path,presetLine:stage.line,line:item.line});
      }
    }
    if(effects.length>16)fail(entry.line,'Effect rack expands beyond 16 effects on this bus.');
    result.set(bus,effects);
  }
  return result;
}
