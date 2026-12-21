import test from 'node:test';
import assert from 'node:assert/strict';
import {timelineZoom,wheelIntent,zoomedScroll} from '../dist/timeline-zoom.mjs';

test('plain wheel and trackpad stay native, Shift scroll pans horizontally',()=>{
 assert.deepEqual(wheelIntent({deltaY:34},500),{kind:'native',horizontal:false});
 assert.deepEqual(wheelIntent({deltaX:34,deltaY:0},500),{kind:'native',horizontal:true});
 assert.deepEqual(wheelIntent({shiftKey:true,deltaY:3,deltaMode:1},500),{kind:'pan',pixels:48});
 assert.deepEqual(wheelIntent({shiftKey:true,deltaX:3,deltaY:0},500),{kind:'native',horizontal:true});
});
test('Ctrl, Command and trackpad pinch zoom in and out with normalized units',()=>{
 assert.equal(wheelIntent({ctrlKey:true,deltaY:-140},500).scale,.5);
 assert.equal(wheelIntent({metaKey:true,deltaY:140},500).scale,-.5);
 assert.equal(wheelIntent({ctrlKey:true,deltaY:-1,deltaMode:2},500).scale,1);
 assert.equal(wheelIntent({ctrlKey:true,deltaY:.5},500).kind,'zoom');
});
test('zoom preserves the same 22 seconds under the pointer after panning at desktop and phone widths',()=>{
 const duration=2738822/48000;
 for(const visible of [120,620]){
  const anchorX=visible*.33, width=visible*4, fraction=22/duration;
  const scroll=width*fraction-anchorX;
  const anchor=timelineZoom({zoom:4,requested:7.28,width,visible,scroll,positionFraction:.72,anchorX});
  const nextWidth=Math.floor(visible*anchor.next), nextScroll=zoomedScroll(anchor,nextWidth,visible);
  assert.ok(Math.abs(duration*(nextScroll+anchorX)/nextWidth-22)<1e-12);
 }
});
test('clamps zoom and pan endpoints, including sticky-label cursor coordinates',()=>{
 const base={zoom:2,width:1200,visible:600,scroll:300,positionFraction:.5};
 assert.equal(timelineZoom({...base,requested:2}),null);
 assert.equal(timelineZoom({...base,requested:50}).next,32);
 assert.equal(timelineZoom({...base,requested:0}).next,1);
 assert.equal(timelineZoom({...base,requested:4,anchorX:-55}).x,0);
 assert.equal(timelineZoom({...base,requested:4,anchorX:800}).x,600);
 assert.equal(zoomedScroll(timelineZoom({...base,requested:1}),600,600),0);
});
