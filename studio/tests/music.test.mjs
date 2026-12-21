import test from 'node:test';
import assert from 'node:assert/strict';
import {parse} from '../dist/recipe.mjs';
import {clockFrame,effectRack,musicalTracks,parseEffectPreset,parsePattern,tempoPeriod} from '../dist/music.mjs';

test('Joined native grammar exposes instrument aliases and keeps notes off the audio layer array',()=>{
  const mix=parse(`mix 48000 48000
bus Drums master
cue hit 44000
instrument kit Kit.nori
note kit @hit 42 103 duration=5000 gain=-750 pan=83 bus=Drums
layer loop.wav 0 500 0 0
pattern kit Pulse.norn @hit 120 bus=Drums
`);
  assert.deepEqual(mix.instruments.get('kit'),{alias:'kit',path:'Kit.nori',line:4});
  assert.equal(mix.layers.length,1);
  assert.equal(mix.patterns[0].bpm,120);
  assert.deepEqual(musicalTracks(mix),[{
    title:'kit',alias:'kit',bus:'Drums',
    notes:[{start:44000,key:42,velocity:103,duration:4000,line:5,gain:-750,pan:83}],
    missingPatterns:[{start:44000,path:'Pulse.norn',line:7}]
  }]);
});

test('Fixed BPM patterns use absolute tick rounding; notes on the same alias in two buses get two tracks',()=>{
  const mix=parse(`mix 48000 96000
bus bass master
instrument same Bass.nori
note same 8000 43 89
pattern same Push.norn 17 117 bus=bass
`);
  const source=`pattern 1 1000
# rational placement, same-time chord
note 123 55 77 1021
note 123 58 85 1004
note 670 59 95 84`;
  const p=parsePattern(source), track=musicalTracks(mix,new Map([['Push.norn',p]])).find(t=>t.bus==='bass');
  const frame=t=>17+Math.floor((t*48000*60+58500)/117000);
  assert.deepEqual(track.notes,p.notes.map(({tick,key,velocity,duration})=>({start:frame(tick),key,velocity,duration:frame(tick+duration)-frame(tick),line:5})));
  assert.equal(track.missingPatterns.length,0);
});

test('Song clock integrates exact tempo changes across held notes and different source resolutions',()=>{
  const mix=parse(`mix 48000 96000
clock 480
tempo 0 120
tempo 480 1000000us
instrument strings Long.nori
cue DOWNBEAT tick=480
pattern strings Legato.norn tick=240
pattern strings Turns.norn tick=240
layer hit.flac @DOWNBEAT 500 0 0
`);
  assert.equal(mix.cues.get('DOWNBEAT'),24000);
  assert.equal(mix.layers[0].start,24000);
  const r=new Map([
    ['Legato.norn',parsePattern('pattern 1 960\nnote 0 52 100 960')],
    ['Turns.norn',parsePattern('pattern 1 1000\nnote 750 60 70 250')],
  ]);
  assert.deepEqual(musicalTracks(mix,r)[0].notes,[
    {start:12000,key:52,velocity:100,duration:36000,line:7},
    {start:36000,key:60,velocity:70,duration:12000,line:8},
  ]);
  assert.equal(clockFrame(mix.songClock,48000,240,750,1000),36000);
  assert.equal(tempoPeriod('91.125'),658436);
  assert.equal(tempoPeriod('521831us'),521831);
});

test('Effect preset references preserve ordered hosts, declared macros and missing resources',()=>{
  const mix=parse(`mix 48000 96000
bus drums master
effect drums highpass 80 .707
effect drums preset Lift.nore boost=2.75
effect master preset Missing.nore`);
  const resource=parseEffectPreset(`effect 1
macro boost 1 -3 6
macro dry 0.5 0 1
eq 4000 .707 $boost
reverb Studio.wav $dry .75
gain 0:1000
`);
  const result=effectRack(mix,new Map([['Lift.nore',resource]]));
  assert.equal(result.get('drums')[0].kind,'highpass');
  assert.deepEqual(result.get('drums')[1].args,['4000','.707','2.75']);
  assert.deepEqual(result.get('drums')[2].args,['Studio.wav','0.5','.75']);
  assert.equal(result.get('master')[0].missing,true);
  assert.throws(()=>effectRack(parse('mix 48000 4096\neffect master preset Lift.nore boost=9'),new Map([['Lift.nore',resource]])),/override/);
});

