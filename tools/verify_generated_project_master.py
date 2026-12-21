#!/usr/bin/env python3
"""Explicit cold native master proof; never publishes or alters the input."""
import argparse, hashlib, json, shutil, struct, subprocess, tempfile
from pathlib import Path

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()

def scope(out):
    if not isinstance(out,str) or not out or Path(out).name!=out or out in ('.','..'):
        raise ValueError("Nora returned a path outside the expected basename scope")
    return out

def rpc(nora,assets,outputs,tool,arguments,writable=False):
    argv=[str(nora),"mcp","--assets",str(assets),"--outputs",str(outputs)]
    if writable: argv.append("--writable-assets")
    requests=[
        {"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25",
          "capabilities":{},"clientInfo":{"name":"Nora cold master gate","version":"1"}}},
        {"jsonrpc":"2.0","method":"notifications/initialized","params":{}},
        {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":arguments}},
    ]
    payload="".join(json.dumps(message,separators=(",",":"))+"\n" for message in requests)
    sent=subprocess.run(argv,input=payload,text=True,capture_output=True,check=True,timeout=180)
    endpoint=next(msg for msg in map(json.loads,sent.stdout.splitlines()) if msg.get("id")==1)
    if "error" in endpoint or endpoint.get("result",{}).get("isError"):
        raise ValueError(f'{tool} failed: {endpoint.get("error", endpoint.get("result"))}')
    return endpoint["result"]["structuredContent"]

def native_wav_export(path):
    # The proof deliberately certifies output of the current native exporter,
    # not arbitrary WAV variants or externally produced playback masters.
    with path.open("rb") as f:
        raw=f.read(58)
    if len(raw)<44 or raw[:4]!=b"RIFF" or raw[8:16]!=b"WAVEfmt ":
        raise ValueError("The supplied master does not have Nora's ordinary wave-export header")
    fmt_size,tag,nch,rate,feed,alignment,bits=struct.unpack_from("<IHHIIHH",raw,16)
    fmt={(1,16):"pcm16",(1,24):"pcm24",(3,32):"float32"}.get((tag,bits))
    if fmt is None or nch not in (1,2) or not 8000<=rate<=96000 \
       or alignment!=nch*(bits//8) or feed!=rate*alignment:
        raise ValueError("Master cannot be reproduced with current Nora native export options")
    if fmt == "float32":
        if fmt_size!=18 or len(raw)<58 or raw[36:46]!=b"\0\0fact\x04\0\0\0":
            raise ValueError("Native float32 master is missing its format extension/sample count")
        offset=50
    else:
        if fmt_size!=16:
            raise ValueError("Native PCM master has an unexpected format header")
        offset=36
    if raw[offset:offset+4]!=b"data":
        raise ValueError("Native master does not have its expected data header")
    payload_size=struct.unpack_from("<I",raw,offset+4)[0]
    file_size=path.stat().st_size
    if (payload_size%alignment or file_size!=offset+8+payload_size+(payload_size&1)
        or struct.unpack_from("<I",raw,4)[0]!=file_size-8):
        raise ValueError("Native master byte size does not match its WAV header")
    frames=payload_size//alignment
    if fmt=="float32" and struct.unpack_from("<I",raw,46)[0]!=frames:
        raise ValueError("Native float32 master sample count does not match its WAV header")
    return fmt,nch,rate,frames


def verify(nora,archive):
    if archive.suffix!=".norie" or not archive.is_file():
        raise ValueError("--archive must be a regular local .norie file")
    original=digest(archive)
    with tempfile.TemporaryDirectory(prefix="nora-cold-master-gate-") as directory:
        root=Path(directory)
        carrier=root/"carrier"; carrier.mkdir()
        output=root/"artifacts"; output.mkdir()
        staged=carrier/archive.name
        shutil.copyfile(archive,staged)
        if digest(staged)!=original:
            raise ValueError("Source archive changed while copying into a disposable root")
        info=rpc(nora,carrier,output,"nora_library",{"action":"archive_inspect","name":archive.name})
        if info.get("kind")!="project" or not info.get("entry") or not info.get("master"):
            raise ValueError("Project requires one selected entry and one explicitly declared WAV master")
        entry=scope(info["entry"]); master=scope(info["master"])
        if not entry.endswith(".nora") or not master.endswith(".wav"):
            raise ValueError("Generated package must pair a .nora recipe with a native WAV")
        installed=rpc(nora,carrier,output,"nora_library",{"action":"archive_import","name":staged.name},True)
        cold=carrier/scope(installed["directory"])
        options=native_wav_export(cold/master)
        sample_format,channels,rate,frames=options
        rr=rpc(nora,cold,output,"nora_eval",{"recipe_file":entry,"format":sample_format,"channels":channels})
        observed=output/scope(rr["artifact"])
        h_render=digest(observed)
        h_master=digest(cold/master)
        return {"archive_sha256":original,"entry":entry,"master":master,"format":sample_format,
                "channels":channels,"sample_rate":rate,"frames":frames,"embedded_master_sha256":h_master,
                "cold_render_sha256":h_render,"cold_render_matches_native_master":h_render==h_master}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nora",type=Path,required=True)
    p.add_argument("--archive",type=Path,required=True)
    args=p.parse_args()
    try:
        report=verify(args.nora.resolve(),args.archive.resolve())
    except (OSError,ValueError,subprocess.SubprocessError,StopIteration) as exc:
        p.exit(2,f"Nora generated-master proof failed: {exc}\n")
    print(json.dumps(report,indent=2))
    if not report["cold_render_matches_native_master"]:
        p.exit(1,"The selected recipe does not reproduce the supplied embedded master.\n")
if __name__=="__main__":
    main()
