#!/usr/bin/env python3
"""Portable held-harmonic regression. Set NORA and optionally NORA_HELD_BASELINE."""
from pathlib import Path
import hashlib,json,math,os,subprocess as sp,sys,tempfile,wave

new=Path(sys.argv[1] if len(sys.argv)>1 else os.environ.get('NORA','./nora')).resolve()
previous=sys.argv[2] if len(sys.argv)>2 else os.environ.get('NORA_HELD_BASELINE')
old=Path(previous).resolve() if previous else None
if old is not None:
 assert old != new,'NORA_HELD_BASELINE must point to a distinct prior binary'
# Raw mono PCM24, not the WAV header. Frozen with a separately pinned
# pre-held executable 3e8574fb33f855af7b272303cb00da8648b7588ee0ab6b1aa1e65f4f24bd43b4.
STOCK_FINITE_PCM24_SHA256='71d504dfc4866b828ea022b603a173edeb3a81d6f52ff46cdfbb2c766e367e95'
def req(i,method,p):
 return {"jsonrpc":"2.0","id":i,"method":method,"params":p}
def rpc(exe,assets,out,tool,kw,error=None):
 p=sp.run([exe,'mcp','--assets',assets,'--outputs',out],
    input=json.dumps(req(0,'initialize',{'protocolVersion':'2025-11-25'}))+'\n'+
          json.dumps(req(1,'tools/call',{'name':'nora_'+tool,'arguments':kw}))+'\n',
         text=True,capture_output=True,check=True,timeout=60)
 q=json.loads(p.stdout.splitlines()[-1])['result']
 if error:
  assert q.get('isError') and error in str(q),q
  return
 assert not q.get('isError'),q
 return q['structuredContent']
def pcm(path,rate=48000):
 with wave.open(str(path),'rb') as f:
  assert f.getnchannels()==1 and f.getframerate()==rate and f.getsampwidth()==3
  r=f.readframes(f.getnframes())
  return [int.from_bytes(r[i:i+3],'little',signed=True) for i in range(0,len(r),3)],r
def render(exe,a,o,script,title,rate=48000):
 opts=dict(recipe=script,format='pcm24',channels=1)
 pf=rpc(exe,a,o,'preflight',opts)
 r=rpc(exe,a,o,'eval',dict(opts,output=title+'.wav'))
 return (*pcm(o/r['artifact'],rate),pf,r)
def rms(x,first,last):
 v=x[first:last];return math.sqrt(sum(k*k for k in v)/len(v))
def frequency(x,rate,seconds,expected):
 k=round(rate*seconds);side=round(rate*.045)
 zz=x[k-side:k+side]
 mean=sum(zz)/len(zz);z=[i-mean for i in zz]
 ls=range(round(rate/expected*.90),round(rate/expected*1.10)+1)
 def corr(d):
  x=z[:-d];y=z[d:]
  return sum(a*b for a,b in zip(x,y))/math.sqrt(sum(a*a for a in x)*sum(b*b for b in y))
 b=max(ls,key=corr)
 assert corr(b)>.93,(seconds,corr(b))
 return rate/b
def near_pitch(x,rate,seconds,target):
 f=frequency(x,rate,seconds,target)
 cents=1200*math.log2(f/target)
 assert abs(cents)<9,(seconds,f,target,cents)
 return round(f,4)
