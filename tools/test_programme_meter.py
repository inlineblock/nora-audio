#!/usr/bin/env python3
"""Generated whole-programme meter regression (NORA; optional NORA_BASELINE)."""
from pathlib import Path
import hashlib,json,math,os,select,struct,subprocess as sp,sys,tempfile,time
from make_public_fixtures import mono16_flac

new = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ["NORA"]).resolve()
old_path = sys.argv[2] if len(sys.argv) > 2 else os.getenv("NORA_BASELINE")
old = Path(old_path).resolve() if old_path else None
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while True:
            x=f.read(65536)
            if not x:break
            h.update(x)
    return h.hexdigest()

def req(i,tool,kw):
    return {'id':i,'jsonrpc':'2.0','method':'tools/call','params':{'name':'nora_'+tool,'arguments':kw}}
def line(x):return (json.dumps(x,separators=(',',':'))+'\n').encode()
init={'id':0,'jsonrpc':'2.0','method':'initialize','params':{'protocolVersion':'2025-11-25'}}
def env(exe,a,o):return [str(exe),'mcp','--assets',str(a),'--outputs',str(o),'--writable-assets']
def rpc(exe,a,o,tool,kw,err=None):
    p=sp.run(env(exe,a,o),input=line(init)+line(req(7,tool,kw)),capture_output=True,check=True,timeout=90)
    result=json.loads(p.stdout.splitlines()[-1])['result']
    if err:
        assert result.get('isError') and err in str(result),result
        return
    assert not result.get('isError'),result
    return result['structuredContent']
def measure(exe,a,o,name,start=None,count=None,meters=True,bins=17,rail=8,kind='asset'):
    args={kind:name,'meters':meters,'bins':bins,'rail_limit':rail}
    if start is not None:args.update(start_frame=start,frame_count=count)
    return rpc(exe,a,o,'analyze',args)
def write_wave(path,rate,ch,kind,count,samples):
    tag,bits = {'16':(1,16),'24':(1,24),'32':(3,32)}[kind]
    width=bits//8;size=count*ch*width
    with path.open('wb') as f:
        f.write(struct.pack('<4sI4s4sIHHIIHH4sI',b'RIFF',36+size+(size&1),b'WAVE',b'fmt ',16,tag,ch,rate,rate*ch*width,ch*width,bits,b'data',size))
        for base in range(0,count,8192):
            q=bytearray()
            for at in range(base,min(count,base+8192)):
                for c in range(ch):
                    v=samples(at,c)
                    if kind=='32':q.extend(struct.pack('<f',v))
                    else:q.extend(int(v).to_bytes(width,'little',signed=True))
            f.write(q)
        if size&1:f.write(b"\0")
def cancellation(exe,a,o,target):
    previous=set(o.iterdir())
    p=sp.Popen(env(exe,a,o),stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.PIPE,bufsize=0)
    short="mix 48000 10000\ninstrument Test Ordered.nori\nnote Test 0 48 100 duration=8000\n"
    spec={"id":22}
    try:
        p.stdin.write(line(init))
        assert select.select([p.stdout],[],[],8)[0]
        assert json.loads(p.stdout.readline())['id']==0
        p.stdin.write(line(req(23,'analyze',{'asset':target.name,'meters':True,'bins':0,'rail_limit':0})))
        until=time.monotonic()+8
        fd=Path('/proc')/str(p.pid)/'fd';observed=False
        while time.monotonic()<until:
            for f in fd.iterdir():
                try:match=os.readlink(f)==str(target)
                except FileNotFoundError:continue
                if match:observed=True;break
            if observed:break
            time.sleep(.001)
        assert observed,'long programme reader did not start'
        t=time.monotonic()
        p.stdin.write(line(req(22,'spec',{})))
        assert select.select([p.stdout],[],[],10)[0]
        frame=json.loads(p.stdout.readline())
        assert frame['id']==22 and not frame['result']['isError'], ('metadata did not bypass running analysis',frame['id'])
        metadata_ms=round((time.monotonic()-t)*1000,3)
        # A real library write must not cross whichever scoped readers are
        # already running. A second queued writer can still be canceled.
        voice='instrument 1\nvoice sub\n'
        pending=line(req(24,'library',{'action':'create','name':'Ordered.nori','text':voice})) + line(req(25,'library',{'action':'create','name':'Never.nori','text':voice}))
        p.stdin.write(pending)
        assert not (a/'Ordered.nori').exists()
        p.stdin.write(line({'jsonrpc':'2.0','method':'notifications/cancelled','params':{'requestId':25,'reason':'cancel queued library write'}}))
        p.stdin.write(line({'jsonrpc':'2.0','method':'notifications/cancelled','params':{'requestId':23,'reason':'stop actual running analysis'}}))
        p.stdin.write(line(req(26,'eval',{'recipe':short,'output':'AfterBarrier.wav'})))
        p.stdin.write(line(req(27,'analyze',{'asset':target.name,'start_frame':0,'frame_count':8000,'meters':True})))
        out,err=p.communicate(timeout=20)
        parsed=list(map(json.loads,out.splitlines()))
        ids=[q['id'] for q in parsed]
        rows={q['id']:q.get('result') for q in parsed}
        assert p.returncode==0 and set(ids)=={24,26,27} and ids.index(24)<ids.index(26), (ids,err)
        assert all(not rows[k]['isError'] for k in ids), rows
        assert (a/'Ordered.nori').read_text()==voice and not (a/'Never.nori').exists()
        output=rows[26]['structuredContent']
        assert output['artifact']=='AfterBarrier.wav'
        stage_id=output['handle'].removeprefix('nora-output:')
        assert len(stage_id)==32
        physical=o/('nora-render-'+stage_id+'.wav')
        alias=o/'AfterBarrier.wav'
        assert set(o.iterdir())-previous=={physical,alias} and os.path.samefile(physical,alias)
        assert rows[27]['structuredContent']['frames']==8000
        return dict(metadata_ms=metadata_ms,active_analysis_cancelled_without_reply=True,queued_write_cancelled=True,
                    ordered_library_then_named_render=True,connection_reuse_frames=8000,observed_ids=ids)
    except BaseException:
        p.kill();p.communicate()
        raise

