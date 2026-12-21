const clamp=(n,lo,hi)=>Math.min(hi,Math.max(lo,n));
const px=(n,mode,height)=>Number.isFinite(n)?n*(mode===1?16:mode===2?height:1):0;
export const MIN_ZOOM=1,MAX_ZOOM=32;

export function wheelIntent(e,height){
  const dy=px(e.deltaY,e.deltaMode,height),dx=px(e.deltaX,e.deltaMode,height);
  if(e.ctrlKey||e.metaKey)return {kind:'zoom',scale:clamp(-dy/280,-1,1)};
  if(e.shiftKey&&Math.abs(dx)<1&&Math.abs(dy)>=1)return {kind:'pan',pixels:dy};
  return {kind:'native',horizontal:Math.abs(dx)>=1};
}
export function timelineZoom({zoom,requested,width,visible,scroll,positionFraction,anchorX}){
  if(!(width>0&&visible>0&&Number.isFinite(requested)))return null;
  const next=clamp(requested,MIN_ZOOM,MAX_ZOOM);
  if(next===zoom)return null;
  const at=positionFraction*width-scroll;
  const x=Number.isFinite(anchorX)?clamp(anchorX,0,visible):at>=0&&at<=visible?at:visible/2;
  return {next,fraction:clamp((x+scroll)/width,0,1),x};
}
export const zoomedScroll=(anchor,width,visible)=>clamp(anchor.fraction*width-anchor.x,0,Math.max(0,width-visible));
