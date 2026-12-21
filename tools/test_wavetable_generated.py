#!/usr/bin/env python3
"""Run generated native wavetable regressions with the specified Nora binary."""
from pathlib import Path
import argparse, hashlib, json, math, os, shutil, subprocess as sp, tempfile, time, wave

A=argparse.ArgumentParser()
A.add_argument('work',type=Path,nargs='?')
A.add_argument('--nora',type=Path,default=Path(os.environ.get('NORA','nora')))
A.add_argument('--legacy',type=Path)
A.add_argument('--with-section-takes',action='store_true')
A.add_argument('--keep-spool',action='store_true')
args=A.parse_args()
owned=tempfile.TemporaryDirectory(prefix='nora-wavetable-generated-') if args.work is None else None
out=(Path(owned.name) if owned is not None else args.work.resolve())/'case'
out.mkdir(exist_ok=False,parents=True)
assets=out/'assets';outputs=out/'outputs';fresh=out/'fresh'
for p in (assets,outputs,fresh):p.mkdir()
rate=48000
frames=86400;gate=67200;tail=5760;note_on=1500
cycle=128
key=39
f0=440*2**((key-69)/12)
sha=lambda b:hashlib.sha256(b.read_bytes()).hexdigest()
text=lambda p,s:p.write_text(s,encoding='utf8')
def int24(x):return min(8388607,max(-8388608,round(x*8388608))).to_bytes(3,'little',signed=True)
def wav(path,pts,channels=1):
    with wave.open(str(path),'wb') as w:
        w.setnchannels(channels);w.setsampwidth(3);w.setframerate(rate)
        w.writeframes(b''.join(map(int24,pts)))
def pcm(path,expected_rate=rate):
    with wave.open(str(path),'rb') as w:
        assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(1,3,expected_rate)
        return w.readframes(w.getnframes())
def audio(raw,left,right):
    return [int.from_bytes(raw[j:j+3],'little',signed=True)/8388608.0 for j in range(left*3,right*3,3)]
def q24(x,period,shift=0):
    return sum(v*complex(math.cos(-2*math.pi*(i+shift)/period),math.sin(-2*math.pi*(i+shift)/period)) for i,v in enumerate(x))
def measure(buf,age,count):
    samples=audio(buf,note_on+age,note_on+age+count)
    weighted=[x*(.5-.5*math.cos(2*math.pi*i/(count-1))) for i,x in enumerate(samples)]
    freq=max((f0+i/20 for i in range(-90,91)),key=lambda fq:abs(q24(weighted,rate/fq)))
    ratio=abs(q24(weighted,rate/(2*freq)))/max(1e-9,abs(q24(weighted,rate/freq)))
    return freq,ratio
points=[.40*(math.sin(2*math.pi*i/cycle)+a*math.sin(4*math.pi*i/cycle+.35))
        for a in (.80,.22)for i in range(cycle)]
groove='Groove.wav'
wav(assets/groove,(.2*math.exp(-i/15000)*math.sin(2*math.pi*181*i/rate)for i in range(40000)))
expected_a,expected_b=.80,.22
rights='software-generated test signals only'
wav(assets/'Color.wav',points)
wav(assets/'Broken.wav',points[:-2]) # odd PCM24 RIFF padding is not this shape control
wav(assets/'Stereo.wav',points,2)
text(assets/'Back.norn','pattern 1 480\nnote 15 39 108 672\n')
base='instrument 1\nvoice wavetable table={file} cycle=128 morph={morph} low=24 high=84 attack_ms=9 decay_ms=100 sustain_milli=720 release_ms=120\n'
score_template='mix 48000 {frames}\nclock 480\ntempo 0 60\nbus Plain master\nbus Color master\ninstrument w {label}.nori\nlayer {groove} 0 650 0 0 resample bus=Plain\npattern w Back.norn tick=0 bus=Color\n'
for name,coord,file in (('Forward','0:1000','Color.wav'),('Reverse','1000:0','Color.wav'),
                        ('Early','0:0','Color.wav'),('Late','1000:1000','Color.wav'),
                        ('InvalidShape','0:1000','Broken.wav'),('InvalidChannels','0:1000','Stereo.wav'),
                        ('WrongPath','0:1000','../Color.wav')):
    text(assets/(name+'.nori'),base.format(file=file,morph=coord))
    text(assets/(name+'.nora'),score_template.format(frames=frames,label=name,groove=groove))
