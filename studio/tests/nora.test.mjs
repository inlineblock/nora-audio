import test from 'node:test';
import assert from 'node:assert/strict';
import {parse,plan,clock,ruler} from '../dist/recipe.mjs';
import {header,summarize,linkFiles,readPeaks} from '../dist/audio.mjs';
const patch='mix 48000 192000\n';
test('Nora v0.1.0 timeline example: loop, cue and sample-rate clock',()=>{
  const script=parse(patch+'cue CONTACT 48000\nlayer crowd.wav 0 550 0 240:2400 in=0 out=66000 plays=3 seam=3000\nlayer pads.wav @CONTACT 900 0 48:960 in=44100 out=74970 resample\n');
  assert.equal(plan(script,script.layers[0]).end,192000);
  const l=script.layers[1];
  assert.equal(l.start,48000);
  assert.equal(plan(script,l).known,false);
  assert.equal(plan(script,l,{rate:44100,frames:74970}).length,33600);
  assert.equal(plan(script,l,{rate:44100,frames:74970}).end,81600);
});
test('Crossfades preserve both endpoints and validate the previous clip',()=>{
  const script=parse('mix 48000 93000\nlayer far.wav 0 550 0 240:0 out=48000\nlayer close.wav 45000 550 0 0:240 out=48000 xfade=3000\n');
  assert.equal(script.layers[0].fadeOut,2999);
  assert.equal(script.layers[1].fadeIn,2999);
  assert.equal(plan(script,script.layers[1]).end,93000);
  assert.match(plan(script,{...script.layers[0],out:47000}).error,/overlap/);
});
test('Ordered buses, gain curves, nested route, sidechain and effect families',()=>{
  const script=parse(patch+'bus a b\nbus b master\ncurve c 0:1000 500:1000 1000:1000\neffect a gain_curve c rise 0 1000\neffect b gain_curve c fall 0 1000\neffect b reverb impulse.wav .25 .75 out=180\neffect a spatial .1 1 propagation\neffect b delay .2 .5\neffect a lowpass 16000 .77\neffect master compressor -5 3 10 100 1 key=a\n');
  assert.equal(script.buses.get('a').output,'b');
  assert.deepEqual(script.buses.get('a').effects[0].points,[[0,0],[500,500],[1000,1000]]);
  assert.deepEqual(script.buses.get('b').effects[0].points,[[0,1000],[500,500],[1000,0]]);
  assert.equal(script.buses.get('master').effects[0].key,'a');
});
test('Missing audio never produces invented durations',()=>{
  const s=parse(patch+'layer missing.wav 12 -750 -1000 22\n');
  assert.deepEqual(plan(s,s.layers[0]),{known:false});
  assert.equal(plan(s,s.layers[0],{rate:48000,frames:552}).end,564);
  assert.match(plan(s,s.layers[0],{rate:44100,frames:552}).error,/differ/);
  assert.match(plan(s,s.layers[0],{rate:48000,frames:199999}).error,/extends/);
});
test('Unknown syntax and invalid inputs identify the failing line',()=>{
  const layer='layer x.wav 0 1000 0 0 ';
  for(const body of ['unsupported','cue x 0\ncue x 1','bus a b\nbus b a','bus a b','effect x eq 1 1 1','curve c 1:1000 0:0','mix 44100 7',layer+'foo=1',layer+'bus=z',layer+'in=8 out=8',layer+'plays=129',layer+'xfade=55',layer+'seam=1',layer+'resample resample','layer x @a 1000 0 0','layer x 1 6000 0 0','layer x 1 1000 0 0:0:0']){
    assert.throws(()=>parse(patch+body),/Line \d+:/,body);
  }
  assert.throws(()=>parse('# no header'),/Missing/);
  assert.throws(()=>parse('x'.repeat(1048577)),/1 MiB/);
});
test('Ruler is stable in seconds and bars, including sub-second clips',()=>{
  assert.equal(clock(59.999,2),'01:00.00');assert.equal(clock(60.125,3),'01:00.125');
  assert.equal(ruler(40,850,96).delta,5);
  for(const duration of [0.0001,.001,.05,1,40,53.5,120,3555]){
    for(const w of [150,490,1024,4500]){
      const {count,delta}=ruler(duration,w);
      assert.ok(count*delta>=duration && (count-1)*delta<duration+.000001);
      assert.ok(count<=1+Math.ceil(w/65));
    }
  }
});
test('Import real browser-style File values; skip ambiguous source names',async()=>{
  const project=new File([patch+'layer Needle.wav 0 500 0 0 out=800\n'],'Test-Session.nora',{type:'text/plain'});
  const source=new File(['audio'],'Needle.wav',{type:'audio/wav'});
  const mix=new File(['audio'],'Test-Session.mp3',{type:'audio/mpeg'});
  const parsed=parse(await project.text());
  const linked=linkFiles([project,source,mix],parsed.layers.map(l=>l.path));
  assert.equal(linked.matches.get('Needle.wav'),source);
  assert.equal(linked.others[0],mix);
  const dup=linkFiles([source],['d/Needle.wav','f/Needle.wav']);
  assert.equal(dup.matches.size,0);assert.equal(dup.ambiguous,1);
  assert.equal(linkFiles([source,source],['Needle.wav']).matches.size,0);
});
test('PCM16 WAV / FLAC clocks and stereo waveform peaks',async()=>{
  const x=new ArrayBuffer(48), v=new DataView(x);
  for(const [i,label] of [[0,'RIFF'],[8,'WAVE'],[12,'fmt '],[36,'data']])for(let j=0;j<label.length;j++)v.setUint8(i+j,label.charCodeAt(j));
  v.setUint32(16,16,true);v.setUint32(24,48000,true);v.setUint16(32,2,true);v.setUint32(40,4,true);
  assert.deepEqual(header(x),{rate:48000,frames:2});
  assert.deepEqual(await readPeaks(new File([x],'demo.wav')),{rate:48000,frames:2});
  const y=new ArrayBuffer(42),b=new DataView(y);
  b.setUint32(0,0x664c6143);b.setUint32(18,44100*4096);b.setUint32(22,9999);
  assert.deepEqual(header(y),{rate:44100,frames:9999});
  assert.deepEqual([...summarize({length:4,numberOfChannels:2,getChannelData:i=>i?[.7,.2,.1,.9]:[-1,0,.1,.2]},2)],[255,230]);
});