test('Reject unsupported authoring, unsafe scoped refs, invalid clocks and broken pattern files',()=>{
  const head='mix 48000 96000\ninstrument x Keys.nori\n';
  for(const source of [
    'instrument drum ../kit.nori','instrument x Again.nori','instrument z https://x.nori',
    'note other 8 42 64','note x 5 42 0','note x 5 128 64','note x 5 42 64 duration=0',
    'note x 5 42 64 pitchbend=3','note x 5 42 64 pan=2 pan=3','note x 5 42 64 bus=none',
    'pattern x groove.norn 7 19','pattern x ../groove.norn 0 90','pattern x g.norn tick=0',
    'effect master preset /x.nore','effect master preset x.nore q=NaN','effect master preset x.nore q=1 q=2',
    'clock 480','clock 480\ntempo 1 120','clock 480\ntempo 0 120\ntempo 0 150',
    'clock 480\ntempo 0 120\ncue t tick=0\ntempo 480 100',
    'clock 480\ntempo 0 120\npattern x g.norn tick=0\nnote x 0 60 90',
  ]) assert.throws(()=>parse(head+source),/Line \d+:/,source);
  for(const source of ['pattern 2 100\nnote 0 10 10 10','pattern 1 10','pattern 1 0\nnote 0 10 10 10',
    'pattern 1 100\nnote 1 10 10 10\nnote 0 10 10 10','pattern 1 100\nnote 0 10 0 10']) {
    assert.throws(()=>parsePattern(source),/Line \d+:|at least one/);
  }
  assert.throws(()=>parseEffectPreset('effect 1\nmacro q 1 0 2\nreverb $q 1 .5'),/numeric field/);
  assert.throws(()=>parseEffectPreset('effect 1\nmacro q 1 0 2\neq 4100 1 0'),/every macro/);
  assert.throws(()=>musicalTracks(parse(head+'pattern x p.norn 95999 120'),new Map([['p.norn',parsePattern('pattern 1 1\nnote 1 60 1 1')]])),/outside this mix/);
});

test('matches native sparse expansion across well over 512 authored notes',()=>{
 const phrase=parsePattern('pattern 1 480\n'+Array.from({length:200},(_,i)=>'note '+i*10+' '+(36+i%48)+' 100 20').join('\n'));
 const src='mix 48000 320000\ninstrument lead Lead.nori\n'+[0,110000,220000].map(n=>'pattern lead Phrase.norn '+n+' 120').join('\n');
 const [track]=musicalTracks(parse(src),new Map([['Phrase.norn',phrase]]));
 assert.equal(track.notes.length,600);
 assert.equal(track.notes[599].start,319500);
 const explicit='mix 48000 120000\ninstrument kit Kit.nori\n'+Array.from({length:620},(_,i)=>'note kit '+i*171+' 42 101 duration=35').join('\n');
 assert.equal(musicalTracks(parse(explicit))[0].notes.length,620);
 // One saved pattern still uses the current native resource schema.
 assert.throws(()=>parsePattern('pattern 1 480\n'+Array.from({length:513},(_,i)=>'note '+i+' 42 100 15').join('\n')),/512 notes/);
 const pattern512=parsePattern('pattern 1 480\n'+Array.from({length:512},(_,i)=>'note '+i+' 42 90 4').join('\n'));
 const placements=(count)=>parse('mix 48000 2000000\ninstrument x Kit.nori\n'+Array.from({length:count},(_,i)=>'pattern x P.norn '+i*30000+' 120').join('\n'));
 const resources=new Map([['P.norn',pattern512]]);
 assert.equal(musicalTracks(placements(32),resources)[0].notes.length,16384);
 assert.throws(()=>musicalTracks(placements(33),resources),/native streaming schedule limit/);
});
