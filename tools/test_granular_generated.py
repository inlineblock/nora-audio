#!/usr/bin/env python3
"""Original generated native granular voice and cold archive regression.

Set NORA to the executable. Optional NORA_GRANULAR_BASELINE is a true
previous build; no recorded files or external tools are needed.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile
import wave

p=argparse.ArgumentParser()
p.add_argument('--nora',type=Path,default=os.getenv('NORA') or None)
p.add_argument('--prior',type=Path,default=os.getenv('NORA_GRANULAR_BASELINE') or None,help='Distinct pre-granular native predecessor')
p.add_argument('--work',type=Path)
a=p.parse_args()
if not a.nora:p.error('set NORA or pass --nora')
exe=a.nora.resolve()
if a.prior:assert a.prior.resolve()!=exe and a.prior.read_bytes()!=exe.read_bytes()
root=a.work.resolve() if a.work else Path(tempfile.gettempdir()).resolve()
assert root.is_dir()
R=48000
K=39
BASE=float(440*2**((K-69)/12))
NOTE=1200
HOLD=20400
RELEASE=4800
FRAMES=28601
CHANNELS=1
def sha(data):return hashlib.sha256(data).hexdigest()
def put(d,n,s): (d/n).write_text(s,encoding='utf8')
def pcm24(data):
    return b''.join((max(-8388608,min(8388607,round(x*8388608)))).to_bytes(3,'little',signed=True)for x in data)
def write(d,n,data):
    with wave.open(str(d/n),'wb') as f:
        f.setparams((1,3,R,0,'NONE','not compressed'))
        f.writeframes(data)
def wav_payload(path):
    with wave.open(str(path),'rb')as f:
        assert (f.getframerate(),f.getnchannels(),f.getsampwidth())==(R,1,3),path
        return f.readframes(f.getnframes())
def numeric(raw,left,right):
    return [int.from_bytes(raw[k:k+3],'little',signed=True)/8388608 for k in range(3*left,3*right,3)]
def peak_frequency(raw,left,right,expected):
    x=numeric(raw,left,right)
    y=[v*(.5-.5*math.cos(2*math.pi*i/(len(x)-1)))for i,v in enumerate(x)]
    def power(f):
        z=2*math.cos(2*math.pi*f/R)
        a0=a1=0.
        for v in y:
            h=v+z*a0-a1
            a1,a0=a0,h
        return a0*a0+a1*a1-z*a0*a1
    bins=[expected*2**(k/1200)for k in range(-42,43,2)]
    levels=[power(f)for f in bins]
    best=max(range(len(bins)),key=levels.__getitem__)
    f=bins[best]
    if 0<best<len(levels)-1:
        l,m,h=levels[best-1:best+2]
        correction=.5*(l-h)/(l-2*m+h) if l-2*m+h else 0.
        f*=2**(correction*2/1200)
    return f,1200*math.log2(f/expected)

wire=lambda row:(json.dumps(row,separators=(',',':'))+'\n').encode()
trace=[]
def mcp(root,out,method,*,expected=None,tool=exe,**kwargs):
    init=dict(jsonrpc='2.0',id=0,method='initialize',params={'protocolVersion':'2025-11-25'})
    req=dict(jsonrpc='2.0',id=1,method='tools/call',
             params=dict(name='nora_'+method,arguments=kwargs))
    b=wire(req)
    got=sp.check_output([tool,'mcp','--assets',root,'--outputs',out,'--writable-assets'],input=wire(init)+b,timeout=25)
    lines=got.splitlines()
    assert len(lines)==2 and json.loads(lines[0])['id']==0
    result=json.loads(lines[1])['result']
    trace.append({'tool':method,'request_bytes':len(b),'reply_bytes':len(lines[1])+1})
    if expected:
        assert result.get('isError') and expected in repr(result).lower(),result
        return result
    assert not result.get('isError'),result
    return result['structuredContent']

def sample(d):
    # Original generated root with independently moving partial mix.
    tone=[]; guard=[]
    for i in range(30000):
        phase=2*math.pi*BASE*i/R
        color=.10+.04*math.sin(2*math.pi*i/12000)
        tone.append(.35*math.sin(phase)+color*math.sin(phase*2+.5))
    for i in range(4200):
        guard.append(.13*math.sin(2*math.pi*211*i/R)*math.exp(-i/1700))
    write(d,'Tone.wav',pcm24(tone));write(d,'Guard.wav',pcm24(guard))
    return BASE,'CC0-1.0 Original generated sample; no externally sourced audio'

voices={
 'Fixed':(0,0),
 'Forward':(430,6),
 'Reverse':(-430,7),
 'Cloud':(820,24),
}
def spec(name,source='Tone.wav'):
    r,j=voices[name]
    return ('instrument 1\n'
    f'voice granular source={source} root={K} in=2048 out=28000 grain_ms=80 hop_ms=20 scan_milli={r} scatter_ms={j} '
    'low=24 high=72 attack_ms=4 decay_ms=40 sustain_milli=800 release_ms=100 seed=9001\n')
def score(name,key,frames=FRAMES,contours='',pattern=False):
    h=f'mix 48000 {frames}\nbus Dry master\nbus Grain master\ninstrument g {name}.nori\nlayer Guard.wav 360 640 -100 0 bus=Dry\n'
    if pattern:return h+'clock 480\ntempo 0 60\npattern g Notes.norn tick=0 bus=Grain\n'
    return h+f'note g {NOTE} {key} 100 duration={HOLD} bus=Grain{contours}\n'
def eval_grain(root,out,recipe):
    r=mcp(root,out,'eval',recipe=recipe,format='pcm24',channels=1,stems=['master','Dry','Grain'])
    data={}
    for z in r['stems']:
        path=out/z['artifact'];data[z['bus']]=wav_payload(path);path.unlink()
    return data

with tempfile.TemporaryDirectory(prefix='nora-granular-native-proof-',dir=str(root))as rd:
    d=Path(rd); assets=d/'assets';out=d/'out';fresh=d/'fresh'
    for folder in (assets,out,fresh):folder.mkdir()
    source_f0,credits=sample(assets)
    for name in voices:put(assets,name+'.nori',spec(name))
    put(assets,'Notes.norn','pattern 1 480\nnote 12 39 100 204\n')
    put(assets,'Invalid.nori',spec('Fixed','../Tone.wav'))
    if a.prior:
        mcp(assets,out,'preflight',recipe=score('Fixed',39),tool=a.prior.resolve(),
            expected="voice must be pluck, sub, harmonic, fm or wavetable")
    mcp(assets,out,'preflight',recipe=score('Invalid',39),expected='scoped .wav basename')
    # Wrong declared pitch only becomes provable when the sample body is
    # read. Header-only plan passes, and a refused actual render publishes
    # no sound. Test both a high mismatch and an aliased lower octave.
    write(assets,'Silent.wav',bytes(30000*3))
    lost=set(out.iterdir())
    for label,declaration,why in (
        ('WrongRoot',spec('Fixed').replace('root=39','root=51'),'does not match declared pitched root'),
        ('WrongOctave',spec('Fixed').replace('root=39','root=27'),'repeats at a shorter period'),
        ('Silent',spec('Fixed','Silent.wav'),'no reliable pitched phase'),
    ):
        put(assets,label+'.nori',declaration)
        h=mcp(assets,out,'preflight',recipe=score(label,39))
        assert h['ok'] and not h['pcm_checked'],h
        mcp(assets,out,'eval',recipe=score(label,39),format='pcm24',channels=1,expected=why)
        assert set(out.iterdir())==lost
    one=mcp(assets,out,'preflight',recipe=score('Forward',39))
    assert one['ok'] and one['assets']==2 and not one['pcm_checked'],one
    two=mcp(assets,out,'preflight',recipe=score('Forward',39)+
        'instrument second Reverse.nori\nnote second 2300 39 100 duration=12000 bus=Grain\n')
    assert two['ok'] and two['assets']==one['assets'] and two['input_read_bytes_est']==one['input_read_bytes_est']
    assert two['voice_work_units']>one['voice_work_units']
    rows={};roots={};tested={}
    for mode in voices:
        for note in (39,51):
            output=eval_grain(assets,out,score(mode,note))
            x=output['Grain']; assert len(x)==FRAMES*3
            f0,cents=peak_frequency(x,NOTE+6000,NOTE+17800,source_f0*2**((note-K)/12))
            assert abs(cents)<20,(mode,note,f0,cents)
            assert any(x[(NOTE+HOLD-400)*3:(NOTE+HOLD)*3])
            assert any(x[(NOTE+HOLD+1000)*3:(NOTE+HOLD+2600)*3])
            assert not any(x[(NOTE+HOLD+RELEASE)*3:])
            if roots:assert output['Dry']==next(iter(roots.values()))['Dry']
            z=eval_grain(assets,out,score(mode,note,frames=15733))
            assert all(y==output[k][:len(y)]for k,y in z.items()),(mode,note,'export prefix')
            rows[f'{mode}:{note}']={'f0':f0,'abs_cents':abs(cents),'dry_sha':sha(output['Dry']),'voice_sha':sha(x),'prefix_exact':True}
            roots[mode,note]=output
    assert len({rows[f'{mode}:39']['voice_sha'] for mode in voices})==4
    assert eval_grain(assets,out,score('Forward',39,pattern=True))==roots['Forward',39]
    # Direct CLI goes through the same source and note clocks. Read the
    # same width/channel payload as the independent tool-path outputs.
    put(assets,'Direct-Grain.nora',score('Forward',39,pattern=True))
    direct=out/'Direct-Grain.wav'
    sp.run([exe,'eval','Direct-Grain.nora','--out',direct,'--format','pcm24','--channels','1'],
           cwd=assets,capture_output=True,check=True,timeout=15)
    assert wav_payload(direct)==roots['Forward',39]['master']
    if a.prior:
        dry=f'mix 48000 {FRAMES}\nbus Dry master\nlayer Guard.wav 360 640 -100 0 bus=Dry\n'
        old=mcp(assets,out,'eval',tool=a.prior.resolve(),recipe=dry,format='pcm24',channels=1,stems=['Dry'])
        old_dry=old['stems'][0]
        assert old_dry['bus']=='Dry' and wav_payload(out/old_dry['artifact'])==roots['Forward',39]['Dry']
    later=eval_grain(assets,out,score('Forward',39,contours=' bend=0:0,60:125,100:0 amp=0:600,50:1000,100:900'))
    assert later['Grain']!=roots['Forward',39]['Grain'] and later['Dry']==roots['Forward',39]['Dry']
    clipped=eval_grain(assets,out,score('Forward',39,frames=15733,contours=' bend=0:0,60:125,100:0 amp=0:600,50:1000,100:900'))
    assert all(y==later[k][:len(y)]for k,y in clipped.items())
    batch=mcp(assets,out,'batch',recipes=[score('Forward',39),score('Reverse',39)],channels=1,format='pcm24')
    for name,record in zip(('Forward','Reverse'),batch['takes']):
        assert wav_payload(out/record['artifact'])==roots[name,39]['master'],record
    # The same sample dependency is available after cold import;
    # this is source authoring, not replaying an embedded earlier master.
    put(assets,'GrainStudy.nora',score('Forward',39,pattern=True))
    items=['sample Tone.wav '+credits,'sample Guard.wav '+credits,
           'instrument Forward.nori','pattern Notes.norn','song GrainStudy.nora Pitched grain source study']
    text='project 2 GrainStudy 1.0.0 GrainStudy.nora\n'+'\n'.join(sorted(items,key=lambda r:r.split()[1].lower()))+'\n'
    mcp(assets,out,'library',action='archive_create',name='GrainStudy.norie',text=text)
    shutil.copyfile(assets/'GrainStudy.norie',fresh/'GrainStudy.norie')
    opened=mcp(fresh,out,'library',action='archive_import',name='GrainStudy.norie')
    rest=fresh/opened['directory']
    for name in ('Tone.wav','Guard.wav','Forward.nori','Notes.norn','GrainStudy.nora'):
        assert sha((rest/name).read_bytes())==sha((assets/name).read_bytes())
    assert eval_grain(rest,out,score('Forward',39,pattern=True))==roots['Forward',39]
    result={'candidate_sha256':sha(exe.read_bytes()),'original_generated_assets_only':True,
            'source_bytes_sha256':sha((assets/'Tone.wav').read_bytes()),'same_prepared_source_charge':one['input_read_bytes_est'],
            'one_exact_renderer_clock':True,'rendered_note_early_and_release':True,'preserved_other_recorded_pcm':True,
            'cold_project_cli_and_dense_batch_equal':True,'wire':trace,'pitch_bend_and_amplitude_prefix_equal':True,'pitch_and_scan':rows,
            'subjective_listening_verified':False}
    print(json.dumps(result,indent=2,sort_keys=True))