with tempfile.TemporaryDirectory(prefix='nora-programme-gate-') as tmp:
    p=Path(tmp);a=p/'inputs';o=p/'outputs';a.mkdir();o.mkdir()
    report={'candidate':sha(new),'stock':sha(old) if old else None,'baseline_compared': old is not None,'short_cases':[]}
    for rate,ch,kind,frames,name in [
        (48000,2,'16',63991,'short-rail'),(96000,1,'24',127031,'short-96k'),
        (44100,2,'24',87304,'short-44k'),(48000,2,'32',66091,'float-hot'),
        (48000,1,'16',0,'empty'),(48000,2,'16',19201,'silent-near-hop')]:
        def signal(i,c):
            if name.startswith(('empty','silent')):return 0
            val=math.sin(2*math.pi*(239+c*51)*i/rate)*(.30 if i%31000<26000 else .01)
            if kind=='32':return 1536.212646484375 if i==17377 and c==1 else val
            if i in (8190,8191,8192,frames-1) and c==ch-1:return -2**(int(kind)-1)
            return round(val*(2**(int(kind)-1)-1))
        path=a/(name+'.wav');write_wave(path,rate,ch,kind,frames,signal)
        first=measure(new,a,o,path.name)
        assert first['frames']==frames and first['rate']==rate
        if old:
            second=measure(old,a,o,path.name)
            assert first==second,(name,first,second)
        if old and frames>18000:
            lo=measure(new,a,o,path.name,7911,min(frames-7911,18437))
            eo=measure(old,a,o,path.name,7911,min(frames-7911,18437))
            assert lo==eo,(name,lo,eo)
        report['short_cases'].append(dict(name=name,frames=frames,meters=first['meters']))
    # 480,000 old inclusive, 480,001 old overflow. Identical attached tone
    # is deliberately quiet early and loud later: means cannot replace gating.
    path=a/'TwoLevels.wav'
    repeat=[round(math.sin(i*2*math.pi/48)*2300) for i in range(48)]
    def tone(i,c):return repeat[i%48]//60 if i<220000 else repeat[i%48]
    write_wave(path,48000,1,'16',500000,tone)
    first=measure(new,a,o,path.name,0,480000)
    if old:
        assert first==measure(old,a,o,path.name,0,480000)
        assert 'error' in measure(old,a,o,path.name,0,480001)['meters']
    p1=measure(new,a,o,path.name,0,480001)
    assert first['meters']['loudness']==p1['meters']['loudness']
    assert abs(first['meters']['true_peak']['dbtp']-p1['meters']['true_peak']['dbtp'])<.01
    assert p1['meters']['loudness']['complete_blocks']==97
    assert measure(new,a,o,path.name,0,480001,False)['meters'] is None
    rpc(new,a,o,'analyze',{'asset':path.name,'start_frame':499999,'frame_count':2,'meters':True},err='window outside WAV frame range')


    # Original generated verbatim FLAC and WAV must agree without an external codec.
    samples=[repeat[i % 48] * (1 if i % 177 < 110 else -1) for i in range(12288)]
    flac=a/'Tone.flac'
    wav=a/'Tone.wav'
    mono16_flac(flac,samples)
    write_wave(wav,48000,1,'16',len(samples),lambda i,c:samples[i])
    assert measure(new,a,o,flac.name)==measure(new,a,o,wav.name)

    # An exact repeated-stereo tone gives a measurable short/long operating
    # point. It is built in scratch from 0.1s payload (no bundled recording).
    long=a/'Long.wav'
    hop=4800
    well=struct.pack('<'+str(2*hop)+'h',*(repeat[i%48] for i in range(2*hop)))
    cycles=1000
    size=cycles*len(well)
    with long.open('wb') as f:
        f.write(struct.pack('<4sI4s4sIHHIIHH4sI',b'RIFF',36+size,b'WAVE',b'fmt ',16,1,2,48000,192000,4,16,b'data',size))
        for _ in range(cycles):
            f.write(well)
    span=measure(new,a,o,long.name,0,480000,bins=0,rail=0)
    full=measure(new,a,o,long.name,bins=0,rail=0)
    assert full['frames']==4_800_000
    assert full['meters']['loudness']['complete_blocks']==997
    for field,subfield in (('loudness','lufs'),('true_peak','dbtp')):
        assert abs(full['meters'][field][subfield]-span['meters'][field][subfield])<.01
    assert full['meters']['loudness']['lufs'] < -12.0
    source_hash=sha(long)
    if (Path('/proc')/'self/fd').is_dir():
        report['active_cancel_and_queue']=cancellation(new,a,o,long)
    else:
        report['active_cancel_and_queue']='active descriptor witness requires Linux procfs; DSP and parity passed'
    assert sha(long)==source_hash
    report['long']={'frames':full['frames'],'meters':full['meters'],'sha256':source_hash}
    print(json.dumps(report,indent=2))
