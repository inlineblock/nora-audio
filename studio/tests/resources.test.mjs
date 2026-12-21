import {test} from 'node:test';import assert from 'node:assert/strict';
import {parseInstrument,loadResources} from '../dist/resources.mjs';import {voicePreview} from '../dist/voice-preview.mjs';import {parse} from '../dist/recipe.mjs';import {musicalTracks} from '../dist/music.mjs';
import {legacySynthetic} from './synthetic.mjs';
test('portable generated v1 pack opens an editable note lane without private recordings', async()=>{
 const r=await loadResources([legacySynthetic()]);
 assert.deepEqual(r.errors,[]);assert.equal(r.packs.length,1);
 const recipe=[...r.files.values()].find(f=>f.name.endsWith('.nora'));
 const mix=parse(await recipe.text());
 const lanes=musicalTracks(mix,r.resources);
 assert.equal(lanes.length,1);assert.equal(lanes[0].notes[0].key,48);
 assert.equal(lanes[0].missingPatterns.length,0);
});
test('native voice schema rejects mixed or invalid forms and produces bounded repeatable browser PCM',()=>{
 const v=parseInstrument('instrument 1\nvoice pluck low=40 high=90 brightness=720 seed=84').voice;
 const a=voicePreview(v,64,50,0),b=voicePreview(v,64,112,0),c=voicePreview(v,64,50,0);assert.deepEqual(a,c);assert(a.some(x=>x!==0));assert(Math.max(...b)>Math.max(...a));assert(b.every(x=>Number.isFinite(x)&&Math.abs(x)<1));assert.throws(()=>parseInstrument('instrument 1\nvoice sub low=90 high=20'));assert.throws(()=>parseInstrument('instrument 1\nvoice pluck seed=2 seed=3'));
});
