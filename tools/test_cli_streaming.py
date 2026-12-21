#!/usr/bin/env python3
"""Direct Nora render matches canonical MCP; generated fixtures, optional Rainlight."""
from pathlib import Path
import argparse,hashlib,json,os,shutil,struct,subprocess,tempfile,wave

def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()

def call(bin,cwd,args):
 return subprocess.run([str(bin)]+[str(x)for x in args],cwd=cwd,capture_output=True,text=True,timeout=10)

def mcp(bin,assets,outputs,tool,args,write=False):
 cmd=[str(bin),'mcp','--assets',str(assets),'--outputs',str(outputs)]
 if write: cmd+=['--writable-assets']
 init={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25'}}
 work={'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'nora_'+tool,'arguments':args}}
 p=subprocess.run(cmd,input='\n'.join(json.dumps(v)for v in (init,work))+'\n',text=True,capture_output=True,timeout=10,check=True)
 return next(x['result']for x in map(json.loads,p.stdout.splitlines())if x['id']==2)

def scoped_render(bin,assets,outputs,body,suffix,fmt='pcm16',ch=2):
 result=mcp(bin,assets,outputs,'eval',{'recipe':body,'output':'Scoped'+suffix+'.wav','format':fmt,'channels':ch})
 assert not result['isError'],result
 data=result['structuredContent']
 return outputs/data['artifact'],data['statistics']

def shim(bin,asset,recipe,out,kind='pcm16',ch=2,want=None):
 p=call(bin,asset,['eval',recipe,'--out',out,'--format',kind,'--channels',ch])
 if want:
  assert p.returncode!=0 and want in p.stderr,p
  return p.stderr.strip()
 assert p.returncode==0,p
 return json.loads(p.stdout)

def no_staged(*dirs):
 for d in dirs: assert not list(d.glob('.nora-cli-*.tmp')),d

def float_wav(path):
 # A wanted small float signal followed by non-finite data in a late source
 # block. This is an encode/publication failure, not malformed WAV header.
 n=90000
 body=struct.pack('<f',.13)*(n-24)+struct.pack('<I',0x7fc00000)*24
 fmt=struct.pack('<4sIHHIIHH',b'fmt ',16,3,1,48000,192000,4,32)
 chunks=fmt+struct.pack('<4sI',b'data',len(body))+body
 path.write_bytes(struct.pack('<4sI4s',b'RIFF',len(chunks)+4,b'WAVE')+chunks)

def generated(a,root):
 cwd=root/'cwd';cwd.mkdir()
 book=root/'recipes';book.mkdir()
 sinks=root/'sinks';sinks.mkdir()
 outputs=root/'scoped';outputs.mkdir()
 sample=cwd/'Flat.wav'
 with wave.open(str(sample),'wb') as w:
  w.setparams((1,2,24000,0,'NONE',''))
  w.writeframes(struct.pack('<942h',*(j*73%4001-2000 for j in range(942))))
 (cwd/'Alias.wav').symlink_to(sample)
 (cwd/'Wrong.flac').write_bytes(sample.read_bytes())
 os.mkfifo(cwd/'Pipe.wav')
 body='mix 24000 1942\nlayer Flat.wav 767 1000 0 0\n'
 score=book/'Local.nora';score.write_text(body)
 controls={}
 for f in ('pcm16','pcm24','float32'):
  for ch in (1,2):
   key=f+str(ch);dest=sinks/(key+'.wav')
   info=shim(a.nora,cwd,score,dest,f,ch)
   native,mstats=scoped_render(a.nora,cwd,outputs,body,key,f,ch)
   assert dest.read_bytes()==native.read_bytes()
   assert info==mstats
   if a.before:
    p=sinks/(key+'-previous.wav')
    assert shim(a.before,cwd,score,p,f,ch)==info
    assert p.read_bytes()==dest.read_bytes()
   controls[key]=sha(dest)
 absolute=book/'absolute.nora';absolute.write_text(body.replace('Flat.wav',str(sample)))
 shim(a.nora,cwd,absolute,'abs-in-rel-out.wav')
 expected=(sinks/'pcm162.wav').read_bytes()
 assert (cwd/'abs-in-rel-out.wav').read_bytes()==expected
 for name in ('Alias.wav','Wrong.flac'):
  case=book/'case.nora';case.write_text(body.replace('Flat.wav',name))
  dst=sinks/(name+'.out.wav')
  shim(a.nora,cwd,case,dst)
  assert dst.read_bytes()==expected
 (cwd/'Scoped.nori').write_text('instrument 1 dynamics=recorded\nzone 60 60 60 1 127 Alias.wav\n')
 case=book/'case.nora';case.write_text(body.replace('Flat.wav','Alias.wav')+'instrument S Scoped.nori\nnote S 842 60 127\n')
 bad=sinks/'cannot-write.wav'
 shim(a.nora,cwd,case,bad,want='cannot read WAV input')
 assert not bad.exists()
 case.write_text(body.replace('Flat.wav','Pipe.wav'))
 shim(a.nora,cwd,case,bad,want='regular audio input file')
 assert not bad.exists()
 old=sha(sample)
 shim(a.nora,cwd,score,sample,want='cannot publish fresh output')
 assert sha(sample)==old
 already=sinks/'existing.wav';already.write_bytes(b'protected')
 shim(a.nora,cwd,score,already,want='cannot publish fresh output')
 assert already.read_bytes()==b'protected'
 float_wav(cwd/'Late.wav')
 late=book/'Late.nora';late.write_text('mix 48000 90000\nlayer Late.wav 0 1000 0 0\n')
 shim(a.nora,cwd,late,bad,want='NaN or infinity')
 assert not bad.exists()
 no_staged(sinks,cwd)
 return dict(consistent_outputs=controls,old_binary_compared=bool(a.before),
             direct_scope=7,late_invalid_pcm_left_no_target_or_stage=True)

def rain(a,root):
 sample=a.rainlight
 assert a.archive_sha==sha(sample/'Rainlight-Crossing.norie')
 live=sample/'Rainlight-Crossing.nora'
 before=sha(live)
 unpack=root/'cold';unpack.mkdir()
 outputs=root/'rolled';outputs.mkdir()
 shutil.copyfile(sample/'Rainlight-Crossing.norie',unpack/'Rainlight-Crossing.norie')
 result=mcp(a.nora,unpack,outputs,'library',{'action':'archive_import','name':'Rainlight-Crossing.norie'},write=True)
 assert not result['isError'],result
 installed=unpack/result['structuredContent']['directory']
 entry=installed/'Rainlight-Crossing.nora'
 assert sha(entry)==before
 a_wav=outputs/'CLI-source.wav'; b_wav=outputs/'CLI-cold.wav'
 direct=shim(a.nora,sample,live,a_wav)
 cold=shim(a.nora,installed,entry,b_wav)
 canonical,stats=scoped_render(a.nora,installed,outputs,entry.read_text(),'Cold')
 assert direct==cold==stats and direct['frames']==383040
 assert sha(a_wav)==sha(b_wav)==sha(canonical)==a.rainlight_sha
 if a.before:
  prior=outputs/'old-file.wav'
  assert 'session voice work limit exceeded' in shim(a.before,sample,live,prior,want='session voice work limit exceeded')
  assert not prior.exists()
 assert sha(live)==before
 no_staged(outputs)
 return dict(frames=383040,source_cold_and_canonical_sha256=sha(a_wav),old_refusal_demonstrated=bool(a.before))

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--nora',type=Path,required=True)
p.add_argument('--before',type=Path)
p.add_argument('--work',type=Path,required=True)
p.add_argument('--rainlight',type=Path)
p.add_argument('--rainlight-sha',default='6dd6de2a360d4767e7f2723fce781700d428e2a602436072f94f39aad82a4637')
p.add_argument('--archive-sha',default='97b548731361d702d7b4d244eac35ee4a03d5e5203d820a9ba077c991eceea4f')
a=p.parse_args()
a.nora=a.nora.resolve();a.before=a.before.resolve() if a.before else None
a.rainlight=a.rainlight.resolve() if a.rainlight else None
if a.before: assert sha(a.before)!=sha(a.nora), 'independent exact prior executable required'
with tempfile.TemporaryDirectory(dir=str(a.work.resolve()),prefix='streaming-cli-')as root:
 root=Path(root)
 print(json.dumps(dict(generated=generated(a,root),rainlight=rain(a,root) if a.rainlight else None),indent=2))

