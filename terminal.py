"""A terminal on a server, for the phone: a WebSocket on the agent's own
HTTPS port, bridged to ssh in a pseudo-terminal.

    GET /terminal/<host>?session=shell     (Upgrade: websocket)

The far end is tmux's "new-session -A": the session named `session` is
attached when it is there and made when it is not -- the desktop's Servers
tab opens the same "shell" session, so the phone and the laptop share it, and
a dropped connection loses nothing. Without tmux on the server it is a plain
login shell.

Frames, after the handshake:
  binary, phone -> agent   keystrokes, as bytes for the pty
  text,   phone -> agent   {"type": "resize", "cols": c, "rows": r}
  binary, agent -> phone   what the terminal printed
  ping / pong / close      as RFC 6455 has them

Stdlib only: it goes to the Mac mini with the agent (agent_setup.FILES).
What crosses it is never logged -- only that a terminal opened and closed.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import socket
import ssl
import struct
import subprocess
import termios
import threading

import hosts

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SESSION = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_FRAME = 1024 * 1024
IDLE = 120.0            # the app pings every 20 s; this long without a word ends it

# What runs on the far side. The login shell parses this before any sh
# exists, and it may be fish or tcsh, so (as in bin/ssh-connect) it is
# exec sh -c '...' with no single quote, backslash, ! or newline inside.
REMOTE = ("exec sh -c 'if command -v tmux >/dev/null 2>&1; then "
          "exec tmux new-session -A -s \"__S__\"; else exec \"$SHELL\" -l; fi'")


def accept_key(key: str) -> str:
    digest = hashlib.sha1((key.strip() + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def argv(host: str, session: str) -> list[str]:
    """How to reach `session` on `host` in a terminal of its own."""
    if not SESSION.match(session):
        raise ValueError("bad session name")
    if hosts.is_local(host):
        return ["sh", "-c", 'unset TMUX; exec tmux new-session -A -s "$0"',
                session]
    script = REMOTE.replace("__S__", session)
    return ["ssh", "-tt", "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={hosts.CONNECT_TIMEOUT}",
            "-o", "ServerAliveInterval=30", "--", host, script]


def frame(opcode: int, payload: bytes = b"") -> bytes:
    """One unmasked frame, server to client."""
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 1 << 16:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + payload


def read_frame(read) -> tuple[int, bytes]:
    """(opcode, payload) of one client frame -- masked, as clients must
    send them. Continuation frames are joined. `read(n)` returns exactly n
    bytes or raises."""
    opcode, chunks = None, []
    while True:
        b0, b1 = read(2)
        fin, op = b0 & 0x80, b0 & 0x0F
        if not b1 & 0x80:
            raise ConnectionError("unmasked client frame")
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", read(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", read(8))[0]
        if n > MAX_FRAME:
            raise ConnectionError("frame too large")
        mask = read(4)
        data = bytearray(read(n))
        for i in range(n):
            data[i] ^= mask[i & 3]
        if op >= 0x8:                       # control frames stand alone
            return op, bytes(data)
        if opcode is None:
            opcode = op
        chunks.append(bytes(data))
        if fin:
            return opcode, b"".join(chunks)


def set_size(fd: int, cols: int, rows: int) -> None:
    cols = max(2, min(int(cols), 1000))
    rows = max(2, min(int(rows), 500))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class Bridge:
    """One terminal: the socket on one side, ssh in a pty on the other."""

    def __init__(self, conn, rfile, host: str, session: str,
                 alive=lambda: True, cols: int = 80, rows: int = 24):
        self.conn = conn
        self.rfile = rfile
        self.alive = alive
        self.send_lock = threading.Lock()
        self.master, slave = os.openpty()
        set_size(self.master, cols, rows)
        env = dict(os.environ, TERM="xterm-256color", LANG="en_US.UTF-8")
        env.pop("TMUX", None)
        self.proc = subprocess.Popen(
            argv(host, session), stdin=slave, stdout=slave, stderr=slave,
            env=env, start_new_session=True, close_fds=True)
        os.close(slave)
        self.done = threading.Event()

    def send(self, opcode: int, payload: bytes = b"") -> None:
        with self.send_lock:
            self.conn.sendall(frame(opcode, payload))

    def _pump_out(self) -> None:
        """pty -> socket, until ssh ends or the socket goes."""
        try:
            while not self.done.is_set():
                ready, _, _ = select.select([self.master], [], [], 1.0)
                if not ready:
                    if self.proc.poll() is not None:
                        break
                    continue
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    break                   # EIO: the far side closed
                if not data:
                    break
                self.send(0x2, data)
        except (OSError, ssl.SSLError):
            pass
        finally:
            self.done.set()
            try:
                self.send(0x8, struct.pack("!H", 1000))
            except (OSError, ssl.SSLError):
                pass

    def _read(self, n: int) -> bytes:
        data = self.rfile.read(n)
        if data is None or len(data) != n:
            raise ConnectionError("closed")
        return data

    def run(self) -> None:
        out = threading.Thread(target=self._pump_out, name="terminal-out",
                               daemon=True)
        out.start()
        try:
            while not self.done.is_set() and self.alive():
                try:
                    opcode, data = read_frame(self._read)
                except (socket.timeout, TimeoutError):
                    break                   # quiet too long: let it go
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    self.send(0xA, data)
                elif opcode == 0x2:
                    os.write(self.master, data)
                elif opcode == 0x1:
                    self._control(data)
        except (OSError, ssl.SSLError, ConnectionError, ValueError):
            pass
        finally:
            self.close()
            out.join(timeout=3)

    def _control(self, data: bytes) -> None:
        try:
            message = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if isinstance(message, dict) and message.get("type") == "resize":
            try:
                set_size(self.master, message.get("cols", 80),
                         message.get("rows", 24))
            except (TypeError, ValueError, OSError):
                pass

    def close(self) -> None:
        """ssh goes; the tmux session on the server stays."""
        self.done.set()
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGHUP)
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            os.close(self.master)
        except OSError:
            pass
