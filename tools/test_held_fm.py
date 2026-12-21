#!/usr/bin/env python3
"""Generated continuous two-operator, existing-note compatibility and exact clocks gate."""
import hashlib, json, math, os, pathlib, subprocess as sp, tempfile, wave
new=pathlib.Path(os.environ["NORA"]).resolve()
BASELINE=os.environ.get("NORA_FM_BASELINE")
# Raw PCM24 from the two independent pre-FM Linux releases, not candidate self-comparison.
HELD_CARRIER_PCM24_SHA256="cbf8d8899c3d3b21a80d76af9989bac3d1a584baf8cba8f296adafd0e84db832"
def call(n,a,w,name,args=None,fail=None):
 def wire(r):return json.dumps(r,separators=(',',':'))+'\n'
 init=dict(jsonrpc='2.0',id=0,method='initialize',params={'protocolVersion':'2025-11-25'})
 req=dict(jsonrpc='2.0',id=1,method='tools/call',params={'name':'nora_'+name,'arguments':args or {}})
 p=sp.run([n,'mcp','--assets',a,'--outputs',w],input=wire(init)+wire(req),text=True,capture_output=True,check=True,timeout=40)
 r=json.loads(p.stdout.splitlines()[-1])['result']
 if fail:
  assert r['isError'] and fail in str(r),r
 else:
  assert not r['isError'],r
 return r['structuredContent']
def pcm(f):
 with wave.open(str(f),'rb') as q:
  assert q.getnchannels()==1 and q.getsampwidth()==3
  frames=q.getnframes();rate=q.getframerate();b=q.readframes(frames)
  return rate,[int.from_bytes(b[i:i+3],'little',signed=True) for i in range(0,len(b),3)],b
def render(n,a,w,recipe,name):
 r=call(n,a,w,'eval',dict(recipe=recipe,format='pcm24',channels=1,output=name+'.wav'))
 return (*pcm(w/r['artifact']),r)
def spectrum(x,rate,hz,start=18000,stop=38000):
 c=0j;W=(stop-start-1);fac=-2j*math.pi*hz/rate
 for i,k in enumerate(range(start,stop)):
  g=.5-.5*math.cos(2*math.pi*i/W)
  cf=fac*k;c+=complex(math.cos(cf.imag),math.sin(cf.imag))*x[k]*g
 return abs(c)
def rms(x,a,b):return math.sqrt(sum(i*i for i in x[a:b])/(b-a))
if __name__=='__main__':
 with tempfile.TemporaryDirectory(prefix='nora-fm-regression-') as k:
  root=pathlib.Path(k);a=root/'assets';o=root/'outputs';a.mkdir();o.mkdir()
  envelope='low=24 high=96 attack_ms=9 decay_ms=110 sustain_milli=650 release_ms=130 variation=0'
  (a/'Carrier.nori').write_text('instrument 1\nvoice harmonic '+envelope+' partials=1:1000\n')
  for name,value in [('Zero',0),('Mallet',1200)]:
   (a/(name+'.nori')).write_text(f'instrument 1\nvoice fm {envelope} ratio_milli=1500 index_milli={value}\n')
  start='mix 48000 96000\ninstrument Voice Carrier.nori\n'
  note='note Voice 0 60 96 duration=60000'
  got=render(new,a,o,start+note+'\n','SameAdditive')
  zero=render(new,a,o,start.replace('Carrier','Zero')+note+'\n','ZeroIndex')
  expected=hashlib.sha256(got[2]).hexdigest()
  assert expected==HELD_CARRIER_PCM24_SHA256 and got[2]==zero[2]
  if BASELINE:
   prior=pathlib.Path(BASELINE).resolve()
   assert prior!=new and hashlib.sha256(prior.read_bytes()).hexdigest()!=hashlib.sha256(new.read_bytes()).hexdigest()
   assert render(prior,a,o,start+note+'\n','PinnedAdditive')[2]==got[2]
  bend=' bend=0:0,65:0,90:320,100:320'
  q=start.replace('Carrier','Mallet')
  rate,motion,raw,meta=render(new,a,o,q+note+bend+'\n','BendMallet')
  _,plain,pr,_=render(new,a,o,q+note+'\n','Mallet')
  assert motion[:38500]==plain[:38500] and motion[46500:59500]!=plain[46500:59500]
  assert meta['statistics']['clipped_samples']==0 and len(motion)==96000
  f0=440*2**((60-69)/12)
  carrier=spectrum(plain,rate,f0);side1=spectrum(plain,rate,f0*.5)/carrier;side2=spectrum(plain,rate,f0*2.5)/carrier
  foreign=spectrum(plain,rate,f0*1.25)/carrier
  assert .58<side1<.88 and .58<side2<.88 and foreign<.012,(side1,side2,foreign)
  assert rms(motion,63250,64050)<rms(motion,60250,61150) and not any(motion[66240:])
  (a/'Bars.norn').write_text('pattern 1 4800\nnote 0 60 96 6000'+bend+'\n')
  assert render(new,a,o,q+'pattern Voice Bars.norn 0 60\n','Pattern')[2]==raw
  (a/'Phrase.nora').write_text(q+note+bend+'\n')
  out=o/'Dense.wav'
  sp.run([new,'eval','Phrase.nora','--out',out,'--format','pcm24','--channels','1'],cwd=a,capture_output=True,check=True,timeout=45)
  assert pcm(out)[2]==raw
  call(new,a,o,'preflight',dict(recipe='mix 8000 8000\ninstrument V Mallet.nori\nnote V 0 96 96 duration=4000\n'),fail='FM sidebands cross Nyquist')
  call(new,a,o,'preflight',dict(recipe='mix 96000 19200\ninstrument V Mallet.nori\nnote V 0 96 96 duration=12000\n'))
  call(new,a,o,'preflight',dict(recipe='mix 8000 8000\ninstrument V Zero.nori\nnote V 0 96 96 duration=4000\n'))
  print(json.dumps(dict(exact_additive_and_fm_zero=True,pin=hashlib.sha256(new.read_bytes()).hexdigest(),relative_sidebands=[side1,side2],
   foreign_at_f0_x1_25=foreign,dense_pattern_exact=True,held_phase_and_release=True,native_wav_sha256=hashlib.sha256(raw).hexdigest()),indent=2))
