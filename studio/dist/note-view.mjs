// Bounded viewport geometry for the browser; note timing is resolved first.
export const endOf=n=>n.start+Math.max(1,n.duration||1);
export function makeNoteIndex(notes){
 const prefixMax=new Float64Array(notes.length);
 let maxEnd=0,lo=127,hi=0;
 for(let i=0;i<notes.length;i++){
  const n=notes[i];
  prefixMax[i]=maxEnd=Math.max(maxEnd,endOf(n));
  lo=Math.min(lo,n.key);hi=Math.max(hi,n.key);
 }
 return {notes,prefixMax,lo:notes.length?lo:0,hi:notes.length?hi:127};
}
export function firstStartingAt(rows,frame){
 let a=0,b=rows.length;
 while(a<b){
  const m=(a+b)>>>1;
  if(rows[m].start<frame)a=m+1;else b=m;
 }
 return a;
}
export function noteWindow(index,start,end){
 let a=0,b=index.prefixMax.length;
 while(a<b){
  const m=(a+b)>>>1;
  if(index.prefixMax[m]<=start)a=m+1;else b=m;
 }
 return [a,firstStartingAt(index.notes,end)];
}
export const noteY=(n,index,height)=>5+(height-16)*(index.hi-n.key)/Math.max(1,index.hi-index.lo);
export function hitNote(index,frame,y,height,xTolerance){
 const [lo,hi]=noteWindow(index,frame-xTolerance,frame+xTolerance+1);
 let winner=-1,best=Infinity;
 for(let i=lo;i<hi;i++){
  const n=index.notes[i];
  const dx=Math.max(0,n.start-frame,frame-endOf(n));
  const dy=Math.abs(noteY(n,index,height)+3-y);
  if(dx>xTolerance||dy>10)continue;
  const distance=dx/Math.max(1,xTolerance)+dy/10;
  if(distance<=best){winner=i;best=distance;}
 }
 return winner;
}
