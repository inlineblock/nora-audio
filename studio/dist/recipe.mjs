// Nora recipe grammar and frame planning. No eval or file access.
import {scopedResource,scalar,tempoPeriod,clockFrame,SCHEDULE_CAPACITY} from './music.mjs';
export const basename = path => path.split(/[\\/]/).pop();
export function parse(source) {
  if (source.length > 2**20) throw Error('Recipe exceeds the 1 MiB viewer limit.');
  const cues = new Map(), buses = new Map([['master',{name:'master',effects:[]}]]), curves = new Map(), layers = [];
  const instruments=new Map(), notes=[],patterns=[], presets=new Set(), timingModes=new Map();
  const mix = {source, cues, buses, curves, layers, instruments, notes, patterns};
  let line = 0, used = 0, clockUsed=false, previousLayer=false;
  const check = (test,msg) => { if (!test) throw Error('Line '+line+': '+msg); };
  function uint(s, max=Number.MAX_SAFE_INTEGER) {
    check(/^\+?\d+$/.test(s) && +s <= max, 'Expected an integer from 0 to '+max+'.');
    return +s;
  }
  function name(s) { check(/^[a-z0-9_-]{1,32}$/i.test(s) && s, 'Invalid bus or curve name.'); return s; }
  function frame(value) {
    const start=value.startsWith('@')?cues.get(value.slice(1)):uint(value,mix.frames-1);
    check(start!==undefined,'Unknown cue: '+value.slice(0,64));
    return start;
  }
  function tickPosition(value) {
    check(mix.songClock?.points.length,'Tick timing needs a clock and tempo at tick 0.');
    clockUsed=true;
    const tick=uint(value.slice(5),100000000), start=clockFrame(mix.songClock,mix.rate,tick);
    check(start<mix.frames,'Tick position is outside this mix.');
    return {tick,start};
  }
  function timing(alias,mode) {
    check(!timingModes.has(alias)||timingModes.get(alias)===mode,'Use one timing mode per instrument alias.');
    timingModes.set(alias,mode);
  }
  function namedOptions(words,fieldTypes) {
    const fields={};
    for(const word of words) {
      const [key,value,...rest]=word.split('=');
      check(!rest.length && !!value && Object.hasOwn(fieldTypes,key) && !Object.hasOwn(fields,key),'Invalid or duplicate option.');
      fields[key]=fieldTypes[key](value);
    }
    return fields;
  }
  function noteBus(value) { check(buses.has(value),'Unknown note bus.'); return value; }
  function signed(s,max) {
    check(/^[+-]?\d+$/.test(s)&&Math.abs(+s)<=max,'Expected a signed integer from -'+max+' to '+max+'.');
    return +s;
  }
  function gainPoints(words) {
    check(words.length && words.length<=1024, 'Expected 1–1024 gain points.');
    let prev=-1;
    return words.map(t=>{
      const pair=t.split(':');
      check(pair.length===2, 'Expected FRAME:MILLI.');
      const frame=uint(pair[0],mix.frames-1), gain=uint(pair[1],4000);
      check(frame>prev, 'Gain frames must increase.'); prev=frame;
      return [frame,gain];
    });
  }
  for (const raw of source.split('\n')) {
    line++;
    const text=raw.trim(); if (!text || text.startsWith('#')) continue;
    const w=text.split(/\s+/), [cmd,a,b,...args]=w;
    const expect=(length,fmt)=>check(w.length===length,'Expected '+fmt+'.');
    if (cmd==='mix') {
      expect(3,'mix RATE FRAMES');
      check(!mix.rate,'Only one mix header is allowed.');
      mix.rate=uint(a,96000); mix.frames=uint(b,28800000);
      check(mix.rate>=8000 && mix.frames>0, 'Rate or duration out of range.');
      mix.duration=mix.frames/mix.rate; continue;
    }
    check(mix.rate, 'Start with mix RATE FRAMES.');
    if (cmd==='cue') {
      expect(3,'cue NAME FRAME');
      check(/^[a-z0-9_-]{1,64}$/i.test(a) && !cues.has(a) && cues.size<256, 'Invalid, duplicate or excess cue.');
      cues.set(a,b.startsWith('tick=')?tickPosition(b).start:uint(b,mix.frames-1));
    } else if (cmd==='clock') {
      expect(2,'clock TICKS_PER_QUARTER');
      check(!mix.songClock,'Only one song clock is allowed.');
      const ppq=uint(a,9600);check(ppq>0,'Clock needs 1–9600 ticks per quarter.');
      mix.songClock={ppq,points:[],line};
    } else if (cmd==='tempo') {
      expect(3,'tempo TICK BPM (or PERIODus)');
      check(mix.songClock&&!clockUsed&&mix.songClock.points.length<128,'Define the full tempo map before using ticks.');
      const tick=uint(a,100000000),period=tempoPeriod(b), prior=mix.songClock.points.at(-1);
      check(period!==undefined&&(prior?tick>prior.tick:tick===0),'Tempo needs increasing ticks starting at 0 and 20–400 BPM or an exact period.');
      const elapsed=prior?prior.elapsed+BigInt(tick-prior.tick)*BigInt(prior.period):0n;
      mix.songClock.points.push({tick,period,elapsed});
    } else if (cmd==='instrument') {
      expect(3,'instrument NAME FILE.nori');
      check(/^[a-z0-9_-]{1,64}$/i.test(a)&&!instruments.has(a)&&instruments.size<16&&scopedResource(b,'.nori'),'Invalid, duplicate or excess instrument.');
      instruments.set(a,{alias:a,path:b,line});
    } else if (cmd==='note') {
      check(w.length>=5&&instruments.has(a),'Expected note INSTRUMENT START KEY VELOCITY with a defined instrument.');
      const key=uint(w[3],127),velocity=uint(w[4],127),start=frame(b);
      check(velocity>0,'Note velocity must be 1–127.');
      const fields=namedOptions(w.slice(5),{bus:noteBus,gain:s=>signed(s,4000),pan:s=>signed(s,1000),duration:s=>{
        const n=uint(s,28800000);check(n>0,'Note duration must be positive.');return n;
      }});
      timing(a,'frame');
      notes.push({alias:a,bus:'master',start,key,velocity,line,...fields});
      check(used+notes.length+patterns.length<=SCHEDULE_CAPACITY,'Arrangement exceeds the native streaming schedule limit.');
      previousLayer=false;
    } else if (cmd==='pattern') {
      check(instruments.has(a)&&scopedResource(b,'.norn')&&w.length>=4,'Expected pattern INSTRUMENT FILE.norn START BPM or tick=N.');
      const musical=w[3].startsWith('tick=');
      const n=musical?4:5;
      check(w.length===n||(w.length===n+1&&w[n].startsWith('bus=')),'Invalid pattern placement.');
      const fields=namedOptions(w.slice(n),{bus:noteBus});
      const position=musical?tickPosition(w[3]):{start:frame(w[3]),bpm:uint(w[4],400)};
      check(musical||position.bpm>=20,'Pattern tempo must be 20–400 BPM.');
      timing(a,musical?'tick':'frame');
      patterns.push({alias:a,path:b,bus:'master',line,...position,...fields});
      check(used+notes.length+patterns.length<=SCHEDULE_CAPACITY,'Arrangement exceeds the native streaming schedule limit.');
      previousLayer=false;
    } else if (cmd==='bus') {
      expect(3,'bus NAME OUTPUT_BUS');
      check(buses.size<16 && !buses.has(name(a)) && a!==b, 'Invalid, duplicate or excess bus.');
      buses.set(a,{name:a,output:name(b),effects:[],line});
    } else if (cmd==='curve') {
      check(w.length>=3 && curves.size<16 && !curves.has(name(a)), 'Invalid, duplicate or excess curve.');
      curves.set(a,gainPoints(w.slice(2)));
    } else if (cmd==='effect') {
      const bus=buses.get(a), effect={kind:b,args,line};
      check(bus && bus.effects.length<16, 'Unknown bus or too many effects.');
      const real=s=>/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(s) && Number.isFinite(+s);
      const pair=['lowpass','highpass','delay','limiter'];
      if (b==='preset') {
        const [path,...parameters]=args;
        check(scopedResource(path,'.nore'),'Expected effect BUS preset FILE.nore [NAME=VALUE ...].');
        if(!presets.has(path)){check(presets.size<16,'Too many distinct effect presets.');presets.add(path);}
        const overrides=new Map();
        for(const word of parameters) {
          const [key,value,...rest]=word.split('=');
          check(!rest.length&&/^[a-z0-9_-]{1,32}$/i.test(key)&&scalar(value)&&!overrides.has(key)&&overrides.size<16,'Invalid or duplicate macro override.');
          overrides.set(key,value);
        }
        effect.path=path;effect.overrides=overrides;
      } else if (b==='gain') effect.points=gainPoints(args);
      else if (b==='gain_curve') {
        const [id,dir,start,end]=args;
        check(curves.has(id) && [1,4].includes(args.length), 'Expected gain_curve NAME [rise|fall START END].');
        effect.points=curves.get(id);
        if (dir) {
          check(['rise','fall'].includes(dir) && uint(start)<uint(end,mix.frames-1), 'Invalid gain transition.');
          effect.points=transition(effect.points,dir,+start,+end);
        }
      } else if (pair.includes(b) || b==='eq') {
        check(args.length===(b==='eq'?3:2) && args.every(real), 'Invalid '+b+' parameters.');
        if (b==='limiter') uint(args[1],28800000);
      } else if (b==='compressor') {
        check((args.length===5 || (args.length===6 && /^key=[a-z0-9_-]{1,32}$/i.test(args[5]))) && args.slice(0,5).every(real), 'Invalid compressor parameters.');
        uint(args[2],28800000); uint(args[3],28800000); effect.key=args[5]?.slice(4);
      } else if (b==='spatial') {
        check((args.length===2 || (args.length===3 && args[2]==='propagation')) && real(args[0]) && real(args[1]), 'Invalid spatial parameters.');
      } else if (b==='reverb') {
        check((args.length===3 || (args.length===4 && args[3].startsWith('out='))) && real(args[1]) && real(args[2]), 'Invalid reverb parameters.');
        if (args[3]) uint(args[3].slice(4),28800000);
      } else check(false,'Unsupported effect: '+String(b).slice(0,64));
      bus.effects.push(effect);
    } else if (cmd==='layer') {
      check(w.length>=6, 'Expected layer PATH START GAIN PAN FADE.');
      const options=new Map();
      for (const word of w.slice(6)) {
        const [key,value,...rest]=word.split('=');
        check(!rest.length && !options.has(key),'Invalid or duplicate option.');
        if (key==='resample' && !value && word===key) options.set(key,true);
        else if (key==='bus' && buses.has(value)) options.set(key,value);
        else if (['in','out','plays','xfade','seam'].includes(key)) options.set(key,uint(value));
        else check(false,'Unknown layer option or undefined bus: '+word.slice(0,64));
      }
      const start=frame(b);
      const fades=w[5].split(':').map(s=>uint(s));
      check(fades.length<=2,'Expected FADE or IN:OUT.');
      check([3,4].every(i=>/^[+-]?\d+$/.test(w[i])) && Math.abs(+w[3])<=4000 && Math.abs(+w[4])<=1000,'Invalid gain or pan.');
      const l={line,text,path:a,start,position:b,gain:+w[3],pan:+w[4],fadeIn:fades[0],fadeOut:fades.at(-1),in:0,plays:1,seam:0,bus:'master',...Object.fromEntries(options)};
      used+=l.plays;
      check(l.plays>0 && used<=128,'Expected 1–128 total plays.');
      check(used+notes.length+patterns.length<=SCHEDULE_CAPACITY,'Arrangement exceeds the native streaming schedule limit.');
      check(l.out===undefined || l.out>l.in,'The source end must be after its start.');
      check(!l.seam || (l.plays>1 && l.seam>=2),'Invalid loop seam.');
      if (l.xfade!==undefined) {
        const prev=layers.at(-1);
        check(previousLayer && l.xfade>=2 && start+l.xfade<=mix.frames && prev?.bus===l.bus && start>=prev.start && !prev.fadeOut && !l.fadeIn,'Invalid crossfade between layers.');
        prev.requiredEnd=start+l.xfade;
        prev.fadeOut=l.fadeIn=l.xfade-1;
      }
      layers.push(l);
      previousLayer=true;
    } else check(false,'Unsupported command: '+cmd.slice(0,64));
  }
  if (!mix.rate) throw Error('Missing mix RATE FRAMES header.');
  if(mix.songClock&&!mix.songClock.points.length) {
    line=mix.songClock.line;check(false,'Clock needs tempo at tick 0.');
  }
  for (const bus of buses.values()) {
    line=bus.line;
    const seen=new Set();
    for (let current=bus;current.output;current=buses.get(current.output)) {
      check(!seen.has(current.name) && buses.has(current.output),'Missing output or cycle in bus routing.');
      seen.add(current.name);
    }
    for (const fx of bus.effects) if (fx.key) { line=fx.line; check(buses.has(fx.key), 'Unknown sidechain bus.'); }
  }
  return mix;
}

