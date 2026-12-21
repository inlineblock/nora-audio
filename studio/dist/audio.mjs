import {basename} from './recipe.mjs';

// Headers preserve the original sample clock even when a browser resamples on decode.
export function header(buffer) {
  const v=new DataView(buffer);
  const str=i=>String.fromCharCode(...new Uint8Array(buffer,i,4));
  if (buffer.byteLength<42) return null;
  if (str(0)==='fLaC' && !(v.getUint8(4)&127)) {
    const rate=v.getUint32(18)>>>12, frames=(v.getUint8(21)&15)*4294967296+v.getUint32(22);
    if (frames && rate) return {rate,frames};
  }
  if (str(0)!=='RIFF' || str(8)!=='WAVE') return null;
  let stride=0,rate=0;
  for(let i=12;i+8<=v.byteLength;) {
    const id=str(i), n=v.getUint32(i+4,true);
    if(id==='fmt ' && n>=16 && i+24<=v.byteLength) {
      rate=v.getUint32(i+12,true); stride=v.getUint16(i+20,true);
    }
    if(id==='data' && stride && rate && n>=stride) return {rate,frames:Math.floor(n/stride)};
    i+=8+n+n%2;
  }
  return null;
}

export function summarize(data,bins=2048) {
  const size=Math.min(data.length,bins), peaks=new Uint8Array(size);
  for(let c=0;c<data.numberOfChannels;c++){
    const channel=data.getChannelData(c);
    for(let i=0;i<size;i++){
      let p=0;
      for(let j=Math.floor(i*channel.length/size),end=Math.floor((i+1)*channel.length/size);j<end;j++) p=Math.max(p,Math.abs(channel[j]));
      peaks[i]=Math.max(peaks[i],Math.min(255,Math.round(255*p)));
    }
  }
  return peaks;
}

export async function readPeaks(file,master=false) {
  const meta=header(await file.slice(0,262144).arrayBuffer());
  if (!master && !meta) throw Error('Choose source WAV or FLAC files.');
  if (file.size>48*2**20 || (meta && meta.frames/meta.rate>210)) return meta;
  try {
    // Only for waveform extraction. Playback always uses the supplied final mix.
    const data=await new OfflineAudioContext(2,1,24000).decodeAudioData(await file.arrayBuffer());
    return {...(meta||{frames:data.length,rate:data.sampleRate}),peaks:summarize(data,master?4096:2048)};
  } catch {return meta;}
}

export function linkFiles(files,paths,asSources=false) {
  const matches=new Map(), others=[];
  const ambiguity=new Set();
  for (const file of files) {
    const path=file.webkitRelativePath||file.name;
    const candidates=[...paths].filter(p=>path===p || path.endsWith('/'+p) || basename(p)===file.name);
    const exact=candidates.filter(p=>path.endsWith('/'+p) || (path===p && path.includes('/')));
    const pool=exact.length ? exact : candidates;
    if (pool.length===1) {
      const key=pool[0];
      if (matches.has(key)) ambiguity.add(key);
      matches.set(key,file);
    } else if (pool.length>1) ambiguity.add(file.name);
    else if (!asSources && (file.type?.startsWith('audio/') || /\.(?:wav|flac|aac|m4a|ogg|mp3|opus)$/i.test(file.name))) others.push(file);
  }
  ambiguity.forEach(key=>matches.delete(key));
  return {matches,others,ambiguous:ambiguity.size};
}
