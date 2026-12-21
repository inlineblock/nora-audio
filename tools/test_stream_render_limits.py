#!/usr/bin/env python3
"""Small generated native contract for trusted streamed work admission (not a stress test)."""
import argparse
from pathlib import Path
import hashlib
import json
import os
import subprocess
import tempfile
import wave

ENV='NORA_STREAM_RENDER_LIMITS'
TONE_FRAMES=128
LAYER='layer Tone.wav 64 1000 0 0\n'
FIT='mix 48000 1024\n'+LAYER
OVER='mix 48000 1025\n'+LAYER
REFUSE='render exceeds weighted processing budget'

def digest(b):
    return hashlib.sha256(b).hexdigest()

def wire(obj):
    return (json.dumps(obj,separators=(',',':'))+'\n').encode()

def config(value):
    env=os.environ.copy()
    env.pop(ENV,None)
    if value is not None:env[ENV]=value
    return env

def mcp(exe,assets,out,tool,*,policy=None,error=None,**arguments):
    init=wire({'jsonrpc':'2.0','id':0,'method':'initialize','params':{'protocolVersion':'2025-11-25'}})
    req=wire({'jsonrpc':'2.0','id':1,'method':'tools/call',
              'params':{'name':'nora_'+tool,'arguments':arguments}})
    p=subprocess.run([exe,'mcp','--assets',assets,'--outputs',out,'--writable-assets'],
        input=init+req,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=10,env=config(policy))
    rows=p.stdout.splitlines()
    assert len(rows)==2 and not p.stderr,p
    assert json.loads(rows[0])['id']==0 and json.loads(rows[1])['id']==1,p
    reply=json.loads(rows[1])
    if error:
        assert (reply.get('error') or reply['result'].get('isError')) and error in repr(reply),reply
        return None
    r=reply['result'];assert not r.get('isError'),r
    return r['structuredContent']

def good_wav(path):
    with wave.open(str(path),'rb') as f:
        assert (f.getframerate(),f.getnchannels(),f.getsampwidth(),f.getnframes())==(48000,2,2,1024)
        pcm=f.readframes(1024)
    assert len(pcm)==4096 and not any(pcm[:64*4]) and not any(pcm[(64+TONE_FRAMES)*4:])
    assert any(pcm[64*4:(64+TONE_FRAMES)*4]),path
    return digest(path.read_bytes())

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('nora',type=Path);p.add_argument('--stock',type=Path);p.add_argument('--work',type=Path)
    opt=p.parse_args();exe=opt.nora.resolve();stock=opt.stock.resolve() if opt.stock else None
    if stock:assert digest(stock.read_bytes())!=digest(exe.read_bytes())
    exact_units=4*(1024+TONE_FRAMES)
    cap=f'{exact_units}:{exact_units*2}:10000'
    with tempfile.TemporaryDirectory(prefix='nora-stream-limits-',dir=opt.work) as root:
        root=Path(root)
        a=root/'assets';o=root/'out';a.mkdir();o.mkdir()
        source_pcm=b''.join((((i*7)%23-11)*700).to_bytes(2,'little',signed=True) for i in range(TONE_FRAMES))
        clip=a/'Tone.wav'
        with wave.open(str(clip),'wb') as w:
            w.setparams((1,2,48000,0,'NONE','not compressed'))
            w.writeframes(source_pcm)
        source_before=digest(clip.read_bytes())
        call=lambda tool,**kwargs:mcp(exe,a,o,tool,**kwargs)
        default=call('preflight',recipe=FIT)
        stock_pcm=None
        if stock:
            assert default==mcp(stock,a,o,'preflight',recipe=FIT)
            baseline=mcp(stock,a,o,'eval',recipe=FIT)
            baseline_wav=o/baseline['artifact']
            stock_pcm=good_wav(baseline_wav)
            baseline_wav.unlink()
        assert 'weighted_work_units' not in default
        assert call('preflight',recipe=OVER)['frames']==1025
        proof=call('preflight',policy=cap,recipe=FIT)
        assert default['frame_visits']==1024+TONE_FRAMES,default
        expected={'weighted_work_units':exact_units,'render_job_work_limit':exact_units,
                  'render_process_work_limit':2*exact_units,'render_deadline_ms':10000}
        assert proof=={**default,**expected},proof
        call('preflight',policy=cap,recipe=OVER,error=REFUSE)
        call('eval',policy=cap,recipe=OVER,error=REFUSE)
        assert list(o.iterdir())==[]
        made=call('library',policy=cap,action='create',name='Score.nora',text=FIT)
        source=a/'Score.nora';assert source.read_text()==FIT
        rev=made['revision']
        before=call('library',policy=cap,action='get',name='Score.nora')
        assert before['revision']==rev
        call('library',policy=cap,action='replace',name='Score.nora',revision=rev,text=OVER,error=REFUSE)
        assert source.read_text()==FIT and call('library',policy=cap,action='get',name='Score.nora')==before
        call('library',policy=cap,action='create',name='Over.nora',text=OVER,error=REFUSE)
        assert not (a/'Over.nora').exists()
        named=call('eval',policy=cap,recipe_file='Score.nora')
        output=o/named['artifact'];wav=good_wav(output)
        assert output.parent==o and (stock_pcm is None or stock_pcm==wav)
        output.unlink()
        stems=call('eval',policy=cap,recipe_file='Score.nora',stems=['master'])
        output=o/stems['stems'][0]['artifact'];assert good_wav(output)==wav
        output.unlink()
        generate=subprocess.run([exe,'eval','Score.nora','--out',o/'Direct.wav'],cwd=a,env=config(cap),
            check=True,capture_output=True,timeout=10)
        assert not generate.stderr and good_wav(o/'Direct.wav')==wav
        (o/'Direct.wav').unlink()
        bad=subprocess.run([exe,'mcp','--assets',a,'--outputs',o],input=b'',
            capture_output=True,timeout=10,env=config('7000:6000:10000'))
        assert bad.returncode!=0 and b'invalid NORA_STREAM_RENDER_LIMITS' in bad.stderr+bad.stdout
        assert list(o.iterdir())==[]
        # Extra unknown option is a schema refusal, not an alternate host policy.
        call('eval',policy=cap,recipe=FIT,render_job_work_limit=5000,error='Unknown tool or invalid arguments')
        assert list(o.iterdir())==[] and digest(clip.read_bytes())==source_before
        assert call('library',policy=cap,action='get',name='Score.nora')==before
    print(json.dumps({'observed_host_policy':expected,'unconfigured_stock_metadata_same':bool(stock),
        'nonzero_stock_parity':stock_pcm is not None,
        'inclusive_exact':True,'scope_denials_no_output':True,'create_replace_same_cap':True,
        'same_wav_mcp_cli_stem_sha256':wav},sort_keys=True))

if __name__=='__main__':
    main()