derivative=original='CC0-1.0 Original generated test signal'
rows=[
    'pattern Back.norn','sample Color.wav '+derivative,'instrument Forward.nori',
    'song Forward.nora Generated Proposed waveform morph',
    'sample '+groove+' '+original,'instrument Reverse.nori','song Reverse.nora Generated Reverse waveform morph',
]
manifest='project 2 Wave-Test 1.0.0 Forward.nora\n'+'\n'.join(sorted(rows,key=lambda x:x.split()[1].lower()))+'\n'
text(assets/'Manifest.txt',manifest)
preparation=dict(table_sha256=sha(assets/'Color.wav'),source_sha256=sha(assets/groove),declared_row_frames=cycle,rights=rights,
    expected_static_ratios=[expected_a,expected_b],expected_clock=rate,expected_note_on=note_on,expected_note_off=note_on+gate)
text(out/'Input.json',json.dumps(preparation,indent=2)+'\n')
nora=args.nora.resolve();trace=[]
def call(root,method,*,expect=True,exe=nora,**arguments):
    init=dict(jsonrpc='2.0',id=0,method='initialize',params=dict(protocolVersion='2025-11-25'))
    req=dict(jsonrpc='2.0',id=1,method='tools/call',params=dict(name='nora_'+method,arguments=arguments))
    wire=lambda z:(json.dumps(z,separators=(',',':'))+'\n').encode()
    start=time.monotonic()
    stream=sp.check_output([exe,'mcp','--assets',root,'--outputs',outputs,'--writable-assets'],
        input=wire(init)+wire(req),timeout=30)
    row=stream.splitlines()[-1];res=json.loads(row)['result']
    assert expect!=res.get('isError',False),res
    trace.append(dict(method=method,request_bytes=len(wire(req)),reply_bytes=len(row)+1,milliseconds=(time.monotonic()-start)*1000))
    return res['structuredContent']
buses=['master','Plain','Color']
def collect(rows):
    raw={v['bus']:pcm(outputs/v['artifact']) for v in rows}
    if not args.keep_spool:
        for name in {v['artifact'] for v in rows}:
            (outputs/name).unlink()
    return raw
def render(root,name,recipe=None):
    recipe=(root/(name+'.nora')).read_text() if recipe is None else recipe
    mapped=call(root,'eval',recipe=recipe,channels=1,format='pcm24',stems=buses)
    assert [item['bus']for item in mapped['stems']]==buses
    return collect(mapped['stems'])
for trial in ('InvalidShape','InvalidChannels','WrongPath'):
    rejected=call(assets,'preflight',recipe=(assets/(trial+'.nora')).read_text(),expect=False)
    signals={'InvalidShape':'complete power-of-two cycles','InvalidChannels':'must be mono','WrongPath':'scoped .wav basename'}
    assert signals[trial] in repr(rejected).lower(),rejected
for name in ('Forward','Reverse'):
    r=call(assets,'preflight',recipe=(assets/(name+'.nora')).read_text(),stems=buses)
    assert r['ok']
takes={name:render(assets,name)for name in ('Forward','Reverse','Early','Late')}
old={'activity':[]}
for n,take in takes.items():
    assert len(take['Color'])==frames*3
    assert take['Plain']==takes['Early']['Plain']
    assert take['master'][:note_on*3]==takes['Early']['master'][:note_on*3]
    cutoff=(note_on+gate+tail)*3
    assert any(take['Color'][cutoff-1400:cutoff-260]) and not any(take['Color'][cutoff:])
    left=measure(take['Color'],5000,12000);right=measure(take['Color'],48000,12000)
    for hz,rel in (left,right):
        assert abs(1200*math.log2(hz/f0))<4,(n,hz,f0)
    old['activity'].append(dict(name=n,whole_color_sha=hashlib.sha256(take['Color']).hexdigest(),zones=[left,right]))
