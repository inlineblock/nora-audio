#!/usr/bin/env python3
"""Fresh agent walkthrough for the native Nora stdio MCP. Only original test material."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

V="2025-11-25"
REFERENCE_SOURCE="5c1aa5814ce06d1cb6effcc9a3f63d565138cce0"
REFERENCE_ELF="6ab5ec82e8dab4938123903eb1cfd86ab66b11bca1bd6e83b6885e615bfb9663"
VOICE="instrument 1\nvoice pluck low=48 high=84 brightness=690 seed=713\n"
PATTERN="pattern 1 480\nnote 0 57 75 55\nnote 120 64 87 80\nnote 240 69 93 68\n"
PARTNER=PATTERN.replace("57 75","60 75")
RECIPE=("mix 48000 24000\nclock 480\ntempo 0 120\nbus keys master\n"
        "instrument ember Ember.nori\npattern ember Guide.norn tick=0 bus=keys\n")
NOTES="# Quick Start\n\nA synthetic example with no third-party recordings.\n"
ARCHIVE="Quick-Start.norie"
MANIFEST=("project 2 Quick-Start 1.0.0 Session.nora master=Playback.wav notes=Notes.md\n"
          "instrument Ember.nori CC0-1.0 Original synthetic example\n"
          "pattern Guide.norn CC0-1.0 Original synthetic example\n"
          "notes Notes.md CC0-1.0 Original synthetic example\n"
          "master Playback.wav CC0-1.0 Original synthetic example\n"
          "song Session.nora CC0-1.0 Original synthetic example\n")
LONG_PATTERN="pattern 1 480\n"+"".join(
    f"note {i*120} {48+i%16} {72+i%41} {24+i%29}\n" for i in range(161))
PATCH_INDEX=2
PATCH_VELOCITY=105

def make(method, id=None, params=None):
    row={"jsonrpc":"2.0","method":method}
    if id is not None: row["id"]=id
    if params is not None: row["params"]=params
    return row

def compact(row):
    return (json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode()

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def result(packet):
    assert "error" not in packet, packet
    r=packet["result"]
    assert not r.get("isError"), r
    return r["structuredContent"] if "structuredContent" in r else r

def failure(packet, match):
    if "error" in packet: detail=packet["error"]["message"]
    else:
        assert packet["result"]["isError"], packet
        detail=packet["result"]["content"][0]["text"]
    assert match.casefold() in detail.casefold(), (match,detail)
    return detail

class Client:
    def __init__(self, binary, repo, output, writable, tag, trace):
        argv=[binary,"mcp","--assets",str(repo),"--outputs",str(output)]
        if writable: argv+=["--writable-assets"]
        self.p=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.seq=1; self.tag=tag; self.trace=trace
        init=make("initialize",0,{"protocolVersion":V,"capabilities":{},
            "clientInfo":{"name":"nora-fresh-agent-check","version":"1"}})
        self.p.stdin.write(compact(init));self.p.stdin.flush()
        wire=self.p.stdout.readline()
        hello=json.loads(wire)
        assert hello["id"]==0 and hello["result"]["protocolVersion"]==V
        self.name=hello["result"]["serverInfo"]["name"]
        self.version=hello["result"]["serverInfo"]["version"]
        self.trace.append({"session":tag,"label":"initialize","request":compact(init).decode(),"response":wire.decode()})
        self.p.stdin.write(compact(make("notifications/initialized")));self.p.stdin.flush()

    def many(self, calls):
        # Outcomes keyed by ID, never by the order in which the engine replies.
        saved={}
        for label,method,args in calls:
            id=self.seq;self.seq+=1
            wire=compact(make(method,id,args))
            self.p.stdin.write(wire)
            saved[id]=(label,wire)
        self.p.stdin.flush()
        outcomes={}
        for _ in calls:
            wire=self.p.stdout.readline(); packet=json.loads(wire)
            label,request=saved.pop(packet["id"])
            outcomes[label]=packet
            self.trace.append({"session":self.tag,"label":label,"request":request.decode(),"response":wire.decode()})
        return outcomes

    def method(self,method,label):
        return self.many([(label,method,None)])[label]

    def call(self, tool,label,**args):
        return self.many([(label,"tools/call",{"name":"nora_"+tool,"arguments":args})])[label]

    def library(self, label, **args):
        return self.call("library",label,**args)

    def close(self):
        if self.p.stdin: self.p.stdin.close()
        assert self.p.wait(timeout=15)==0,self.p.stderr.read().decode()
        self.p.stdout.close()
        self.p.stderr.close()

@contextmanager
def session(binary,repo,output,writable,tag,trace):
    c=Client(binary,repo,output,writable,tag,trace)
    try: yield c
    finally: c.close()

def wav(path):
    with wave.open(str(path),"rb") as f:
        assert (f.getframerate(),f.getnchannels(),f.getsampwidth(),f.getnframes())==(48000,2,2,24000)
        pcm=f.readframes(24000)
    assert any(pcm)
    return hashlib.sha256(pcm).hexdigest()

def run(binary,root,require_named=False):
    assets,output,carrier,receiver=(root/x for x in ("assets","output","receiver-assets","receiver-output"))
    for p in (assets,output,carrier,receiver):p.mkdir()
    trace=[]
    binary_digest=sha(Path(binary))
    reference_only=binary_digest==REFERENCE_ELF
    facts={"reference_source":REFERENCE_SOURCE,"binary_sha256":binary_digest,
           "matches_reference_elf":reference_only,
           "scope":"Stdio MCP on original synthetic notes; no direct Rattle or hardware performance claim",
           "practical_failures":{}}
    with session(binary,assets,output,False,"fresh-read-only",trace) as c:
        tools=result(c.method("tools/list","discover"))["tools"]
        records={t["name"]:t for t in tools}
        needs={"nora_library","nora_spec","nora_preflight","nora_eval","nora_inspect"}
        assert needs<=set(records),records.keys()
        supports={key:"recipe_file" in records[key]["inputSchema"]["properties"]
                  for key in ("nora_preflight","nora_eval")}
        assert supports["nora_preflight"]==supports["nora_eval"]
        named=supports["nora_eval"]
        if require_named: assert named, "This executable does not advertise named recipes"
        if named:
            for key in supports:
                assert records[key]["inputSchema"]["oneOf"]==[
                    {"required":["recipe"]},{"required":["recipe_file"]}]
        facts["native_named_recipe_verified"]=named
        actions=records["nora_library"]["inputSchema"]["properties"]["action"]["enum"]
        assert "archive_create" in actions and "transform_events" in actions and "patch_events" in actions
        facts.update(discovery_tools=len(tools),discovery_library_actions=len(actions),server_version=c.version)
        facts["library_marked_destructive_even_when_actions_read"]=records["nora_library"]["annotations"]["destructiveHint"]
        assert result(c.library("empty",action="list",limit=1))["items"]==[]
        facts["practical_failures"]["host_write_optin"]=failure(c.library("no-writes-yet",action="create",
            name="Ember.nori",text=VOICE),"read-only")
        assert list(assets.iterdir())==[]
    with session(binary,assets,output,True,"author",trace) as c:
        spec=result(c.call("spec","recipe-reference"))["content"][0]["text"]
        assert "voice pluck|sub" in spec
        for file,source in [("Ember.nori",VOICE),("Guide.norn",PATTERN),("Partner.norn",PARTNER),
                            ("Notes.md",NOTES),("Session.nora",RECIPE),("LongPageA.norn",LONG_PATTERN),
                            ("LongPageB.norn",LONG_PATTERN)]:
            r=result(c.library("create-"+file,action="create",name=file,text=source))
            assert r["name"]==file and (assets/file).read_text()==source
        src=result(c.library("recipe-get",action="get",name="Session.nora"))
        assert src["text"]==RECIPE
        expected=result(c.call("preflight","preflight",recipe=RECIPE))
        assert expected["pcm_checked"] is False and expected["assets"]==0 and expected["voice_work_units"]>0
        if named:
            assert result(c.call("preflight","named-preflight",recipe_file="Session.nora"))==expected
            base_outputs=set(output.iterdir())
            (assets/"NonRecipe.nori").write_text(VOICE)
            (assets/"Link.nora").symlink_to("Session.nora")
            (assets/"OverLimit.nora").write_text("#"*65537)
            (assets/"Invalid.nora").write_bytes(b"mix 48000 24000\n\x00")
            for tool in ("preflight","eval"):
                for label,args,msg in (
                    ("both",{"recipe":RECIPE,"recipe_file":"Session.nora"},"exactly one"),
                    ("wrong-kind",{"recipe_file":"NonRecipe.nori"},"portable .nora basename"),
                    ("not-basename",{"recipe_file":"sub/Session.nora"},"portable .nora basename"),
                    ("missing-file",{"recipe_file":"Absent.nora"},"missing library resource"),
                    ("symlink",{"recipe_file":"Link.nora"},"regular file"),
                    ("oversized",{"recipe_file":"OverLimit.nora"},"oversized"),
                    ("invalid-source",{"recipe_file":"Invalid.nora"},"control in source"),
                ):
                    failure(c.call(tool,"named-"+tool+"-"+label,**args),msg)
            assert set(output.iterdir())==base_outputs
            for bad in ("NonRecipe.nori","Link.nora","OverLimit.nora","Invalid.nora"):
                (assets/bad).unlink()
        elif reference_only:
            named_rejected=c.call("preflight","file-only-preflight",recipe_file="Session.nora")
            facts["practical_failures"]["named_recipe"]=failure(named_rejected,"invalid arguments")
            assert failure(c.call("eval","file-only-eval",recipe_file="Session.nora"),"invalid arguments")
        bad=c.call("preflight","line-diagnostic",recipe=RECIPE.replace("bus=keys","bus=not_declared"))
        failure(bad,"bus")
        assert bad["result"]["structuredContent"]["line"]==6
        long=RECIPE.replace("24000","2880001")
        assert result(c.call("preflight","stream-frames-over-legacy-cap",recipe=long))["frames"]==2880001
        if reference_only: failure(c.call("batch","batch-still-cumulative",recipes=[long]),"2880000")

        # Two legitimate, parallel edits within one connection. A stale
        # revision after a successful change does not replace any source.
        version={}
        for f in ("Guide.norn","Partner.norn"):
            version[f]=result(c.library("page-"+f,action="read_events",name=f,limit=1))["revision"]
        together=c.many([(f,"tools/call",{"name":"nora_library","arguments":dict(action="patch_events",
            name=f,revision=version[f],edits=[{"index":0,"velocity":99}])}) for f in version])
        assert all(result(packet)["edited"]==1 for packet in together.values())
        facts["parallel_disjoint_edits"]=len(together)
        changed=(assets/"Guide.norn").read_bytes()
        facts["practical_failures"]["stale_revision"]=failure(c.library("stale-edit",action="patch_events",
            name="Guide.norn",revision=version["Guide.norn"],edits=[{"index":0,"velocity":110}]),"stale revision")
        assert (assets/"Guide.norn").read_bytes()==changed

        # Same authored event change in two equal copies; compare complete
        # observed request/reply pairs from each workflow, not a token estimate.
        a=result(c.library("small-page",action="read_events",name="LongPageA.norn",limit=3))
        before=result(c.library("whole-pattern",action="get",name="LongPageB.norn"))
        edited=before["text"].splitlines(keepends=True)
        target=edited[PATCH_INDEX+1].split()
        target[3]=str(PATCH_VELOCITY)
        edited[PATCH_INDEX+1]=" ".join(target)+"\n"
        assert a["events"][PATCH_INDEX][0]==PATCH_INDEX and a["event_count"]==161
        sm=result(c.library("typed-update",action="patch_events",name="LongPageA.norn",revision=a["revision"],
            edits=[{"index":PATCH_INDEX,"velocity":PATCH_VELOCITY}]))
        full=result(c.library("replace-pattern",action="replace",name="LongPageB.norn",revision=before["revision"],
            text="".join(edited)))
        assert sm["revision"]==full["revision"]
        assert (assets/"LongPageA.norn").read_bytes()==(assets/"LongPageB.norn").read_bytes()

        render=result(c.call("eval","native-render",recipe=RECIPE))
        playback=output/render["artifact"]
        facts["master_pcm_sha256"]=wav(playback)
        if named:
            from_file=result(c.call("eval","named-render",recipe_file="Session.nora"))
            assert (output/from_file["artifact"]).read_bytes()==playback.read_bytes()
            options={"stems":["keys","master"]}
            inline_plan=result(c.call("preflight","inline-stem-plan",recipe=RECIPE,**options))
            assert result(c.call("preflight","named-stem-plan",recipe_file="Session.nora",**options))==inline_plan
            selection=result(c.call("eval","named-stem-render",recipe_file="Session.nora",**options))
            assert [x["bus"] for x in selection["stems"]]==options["stems"]
            assert (output/selection["stems"][1]["artifact"]).read_bytes()==playback.read_bytes()
        facts["practical_failures"]["filename_not_handle"]=failure(c.call("inspect","filename-is-not-handle",
            artifact=render["artifact"]),"artifact handle")
        assert result(c.call("inspect","actual-handle",artifact=render["handle"]))["frames"]==24000

        if reference_only:
            facts["practical_failures"]["archive_no_inline_manifest"]=failure(c.library("archive-inline-manifest",
                action="archive_create",name=ARCHIVE,text=MANIFEST),"unexpected archive_create option")
            facts["practical_failures"]["library_cannot_stage_manifest"]=failure(c.library("library-manifest",
                action="create",name="Project.txt",text=MANIFEST),"basename")
            facts["practical_failures"]["library_cannot_promote_render"]=failure(c.library("output-not-asset",
                action="create",name="Playback.wav",**{"from":render["artifact"]}),"missing library resource")
            assert not (assets / ARCHIVE).exists()

        # This is an explicit host action, not an MCP feature or an ambient write.
        (assets/"Project.txt").write_text(MANIFEST)
        shutil.copyfile(playback,assets/"Playback.wav")
        made=result(c.library("host-staged-archive",action="archive_create",name=ARCHIVE,manifest="Project.txt"))
        assert made["members"]==5
        data=result(c.library("project-header",action="archive_inspect",name=ARCHIVE))
        assert data["notes"]=="Notes.md" and data["entry"]=="Session.nora"
        assert result(c.library("declared-notes",action="archive_get_notes",name=ARCHIVE))["text"]==NOTES
        assert result(c.library("bounded-members",action="archive_members",name=ARCHIVE,limit=2))["next_offset"]==2
        result(c.library("project-export",action="archive_export",name=ARCHIVE))
        assert (output/ARCHIVE).read_bytes()==(assets/ARCHIVE).read_bytes()

    # A different, empty receiver gets just the portable project.
    shutil.copyfile(output/ARCHIVE,carrier/ARCHIVE)
    with session(binary,carrier,receiver,True,"cold-receiver",trace) as c:
        installed=result(c.library("cold-install",action="archive_import",name=ARCHIVE))["directory"]
    assert set(p.name for p in (carrier/installed).iterdir())=={
        "Ember.nori","Guide.norn","Notes.md","Playback.wav","Session.nora","MANIFEST.txt"}
    with session(binary,carrier/installed,receiver,False,"cold-session",trace) as c:
        if named:
            request={"recipe_file":"Session.nora"}
        else:
            recipe=result(c.library("cold-recipe",action="get",name="Session.nora"))["text"]
            request={"recipe":recipe}
        end=result(c.call("eval","cold-rerender",**request))
    expected=(receiver/end["artifact"]).read_bytes()
    assert expected==(carrier/installed/"Playback.wav").read_bytes()==playback.read_bytes()
    facts["cold_exact_wav"]=True
    facts["archive_sha256"]=sha(output/ARCHIVE)
    def wire(labels):
        chosen=[r for r in trace if r["label"] in labels]
        return {"request_bytes":sum(len(x["request"].encode()) for x in chosen),
                "response_bytes":sum(len(x["response"].encode()) for x in chosen)}
    facts["wire_bytes"]={"discovery":wire({"discover"}),"full_recipe_reference":wire({"recipe-reference"}),
        "small_edit":wire({"small-page","typed-update"}),
        "whole_pattern_edit":wire({"whole-pattern","replace-pattern"}),
        "get_recipe":wire({"recipe-get"}),"preflight":wire({"preflight"}),"eval":wire({"native-render"})}
    if named:
        facts["wire_bytes"]["stored_inline_workflow"]=wire({"recipe-get","preflight","native-render"})
        facts["wire_bytes"]["stored_named_workflow"]=wire({"named-preflight","named-render"})
    elif reference_only:
        facts["unsupported_named_attempt_request_bytes"]=wire({"file-only-preflight","file-only-eval"})["request_bytes"]
    return facts,trace

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",required=True,type=Path)
    p.add_argument("--receipt",type=Path)
    p.add_argument("--trace",type=Path)
    p.add_argument("--require-named-recipe",action="store_true",help="Require the named-recipe feature in this executable")
    args=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="nora-fresh-agent-") as temp:
        results,trace=run(str(args.nora.resolve()),Path(temp),args.require_named_recipe)
    print(json.dumps(results,indent=2))
    if args.receipt: args.receipt.write_text(json.dumps(results,indent=2)+"\n")
    if args.trace: args.trace.write_text("".join(json.dumps(row,separators=(",",":"))+"\n" for row in trace))

if __name__=="__main__": main()
