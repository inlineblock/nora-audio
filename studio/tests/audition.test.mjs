import test from 'node:test';
import assert from 'node:assert/strict';
import {takePicker,pitchRate,auditionGain,createAuditionEngine,AUDITION_LIMITS} from '../dist/audition.mjs';
const sample=(extra={})=>({lo:59,hi:72,root:60,vlo:1,vhi:127,path:'tone.wav',gain:1000,release:480,choke:0,...extra});
const file=()=>({size:1024});
const buffer=(length=48000,num=1)=>({length,numberOfChannels:num,duration:length/48000});
function fake(){
 class Param {value=1; calls=[];setValueAtTime(...a){this.calls.push(['set',...a]);this.value=a[0];}cancelAndHoldAtTime(...a){this.calls.push(['hold',...a]);}linearRampToValueAtTime(...a){this.calls.push(['ramp',...a]);}}
 class Base {connect(){}disconnect(){}}
 const creates=[],gains=[];
 const ctx={state:'running',currentTime:2,sampleRate:48000,destination:{},closed:false,
   createDynamicsCompressor:()=>Object.assign(new Base(),Object.fromEntries(['threshold','knee','ratio','attack','release'].map(k=>[k,new Param()]))),
   createGain(){const x=Object.assign(new Base(),{gain:new Param()});gains.push(x);return x;},
   createBufferSource(){const x=Object.assign(new Base(),{playbackRate:new Param(),began:[],ends:[],start(t){this.began.push(t);},stop(t){this.ends.push(t);}});creates.push(x);return x;},
   async close(){this.closed=true;}};
 return {ctx,creates,gains};
}
test('velocity bands, per-zone alternating takes, pitch and recorded velocity',()=>{
 const s1=sample({vhi:79,path:'soft1.wav'}),s2=sample({vhi:79,path:'soft2.wav'}),h=sample({vlo:80,path:'hard.wav'});
 const p=takePicker([s1,s2,h]);
 assert.equal(p(60,30),s1);assert.equal(p(61,40),s2);assert.equal(p(67,100),h);assert.equal(p(60,70),s1);
 assert.equal(p(48,100),null);assert.equal(pitchRate(72,60),2);assert.equal(pitchRate(48,60),.5);
 assert.equal(auditionGain({gain:1000},'recorded',12),.55);
 assert.equal(auditionGain({gain:1000},'linear',127),.55);
 assert.equal(auditionGain({gain:1000},'linear',0),0);
});
test('play actual selected buffers, pitch rate, round robin/cache, 3ms choke and note-off',async()=>{
 const {ctx,creates,gains}=fake(), log=[], files=new Map([['tone.wav',file()],['alternate.wav',file()]]);
 const zones=[sample({choke:2}),sample({choke:2,path:'alternate.wav'})];
 const e=createAuditionEngine({zones,dynamics:'recorded'},files,{makeContext:()=>ctx,decode:async f=>{log.push(f);return buffer();}});
 assert.equal(await e.play(72,100,'a'),true);assert.equal(creates[0].playbackRate.value,2);
 assert.equal(creates[0].buffer.length,48000);assert.equal(gains[0].gain.value,.55);
 assert.equal(await e.play(60,100,'b'),true);
 assert.ok(Math.abs(creates[0].ends[0]-2.004)<1e-9);
 assert.deepEqual(gains[0].gain.calls.at(-1),['ramp',0,2.003]);
 e.release('b');assert.ok(Math.abs(creates[1].ends[0]-2.011)<1e-9);
 assert.equal(await e.play(60,100,'c'),true);assert.equal(log.length,2);
 e.dispose();assert.equal(ctx.closed,true);assert.equal(await e.play(60,100,'x'),false);
});
test('pending decode cannot play after release or stop',async()=>{
 const {ctx,creates}=fake(), files=new Map([['tone.wav',file()]]);
 let done, started;const wait=new Promise(r=>started=r);
 const e=createAuditionEngine({zones:[sample()]},files,{makeContext:()=>ctx,decode:()=>{started();return new Promise(r=>done=r);}});
 const p=e.play(60,100,'hold');await wait;e.release('hold');done(buffer());assert.equal(await p,false);
 assert.equal(creates.length,0);assert.equal(await e.play(60,100,'play'),true);e.stop();
 assert.equal(creates.length,1);assert.ok(creates[0].ends.length);e.dispose();
});
test('scoped local files only, cache bound and voice cap',async()=>{
 const {ctx,creates}=fake(), messages=[], files=new Map([['tone.wav',file()]]);
 const e=createAuditionEngine({zones:[sample()]},files,{makeContext:()=>ctx,decode:async()=>buffer(),onStatus:m=>messages.push(m)});
 await Promise.all(Array.from({length:AUDITION_LIMITS.voices},(_,i)=>e.play(60,80,i)));
 assert.equal(creates.length,AUDITION_LIMITS.voices);
 assert.equal(await e.play(60,80,'extra'),false);assert.match(messages.at(-1),/Too many/);
 e.dispose();
 const q=createAuditionEngine({zones:[sample({path:'https://bad.invalid/a.wav'})]},files,{makeContext:()=>ctx,decode:async()=>{throw Error('no');},onStatus:m=>messages.push(m)});
 assert.equal(await q.play(60,80,'blocked'),false);assert.match(messages.at(-1),/Unsupported/);
 q.dispose();
});
