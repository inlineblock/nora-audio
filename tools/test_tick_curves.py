#!/usr/bin/env python3
"""Generated-only beat-anchored automation test. Use NORA and optional NORA_TICK_BASELINE."""
import argparse, hashlib, io, json, os, struct, subprocess, tempfile, wave
from pathlib import Path

def digest(value):
 if isinstance(value,Path): value=value.read_bytes()
 return hashlib.sha256(value).hexdigest()

def rpc(bin,asset,out,name,args,failure=None):
 init={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25'}}
 call={'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'nora_'+name,'arguments':args}}
 request='\n'.join(json.dumps(x,separators=(',',':'))for x in (init,call))+'\n'
 before=set(out.iterdir())
 result=subprocess.run([str(bin),'mcp','--assets',str(asset),'--outputs',str(out)],
  input=request,capture_output=True,encoding='utf-8',check=True,timeout=14)
 reply=next(x['result']for x in map(json.loads,result.stdout.splitlines())if x['id']==2)
 if failure:
  assert reply['isError'] and failure in reply['content'][0]['text'],(failure,reply)
  assert set(out.iterdir())==before
  return reply['content'][0]['text']
 assert not reply['isError'],reply
 return reply['structuredContent']

def mono_wav(w,width):
 with wave.open(io.BytesIO(w),'rb')as r:
  assert r.getnchannels()==1 and r.getsampwidth()==width
  p=r.readframes(r.getnframes())
 return [int.from_bytes(p[i:i+width],'little',signed=True)for i in range(0,len(p),width)]

def general(a,tmp):
 asset=tmp/'generated';asset.mkdir()
 out=tmp/'outputs';out.mkdir()
 with wave.open(str(asset/'DC.wav'),'wb')as w:
  w.setparams((1,2,24000,0,'NONE',''))
  w.writeframes(struct.pack('<h',10000)*9001)
 # t60=1500, t120=3000, t180=6000. At the tempo change a frame-linear
 # slope is exactly ~1/3; tick-linear interpolation would instead be 1/2.
 head='mix 24000 9001\nclock 480\ntempo 0 500000us\ntempo 120 1000000us\nbus Lead master\n'
 end='effect Lead gain_curve Rise\nlayer DC.wav 0 1000 0 0 bus=Lead\n'
 tick=head+'curve Rise unit=tick 60:0 180:1000\n'+end
 frame=head+'curve Rise 1500:0 6000:1000\n'+end
 d=rpc(a.nora,asset,out,'eval',{'recipe':tick,'format':'pcm16','channels':1})
 f=rpc(a.nora,asset,out,'eval',{'recipe':frame,'format':'pcm16','channels':1})
 wav=(out/d['artifact']).read_bytes()
 assert wav==(out/f['artifact']).read_bytes() and d['statistics']==f['statistics']
 assert digest(wav)=='567bf643def998b68db43a19da03922128dcf10e37956c2f8664dca00ae447ca'
 if a.before:
  old=rpc(a.before,asset,out,'eval',{'recipe':frame,'format':'pcm16','channels':1})
  assert wav==(out/old['artifact']).read_bytes()
  rpc(a.before,asset,out,'preflight',{'recipe':tick},'expected nonnegative effect frames')
 vals=mono_wav(wav,2)
 # On the accepted joined runtime, direct single CLI is another entry
 # point to this same canonical parser/stream. The previous distinct
 # native artifact and pinned PCM digest remain the independent reference.
 srcfile=asset/'Tick.nora';srcfile.write_text(tick)
 cli_path=out/'Direct.wav'
 c=subprocess.run([str(a.nora),'eval',srcfile.name,'--out',str(cli_path),'--format','pcm16','--channels','1'],
    cwd=asset,check=True,capture_output=True,text=True,timeout=15)
 assert cli_path.read_bytes()==wav and json.loads(c.stdout)==d['statistics']
 assert len(vals)==9001 and all(abs(vals[i]-v)<=1 for i,v in
     ((0,0),(1499,0),(1500,0),(3000,3333),(3750,5000),(6000,10000),(9000,10000)))
 # A rendered window does not rebase score knots. PCM16 avoids audition
 # conversion/attenuation and lets the crop compare exact stored bytes.
 crop=rpc(a.nora,asset,out,'preview',{'artifact':d['handle'],'start_frame':2800,'frame_count':1500,'delivery':'artifact'})
 assert crop['start_frame']==2800 and crop['frame_count']==1500
 assert mono_wav((out/crop['artifact']).read_bytes(),2)==vals[2800:4300]
 prefix='mix 48000 96001\nclock 480\ntempo 0 500000us\n'
 collision='mix 48000 96001\nclock 9600\ntempo 0 400\n'
 tests=[
   ('mix 48000 96001\ncurve C unit=tick 0:0\n','tick timing needs a clock and tempo at tick 0'),
   ('mix 48000 96001\nclock 480\ncurve C unit=tick 0:0\n','tick timing needs a clock and tempo at tick 0'),
   (prefix+'curve C unit=tick 0:0\ntempo 120 1000000us\n','before tick placements and cues (including tick curves)'),
   (collision+'curve C unit=tick 2:0 3:1000\n','strictly increasing mix frames'),
   (prefix+'curve C unit=tick 100:0 100:1000\n','strictly increasing mix frames'),
   (prefix+'curve C unit=tick 105:0 101:1000\n','strictly increasing mix frames'),
   (prefix+'curve C unit=tick 1921:1000\n','curve tick maps outside mix'),
   (prefix+'curve C unit=tick -1:1000\n','ticks must be 0..100000000'),
   (prefix+'curve C unit=tick\n','expected curve NAME unit=tick TICK:MILLI'),
   (prefix+'curve C unit=tick 30:2:3\n','expected curve TICK:MILLI'),
   (prefix+'curve C unit=tick 0:0\ncurve C 0:0\n','duplicate curve name'),
   (prefix+'curve C unit=tick 0:4001\n','gain'),
   (prefix+'bus A master\nbus B master\ncurve C unit=tick 0:1001\nsend A B 1000 curve=C\n','send curve values must be 0..1000'),
 ]
 for body,diagnostic in tests: rpc(a.nora,asset,out,'preflight',{'recipe':body},diagnostic)
 return dict(cross_tempo_frame_linear_sample=vals[3000],legacy_wav_sha256=digest(wav),
             exact_rendered_crop=True,old_checked=bool(a.before),negative_guards=len(tests))


def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--nora',type=Path,default=os.getenv('NORA') or None)
 p.add_argument('--before',type=Path,default=os.getenv('NORA_TICK_BASELINE') or None,
                help='optional distinct previous executable for an independent legacy comparison')
 p.add_argument('--work',type=Path,help='optional private scratch directory')
 a=p.parse_args()
 if not a.nora:p.error('set NORA or pass --nora')
 a.nora=a.nora.resolve()
 a.before=a.before.resolve() if a.before else None
 if a.before:assert digest(a.nora)!=digest(a.before),'the previous executable must be distinct'
 work=str(a.work.resolve()) if a.work else None
 with tempfile.TemporaryDirectory(dir=work,prefix='nora-tick-curves-')as tmp:
  item=general(a,Path(tmp))
  print(json.dumps(dict(candidate_sha256=digest(a.nora),previous_sha256=digest(a.before) if a.before else None,**item),indent=2))
if __name__=='__main__':main()