function transition(points,dir,a,b) {
  // Same fixed-point smooth step applied at the knots as routing.rs.
  const q=1048576;
  return points.map(([f,g])=>{
    const t=Math.max(0,Math.min(q,Math.floor((f-a)*q/(b-a))));
    const squared=Math.round(t*t/q), cubed=Math.round(squared*t/q);
    const k=Math.min(q,Math.round(cubed*(10*q+6*squared-15*t)/q));
    const raised=Math.round(g*k/q);
    return [f,dir==='rise' ? raised : g-raised];
  });
}

export function plan(mix,l,asset) {
  // Missing recordings never acquire an invented duration or resampling ratio.
  const out=l.out??asset?.frames, rate=asset?.rate??(!l.resample?mix.rate:undefined);
  if (out===undefined || !rate) return {known:false};
  if (out<=l.in || (asset && out>asset.frames)) return {known:false,error:'Source range exceeds this recording.'};
  if (!l.resample && rate!==mix.rate) return {known:false,error:'Recording and mix rates differ. Missing resample.'};
  const length=Math.ceil((out-l.in)*mix.rate/rate), stride=length-l.seam, end=l.start+length+(l.plays-1)*stride;
  const fi=l.fadeIn+Number(!!l.xfade),fo=l.fadeOut+Number(!!l.requiredEnd);
  if (stride<=0 || (l.plays===1 ? fi+fo>length : Math.max(fi,fo)>stride || (l.plays>2 && 2*l.seam>length))) return {known:false,error:'Overlapping fades or loop seams.'};
  if (l.requiredEnd && l.requiredEnd!==end) return {known:false,error:'The crossfade does not match the overlap.'};
  if (end>mix.frames) return {known:false,error:'Layer extends beyond the mix.'};
  return {known:true,length,stride,end,out,rate};
}

export function ruler(seconds,width,bpm) {
  const step=bpm?240/bpm:1;
  const min=seconds*65/Math.max(1,width)/step;
  const unit=bpm?2**Math.max(0,Math.ceil(Math.log2(min))):[1,2,5,10].map(v=>v*10**Math.floor(Math.log10(min))).find(v=>v>=min);
  const delta=unit*step;
  return {delta,count:Math.ceil(seconds/delta),unit};
}

export function clock(seconds,precision=2) {
  const k=10**precision, v=Math.round(Math.max(0,seconds)*k);
  return String(Math.floor(v/(60*k))).padStart(2,'0')+':'+String(Math.floor((v/k)%60)).padStart(2,'0')+(precision?'.'+String(v%k).padStart(precision,'0'):'');
}
