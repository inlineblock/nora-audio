#!/usr/bin/env python3
"""Black-box Nora stream contract. Run with <previous 8e23092 exe> <candidate exe>.

The comparison binary supplies a real dense oracle, not a copy of the
candidate. No downloaded media or private material is needed.
"""
from pathlib import Path
import os, sys, tempfile, hashlib, json, struct, wave, subprocess as sp, time, select

def sha(path):
    with open(path,"rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()
class MCP:
    def __init__(self, exe, assets, out):
        self.out=out
        self.proc=sp.Popen([str(Path(exe).resolve()),'mcp','--assets',str(assets),'--outputs',str(out)],stdin=sp.PIPE,stdout=sp.PIPE,bufsize=0)
        self.n=0
        self.send('initialize',dict(protocolVersion="2025-11-25",capabilities={},clientInfo=dict(name="stream",version="1")))
        assert 'result' in self.read()
        self.send('notifications/initialized',{},False)
    def send(self,method,params,rpc=True):
        packet=dict(jsonrpc='2.0',method=method,params=params)
        if rpc:
            self.n+=1
            packet['id']=self.n
        self.proc.stdin.write((json.dumps(packet,separators=(',',':'))+'\n').encode())
        self.proc.stdin.flush()
    def read(self):
        assert select.select([self.proc.stdout], [], [], 180)[0],"timeout"
        line=self.proc.stdout.readline()
        assert line,(self.proc.poll(),"no reply")
        packet=json.loads(line)
        assert packet["id"]==self.n,packet
        return packet
    def tool(self,name,args,bad=None):
        self.send('tools/call',dict(name='nora_'+name,arguments=args))
        r=self.read()['result']
        if bad:
            assert r.get("isError") and bad in str(r),r
            return r
        assert not r.get("isError"),r
        return r['structuredContent']
    def close(self):
        # wait4 can inherit the fixture-building parent's historical RSS.
        # Linux exposes the post-exec peak for just the server.
        high=None
        status_file=Path('/proc')/str(self.proc.pid)/'status'
        if status_file.exists():
            for line in status_file.read_text().splitlines():
                if line.startswith('VmHWM:'): high=int(line.split()[1])
        self.proc.stdin.close()
        _,status,stats=os.wait4(self.proc.pid,0)
        self.proc.returncode=os.waitstatus_to_exitcode(status)
        assert self.proc.returncode==0,status
        return dict(server_hwm_kib=high,wait4_rss_kib=stats.ru_maxrss if sys.platform!='darwin' else stats.ru_maxrss/1024,user_s=stats.ru_utime,sys_s=stats.ru_stime)

REFERENCE = """mix 48000 110593
bus key master
bus bed master
bus fx bed
effect key delay 89 137
effect bed compressor -30 4 80 2200 0 key=key
effect fx reverb room.wav .875 .12 out=129
effect master gain 0:850 8191:551 8192:1300 65535:650 97001:990
effect master limiter -2 1100
layer main.wav 3001 650 -250 220:379 in=799 out=43712 bus=key
layer bright.wav 6961 700 150 0:110 in=33 out=16030 plays=5 seam=179 bus=fx resample
layer main.wav 8624 -210 740 21:205 in=27777 out=77661 bus=bed
instrument pluck pluck.nori
note pluck 13 55 126 duration=54891 bus=bed
note pluck 8191 61 78 duration=62654 bus=key
instrument kit hats.nori
note kit 28672 58 57 duration=39720 bus=fx
note kit 32768 62 71 duration=9216 bus=fx
note kit 79012 60 49 duration=5106 bus=fx
"""
def write(path,rate,channels,width,values):
    with wave.open(str(path),"wb") as w:
        w.setparams((channels,width,rate,0,"NONE","not compressed"))
        w.writeframes(b''.join(int(x).to_bytes(width,'little',signed=True) for x in values))
def stress(buses):
    recipe=['mix 48000 9163200','instrument a pluck.nori']
    recipe.extend(f'bus b{i} master' for i in range(1,buses))
    recipe.extend(f'pattern a score.norn {i*142800} 300 bus=b{1+i%(buses-1)}' for i in range(64))
    recipe.append('layer bed.wav 0 1000 0 0')
    return '\n'.join(recipe)+'\n'
def assert_clean(o):
    leftovers=list(o.glob('*.tmp'))
    assert not leftovers,leftovers
def run(old,exe,a,o):
    proof=dict(base_sha256=sha(old),candidate_sha256=sha(exe),pcm_checks=[],long=[])
    write(a/'main.wav',48000,2,2,((v*2879)%12011-6005 for v in range(200000)))
    write(a/'bright.wav',44100,1,3,((v*19097)%440067-220033 for v in range(88018)))
    write(a/'room.wav',48000,1,2,[8192]+[0]*62+[-1280]+[0]*64+[113]+[0]*33000)
    (a/'hats.nori').write_text('instrument 1\nzone 58 62 60 1 127 main.wav release=1000 choke=1\n')
    (a/'pluck.nori').write_text('instrument 1\nvoice pluck attack_ms=7 decay_ms=2300 variation=770 seed=71\n')
    (a/'score.norn').write_text('pattern 1 9600\n'+''.join(f'note {i*1750} {38+i*13%34} {48+i%33} {3600+i%5*677}\n' for i in range(80)))
    with wave.open(str(a/'bed.wav'),'wb') as w:
        w.setparams((1,2,48000,9163200,"NONE","not compressed"))
        for _ in range(190):w.writeframesraw(bytes(96000))
        w.writeframes(bytes((43200-3)*2)+struct.pack('<hhh',2467,-6543,1013))
    m=MCP(exe,a,o)
    prior=MCP(old,a,o)
    for fmt in ["pcm16","pcm24","float32"]:
        for channels in [1,2]:
            args=dict(recipe=REFERENCE,format=fmt,channels=channels)
            expected=prior.tool("eval",args)
            actual=m.tool("eval",args)
            v=sha(o/actual['artifact']); w=sha(o/expected['artifact'])
            assert expected["statistics"]==actual["statistics"],(expected,actual)
            assert v==w,(fmt,channels,v,w)
            proof['pcm_checks'].append(dict(format=fmt,channels=channels,sha256=v,meters_equal=True))
    prior.close()
    print('6 exact render comparisons passed',file=sys.stderr,flush=True)
    short='mix 48000 8192\nlayer main.wav 0 1000 0 0 out=1 plays=8192\n'
    one=m.tool('eval',dict(recipe=short))
    with wave.open(str(o/one['artifact'])) as w: assert w.readframes(8192)==struct.pack('<hh',-6005,-3126)*8192
    proof['one_frame_consecutive_plays']=8192
    head='mix 48000 8192\n'
    line='layer main.wav 3 1000 0 0 out=1\n'
    m.tool('preflight',dict(recipe=head+line*512))
    m.tool('preflight',dict(recipe=head+line*513),bad='simultaneous')
    m.tool('eval',dict(recipe=head+line*513,output='reject.wav'),bad='simultaneous')
    assert not (o/'reject.wav').exists()
    proof['q20_headroom_boundary']=512
    m.tool('preflight',dict(recipe='mix 48000 16000000\n'+'layer main.wav 0 1000 0 0 plays=150\n'*150),bad='schedule')
    m.tool('preflight',dict(recipe='mix 48000 16000000\n'+'layer main.wav 0 1000 0 0 plays=150\n'*105),bad='input window')
    m.tool('preflight',dict(recipe='mix 48000 16000000\n'+'layer bright.wav 0 1000 0 0 plays=150 resample\n'*24),bad='weighted processing')
    proof['memory_io_work_rejections']=True
    assert_clean(o)
    m.close()
    digests=[]
    for count in (16,64):
        m=MCP(exe,a,o)
        args=dict(recipe=stress(count))
        pf=m.tool('preflight',args)
        assert pf['q20_bus_bytes_upper']==8192*16*count,pf
        assert pf['voice_bytes_peak_est']<=8192*8,pf
        start=time.monotonic()
        result=m.tool('eval',args)
        elapsed=time.monotonic()-start
        stats=m.close()
        assert (stats['server_hwm_kib'] or stats['wait4_rss_kib'])<96*1024,stats
        assert result['statistics']['clipped_samples']==0,result
        with wave.open(str(o/result['artifact'])) as w:
            assert w.getnframes()==9163200
            assert any(w.readframes(48000))
            w.setpos(9163197)
            assert w.readframes(3)==struct.pack('<hhhhhh',2467,2467,-6543,-6543,1013,1013)
        digest=sha(o/result['artifact']);digests.append(digest)
        proof['long'].append(dict(buses=count,seconds=190.9,notes=5120,sha256=digest,elapsed_s=elapsed,preflight=pf,**stats))
        print('admitted',count,stats,file=sys.stderr,flush=True)
    assert digests[0]==digests[1]
    before=set(o.iterdir())
    m=MCP(exe,a,o)
    m.send('tools/call',dict(name='nora_eval',arguments=dict(recipe=stress(64),output="cancel.wav")))
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        outputs=list(o.glob('.nora-*.tmp'))
        if outputs and (size:=outputs[0].stat().st_size)>12*8192*4:break
        time.sleep(.001)
    else: raise RuntimeError("no staged prefix")
    m.send('notifications/cancelled',dict(requestId=m.n),False)
    deadline=time.monotonic()+3
    while set(o.iterdir())!=before and time.monotonic()<deadline: time.sleep(.001)
    assert set(o.iterdir())==before,"cancel did not remove staged file"
    # A metadata request must still complete on the same live connection.
    assert m.tool("preflight",dict(recipe=short))["ok"]
    m.proc.stdin.close()
    response=m.proc.stdout.read()
    assert not response,response
    m.close()
    assert set(o.iterdir())==before,list(o.iterdir())
    proof['late_cancel']=dict(bytes_before_cancel=size,unpublished=True,received=response.decode())
    m=MCP(exe,a,o)
    m.send('tools/call',dict(name='nora_eval',arguments=dict(recipe=stress(64),output="source-changed.wav")))
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        outputs=list(o.glob('.nora-*.tmp'))
        if outputs and outputs[0].stat().st_size>12*8192*4:break
        time.sleep(.001)
    else: raise RuntimeError("no staged prefix for source mutation")
    # Force an in-place size change after the renderer retained its descriptor.
    with open(a/'bed.wav','ab') as f:f.write(b'\0\0')
    error=m.read()['result']
    assert error.get('isError') and 'input WAV changed' in str(error),error
    assert set(o.iterdir())==before,"input mutation must not publish"
    assert m.tool("preflight",dict(recipe=short))["ok"]
    m.close()
    proof['source_changed_mid_render_unpublished']=True
    print(json.dumps(proof,indent=2))
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as root:
        a,o=Path(root)/'a',Path(root)/'o'; a.mkdir();o.mkdir()
        run(sys.argv[1],sys.argv[2],a,o)
