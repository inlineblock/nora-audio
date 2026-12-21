#!/usr/bin/env python3
"""Contract test for Nora's non-destructive output-root census."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile

NORA = str(Path(os.environ["NORA"]).resolve())


class Client:
    def __init__(self, assets, outputs):
        self.process = subprocess.Popen(
            [NORA, "mcp", "--assets", str(assets), "--outputs", str(outputs)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.request_id = 0

    def __enter__(self):
        self.rpc("initialize", {"protocolVersion": "2025-11-25"})
        return self

    def __exit__(self, *_):
        self.process.stdin.close()
        assert self.process.wait(timeout=10) == 0

    def rpc(self, method, params):
        self.request_id += 1
        payload = {"jsonrpc": "2.0", "id": self.request_id,
                   "method": method, "params": params}
        self.process.stdin.write((json.dumps(payload) + "\n").encode())
        self.process.stdin.flush()
        assert select.select([self.process.stdout], [], [], 10)[0], "Nora timed out"
        reply = json.loads(self.process.stdout.readline())
        assert reply["id"] == self.request_id, reply
        return reply

    def tool(self, name, **args):
        return self.rpc("tools/call", {"name": name, "arguments": args})["result"]

    def status(self):
        result = self.tool("nora_output_status")
        assert not result["isError"], result
        return result["structuredContent"]


def expected(directory):
    sizes, names = {}, 0
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file():
            continue
        st = path.stat()
        sizes[(st.st_dev, st.st_ino)] = st.st_size
        names += 1
    return {"logical_bytes": sum(sizes.values()), "distinct_files": len(sizes),
            "regular_entries": names}


with tempfile.TemporaryDirectory(prefix="nora-output-status-") as tmp:
    root = Path(tmp)
    assets, outputs, second = [root / d for d in ("assets", "outputs", "second")]
    for directory in (assets, outputs, second):
        directory.mkdir()

    with Client(assets, outputs) as a, Client(assets, outputs) as b, Client(assets, second) as c:
        schema = a.rpc("tools/list", {})["result"]["tools"]
        assert next(tool for tool in schema if tool["name"] == "nora_output_status")["annotations"]["readOnlyHint"]
        assert a.status() == {"logical_bytes": 0, "distinct_files": 0, "regular_entries": 0}
        assert a.rpc("tools/call", {"name": "nora_output_status",
                                   "arguments": {"output": str(second)}})["error"]["code"] == -32602
        audio = a.tool("nora_eval", recipe="mix 48000 8\n", output="owned.wav")["structuredContent"]
        original = (outputs / "owned.wav").read_bytes()
        assert b.status() == {"logical_bytes": len(original), "distinct_files": 1, "regular_entries": 2}
        assert not b.tool("nora_inspect", artifact=audio["handle"])["isError"]
        assert c.status()["logical_bytes"] == 0
        assert c.tool("nora_inspect", artifact=audio["handle"])["isError"]

        # No metadata traversal, payload read, or path disclosure.
        (assets / "source.wav").write_bytes(b"not counted" * 10)
        (outputs / "outside.wav").symlink_to(assets / "source.wav")
        (outputs / "broken.wav").symlink_to(root / "absent")
        (outputs / "dt").mkdir()
        (outputs / "dt" / "nested.wav").write_bytes(b"nested" * 10)
        os.mkfifo(outputs / "pipe.wav")
        (outputs / ".nora-abandoned.tmp").write_bytes(b"partial")
        (outputs / "private-name.txt").write_bytes(b"not audio but charged")
        disk = expected(outputs)
        receipt = a.tool("nora_output_status")
        assert receipt["structuredContent"] == disk, receipt
        assert "private-name" not in json.dumps(receipt) and str(root) not in json.dumps(receipt)
        assert disk["regular_entries"] == 4 and disk["distinct_files"] == 3

        # A real independent MCP writer publishes while another reader takes
        # informational scans. A resulting stable scan must match disk exactly.
        def write():
            return [b.tool("nora_eval", recipe="mix 48000 8000\n") for _ in range(20)]
        with (outputs / "owned.wav").open("rb") as held, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(write)
            for _ in range(20):
                current = a.status()
                assert current["regular_entries"] >= current["distinct_files"] >= 3
                assert held.read() == original
                held.seek(0)
            assert all(not reply["isError"] for reply in pending.result(timeout=10))
        assert a.status() == expected(outputs)
        assert (outputs / "owned.wav").read_bytes() == original
        assert not b.tool("nora_inspect", artifact=audio["handle"])["isError"]
        assert c.status()["logical_bytes"] == 0

        # No partial "total" for a large root. One additional non-file also
        # exceeds the scan cap, so a host cannot hide unbounded work in symlinks.
        for i in range(16_384):
            (second / str(i)).touch()
        assert c.status() == {"logical_bytes": 0, "distinct_files": 16_384, "regular_entries": 16_384}
        (second / "last").symlink_to(outputs / "owned.wav")
        overflow = c.tool("nora_output_status")
        assert overflow["isError"] and "16384-entry" in overflow["content"][0]["text"]
        assert "structuredContent" not in overflow

print("Nora: read-only process scopes, alias dedupe, no traversal, live writers/readers, and strict scan cap passed")
