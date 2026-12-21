import test from 'node:test';
import assert from 'node:assert/strict';
import {makeNoteIndex,endOf,firstStartingAt,noteWindow,noteY,hitNote} from '../dist/note-view.mjs';

test('includes a sustained earlier note and exact same-time chords in scroll windows',()=>{
 const notes=[{start:1,duration:560,key:42},{start:50,duration:10,key:50},
  {start:500,key:48},{start:500,key:60},{start:550,key:63},{start:600,key:70}];
 const index=makeNoteIndex(notes),[lo,hi]=noteWindow(index,490,530);
 assert.deepEqual(notes.slice(lo,hi).filter(n=>endOf(n)>490),[notes[0],notes[2],notes[3]]);
 assert.equal(firstStartingAt(notes,500),2);
 assert.equal(hitNote(index,500,noteY(notes[3],index,100)+3,100,9),3);
 assert.equal(hitNote(index,510,noteY(notes[0],index,100)+3,100,9),0);
 assert.equal(hitNote(index,590,110,100,7),-1);
 assert.deepEqual(noteWindow(index,650,700),[6,6]);
});
test('16,384-note timeline still queries a narrow viewport without full-array scans in the ordinary case',()=>{
 const rows=Array.from({length:16384},(_,i)=>({start:i*2000,duration:100,key:30+i%45}));
 const idx=makeNoteIndex(rows);
 for(let i=0;i<20;i++){
  const at=11900+i,from=rows[at].start;
  assert.deepEqual(noteWindow(idx,from-800,from+1200),[at,at+1]);
 }
 assert.equal(idx.prefixMax.byteLength,16384*8);
});
