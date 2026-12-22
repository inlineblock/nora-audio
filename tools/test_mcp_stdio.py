#!/usr/bin/env python3
"""OS-pipe disconnect/backpressure checks with tiny synthetic WAVs."""
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
import wave

NORA = str(Path(os.environ['NORA']).resolve())


def line(obj):
    return (json.dumps(obj, separators=(',', ':')) + '\n').encode()


def request(i, method, params=None):
    obj = {'jsonrpc': '2.0', 'id': i, 'method': method}
    if params is not None:
        obj['params'] = params
    return line(obj)


def preview(i):
    return request(i, 'tools/call', {'name': 'nora_preview', 'arguments':
                   {'asset': 'clip.wav', 'start_frame': 0, 'frame_count': 96000}})


def write(p, data, limit=3):
    fd = p.stdin.fileno()
    os.set_blocking(fd, False)
    deadline = time.monotonic() + limit
    while data:
        remaining = deadline - time.monotonic()
        assert remaining > 0 and select.select([], [fd], [], remaining)[1], 'request send timeout'
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            pass


def read_all(p, until_newline=False, slow=False, limit=20):
    data = bytearray()
    deadline = time.monotonic() + limit
    fd = p.stdout.fileno()
    while len(data) < 3 * 1024 * 1024:
        remaining = deadline - time.monotonic()
        assert remaining > 0 and select.select([fd], [], [], remaining)[0], 'response timeout'
        chunk = os.read(fd, 4096 if slow else 65536)
        if not chunk:
            return bytes(data)
        data.extend(chunk)
        if until_newline and data.endswith(b'\n'):
            return bytes(data)
        if slow:
            time.sleep(0.12)
    raise AssertionError('response exceeded test bound')


def cleanup(p):
    # Test failure must not leave a hung server or orphaned subprocess.
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=1)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=3)
    for f in (p.stdin, p.stdout):
        if f and not f.closed:
            f.close()


def start(a, o):
    p = subprocess.Popen([NORA, 'mcp', '--assets', str(a), '--outputs', str(o)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, bufsize=0)
    try:
        write(p, request(0, 'initialize', {'protocolVersion': '2025-11-25'}))
        assert json.loads(read_all(p, until_newline=True, limit=3))['id'] == 0
        return p
    except BaseException:
        cleanup(p)
        raise


def run(a, o):
    # Real disconnect with request pipe left open, both idle and with work.
    for traffic in (False, True):
        p = start(a, o)
        try:
            if traffic:
                write(p, preview(1))
            p.stdout.close()
            assert p.wait(timeout=2) == 1, 'abandoned stdout must fail, not claim delivery'
        finally:
            cleanup(p)
    # Stalled consumer with request pipe still open, and after clean EOF.
    # 8 * 256 KiB responses exceed ordinary pipe capacity, no disk output.
    burst = b''.join(preview(i) for i in range(1, 9))
    for eof in (False, True):
        p = start(a, o)
        try:
            start_time = time.monotonic()
            write(p, burst)
            if eof:
                p.stdin.close()
            assert p.wait(timeout=9) == 1, 'unread stdout must fail with bounded teardown'
            elapsed = time.monotonic() - start_time
            assert elapsed >= 4.5, 'response stalled before the advertised allowance'
        finally:
            cleanup(p)
    # Slow but progressing output must not hit a whole-frame deadline. EOF
    # still drains every accepted request with normal JSON-RPC framing.
    p = start(a, o)
    try:
        write(p, preview(1) + request(2, 'ping'))
        p.stdin.close()
        start_time = time.monotonic()
        payload = read_all(p, slow=True)
        elapsed = time.monotonic() - start_time
        assert elapsed > 5, 'slow reader fixture did not exceed whole-frame timeout'
        replies = {obj['id']: obj for obj in map(json.loads, payload.splitlines())}
        assert set(replies) == {1, 2} and replies[2]['result'] == {}
        assert not replies[1]['result']['isError'] and len(payload) > 250000
        assert p.wait(timeout=2) == 0, 'healthy request EOF must drain successfully'
    finally:
        cleanup(p)
    assert not list(o.iterdir()), 'inline preview created unexpected output'


with tempfile.TemporaryDirectory(prefix='nora-mcp-stdio-') as tmp:
    a, o = Path(tmp) / 'in', Path(tmp) / 'out'
    a.mkdir()
    o.mkdir()
    with wave.open(str(a / 'clip.wav'), 'wb') as f:
        f.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        f.writeframes(b'\x10\x00' * 96000)
    run(a, o)
print('Nora: actual OS stdio half-close, stalled peer, slow progress and clean EOF passed')
