#!/usr/bin/env python3
"""The phone's terminal bridge (terminal.py), checked without a network.

A socketpair stands in for the phone's WebSocket and `sh` for the ssh: the
bridge still runs it in a real pty, so echo, resizing and hang-up are the
real thing. Nothing remote, no tmux of yours.

    python3 tests/test_terminal.py
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import terminal as T  # noqa: E402

total = failures = 0


def check(label: str, passed: bool, detail: str = "") -> None:
    global total, failures
    total += 1
    if passed:
        print(f"ok   {label}")
    else:
        failures += 1
        print(f"FAIL {label}" + (f"   {detail}" if detail else ""))


def client_frame(opcode: int, payload: bytes) -> bytes:
    mask = os.urandom(4)
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    return head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload))


def read_server(sock, until: bytes, seconds: float = 5.0) -> tuple[bytes, list]:
    """Everything the bridge sent until `until` shows up in the output."""
    sock.settimeout(0.2)
    buf, out, ops = b"", b"", []
    end = time.monotonic() + seconds
    while time.monotonic() < end and until not in out:
        try:
            got = sock.recv(65536)
        except socket.timeout:
            continue
        if not got:
            break
        buf += got
        while len(buf) >= 2:
            n = buf[1] & 0x7F
            at = 2
            if n == 126:
                n = struct.unpack("!H", buf[2:4])[0]
                at = 4
            elif n == 127:
                n = struct.unpack("!Q", buf[2:10])[0]
                at = 10
            if len(buf) < at + n:
                break
            op = buf[0] & 0x0F
            ops.append(op)
            if op == 0x2:
                out += buf[at:at + n]
            buf = buf[at + n:]
    return out, ops


def main() -> int:
    check("handshake: RFC 6455's own example key",
          T.accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
    check("argv: a session name with anything odd in it is refused",
          all(_raises(lambda s=s: T.argv("web", s)) for s in
              ("a b", "x;y", "$(id)", "", "a" * 65)))
    remote = T.argv("web", "shell")
    check("argv: ssh with a pty to the server, tmux new-session -A shell",
          remote[:2] == ["ssh", "-tt"] and remote[-2] == "web"
          and 'tmux new-session -A -s "shell"' in remote[-1]
          and remote[remote.index("--") + 1] == "web")
    check("argv: the remote script parses in any login shell",
          not any(c in remote[-1].split("'", 1)[1].rsplit("'", 1)[0]
                  for c in "'\\!\n"))

    real = T.argv
    T.argv = lambda host, session: ["sh", "-i"]
    phone, agent = socket.socketpair()
    try:
        bridge = T.Bridge(agent, agent.makefile("rb"), "web", "shell",
                          cols=100, rows=30)
        runner = threading.Thread(target=bridge.run, daemon=True)
        runner.start()
        phone.sendall(client_frame(0x2, b"echo hel''lo-term\n"))
        out, _ = read_server(phone, b"hello-term")
        check("keystrokes reach the shell and its output comes back",
              b"hello-term" in out, repr(out[-200:]))
        phone.sendall(client_frame(0x2, b"stty size\n"))
        out, _ = read_server(phone, b"30 100")
        check("the size asked for at the start is the pty's", b"30 100" in out,
              repr(out[-200:]))
        phone.sendall(client_frame(0x1, b'{"type":"resize","cols":61,"rows":17}'))
        time.sleep(0.2)
        phone.sendall(client_frame(0x2, b"stty size\n"))
        out, _ = read_server(phone, b"17 61")
        check("a resize message resizes it", b"17 61" in out, repr(out[-200:]))
        phone.sendall(client_frame(0x9, b"hi"))
        _, ops = read_server(phone, b"\x00never", seconds=1.0)
        check("a ping is answered with a pong", 0xA in ops, repr(ops))
        phone.sendall(client_frame(0x8, struct.pack("!H", 1000)))
        runner.join(timeout=5)
        check("closing the socket ends the bridge and the process",
              not runner.is_alive() and bridge.proc.poll() is not None)
    finally:
        T.argv = real
        phone.close()
        agent.close()

    phone, agent = socket.socketpair()
    T.argv = lambda host, session: ["sh", "-c", "echo bye; exit 0"]
    try:
        bridge = T.Bridge(agent, agent.makefile("rb"), "web", "shell")
        runner = threading.Thread(target=bridge.run, daemon=True)
        runner.start()
        out, ops = read_server(phone, b"\x00never", seconds=2.0)
        phone.close()
        runner.join(timeout=5)
        check("the shell exiting closes the terminal, with a close frame",
              b"bye" in out and 0x8 in ops and not runner.is_alive(),
              repr((out, ops)))
    finally:
        T.argv = real
        agent.close()

    print(f"\n{total - failures}/{total} passed")
    return 1 if failures else 0


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


if __name__ == "__main__":
    raise SystemExit(main())
