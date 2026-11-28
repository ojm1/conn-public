#!/usr/bin/env python3
"""keys.py, checked without 1Password and without servers: every server
script runs through a local sh against a temp HOME (hosts.run_argv
patched, as test_agent_api does), once with this machine's tools and once
with a macOS-like PATH (shasum, not sha256sum; base64 -D; awk in POSIX
mode). op is a fake script that records its argv and stdin.

    python3 tests/test_keys.py
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hosts  # noqa: E402
import keys as K  # noqa: E402

failures = 0
total = 0


def check(label: str, passed: bool, detail: str = "") -> None:
    global failures, total
    total += 1
    failures += not passed
    print(f"{'ok  ' if passed else 'FAIL'} {label}"
          + (f"\n     {detail}" if detail and not passed else ""))


def raises(fn, exc=Exception):
    """The exception fn raises (of type exc), or None."""
    try:
        fn()
    except exc as e:
        return e
    return None


SECRET = "s3cr3t-Value-9f8e7d"


# ---------------------------------------------------------------------------
# A fake server: local sh, temp HOME, every run recorded
# ---------------------------------------------------------------------------

class Server:
    """hosts.run_argv pointed at a local sh with HOME=`home` (and, for the
    mac flavour, a PATH of our own), and subprocess.run wrapped so each
    round trip's argv, stdin, stdout and stderr are kept for inspection."""

    def __init__(self, home: Path, path_env: str | None = None):
        self.home = home
        self.path_env = path_env
        self.runs: list[dict] = []

    def __enter__(self):
        self._argv, self._run = hosts.run_argv, subprocess.run
        extra = [f"PATH={self.path_env}"] if self.path_env else []
        sh = shutil.which("sh")
        hosts.run_argv = lambda host, opts=None: (
            ["env", f"HOME={self.home}", *extra, sh])
        real = self._run

        def recording(argv, *a, **kw):
            done = real(argv, *a, **kw)
            self.runs.append({"argv": list(argv), "input": kw.get("input"),
                              "stdout": done.stdout, "stderr": done.stderr})
            return done
        subprocess.run = recording
        return self

    def __exit__(self, *exc):
        hosts.run_argv, subprocess.run = self._argv, self._run

    def leaked(self, value: str, *, skip_stdout_of: int | None = None) -> list[str]:
        """Where `value` showed up in the clear: argv, the script itself,
        stdout or stderr of any run."""
        v = value.encode()
        where = []
        for i, r in enumerate(self.runs):
            if any(value in a for a in r["argv"]):
                where.append(f"run {i} argv")
            if r["input"] and v in r["input"]:
                where.append(f"run {i} script")
            if v in (r["stdout"] or b"") and i != skip_stdout_of:
                where.append(f"run {i} stdout")
            if v in (r["stderr"] or b""):
                where.append(f"run {i} stderr")
        return where


def mac_path(tmp: Path) -> str:
    """A bin folder that looks like macOS to the scripts: no sha256sum, a
    shasum that wants -a 256, a base64 that decodes only with -D, and awk
    held to POSIX."""
    bindir = tmp / "macbin"
    bindir.mkdir()
    for tool in ("cat", "cp", "chmod", "mv", "mkdir", "rm", "find", "env",
                 "sh", "printf", "ls"):
        real = shutil.which(tool)
        if real:
            (bindir / tool).symlink_to(real)
    sha, b64, awk = (shutil.which(t) for t in ("sha256sum", "base64", "awk"))
    scripts = {
        "shasum": f'[ "$1" = -a ] && [ "$2" = 256 ] || exit 2\nexec {sha}\n',
        # Old macOS: -d is not an option, -D decodes, no args encodes on one line.
        "base64": (f'case "$1" in -D) exec {b64} -d ;; "") exec {b64} -w0 ;;'
                   f' *) echo "base64: invalid option" >&2; exit 64 ;; esac\n'),
        "awk": (f'exec {awk} --posix "$@"\n' if "gawk" in os.path.realpath(awk)
                else f'exec {awk} "$@"\n'),
    }
    for name, body in scripts.items():
        p = bindir / name
        p.write_text("#!" + shutil.which("sh") + "\n" + body)
        p.chmod(0o755)
    return str(bindir)


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


