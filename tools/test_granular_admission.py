#!/usr/bin/env python3
"""Header-only policy at both native octave/rate bounds and mix Nyquist."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import wave

p=argparse.ArgumentParser()
p.add_argument('--nora',type=Path,default=os.getenv('NORA') or None)
p.add_argument('--work',type=Path)
a=p.parse_args()
if not a.nora:p.error('set NORA or pass --nora')
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def wire(z):return (json.dumps(dict(jsonrpc='2.0',**z),separators=(',',':'))+'\n').encode()
def prepare(rate,key,asset):
    pitch=440*2**((key-69)/12)
    data=b''.join(round(8200*math.sin(2*math.pi*pitch*i/rate)).to_bytes(2,'little',signed=True)
                  for i in range(29500))
    with wave.open(str(asset),'wb')as f:
        f.setparams((1,2,rate,0,'NONE','not compressed'))
        f.writeframes(data)
checks={}
with tempfile.TemporaryDirectory(prefix='grain-admission-',dir=a.work) as name:
    d=Path(name); assets=d/'assets';out=d/'outputs'
    assets.mkdir();out.mkdir()
    for n,r,key in [('Middle',48000,39),('RateLow',8000,39),('RateHigh',96000,39),('NearNyquist',48000,95),('AboveNyquist',48000,96)]:
        prepare(r,key,assets/(n+'.wav'))
    for voice,root,sample in [('Middle',39,'Middle'),('RateLow',39,'RateLow'),('RateHigh',39,'RateHigh'),
                              ('InsideNyquist',95,'NearNyquist'),('BeyondNyquist',96,'AboveNyquist')]:
        (assets/(voice+'.nori')).write_text('instrument 1\nvoice granular source='+sample+'.wav '
          f'root={root} in=2048 out=28000 grain_ms=80 hop_ms=20 scan_milli=430 low=12 high=96\n')
    init=wire(dict(id=0,method='initialize',params={'protocolVersion':'2025-11-25'}))
    def preflight(label,v,k,rate,want=None,hold_bend=''):
        recipe=f'mix {rate} 14000\ninstrument g {v}.nori\nnote g 1000 {k} 96 duration=11000{hold_bend}\n'
        q=wire(dict(id=1,method='tools/call',params={'name':'nora_preflight','arguments':{'recipe':recipe}}))
        raw=subprocess.check_output([a.nora.resolve(),'mcp','--assets',assets,'--outputs',out],input=init+q,timeout=15)
        data={row['id']:row for row in map(json.loads,raw.splitlines())}
        got=data[1]['result']
        content=got.get('structuredContent',{})
        if want:assert got['isError'] and want in repr(got).lower(),got
        else:assert not got['isError'] and content['ok'] and not content['pcm_checked'],got
        assert not any(out.iterdir())
        checks[label]=dict(want=want,key=k,mix_rate=rate,ok=not bool(want),output_created=False)
    preflight('down octave exactly','Middle',27,48000)
    preflight('down octave exceeded','Middle',26,48000,'within one octave')
    preflight('up octave exactly','Middle',51,48000)
    preflight('up octave exceeded','Middle',52,48000,'within one octave')
    preflight('source effective 8 kHz exactly','RateLow',39,48000)
    preflight('source effective below 8 kHz','RateLow',38,48000,'outside sample playback rate')
    preflight('source effective 96 kHz exactly','RateHigh',39,48000)
    preflight('source effective above 96 kHz','RateHigh',40,48000,'outside sample playback rate')
    preflight('physical fundamental below mix Nyquist','InsideNyquist',95,8000,hold_bend=' bend=0:1200,100:1200')
    preflight('physical fundamental crosses mix Nyquist','BeyondNyquist',96,8000,'crosses mix nyquist',hold_bend=' bend=0:1200,100:1200')
print(json.dumps(dict(candidate_sha256=digest(a.nora),preflight_only=True,checks=checks),indent=2,sort_keys=True))
