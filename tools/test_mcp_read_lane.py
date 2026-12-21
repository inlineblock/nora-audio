#!/usr/bin/env python3
"""Original synthetic MCP fixtures; check read latency and ordered write/cancel."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from contextlib import contextmanager

VOICE = "instrument 1\nvoice pluck low=48 high=84 brightness=690 seed=713\n"
PATTERN = "pattern 1 480\n" + "".join(
    f"note {i*120} {48+i%16} {72+i%41} {24+i%29}\n" for i in range(161))
RECIPE = "mix 48000 288000\nbus keys master\ninstrument ember Ember.nori\n" + "".join(
    f"note ember {i*480} {48+i%24} {74+i%47} duration={510+i%501} bus=keys\n" for i in range(580))

def encode(obj):
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode()

def result(message):
    assert "error" not in message and not message["result"].get("isError"), message
    return message["result"].get("structuredContent", message["result"])

class Client:
    def __init__(self, process):
        self.p = process
        self.serial = 0

    def send(self, method, params, notify=False):
        call = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.serial += 1
            call["id"] = self.serial
        frame = encode(call)
        self.p.stdin.write(frame)
        return call.get("id"), len(frame)

    def request(self, tool, **options):
        return self.send("tools/call", {"name": tool, "arguments": options})

    def flush(self):
        self.p.stdin.flush()

    def take(self):
        line = self.p.stdout.readline()
        assert line, "Nora closed its response channel"
        return json.loads(line), len(line), time.perf_counter_ns()

    def call(self, tool, **options):
        ident, _ = self.request(tool, **options)
        self.flush()
        message, _, _ = self.take()
        assert message["id"] == ident, message
        return result(message)

@contextmanager
def mcp(binary, assets, output):
    process = subprocess.Popen([str(binary), "mcp", "--assets", str(assets), "--outputs",
                                str(output), "--writable-assets"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client = Client(process)
    try:
        init, _ = client.send("initialize", {"protocolVersion": "2025-11-25",
           "capabilities": {}, "clientInfo": {"name": "Nora-read-lane-proof", "version": "1"}})
        client.flush()
        response, _, _ = client.take()
        assert response["id"] == init and result(response)["protocolVersion"] == "2025-11-25"
        client.send("notifications/initialized", {}, notify=True)
        client.flush()
        yield client
        process.stdin.close()
        assert process.wait(timeout=5) == 0
        assert process.stdout.read() == b"", "Unexpected extra reply"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

def configure(directory):
    assets=directory/"assets"; assets.mkdir()
    output=directory/"output"; output.mkdir()
    for name, contents in {"Ember.nori":VOICE,"Session.nora":RECIPE,"Guide.norn":PATTERN}.items():
        (assets/name).write_text(contents)
    return assets,output

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()

def resident(pid):
    p = Path(f"/proc/{pid}/status")
    if not p.is_file():
        return {}
    found={}
    for line in p.read_text().splitlines():
        key, _, rest=line.partition(":")
        if key in ("VmRSS","VmHWM"):
            value,unit=rest.split()
            assert unit=="kB"
            found[key+"_KiB"]=int(value)
    return found

def assert_read(action, data):
    if action=="get":
        assert data["text"]==RECIPE
    elif action=="list":
        assert data["items"]==["Ember.nori","Guide.norn"]
    else:
        assert len(data["events"])==2 and data["event_count"]==161

def lane_one(binary, clients, expect):
    with tempfile.TemporaryDirectory(prefix="nora-read-lane-") as temp:
        assets,output=configure(Path(temp))
        with mcp(binary,assets,output) as c:
            plan={}
            started=time.perf_counter_ns()
            for _ in range(2):
                i,n=c.request("nora_eval",recipe=RECIPE)
                plan[i]=("render",n)
            control,n=c.request("nora_assets",limit=1)
            c.flush()
            first, _, published=c.take()
            # A genuinely concurrent control ensures this is not a benchmark
            # of idle reads. No unstable millisecond threshold is asserted.
            assert first["id"]==control, first
            result(first)
            begin=time.perf_counter_ns()
            for i in range(clients):
                action=("read_events","get","list")[i%3]
                args=dict(action=action)
                if action!="list":
                    args["name"]= "Session.nora" if action=="get" else "Guide.norn"
                if action!="get": args["limit"]=2
                ident,n=c.request("nora_library",**args)
                plan[ident]=(action,n)
            c.flush()
            history=[]; rendered=[]; tail=""
            for _ in plan:
                row,size,after=c.take()
                ty,sent=plan[row["id"]]
                answer=result(row)
                history.append({"kind":ty,"elapsed_ms":round((after-(started if ty=="render" else begin))/1e6,5),
                                "request_bytes":sent,"reply_bytes":size})
                if ty=="render": rendered.append(output/answer["artifact"])
                else: assert_read(ty,answer)
                tail=ty
            rendered=[digest(p) for p in rendered]
            assert len(rendered)==2 and len(set(rendered))==1
            if expect=="baseline":
                assert [h["kind"] for h in history[:2]]==["render","render"], history
            else:
                assert tail=="render",history
            mem=resident(c.p.pid)
            return {"clients":clients,"round_ms":round((after-started)/1e6,5),
                    "control_ms":round((published-started)/1e6,5),"history":history,
                    "render_sha256":rendered[0],**mem}

def verify_fences(binary):
    with tempfile.TemporaryDirectory(prefix="nora-read-fence-") as temp:
        assets,output=configure(Path(temp))
        with mcp(binary,assets,output) as c:
            initial=c.call("nora_library",action="read_events",name="Guide.norn",limit=1)
            first=initial["revision"]
            export,_=c.request("nora_eval",recipe=RECIPE)
            ctrl,_=c.request("nora_assets",limit=1)
            c.flush()
            assert c.take()[0]["id"]==ctrl
            write,_=c.request("nora_library",action="patch_events",name="Guide.norn",
                revision=first,edits=[{"index":0,"velocity":97}])
            read,_=c.request("nora_library",action="read_events",name="Guide.norn",limit=1)
            c.flush()
            records={}
            for _ in range(3):
                row,_,_=c.take()
                records[row["id"]]=result(row)
            assert list(records)==[export,write,read],records
            accepted=records[read]
            assert accepted["revision"]==records[write]["revision"]!=first
            assert accepted["events"][0][3]==97
            # Need real outstanding render work so this change is still
            # queued when the cancellation arrives.
            export,_=c.request("nora_eval",recipe=RECIPE)
            ctrl,_=c.request("nora_assets",limit=1)
            c.flush()
            assert c.take()[0]["id"]==ctrl
            write,_=c.request("nora_library",action="patch_events",name="Guide.norn",
                revision=accepted["revision"],edits=[{"index":0,"velocity":103}])
            c.send("notifications/cancelled",{"requestId":write},notify=True)
            read,_=c.request("nora_library", action="read_events",name="Guide.norn",limit=1)
            c.flush()
            records={}
            for _ in range(2):
                row,_,_=c.take()
                records[row["id"]]=result(row)
            assert set(records)=={export,read} and records[read]==accepted
            assert (assets/"Guide.norn").read_text().splitlines()[1].split()[3]=="97"
            c.send("notifications/cancelled",{"requestId":export},notify=True)
            assert c.call("nora_library",action="read_events",name="Guide.norn",limit=1)==accepted
            stale,_=c.request("nora_library",action="patch_events",name="Guide.norn",
                revision=first,edits=[{"index":0,"velocity":103}])
            c.flush()
            error,_,_=c.take()
            assert error.get("id")==stale and error["result"]["isError"]
            assert "stale" in error["result"]["content"][0]["text"]
            assert c.call("nora_library",action="read_events",name="Guide.norn",limit=1)==accepted
            return {"accepted_revision_visible":True,"queued_edit_cancelled":True,
                    "late_cancel_did_not_undo_export":True,"stale_edit_rejected":True}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nora",type=Path,nargs="?",default=Path(os.environ.get("NORA","./nora")))
    parser.add_argument("--expect",choices=["baseline","candidate"],default="candidate")
    parser.add_argument("--widths",type=int,nargs="+",default=[1,4,16])
    parser.add_argument("--rounds",type=int,default=1)
    parser.add_argument("--no-fences",action="store_true")
    args=parser.parse_args()
    binary=args.nora.resolve()
    assert 1<=args.rounds<=20 and all(1<=w<=16 for w in args.widths)
    proof={"sha256":digest(binary),"expected_lane":args.expect,
        "one_stdio_server_two_concurrent_real_exports":True,
        "rounds":[lane_one(binary,w,args.expect) for w in args.widths for _ in range(args.rounds)]}
    if not args.no_fences:
        proof["write_fences"]=verify_fences(binary)
    print(json.dumps(proof,indent=2))
if __name__=="__main__":
    main()