test={x['name']:x['zones']for x in old['activity']}
assert abs(test['Early'][0][1]-expected_a)<.02 and abs(test['Late'][0][1]-expected_b)<.02
assert test['Forward'][0][1]>test['Forward'][1][1]+.20
assert test['Reverse'][0][1]<test['Reverse'][1][1]-.20
# A source harmonic outside the selected band may not fold into an alias.
text(assets/'High.nori',base.format(file='Color.wav',morph='0:0').replace('high=84','high=96'))
small='mix 8000 8000\ninstrument H High.nori\nnote H 0 96 110 duration=6500\n'
high=call(assets,'eval',recipe=small,channels=1,format='pcm24')
hi_raw=pcm(outputs/high['artifact'],8000)
hz_high=440*2**((96-69)/12)
win=audio(hi_raw,1600,5600)
x=[v*(.5-.5*math.cos(2*math.pi*i/(len(win)-1))) for i,v in enumerate(win)]
fold=abs(q24(x,8000/(8000-2*hz_high)))/abs(q24(x,8000/hz_high))
assert fold<.002,fold
call(assets,'preflight',recipe=small.replace('duration=6500','duration=6500 bend=0:0,100:1200'),expect=False)
old['high_note_folded_H2_over_carrier']=fold
scored=(assets/'Forward.nora').read_text()
denser=outputs/'Dense-Parity.wav'
sp.run([nora,'eval','Forward.nora','--out',denser,'--format','pcm24','--channels','1'],
       cwd=assets,check=True,capture_output=True,timeout=30)
assert pcm(denser)==takes['Forward']['master']
def clock_routes(recipe,terminal_bend='',terminal_amp=''):
    bare='\n'.join(x for x in recipe.splitlines() if not x.startswith(('clock ','tempo ','pattern ')))+'\n'
    return {
      'direct':bare+'note w 1500 39 108 duration=67200 bus=Color'+terminal_bend+terminal_amp+'\n',
      'literal':bare+'pattern w Back.norn 0 60 bus=Color\n',
      'score':recipe,
    }