with tempfile.TemporaryDirectory(prefix='nora-held-additive-') as d:
 p=Path(d);a=p/'input';o=p/'output';a.mkdir();o.mkdir()
 (a/'Held.nori').write_text('instrument 1\nvoice harmonic low=24 high=84 attack_ms=15 decay_ms=90 sustain_milli=720 release_ms=120 partials=1:1000,2:310,3:110,5:60,7:-25\n')
 (a/'Old.nori').write_text('instrument 1\nvoice sub low=24 high=84 attack_ms=14 decay_ms=200 release_ms=80\n')
 H='mix 48000 100800\ninstrument lead Held.nori\n'
 N='note lead 0 48 98 duration=60000'
 contour=' bend=0:0,62:0,85:300,100:300'
 note=H+N+contour+'\n'
 y,body,pf,info=render(new,a,o,note,'HeldMotion')
 static,unbent,_,_=render(new,a,o,H+N+'\n','HeldStatic')
 assert len(y)==100800 and pf['voice_work_units']>0 and info['statistics']['clipped_samples']==0
 assert info['statistics']['frames']==pf['frames']==len(y)
 assert y[:37000]==static[:37000] and y[45000:60000]!=static[45000:60000]
 amp=render(new,a,o,H+N+contour+' amp=0:1000,62:1000,100:500\n','HeldMotionPressure')[0]
 assert amp[:37000]==y[:37000] and amp[45000:60000]!=y[45000:60000]
 assert max(abs(2*a-b) for a,b in zip(amp[60000:65760],y[60000:65760]))<=2
 plateau=rms(static,18000,27000); late=rms(static,44000,55000)
 assert .08*8388608<late and .94<late/plateau<1.06,(plateau,late)
 part1=rms(y,60200,61000);part2=rms(y,64000,65000)
 assert 0<part2<part1<late*1.22 and any(y[59936:60000]) and not any(y[65760:])
 base=440*2**((48-69)/12)
 ears=[near_pitch(y,48000,.4,base),near_pitch(y,48000,1.18,base*2**(.25))]
 dry_other=H.replace('Held.nori','Old.nori')+N+contour+'\n'
 finite,finite_raw,_,_=render(new,a,o,dry_other,'FiniteRegression')
 assert hashlib.sha256(finite_raw).hexdigest()==STOCK_FINITE_PCM24_SHA256
 if old is not None:
  prior,prior_raw,_,_=render(old,a,o,dry_other,'StockFinite')
  assert hashlib.sha256(prior_raw).hexdigest()==STOCK_FINITE_PCM24_SHA256
  assert prior_raw==finite_raw and not any(prior[14500:])
 assert not any(finite[14500:]) and any(y[44000:55000])
 (a/'Phrase.norn').write_text('pattern 1 4800\nnote 0 48 98 6000'+contour+'\n')
 assert render(new,a,o,H+'pattern lead Phrase.norn 0 60\n','HeldPattern')[1]==body
 Q='note lead 51019 43 76 duration=22000 bend=0:0,40:-80,100:-80\n'
 lower=render(new,a,o,H+Q,'OverlapSingle')[0]
 poly=render(new,a,o,note+Q,'OverlapBend')[0]
 poly_delta=max(abs(f+(g+h)*-1) for f,g,h in zip(poly,y,lower))
 assert poly_delta<=1,poly_delta
 cut=note.replace('100800','63201')
 assert render(new,a,o,cut,'ClippedDuringRelease')[1]==body[:3*63201]
 early,_,_,_=render(new,a,o,H+N.replace('60000','220')+'\n','EarlyNoteOff')
 assert 0<max(map(abs,early))<max(map(abs,static))//2 and not any(early[5980:])
 (a/'Phrase.nora').write_text(note)
 dense=o/'Dense.wav'
 sp.run([new,'eval','Phrase.nora','--out',dense,'--format','pcm24','--channels','1'],cwd=a,check=True,capture_output=True,timeout=60)
 assert pcm(dense)[1]==body
 # At 8k/this high note the fundamental remains in band but a profile with
 # only a high harmonic is not allowed to produce a misleading silent note.
 (a/'Sparse.nori').write_text('instrument 1\nvoice harmonic low=36 high=96 partials=7:1000\n')
 rpc(new,a,o,'preflight',dict(recipe='mix 8000 2500\ninstrument lead Sparse.nori\nnote lead 0 96 100 duration=2000\n'),error='no audible harmonics')
 (a/'Busy.nori').write_text('instrument 1\nvoice harmonic partials='+','.join(f'{i}:1' for i in range(1,160))+'\n')
 # The streaming path uses actual weighted work, not the separate
 # legacy dense voice budget. Admit this genuine long prediction;
 # reject only the larger workload beyond the existing global budget.
 busy='mix 48000 480000\ninstrument lead Busy.nori\nnote lead 0 24 100 duration=470000\n'
 accepted=rpc(new,a,o,'preflight',dict(recipe=busy))
 assert accepted['voice_work_units']>24_000_000
 rejected=busy.replace('480000','3000000').replace('470000','2970000')
 rpc(new,a,o,'preflight',dict(recipe=rejected),error='render exceeds weighted processing budget')
 print(json.dumps(dict(exact_finite_stock=True,overlap_sum_residual_pcm24=poly_delta,native_hold_plateau_ratio=late/plateau,
  expected_bend_f0_hz=ears,native_release_frames=5760,exact_dense_mcp_pattern_and_clipped_release=True,
  late_full_scale_rms=late/8388608,held_sha=hashlib.sha256(body).hexdigest(),work=pf['voice_work_units']),indent=2))