# ---------------------------------------------------------------------------
# Server tests (run once per flavour)
# ---------------------------------------------------------------------------

def test_server(tmp: Path, flavour: str, path_env: str | None) -> None:
    home = tmp / f"home-{flavour}"
    home.mkdir()
    tag = f"[{flavour}] "
    with Server(home, path_env) as srv:
        # --- send into a file (and folder) that doesn't exist
        env = home / "app" / "sub" / ".env"
        K.send("box", "~/app/sub/.env", "API_KEY", SECRET)
        check(tag + "send: creates the folder and the file",
              env.read_bytes() == f"API_KEY={SECRET}\n".encode(),
              repr(env.read_bytes() if env.exists() else None))
        check(tag + "send: new file is mode 600", mode(env) == 0o600,
              oct(mode(env)))
        check(tag + "send: no .bak when there was nothing before",
              not (env.parent / ".env.bak").exists())
        check(tag + "send: no temp file left behind",
              sorted(p.name for p in env.parent.iterdir()) == [".env"],
              str(list(env.parent.iterdir())))

        # --- replace in place; every other line byte for byte
        before = (b"# top comment\n"
                  b"APP_ENV=production\n"
                  b"  export API_KEY=old-value  # trailing\n"
                  b"WIN=crlf-line\r\n"
                  b"\n"
                  b"OTHER=\"keep me\"\n"
                  b"API_KEY=duplicate-later\n"
                  b"LAST=1\n")
        env.write_bytes(before)
        env.chmod(0o644)
        K.send("box", "~/app/sub/.env", "API_KEY", "new")
        after = env.read_bytes()
        want = (b"# top comment\n"
                b"APP_ENV=production\n"
                b"export API_KEY=new\n"
                b"WIN=crlf-line\r\n"
                b"\n"
                b"OTHER=\"keep me\"\n"
                b"LAST=1\n")
        check(tag + "send: replaces the line in place, keeps export, drops "
              "the later duplicate, leaves the rest alone",
              after == want, repr(after))
        check(tag + "send: previous file kept as .env.bak",
              (env.parent / ".env.bak").read_bytes() == before)
        check(tag + "send: mode 600 on the file and the .bak",
              mode(env) == 0o600 and mode(env.parent / ".env.bak") == 0o600,
              f"{oct(mode(env))} {oct(mode(env.parent / '.env.bak'))}")

        # --- CRLF files stay CRLF
        crlf = home / "win" / ".env"
        crlf.parent.mkdir()
        crlf.write_bytes(b"A=1\r\nAPI_KEY=old\r\nB=2\r\n")
        K.send("box", "~/win/.env", "API_KEY", "fresh")
        check(tag + "CRLF: replaced line keeps its CRLF, others untouched",
              crlf.read_bytes() == b"A=1\r\nAPI_KEY=fresh\r\nB=2\r\n",
              repr(crlf.read_bytes()))
        K.send("box", "~/win/.env", "NEW_ONE", "x")
        check(tag + "CRLF: a line appended to a CRLF file is CRLF too",
              crlf.read_bytes() == b"A=1\r\nAPI_KEY=fresh\r\nB=2\r\nNEW_ONE=x\r\n",
              repr(crlf.read_bytes()))
        check(tag + "CRLF: the value reads back without the CR",
              K.read_value("box", "~/win/.env", "API_KEY") == "fresh")

        # --- awkward values round-trip: send, read back, hash matches,
        # and a shell sourcing the file sees the same value
        awkward = ["has space", 'dq"uote', "sq'uote", "dollar$HOME${X}",
                   "back\\slash\\", "hash # not a comment", "#leading",
                   "tab\there", "`uname`", "ünïcødé ✓", "=eq=", "",
                   "  padded  ", "a\\\"b", "$(id)"]
        for i, value in enumerate(awkward):
            name = f"V{i}"
            K.send("box", "~/q/.env", name, value)
            back = K.read_value("box", "~/q/.env", name)
            status = K.env_status("box", "~/q/.env", {name: K.sha256(value)})
            check(tag + f"quoting: {value!r} round-trips",
                  back == value and status == {name: "ok"},
                  f"read {back!r}, status {status}, line "
                  f"{(home / 'q/.env').read_text().splitlines()[-1]!r}")
        names = " ".join(f'"$V{i}"' for i in range(len(awkward)))
        sourced = subprocess.run(
            ["sh", "-c", f'. "$1"; printf "%s\\n" {names}', "sh",
             str(home / "q/.env")],
            capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
        check(tag + "quoting: a shell sourcing the file reads every value",
              sourced.stdout.split("\n")[:-1] == awkward,
              repr(sourced.stdout) + sourced.stderr)
        check(tag + "quoting: plain values are written bare",
              f"V{awkward.index('=eq=')}==eq=" in
              (home / "q/.env").read_text().splitlines())

        # --- values that can't be a .env line
        for bad in ("two\nlines", "cr\rhere", "nul\0"):
            e = raises(lambda: K.send("box", "~/q/.env", "BAD", bad),
                       ValueError)
            check(tag + f"refuses a value with {bad[-5:]!r}",
                  e is not None and "line break" in str(e) and bad not in str(e),
                  repr(e))
        check(tag + "a refused value left the file alone",
              "BAD" not in (home / "q/.env").read_text())

        # --- env_status: ok / stale / miss, and a missing file
        st = home / "st" / ".env"
        st.parent.mkdir()
        st.write_text(f'GOOD="{SECRET}"\nOLD=yesterday\n# MISSING={SECRET}\n')
        srv.runs.clear()
        got = K.env_status("box", "~/st/.env", {
            "GOOD": K.sha256(SECRET), "OLD": K.sha256(SECRET),
            "MISSING": K.sha256(SECRET)})
        check(tag + "env_status: ok, stale and miss",
              got == {"GOOD": "ok", "OLD": "stale", "MISSING": "miss"}, str(got))
        check(tag + "env_status: the value never crosses the wire",
              not srv.leaked(SECRET) and not srv.leaked("yesterday"),
              str(srv.leaked(SECRET) + srv.leaked("yesterday")))
        got = K.env_status("box", "~/nowhere/.env", {"GOOD": K.sha256("x")})
        check(tag + "env_status: a missing file is all miss",
              got == {"GOOD": "miss"} and not (home / "nowhere").exists(),
              str(got))

        # --- env_names: names only, in order, each once
        names_file = home / "names" / ".env"
        names_file.parent.mkdir()
        names_file.write_text(
            "# COMMENTED=1\n"
            f"export ALPHA={SECRET}\n"
            "BETA = spaced\n"
            "\n"
            "not a line\n"
            "export\n"
            "GAMMA='single'\r\n"
            f"ALPHA={SECRET}2\n"
            "_UNDER=1\n")
        srv.runs.clear()
        got = K.env_names("box", "~/names/.env")
        check(tag + "env_names: names in file order, each once",
              got == ["ALPHA", "BETA", "GAMMA", "_UNDER"], str(got))
        check(tag + "env_names: no value in any output",
              not srv.leaked(SECRET) and not srv.leaked("spaced"),
              str(srv.leaked(SECRET)))
        check(tag + "env_names: missing file is no names",
              K.env_names("box", "~/nothing/.env") == [])

        # --- the parsing rules, on a hand-written file
        hand = home / "hand" / ".env"
        hand.parent.mkdir()
        hand.write_text(
            'A="x y" # comment\n'
            "B='lit $x \\n'\n"
            "C=plain # comment\n"
            "D =  spaced out  \n"
            "export E=1\n"
            'F="esc\\"q"\n'
            "G=\n"
            "H= # only a comment\n"
            "I=last\nI=wins\n")
        expect = {"A": "x y", "B": "lit $x \\n", "C": "plain", "D": "spaced out",
                  "E": "1", "F": 'esc"q', "G": "", "H": "", "I": "wins"}
        got = {n: K.read_value("box", "~/hand/.env", n) for n in expect}
        check(tag + "parsing: quotes, comments, export, spaces, last wins",
              got == expect, str(got))

        # --- read_value: in memory; NotFound when absent
        srv.runs.clear()
        v = K.read_value("box", "~/st/.env", "GOOD")
        check(tag + "read_value: returns the value", v == SECRET, repr(v))
        check(tag + "read_value: value comes back encoded, not in the clear",
              not srv.leaked(SECRET), str(srv.leaked(SECRET)))
        e = raises(lambda: K.read_value("box", "~/st/.env", "MISSING"),
                   K.NotFound)
        check(tag + "read_value: NotFound (a KeyError) for an absent name",
              isinstance(e, KeyError) and "MISSING" in str(e), repr(e))
        check(tag + "read_value: NotFound for an absent file",
              raises(lambda: K.read_value("box", "~/none/.env", "X"),
                     K.NotFound) is not None)

        # --- remove
        rm = home / "rm" / ".env"
        rm.parent.mkdir()
        rm.write_bytes(b"KEEP=1\nGONE=a\r\nKEEP2=2\nGONE=b\n")
        check(tag + "remove: True when the name was there",
              K.remove("box", "~/rm/.env", "GONE") is True)
        check(tag + "remove: every line of it gone, the rest untouched",
              rm.read_bytes() == b"KEEP=1\nKEEP2=2\n", repr(rm.read_bytes()))
        check(tag + "remove: .bak of the previous file",
              (rm.parent / ".env.bak").read_bytes()
              == b"KEEP=1\nGONE=a\r\nKEEP2=2\nGONE=b\n")
        (rm.parent / ".env.bak").unlink()
        check(tag + "remove: False and no rewrite when it isn't there",
              K.remove("box", "~/rm/.env", "GONE") is False
              and not (rm.parent / ".env.bak").exists())
        check(tag + "remove: False for a missing file",
              K.remove("box", "~/nope/.env", "GONE") is False
              and not (home / "nope").exists())

        # --- a symlinked .env is written through, not replaced
        shared = home / "shared" / ".env"
        shared.parent.mkdir()
        shared.write_text("A=1\n")
        rel = home / "release"
        rel.mkdir()
        (rel / ".env").symlink_to(shared)
        K.send("box", "~/release/.env", "A", "2")
        check(tag + "symlink: link kept, its target updated",
              (rel / ".env").is_symlink() and shared.read_text() == "A=2\n",
              shared.read_text())

        # --- absolute and relative paths
        K.send("box", str(home / "abs" / ".env"), "X", "1")
        K.send("box", "rel/.env", "X", "1")
        check(tag + "paths: absolute and home-relative both work",
              (home / "abs/.env").read_text() == "X=1\n"
              and (home / "rel/.env").read_text() == "X=1\n")

        # --- hostile names never reach a script
        srv.runs.clear()
        for bad in ("A;touch pwned", "1ABC", "A B", "$(touch pwned)", "A\n",
                    "", "A-B", "ÄKEY"):
            hits = [fn.__name__ for fn in (
                lambda: K.send("box", "~/h/.env", bad, "v"),
                lambda: K.remove("box", "~/h/.env", bad),
                lambda: K.read_value("box", "~/h/.env", bad),
                lambda: K.env_status("box", "~/h/.env", {bad: "0" * 64}))
                if raises(fn, ValueError) is None]
            check(tag + f"hostile name {bad!r} refused everywhere", not hits,
                  str(hits))
        check(tag + "hostile names: no script ran, nothing created",
              not srv.runs and not (home / "h").exists()
              and not list(home.rglob("pwned")))

        # --- find_env_files
        for rel_path in ("proj/.env", "proj/.env.production", "proj/.env.example",
                         "proj/.env.bak", "proj/node_modules/pkg/.env",
                         "proj/vendor/x/.env", ".cache/x/.env", "a/b/c/.env",
                         "a/b/c/d/.env", ".env"):
            p = home / "find" / rel_path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("X=1\n")
        fhome = home / "find"
        saved = hosts.run_argv
        hosts.run_argv = lambda host, opts=None: (
            saved(host)[:1] + [f"HOME={fhome}"] + saved(host)[2:])
        got = K.find_env_files("box")
        hosts.run_argv = saved
        check(tag + "find_env_files: ~/ paths, skipping dependency folders, "
              "templates and too-deep files",
              got == ["~/.env", "~/a/b/c/.env", "~/proj/.env",
                      "~/proj/.env.production"], str(got))

    # --- the whole run never let SECRET out except read_value's encoded reply
    check(tag + "no value was ever on a command line",
          not any(SECRET in a for r in srv.runs for a in r["argv"]))


def test_server_errors(tmp: Path) -> None:
    real = hosts.run_argv
    try:
        K.SERVER_TIMEOUT, saved_timeout = 1, K.SERVER_TIMEOUT
        hosts.run_argv = lambda host, opts=None: ["sleep", "5"]
        e = raises(lambda: K.env_names("slow", "~/.env"), K.ServerError)
        check("errors: a server that hangs times out with a plain message",
              e is not None and "did not answer" in str(e), repr(e))
        K.SERVER_TIMEOUT = saved_timeout

        hosts.run_argv = lambda host, opts=None: [
            "sh", "-c", f"cat >/dev/null; echo 'ssh: oops {SECRET}' >&2; exit 255"]
        e = raises(lambda: K.send("bad", "~/.env", "K", SECRET), K.ServerError)
        check("errors: a failed send's message never holds the value",
              e is not None and SECRET not in str(e) and "bad" in str(e), repr(e))

        hosts.run_argv = lambda host, opts=None: ["/nonexistent/ssh"]
        e = raises(lambda: K.env_names("gone", "~/.env"), K.ServerError)
        check("errors: no transport is a ServerError, not an OSError",
              e is not None, repr(e))

        home = tmp / "home-err"
        (home / "ro").mkdir(parents=True)
        (home / "ro" / ".env").write_text("A=1\n")
        (home / "ro").chmod(0o500)
        hosts.run_argv = lambda host, opts=None: ["env", f"HOME={home}", "sh"]
        e = raises(lambda: K.send("box", "~/ro/.env", "A", "2"), K.ServerError)
        (home / "ro").chmod(0o700)
        check("errors: an unwritable folder says which step failed",
              e is not None and "could not be written" in str(e)
              and (home / "ro/.env").read_text() == "A=1\n", repr(e))

        check("errors: ~user paths are refused",
              raises(lambda: K.send("box", "~root/.env", "A", "1"),
                     ValueError) is not None)
    finally:
        hosts.run_argv = real


# ---------------------------------------------------------------------------
# 1Password: a fake op
# ---------------------------------------------------------------------------

FAKE_OP = r'''
import json, os, sys
log = os.environ["FAKE_OP_LOG"]
data = sys.stdin.read() if not sys.stdin.isatty() else ""
with open(log, "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "stdin": data}) + "\n")
args = sys.argv[1:]
if os.environ.get("FAKE_OP_FAIL"):
    sys.stderr.write("[ERROR] 2026/11/26 10:00:00 could not save: " + data + "\n")
    sys.exit(1)
if os.environ.get("FAKE_OP_NOACCT"):
    sys.stderr.write("[ERROR] 2026/11/26 10:00:00 No accounts configured for use with 1Password CLI.\n")
    sys.exit(1)
if args[:2] == ["account", "list"]:
    sys.stdout.write(os.environ.get("FAKE_OP_ACCOUNTS", "[]"))
elif args[0] == "read":
    sys.stdout.write(os.environ["FAKE_OP_VALUE"])
elif args[:2] == ["item", "create"]:
    t = json.loads(data)
    sys.stdout.write(json.dumps({"id": "abc123xyz", "title": t["title"],
                                 "vault": {"id": "v1", "name": "Servers"},
                                 "fields": t["fields"]}))
elif args[:2] == ["item", "get"]:
    sys.stdout.write(json.dumps({"id": "abc123xyz", "title": args[2],
        "fields": [{"id": "username", "label": "username", "value": "me"},
                   {"id": "credential", "label": "credential",
                    "type": "CONCEALED", "value": "old-value"},
                   {"id": "x1", "label": "token", "value": "in-section",
                    "section": {"id": "s1", "label": "Prod"}}]}))
elif args[:2] == ["item", "edit"]:
    sys.stdout.write("ok")
else:
    sys.stderr.write("unknown command\n"); sys.exit(2)
'''


def test_op(tmp: Path) -> None:
    fake = tmp / "fake-op"
    fake.write_text(f"#!{sys.executable}\n{FAKE_OP}")
    fake.chmod(0o755)
    log = tmp / "op-log.jsonl"
    os.environ["FAKE_OP_LOG"] = str(log)
    saved_op = K.OP
    K.OP = str(fake)

    def calls():
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return [json.loads(x) for x in lines]

    try:
        # --- accounts
        e = raises(K.accounts, K.OpError)
        check("op: no accounts is an OpError pointing at the app setting",
              e is not None and "Integrate with 1Password CLI" in str(e), repr(e))
        os.environ["FAKE_OP_ACCOUNTS"] = json.dumps(
            [{"url": "my.1password.com", "email": "a@b", "account_uuid": "U1"}])
        got = K.accounts()
        check("op: accounts() lists them",
              len(got) == 1 and got[0]["account_uuid"] == "U1", str(got))
        check("op: accounts() ran `op account list --format json`",
              calls()[-1]["argv"] == ["account", "list", "--format", "json"])
        os.environ["FAKE_OP_NOACCT"] = "1"
        e = raises(lambda: K.read("op://V/I/f", "acct"), K.OpError)
        del os.environ["FAKE_OP_NOACCT"]
        check("op: op's own 'no accounts' error becomes the same hint",
              e is not None and "Integrate with 1Password CLI" in str(e), repr(e))
        calls()

        # --- read
        os.environ["FAKE_OP_VALUE"] = SECRET
        v = K.read("op://Servers/Missive API key/credential", "widgets")
        c = calls()[-1]
        check("op: read() returns the value from stdout", v == SECRET, repr(v))
        check("op: read() names the account and the ref",
              c["argv"] == ["read", "--no-newline", "--account", "widgets", "--",
                            "op://Servers/Missive API key/credential"],
              str(c["argv"]))
        check("op: bad refs and missing accounts refused before op runs",
              raises(lambda: K.read("Servers/x/y", "a"), ValueError) is not None
              and raises(lambda: K.read("op://a/b/c", ""), K.OpError) is not None
              and raises(lambda: K.read("op://a/b/c", "--x"), K.OpError)
              is not None and not calls())

        # --- create: value on stdin only
        ref = K.create("personal", "Servers", "Missive API key", "credential",
                       SECRET)
        c = calls()
        check("op: create() returns an id-based ref",
              ref == "op://Servers/abc123xyz/credential", ref)
        check("op: create() keeps the value off argv",
              all(SECRET not in a for x in c for a in x["argv"]), str(c))
        tmpl = json.loads(c[-1]["stdin"])
        check("op: create() pipes a template holding the value",
              c[-1]["argv"][:2] == ["item", "create"] and c[-1]["argv"][-1] == "-"
              and "--account" in c[-1]["argv"] and "personal" in c[-1]["argv"]
              and tmpl["category"] == "API_CREDENTIAL"
              and tmpl["fields"][0]["value"] == SECRET
              and tmpl["fields"][0]["type"] == "CONCEALED", str(c[-1]))
        check("op: create() refuses a multi-line value",
              raises(lambda: K.create("a", "V", "t", "f", "x\ny"), ValueError)
              is not None and not calls())

        # --- update: get, edit one field, pipe back
        K.update("op://Servers/Missive API key/credential", "widgets", SECRET)
        c = calls()
        check("op: update() gets the item then edits it",
              [x["argv"][:2] for x in c] == [["item", "get"], ["item", "edit"]]
              and all("widgets" in x["argv"] for x in c), str(c))
        check("op: update() keeps the value off argv",
              all(SECRET not in a for x in c for a in x["argv"]))
        sent = json.loads(c[-1]["stdin"])
        by_id = {f["id"]: f["value"] for f in sent["fields"]}
        check("op: update() changes only that field",
              by_id == {"username": "me", "credential": SECRET,
                        "x1": "in-section"}, str(by_id))
        K.update("op://Servers/Missive API key/Prod/token", "widgets", "new2")
        sent = json.loads(calls()[-1]["stdin"])
        check("op: update() finds a field by section and label",
              {f["id"]: f["value"] for f in sent["fields"]}["x1"] == "new2")
        e = raises(lambda: K.update("op://S/I/nofield", "b", "v"), K.OpError)
        check("op: update() on a missing field is an OpError",
              e is not None and "nofield" in str(e), repr(e))
        calls()

        # --- failures never echo the value
        os.environ["FAKE_OP_FAIL"] = "1"
        e = raises(lambda: K.create("a", "V", "t", "credential", SECRET),
                   K.OpError)
        del os.environ["FAKE_OP_FAIL"]
        check("op: an op error that echoes its input is scrubbed",
              e is not None and SECRET not in str(e)
              and "could not save" in str(e), repr(e))
        check("op: and the exception chain holds nothing either",
              e is not None and e.__cause__ is None and e.__context__ is None
              or (e is not None and SECRET not in repr(e.__context__)))

        calls()

        # --- injection points
        e = raises(lambda: K.accounts(op=str(tmp / "no-such-op")), K.OpError)
        check("op: a missing op binary says so",
              e is not None and "not installed" in str(e), repr(e))
        e = raises(lambda: K._op(["item", "edit", SECRET], secret=SECRET),
                   K.OpError)
        check("op: refuses outright to put the secret in argv",
              e is not None and not calls(), repr(e))

        # --- import: server -> memory -> op stdin
        home = tmp / "home-import"
        (home / "app").mkdir(parents=True)
        (home / "app/.env").write_text(f'STRIPE_SECRET="{SECRET}"\n')
        with Server(home) as srv:
            ref = K.import_key("box", "~/app/.env", "STRIPE_SECRET", "widgets",
                               "Servers")
        c = calls()
        check("op: import_key() copies the server's value into a new item",
              ref == "op://Servers/abc123xyz/credential"
              and json.loads(c[-1]["stdin"])["fields"][0]["value"] == SECRET
              and json.loads(c[-1]["stdin"])["title"] == "STRIPE_SECRET", ref)
        check("op: import_key() kept the value off every argv",
              all(SECRET not in a for x in c for a in x["argv"])
              and not any(SECRET in a for r in srv.runs for a in r["argv"]))
    finally:
        K.OP = saved_op
        for k in ("FAKE_OP_ACCOUNTS", "FAKE_OP_VALUE", "FAKE_OP_FAIL",
                  "FAKE_OP_NOACCT"):
            os.environ.pop(k, None)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def test_config(tmp: Path) -> None:
    path = tmp / "cfg" / "keys.toml"
    cfg = K.load(path)
    check("config: a missing file is an empty Config",
          cfg.keys == {} and cfg.accounts == {})
    cfg.accounts = {"widgets": "widgets.1password.com", "odd name": 'q"uote'}
    K.set_key(cfg, K.Key("MISSIVE_API_KEY", project="personal",
                         ref="op://Servers/Missive API key/credential",
                         account="my.1password.com",
                         why='Missive tools\n"inbox" sync \\ ünï',
                         targets=["mini:~/missive-tools/.env"]))
    K.set_key(cfg, K.Key("STRIPE_KEY", project="widgets",
                         ref="op://Widgets/abc/credential"))
    K.save(cfg, path)
    back = K.load(path)
    check("config: save then load round-trips every field",
          back == cfg, f"{back}\n     != {cfg}")
    check("config: account_for prefers the key's own account",
          back.account_for("MISSIVE_API_KEY") == "my.1password.com")
    check("config: account_for falls back to the project default",
          back.account_for("STRIPE_KEY") == "widgets.1password.com")
    K.set_key(back, K.Key("ORPHAN", project="acme"))
    e = raises(lambda: back.account_for("ORPHAN"), K.ConfigError)
    check("config: no account anywhere is a ConfigError", e is not None, repr(e))

    check("config: add_target adds once",
          K.add_target(back, "STRIPE_KEY", "web-01:~/site/.env")
          and not K.add_target(back, "STRIPE_KEY", "web-01:~/site/.env")
          and back.keys["STRIPE_KEY"].targets == ["web-01:~/site/.env"])
    check("config: add_target refuses a target without host:path",
          raises(lambda: K.add_target(back, "STRIPE_KEY", "nocolon"),
                 ValueError) is not None)
    check("config: remove_target",
          K.remove_target(back, "STRIPE_KEY", "web-01:~/site/.env")
          and not K.remove_target(back, "STRIPE_KEY", "web-01:~/site/.env"))
    check("config: remove_key", K.remove_key(back, "ORPHAN")
          and not K.remove_key(back, "ORPHAN"))
    K.save(back, path)
    check("config: the second save left a .bak of the first",
          K.load(path.with_name("keys.toml.bak")) == cfg)
    check("config: no temp files left beside it",
          sorted(p.name for p in path.parent.iterdir())
          == ["keys.toml", "keys.toml.bak"],
          str(list(path.parent.iterdir())))
    check("config: parse_target splits on the first colon",
          K.parse_target("mini:~/a:b/.env") == ("mini", "~/a:b/.env"))
    check("config: set_key refuses a bad name",
          raises(lambda: K.set_key(back, K.Key("BAD NAME")), ValueError)
          is not None)
    path.write_text("[keys.X\n")
    check("config: a broken file is a ConfigError",
          raises(lambda: K.load(path), K.ConfigError) is not None)
    check("parse_ref: with and without a section",
          K.parse_ref("op://V/I/f") == ("V", "I", "", "f")
          and K.parse_ref("op://V/I/S/f") == ("V", "I", "S", "f")
          and raises(lambda: K.parse_ref("op://V/I/f?attribute=otp"),
                     ValueError) is not None)


def test_target_status(tmp: Path) -> None:
    home = tmp / "home-ts"
    (home / "a").mkdir(parents=True)
    (home / "a/.env").write_text(f"K={SECRET}\n")
    (home / "b").mkdir()
    (home / "b/.env").write_text("K=old\n")
    key = K.Key("K", targets=["box:~/a/.env", "box:~/b/.env", "box:~/c/.env"])
    with Server(home):
        got = K.target_status(key, SECRET)
    check("target_status: per target ok / stale / miss",
          got == {"box:~/a/.env": "ok", "box:~/b/.env": "stale",
                  "box:~/c/.env": "miss"}, str(got))


def test_classify() -> None:
    want = {
        "APP_ENV": "plain", "APP_DEBUG": "plain", "APP_URL": "plain",
        "DB_HOST": "plain", "DB_PORT": "plain", "DB_DATABASE": "plain",
        "MAIL_FROM_ADDRESS": "plain", "LOG_CHANNEL": "plain",
        "CACHE_DRIVER": "plain", "DB_CONNECTION": "plain", "TZ": "plain",
        "NODE_ENV": "plain", "PORT": "plain", "REDIS_HOST": "plain",
        "APP_KEY": "secret", "DB_PASSWORD": "secret", "STRIPE_SECRET": "secret",
        "GITHUB_TOKEN": "secret", "MISSIVE_API_KEY": "secret",
        "SENTRY_DSN": "secret", "AWS_SECRET_ACCESS_KEY": "secret",
        "BASIC_AUTH": "secret", "PRIVATE_KEY_PATH": "secret",
        "OPENAI_APIKEY": "secret", "GOOGLE_CREDENTIALS": "secret",
        "MAIL_PASS": "secret",
        "DB_USERNAME": "unsure", "FEATURE_FLAGS": "unsure",
    }
    got = K.classify_all(list(want))
    wrong = {n: g for n, g in got.items() if g != want[n]}
    check("classify: plain settings, secrets, and the rest unsure",
          not wrong, str(wrong))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        test_config(tmp)
        test_classify()
        test_server(tmp, "linux", None)
        test_server(tmp, "macos", mac_path(tmp))
        test_server_errors(tmp)
        test_target_status(tmp)
        test_op(tmp)
    print(f"\n{total - failures}/{total} passed")
    if failures:
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