def crop(recipe,n): return recipe.replace('mix 48000 86400','mix 48000 '+str(n),1)
routes=clock_routes(scored)
clock_metrics=[]
for route,recipe in routes.items():
    whole=takes['Forward'] if route=='score' else render(assets,route,recipe)
    assert whole==takes['Forward']
    for short in (48001,71501):  # in the hold and in the finite release
        small=render(assets,route,crop(recipe,short))
        diffs={}
        for b in buses:
            ref=whole[b][:3*short]
            delta=[i//3 for i in range(0,3*short,3) if ref[i:i+3]!=small[b][i:i+3]]
            diffs[b]=(len(delta),delta[:1])
        clock_metrics.append(dict(route=route,output_frames=short,bus_differences=diffs))
        assert diffs['Plain'][0]==0
        assert not any(v[0] for v in diffs.values()),(route,short,diffs)
old['clock_metrics']=clock_metrics
# A very long authored gate must not reserve any extra rendered frames
# or source data when the final export never reaches the tail.
ordinary=(assets/'Back.norn').read_text()
budget_keys=('assets','input_read_bytes_est','decoded_audio_bytes_est',
             'frame_visits','voice_work_units','voice_bytes_peak_est','q20_bus_bytes_upper')
for route in ('literal','score'):
    limited=crop(routes[route],48001)
    plain=call(assets,'preflight',recipe=limited)
    text(assets/'Back.norn',ordinary.replace('108 672','108 99999999'))
    enormous=call(assets,'preflight',recipe=limited)
    assert [plain[k]for k in budget_keys]==[enormous[k] for k in budget_keys],(route,plain,enormous)
    text(assets/'Back.norn',ordinary)
# Expressive variants must use the same authored clock for morph, pitch,
# and amplitude, without moving the actual key-off or extending the export.
expressive=' bend=0:0,40:70,100:0 amp=0:1000,50:700,100:1000'
text(assets/'Back.norn',ordinary.rstrip()+expressive+'\n')
expr=clock_routes(scored,' bend=0:0,40:70,100:0',' amp=0:1000,50:700,100:1000')
for route,expr_recipe in expr.items():
    full=render(assets,route,expr_recipe)
    shortened=render(assets,route,crop(expr_recipe,48001))
    assert full['Color']!=takes['Forward']['Color']
    assert all(shortened[b]==full[b][:3*48001]for b in buses),(route,'expressive prefix')
text(assets/'Back.norn',ordinary)
if args.with_section_takes:
    common='section Colors ppq=480 tick=0 end_tick=687\ntake Colors Chosen Back.norn\ntake Colors Wrong Out-Of-Section.norn\nselect Colors Chosen\n'
    text(assets/'Out-Of-Section.norn',ordinary.replace('108 672','108 673'))
    for route in ('literal','score'):
        setup,placement=routes[route].rstrip().rsplit('\n',1)
        chosen=setup+'\n'+common+placement.replace('Back.norn','take=Colors')+'\n'
        full=render(assets,route,chosen)
        assert full==takes['Forward']
        # Sections must themselves fit inside the source recipe. A crop
        # inside the declared section is correctly rejected; a shorter mix
        # that keeps the section but crops release preserves the audio prefix.
        cut_before_boundary=call(assets,'preflight',recipe=crop(chosen,48001),expect=False)
        assert 'take section must span at least one frame inside the mix' in repr(cut_before_boundary).lower(),cut_before_boundary
        brief=render(assets,route,crop(chosen,71501))
        assert all(brief[b]==full[b][:3*71501]for b in buses),(route,'chosen section prefix')
        invalid=call(assets,'preflight',recipe=chosen.replace('select Colors Chosen','select Colors Wrong'),expect=False)
        assert 'section' in repr(invalid).lower(),invalid
    old['section_clock_unchanged']=True

# Protect all published single-voice/sampled controls on the exact old ELF.
# These are dry comparisons to the *sanctioned prior binary*, never candidate to itself.
if args.legacy:
    legacy=args.legacy.resolve()
    for label,declaration in (
        ('Sample',f'zone 36 43 39 1 127 {groove}'),
        ('Sub','voice sub low=24 high=84 attack_ms=9 decay_ms=720 variation=300 seed=12345'),
        ('Harmonic','voice harmonic partials=1:1000,2:410 low=24 high=84'),
        ('FM','voice fm ratio_milli=1500 index_milli=800 low=24 high=84'),
    ):
        filename=label+'-protected.nori'
        text(assets/filename,'instrument 1\n'+declaration+'\n')
        for route,recipe in routes.items():
            recipe=recipe.replace('Forward.nori',filename)
            for r in (recipe,crop(recipe,48001),crop(recipe,71501)):
                got=call(assets,'eval',recipe=r,channels=1,format='pcm24',stems=buses)
                control=call(assets,'eval',recipe=r,channels=1,format='pcm24',stems=buses,exe=legacy)
                assert collect(got['stems'])==collect(control['stems']),(label,route,r)
    old['legacy_source_control_elf']=sha(legacy)
# Same backing did not admit extra events: score path still rejects a note beyond the output.
text(assets/'Back.norn','pattern 1 480\nnote 15 39 108 672\nnote 900 39 108 120\n')
for route,recipe in routes.items():
    if route!='direct':
        failure=call(assets,'preflight',recipe=crop(recipe,48001),expect=False)
        assert 'start frame outside mix' in repr(failure).lower(),failure
text(assets/'Back.norn','pattern 1 480\nnote 15 39 108 672\n')
call(assets,'library',action='archive_create',name='Wave-Test.norie',text=manifest)
shutil.copyfile(assets/'Wave-Test.norie',fresh/'Wave-Test.norie')
r=call(fresh,'library',action='archive_import',name='Wave-Test.norie')
opened=fresh/r['directory']
for s in ('Color.wav',groove):
    assert sha(opened/s)==sha(assets/s)
for arm in ('Forward','Reverse'):
    assert render(opened,arm)==takes[arm]
old.update(archive_replay_exact=True,native_binary_sha=sha(nora),sources=preparation,wire=trace)
text(out/'Native.json',json.dumps(old,indent=2)+'\n')
print(json.dumps(old,indent=2))
