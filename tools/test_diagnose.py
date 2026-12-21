#!/usr/bin/env python3
"""One generated canonical MCP diagnosis gate. No private or blinded assets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import wave

RATE = 8000
TOTAL = RATE * 212
START, STOP = RATE * 200 + 3, RATE * 210
ORIGIN, DELAY = START - 1204, 2400
SHIFTED_HIT = ORIGIN + DELAY
TEXT = f"""mix {RATE} {TOTAL}
bus Echo master
bus Origin Echo
bus KeyQuiet master
bus Key KeyQuiet
bus KeyOrigin Key
bus Guard master
bus Decoy master
effect Echo delay {DELAY} {DELAY}
effect KeyQuiet gain 0:0
effect Guard compressor -27 2 48 1600 0 key=Key
effect Decoy gain 0:0
layer Pop.wav {ORIGIN} 1000 0 0 bus=Origin
layer Key.wav {START-500} 1000 0 0 bus=KeyOrigin
layer Guard.wav {START-64} 1000 0 0 bus=Guard
layer Pop.wav {START+111} 1000 0 0 bus=Decoy
layer Lead.wav {START+15} 1000 0 0 out=64 anchor=32 protect=4:4 bus=Decoy
"""
DRAFT = TEXT.replace(f"layer Pop.wav {ORIGIN} 1000", f"layer Pop.wav {ORIGIN} 0")
assert len(DRAFT) < len(TEXT)

def scope(path, data):
    with wave.open(str(path), 'wb') as out:
        out.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        out.writeframes(b''.join(s.to_bytes(2, 'little', signed=True) for s in data))

def wire(o):
    return (json.dumps(o, separators=(',', ':')) + '\n').encode()

class Server:
    def __init__(self, exe, assets, outputs, tmp):
        env = {'LC_ALL':'C','LANG':'C','PATH':'/usr/bin:/bin','HOME':str(tmp),'TMPDIR':str(tmp)}
        self.p = subprocess.Popen([str(exe),'mcp','--assets',str(assets),'--outputs',str(outputs)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=assets, env=env)
        self.id = 0
        self.trace = []
        row = self.request('initialize', {'protocolVersion':'2025-11-25'})
        assert 'result' in row, row

    def request(self, method, params):
        self.id += 1
        call = wire({'jsonrpc':'2.0','id':self.id,'method':method,'params':params})
        self.p.stdin.write(call)
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        assert line, 'missing MCP reply'
        row = json.loads(line)
        assert row['id'] == self.id, row
        self.trace.append((method, params.get('name'), len(call), len(line)))
        return row

    def call(self, tool, args, error=None):
        row = self.request('tools/call', {'name':'nora_'+tool,'arguments':args})
        result = row['result']
        if error:
            assert result['isError'] and error in repr(result), result
            return None
        assert not result['isError'], result
        if tool=='diagnose':
            blocks=result['content']
            assert len(blocks)==1 and blocks[0]['type']=='text'
            assert json.loads(blocks[0]['text'])==result['structuredContent']
        return result['structuredContent']

    def close(self):
        self.p.stdin.close()
        assert self.p.wait(timeout=5) == 0
        assert not self.p.stderr.read()

    def cleanup(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait(timeout=5)
        for f in (self.p.stdin,self.p.stdout,self.p.stderr):
            if not f.closed: f.close()

def committed_range(s, name, out):
    r = s.call('eval',{'recipe_file':name,'format':'pcm24','channels':2})
    p = out / r['artifact']
    assert p.parent == out and p.name == r['artifact'] and p.is_file() and not p.is_symlink()
    assert p.stat().st_nlink == 1 and p.stat().st_size == TOTAL*6+44
    with wave.open(str(p), 'rb') as w:
        assert (w.getframerate(),w.getnframes(),w.getnchannels(),w.getsampwidth()) == (RATE,TOTAL,2,3)
        w.setpos(START)
        audio = w.readframes(STOP-START)
    p.unlink()
    assert not list(out.iterdir())
    return audio

def run(exe, tmp):
    assets, outputs = (tmp/s for s in ('assets','outputs'))
    for d in (assets,outputs): d.mkdir(mode=0o700)
    scope(assets/'Pop.wav', [12000])
    scope(assets/'Key.wav', [10500 if i%47<24 else -10500 for i in range(1000)])
    scope(assets/'Guard.wav', [((i*479)%6901)-3450 for i in range(3521)])
    scope(assets/'Lead.wav', [1234]*64)
    (assets/'Local.nora').write_text(TEXT)
    (assets/'Draft.nora').write_text(DRAFT)
    # An ordinary valid but later timeline, for numeric scope refusal only.
    (assets/'Long.nora').write_text(f'mix {RATE} {RATE*220}\n')
    same = lambda: {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in assets.iterdir()}
    authored = same()
    s = Server(exe,assets,outputs,tmp)
    try:
        declared = s.request('tools/list',{})['result']['tools']
        rows = [tool for tool in declared if tool['name']=='nora_diagnose']
        assert len(rows)==1 and rows[0]['annotations']['readOnlyHint']
        r = s.call('library',{'action':'get','name':'Local.nora'})
        assert r['text']==TEXT
        rev = r['revision']
        args = {'recipe_file':'Local.nora','revision':rev,'start_frame':START,
                'frame_count':STOP-START,'taps':['Echo','Guard','Decoy']}
        identity = lambda path,bus: {'line':next(i for i,row in enumerate(TEXT.splitlines(),1)
             if row.startswith('layer '+path+' ') and row.endswith('bus='+bus)),'asset':path}
        before=s.call('diagnose',args)
        assert before['revision']==rev and before['recipe_file']=='Local.nora'
        assert before['rate']==RATE and before['start_frame']==START and before['frame_count']==STOP-START
        assert before['through_frame_per_arm']==1687552 and before['arms']==1 and before['reserved_work_units']>0
        assert before['captured_wav_sources']==4 and 'comparison' not in before
        measures={r['bus']:r['signal'] for r in before['taps']}
        assert list(measures)==['master','Echo','Guard','Decoy']
        assert measures['Echo']=={'peak_q20':str(12000*(1<<20)),'nonzero_frames':1,
                 'first_frame':SHIFTED_HIT,'last_frame_exclusive':SHIFTED_HIT+1}
        assert measures['Guard']['nonzero_frames']>2000
        assert measures['Decoy']=={'peak_q20':'0','nonzero_frames':0,'first_frame':None,'last_frame_exclusive':None}
        culprit=identity('Pop.wav','Origin')
        a=s.call('diagnose',{**args,'mute':culprit})
        assert a['arms']==2 and a['through_frame_per_arm']==before['through_frame_per_arm']
        assert a['reserved_work_units']==2*before['reserved_work_units'] and a['taps']==before['taps']
        comp=a['comparison']
        assert comp['edit']=={**culprit,'kind':'mute_direct_layer','bus':'Origin',
            'from_gain_milli':1000,'to_gain_milli':0}
        assert comp['other_authored_controls_unchanged']
        assert comp['master_difference']=={'peak_q20':str(12000*(1<<20)),'nonzero_frames':1,
            'first_frame':SHIFTED_HIT,'last_frame_exclusive':SHIFTED_HIT+1}
        assert comp['muted_master']==measures['Guard']
        assert not list(outputs.iterdir())
        s.call('diagnose',{**args,'revision':'0'*16},'missing or stale revision')
        s.call('diagnose',{**args,'mute':{**culprit,'asset':'Guard.wav'}},'source identity does not match')
        s.call('diagnose',{**args,'mute':identity('Key.wav','KeyOrigin')},'alter an explicit sidechain key')
        s.call('diagnose',{**args,'mute':identity('Lead.wav','Decoy')},'anchored, protected or crossfaded')
        s.call('diagnose',{**args,'taps':['master']},'master is implicit')
        s.call('diagnose',{**args,'frame_count':RATE*10+1},'ten-second limit')
        long=s.call('library',{'action':'get','name':'Long.nora'})
        s.call('diagnose',{'recipe_file':'Long.nora','revision':long['revision'],'start_frame':RATE*213,
                            'frame_count':8},'longer exact prefix')
        assert not list(outputs.iterdir()) and same()==authored
        # Independent full-length ordinary renders, not the new range helper.
        # Compare only their exact committed binary window; delete each owned
        # render before the next. This is a generated numerical gate, not ears.
        live=committed_range(s,'Local.nora',outputs)
        muted=committed_range(s,'Draft.nora',outputs)
        changed=[START+i for i in range(STOP-START)
            if live[6*i:6*i+6]!=muted[6*i:6*i+6]]
        assert changed==[SHIFTED_HIT] and same()==authored
        def signed_codes(data):
            return (int.from_bytes(data[i:i+3],'little',signed=True)
                    for i in range(0,len(data),3))
        # Ordinary PCM24 quantization maps an unclipped Q20 peak to one
        # nearest code (2^20 Q20 units / 256). Use only the two existing
        # uninterrupted outputs; do not infer a level from scheduling.
        peaks=[]
        for raw, signal in [(live,measures['master']),(muted,comp['muted_master'])]:
            peak=max(map(abs,signed_codes(raw)))
            assert peak<8388607
            assert peak==(int(signal['peak_q20'])+2048)//4096
            peaks.append(peak)
        # First 32 queried frames contain only Guard: because KeyQuiet's
        # primary is muted, the pre-window key changes gain but adds no PCM.
        early=list(signed_codes(live[:32*6]))
        dry=[(((i*479)%6901)-3450)*256 for i in range(64,96)]
        assert early[::2]==early[1::2]  # only the centered guard is routed here
        assert live[:32*6]==muted[:32*6]
        assert 0<sum(v*v for v in early[::2])<sum(v*v for v in dry)
        s.close()
        measurements=[(q,a) for m,n,q,a in s.trace if n=='nora_diagnose']
        print(json.dumps({'baseline_wav_window_sha256':hashlib.sha256(live).hexdigest(),
          'muted_wav_window_sha256':hashlib.sha256(muted).hexdigest(),'one_identical_changed_frame':SHIFTED_HIT,
          'exact_changed_frames':len(changed),'scope_rate':RATE,'processed_prefix_frames_per_arm':a['through_frame_per_arm'],
          'wire_bytes_measure_then_compare':measurements[:2], 'negative_controls':len(measurements)-2,
          'whole_oracle_pcm24_peaks':peaks,'guard_only_first32_attenuated':True,
          'private_audio_read':False,'diagnostic_artifacts_written':False}, sort_keys=True))
    finally:
        s.cleanup()

if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--nora',type=Path,required=True)
    ap.add_argument('--sha256',required=True)
    ap.add_argument('--owned-tmp',type=Path,required=True)
    ap.add_argument('--affirm-allocated',action='store_true')
    args=ap.parse_args()
    assert args.affirm_allocated
    nora=args.nora.resolve()
    assert hashlib.sha256(nora.read_bytes()).hexdigest()==args.sha256
    with tempfile.TemporaryDirectory(prefix='nora-diagnosis-test-',dir=args.owned_tmp) as temp:
        run(nora,Path(temp))
