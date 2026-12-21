#!/usr/bin/env python3
"""Dense verified pattern mutations with normal scoped JSON admission."""
import argparse,json,os,subprocess,tempfile
from pathlib import Path
from test_agent_quickstart import compact, make, result, failure, session

N = 512
INITIAL=[[i*120,55+i%12,80+i%30,100+i%33] for i in range(N)]
def encode(events):
    return "pattern 1 480\n"+"".join("note "+" ".join(map(str,e))+"\n" for e in events)

def packet(args,request_id=84,tool="nora_library"):
    return compact(make("tools/call",request_id,{"name":tool,"arguments":args}))

def raw_rpc(binary, assets, output, request):
    hello=compact(make("initialize",0,{"protocolVersion":"2025-11-25",
            "capabilities":{},"clientInfo":{"name":"Nora dense patch gate","version":"1"}}))
    response=subprocess.run([binary,"mcp","--assets",str(assets),"--outputs",str(output),"--writable-assets"],
          input=hello+request,capture_output=True,check=True,timeout=10)
    result_lines=response.stdout.splitlines()
    assert len(result_lines)==2,result_lines
    reply=json.loads(result_lines[-1])
    return reply,len(request),len(result_lines[-1])+1

def must_parse_error(reply):
    assert reply["id"] is None and reply["error"]["code"]==-32700,reply

def node_count(obj):
    children=obj if isinstance(obj,list) else obj.values() if isinstance(obj,dict) else ()
    return 1+sum(map(node_count,children))

def run(binary,root):
    a=root/"assets";a.mkdir()
    o=root/"out";o.mkdir()
    original=encode(INITIAL)
    for name in ("Dense.norn","Whole.norn","Boundary.norn"):
        (a/name).write_text(original)
    with session(binary,a,o,False,"cold",[]) as c:
        ref=result(c.library("rev",action="read_events",name="Dense.norn",limit=1))["revision"]
        assert result(c.library("boundary-rev",action="read_events",name="Boundary.norn",limit=1))["revision"]==ref
    drop=list(range(240,368))
    add=[{"tick":i*120+15,"key":73+i%3,"velocity":104,"duration":160} for i in drop]
    change=[{"index":i,"velocity":96} for i in range(192)]
    expected=[[*e[:2],96,e[3]] if i<192 else e for i,e in enumerate(INITIAL) if i not in drop]
    expected=encode(sorted(expected+[[e[k] for k in ("tick","key","velocity","duration")] for e in add],key=lambda e:e[0]))
    request={"action":"patch_events","name":"Dense.norn","revision":ref,
             "edits":change,"delete_indices":drop,"inserts":add}
    wire=packet(request)
    assert len(wire)<96*1024 and node_count(json.loads(wire))>512
    dense,request_bytes,reply_bytes=raw_rpc(binary,a,o,wire)
    dense=result(dense)
    assert (dense["edited"],dense["deleted"],dense["inserted"])==(192,128,128)
    assert (a/"Dense.norn").read_text()==expected
    whole,whole_req,whole_rep=raw_rpc(binary,a,o,packet({"action":"replace","name":"Whole.norn",
                                            "revision":ref,"text":expected}))
    assert dense["revision"]==result(whole)["revision"]
    assert (a/"Whole.norn").read_bytes()==(a/"Dense.norn").read_bytes()
    # Entire original and result capacity can be replaced via one typed patch;
    # these are still existing 512-event patterns, not a new project limit.
    replacement=[{"tick":i*120+30,"key":64+i%5,"velocity":115,"duration":141} for i in range(N)]
    largest={"action":"patch_events","name":"Boundary.norn","revision":ref,
                    "delete_indices":list(range(N)),"inserts":replacement}
    cli=subprocess.run([binary,"library","--assets",str(a),"--outputs",str(o),"--writable-assets",
                       json.dumps(largest,separators=(",",":"))],capture_output=True,text=True,check=True,timeout=10)
    wide=json.loads(cli.stdout)
    assert (wide["deleted"],wide["inserted"])==(N,N)
    assert (a/"Boundary.norn").read_text()==encode([[e[k] for k in ("tick","key","velocity","duration")] for e in replacement])
    baseline=(a/"Dense.norn").read_bytes()
    r=dict(request,revision=dense["revision"])
    for action,reason in [
        (dict(r,edits=change+change),"duplicate event edit"),
        (dict(r,delete_indices=drop+drop),"duplicate delete"),
        (dict(r,delete_indices=[*drop,0]),"edit and delete"),
        (dict(r,revision=ref),"stale revision"),
    ]:
        failed,_,_=raw_rpc(binary,a,o,packet(action))
        failure(failed,reason)
        assert (a/"Dense.norn").read_bytes()==baseline
    # Identical large argument body on any other route must NOT obtain the
    # special note operation allowance.
    must_parse_error(raw_rpc(binary,a,o,packet(dict(r,action="list")))[0])
    must_parse_error(raw_rpc(binary,a,o,packet(r,tool="nora_eval"))[0])
    extra=0
    for _ in range(20): extra=[extra]
    must_parse_error(raw_rpc(binary,a,o,packet(dict(r,extra=extra)))[0])
    large_but_valid_shape=dict(r)
    large_but_valid_shape["inserts"]=[dict(add[0],bend="0"*100_000)]
    must_parse_error(raw_rpc(binary,a,o,packet(large_but_valid_shape))[0])
    assert (a/"Dense.norn").read_bytes()==baseline and not list(o.iterdir())
    return {"dense_512_note_result_exact":True,"dense_operation_counts":[192,128,128],
            "typed_bytes":[request_bytes,reply_bytes],"whole_bytes_excludes_get":[whole_req,whole_rep],
            "whole_512_note_structural_cli_verified":True,
            "duplicates_stale_other_routes_frame_and_depth_preserved":True}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--nora",type=Path,default=Path(os.environ.get("NORA","./nora")));a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-note-budget-") as directory:
        print(json.dumps(run(str(a.nora.resolve()),Path(directory)),indent=2))
