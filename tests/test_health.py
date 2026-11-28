#!/usr/bin/env python3
"""health.py: the server health probe, its judgement, and its fixes.

    python3 tests/test_health.py

parse() and issues() are fed canned output from an Ubuntu box and a Mac.
SCRIPT is run for real on this machine through sh, and again with HOME
pointed at a folder of the test's own holding a fake claude and tmux config.
The fixes only ever run against a temp HOME with a fake tmux first on PATH
that records what it was asked, so nothing touches the real tmux server,
the real ~/.tmux.conf or any server. No ssh.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import health as H  # noqa: E402
import hosts  # noqa: E402

FAILURES = 0


def check(name: str, passed: bool, detail: str = "") -> None:
    global FAILURES
    FAILURES += not passed
    print(f"{'ok  ' if passed else 'FAIL'} {name}"
          + (f"   {detail}" if detail and not passed else ""))


UBUNTU = """\
Welcome to Ubuntu 24.04.5 LTS
health=1
os=Ubuntu 24.04.5 LTS
platform=Linux
kernel=6.8.0-138-generic
uptime_s=7372007
cpus=2
load1=5.30
mem_total_kb=4003916
mem_avail_kb=1590588
disk_pct=96
disk_free_kb=3145728
disk_total_kb=78067612
claude=2.1.99
claude_path=/home/tsw/.local/bin/claude
claude_account=Acme Corp=Pty
tmux=3.4
tmux_running=1
tmux_mouse=off
tmux_conf_mouse=
tmux_history=2000
tmux_history_src=live
end=1
"""

MAC = """\
health=1
os=macOS 26.7.3
platform=Darwin
kernel=25.6.0
uptime_s=3801600
cpus=10
load1=2.09
mem_total_kb=16777216
mem_avail_kb=
disk_pct=81
disk_free_kb=29160092
disk_total_kb=239362496
claude=
claude_path=
claude_account=
tmux=3.8
tmux_running=0
tmux_mouse=conf-on
tmux_conf_mouse=on
tmux_history=50000
tmux_history_src=conf
end=1
"""


def test_parse_and_issues() -> None:
    u = H.parse(UBUNTU)
    check("parse: numbers are numbers", u["cpus"] == 2 and u["load1"] == 5.3
          and u["uptime_s"] == 7372007 and u["disk_pct"] == 96, repr(u))
    check("parse: a motd line is skipped", "Welcome to Ubuntu 24.04.5 LTS" not in str(u.keys()))
    check("parse: only the first = splits", u["claude_account"] == "Acme Corp=Pty")
    m = H.parse(MAC)
    check("parse: a blank number is None", m["mem_avail_kb"] is None)
    check("parse: a blank string stays blank", m["claude"] == "")

    found = H.issues(u, latest_claude="2.1.332")
    titles = [i.title for i in found]
    by_fix = {i.fix: i for i in found}
    check("issues ubuntu: disk 96% is bad and first",
          found[0].level == "bad" and found[0].fix == "disk"
          and "96%" in found[0].title and "3.0 GB" in found[0].detail, repr(found[0]))
    check("issues ubuntu: mouse off warns, with the words the page shows",
          by_fix.get("mouse_on") is not None
          and by_fix["mouse_on"].title == "tmux mouse is off"
          and by_fix["mouse_on"].detail == "Scrolling in chats won't work"
          and by_fix["mouse_on"].level == "warn")
    check("issues ubuntu: 2000 lines of history is info",
          by_fix.get("history") is not None and by_fix["history"].level == "info")
    check("issues ubuntu: 2.1.99 is older than 2.1.332 (by number, not text)",
          by_fix.get("update_claude") is not None, repr(titles))
    check("issues ubuntu: load 5.3 on 2 CPUs is high",
          any(i.title == "Load is high" for i in found), repr(titles))
    check("issues ubuntu: Linux uptime of 85 days says nothing about rebooting",
          "reboot" not in by_fix)
    check("issues: no latest version, no out-of-date warning",
          "update_claude" not in {i.fix for i in H.issues(u)})
    check("issues: the same version is not out of date",
          "update_claude" not in {i.fix for i in H.issues(u, "2.1.99")})

    found = H.issues(m, latest_claude="2.1.332")
    by_fix = {i.fix: i for i in found}
    check("issues mac: 44 days up says reboot before 49",
          by_fix.get("reboot") is not None
          and by_fix["reboot"].title == "Reboot before 49 days"
          and "44 days" in by_fix["reboot"].detail, repr(found))
    check("issues mac: no claude is a warning with install offered",
          by_fix.get("install_claude") is not None
          and by_fix["install_claude"].level == "warn")
    check("issues mac: disk 81% warns", by_fix.get("disk") is not None
          and by_fix["disk"].level == "warn")
    check("issues mac: mouse on in the config is fine", "mouse_on" not in by_fix)
    check("issues mac: 50000 lines is fine", "history" not in by_fix)
    check("issues mac: load 2.09 on 10 CPUs is fine",
          not any(i.title == "Load is high" for i in found))
    check("issues mac: worst first",
          [i.level for i in found] == sorted(
              (i.level for i in found), key=lambda l: H._ORDER[l]))
    young = dict(m, uptime_s=39 * 86400)
    check("issues mac: 39 days up is fine",
          "reboot" not in {i.fix for i in H.issues(young)})
    check("issues: tmux missing is a warning, and no tmux option nags",
          [i.title for i in H.issues({"tmux": "", "tmux_mouse": "",
                                      "claude": "2.1.1"})]
          == ["tmux is not installed"])
    check("issues: a healthy box has nothing to say",
          H.issues({"tmux": "3.4", "tmux_mouse": "on", "tmux_history": 50000,
                    "claude": "2.1.332", "disk_pct": 40, "load1": 0.5,
                    "cpus": 4, "platform": "Linux", "uptime_s": 99 * 86400},
                   "2.1.332") == [])
    check("newest: by number", H.newest(["2.1.99", "2.1.332", "", "x"]) == "2.1.332")
    check("newest: nothing", H.newest(["", None]) == "")


KEYS = ("os platform kernel uptime_s cpus load1 mem_total_kb mem_avail_kb "
        "disk_pct disk_free_kb disk_total_kb claude claude_path claude_account "
        "tmux tmux_running tmux_mouse tmux_conf_mouse tmux_history "
        "tmux_history_src").split()


def test_script_here() -> None:
    """The real probe on this laptop: read-only, so safe against the real
    HOME, and it must be quick."""
    started = time.monotonic()
    done = subprocess.run(["sh"], input=H.SCRIPT.encode(), capture_output=True,
                          timeout=30)
    took = time.monotonic() - started
    info = H.parse(done.stdout.decode())
    missing = [k for k in KEYS if k not in info]
    check("script here: every key is printed", not missing and done.returncode == 0,
          f"missing {missing}, rc {done.returncode}, err {done.stderr[-300:]!r}")
    check("script here: under 2s", took < 2, f"{took:.2f}s")
    check("script here: numbers read", all(isinstance(info.get(k), int)
                                           for k in ("uptime_s", "cpus", "disk_pct")),
          repr(info))
    check("script here: nothing on stderr", not done.stderr.strip(),
          repr(done.stderr[-300:]))
    try:
        got = H.check(hosts.LOCAL)
        check("check local: parsed, with rtt_ms", got["host"] == "local"
              and isinstance(got["rtt_ms"], int) and "health" not in got
              and "end" not in got and got.get("os"))
    except H.HealthError as exc:
        check("check local: parsed, with rtt_ms", False, str(exc))


def fake_bin(tmp: Path) -> tuple[Path, Path]:
    """A bin folder with a tmux that records its argv in a log and answers
    like a server that is (FAKE_TMUX_RUNNING=1) or is not running."""
    bin_ = tmp / "bin"
    bin_.mkdir(exist_ok=True)
    log = tmp / "tmux.log"
    tmux = bin_ / "tmux"
    tmux.write_text(f"""#!/bin/sh
printf '%s\\n' "$*" >> {log}
case "$1" in
  -V) echo "tmux 3.4"; exit 0 ;;
  show|show-options)
    [ "$FAKE_TMUX_RUNNING" = 1 ] || {{ echo "no server running" >&2; exit 1; }}
    case "$3" in mouse) echo off ;; history-limit) echo 2000 ;; esac
    exit 0 ;;
  set|set-option) [ "$FAKE_TMUX_RUNNING" = 1 ] || exit 1; exit 0 ;;
esac
exit 0
""")
    tmux.chmod(0o755)
    return bin_, log


def run_in(home: Path, script: str, bin_: Path, running: bool) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(home), PATH=f"{bin_}:{os.environ['PATH']}",
               FAKE_TMUX_RUNNING="1" if running else "0")
    env.pop("TMUX", None)
    env.pop("XDG_CONFIG_HOME", None)
    return subprocess.run(["sh"], input=script.encode(), capture_output=True,
                          env=env, timeout=30)


def test_script_fake_home(tmp: Path) -> None:
    home = tmp / "probe-home"
    (home / ".local" / "bin").mkdir(parents=True)
    claude = home / ".local" / "bin" / "claude"
    calls = tmp / "claude.log"
    claude.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {calls}\n'
                      'echo "2.1.300 (Claude Code)"\n')
    claude.chmod(0o755)
    (home / ".claude.json").write_text(
        '{\n  "numStartups": 3,\n  "oauthAccount": {\n'
        '    "emailAddress": "someone@example.com",\n'
        '    "organizationName": "Example Org",\n    "x": 1\n  }\n}\n')
    (home / ".tmux.conf").write_text(
        "set -g mouse off\nset -g mouse on  # wheel\nset-option -g history-limit 20000\n")
    bin_, log = fake_bin(tmp)
    info = H.parse(run_in(home, H.SCRIPT, bin_, running=False).stdout.decode())
    check("script: claude in ~/.local/bin, its version", info.get("claude") == "2.1.300"
          and info.get("claude_path") == str(claude), repr(info))
    check("script: claude was only asked --version",
          calls.read_text().split("\n")[:-1] == ["--version"], calls.read_text())
    check("script: the account name, value only", info.get("claude_account") == "Example Org")
    check("script: no server, the config's last mouse line wins -> conf-on",
          info.get("tmux_mouse") == "conf-on" and info.get("tmux_running") == 0, repr(info))
    check("script: history from the config",
          info.get("tmux_history") == 20000 and info.get("tmux_history_src") == "conf")
    info = H.parse(run_in(home, H.SCRIPT, bin_, running=True).stdout.decode())
    check("script: a running server's own value beats the config",
          info.get("tmux_mouse") == "off" and info.get("tmux_history") == 2000
          and info.get("tmux_history_src") == "live", repr(info))
    asked = [line.split()[0] for line in log.read_text().splitlines()]
    check("script: tmux was only asked -V and show", set(asked) <= {"-V", "show"},
          log.read_text())

    (home / ".tmux.conf").unlink()
    info = H.parse(run_in(home, H.SCRIPT, bin_, running=False).stdout.decode())
    check("script: no config, no server -> off, default history",
          info.get("tmux_mouse") == "off" and info.get("tmux_history") == 2000
          and info.get("tmux_history_src") == "default", repr(info))


def test_check_and_route(tmp: Path) -> None:
    real_argv, real_resolve = hosts.run_argv, hosts.resolve
    home = tmp / "check-home"
    home.mkdir()
    try:
        hosts.run_argv = lambda host, opts=None: ["env", f"HOME={home}", "sh"]
        got = H.check("box")
        check("check: a remote host goes through run_argv",
              got["host"] == "box" and "disk_pct" in got, repr(got)[:200])
        hosts.run_argv = lambda host, opts=None: [
            "sh", "-c", "cat >/dev/null; echo 'Permission denied (publickey).' >&2; exit 255"]
        try:
            H.check("box")
            check("check: ssh failing raises HealthError with its reason", False)
        except H.HealthError as exc:
            check("check: ssh failing raises HealthError with its reason",
                  "Permission denied" in str(exc), str(exc))
        hosts.run_argv = lambda host, opts=None: ["sh", "-c", "cat >/dev/null; echo health=1"]
        try:
            H.check("box")
            check("check: output that stops part way is an error", False)
        except H.HealthError as exc:
            check("check: output that stops part way is an error", "part way" in str(exc))
        hosts.run_argv = lambda host, opts=None: ["sh", "-c", "sleep 5"]
        try:
            H.check("box", timeout=0.5)
            check("check: a host that hangs times out", False)
        except H.HealthError as exc:
            check("check: a host that hangs times out", "did not answer" in str(exc))

        seen = []
        hosts.run_argv = lambda host, opts=None: seen.append(host) or ["sh"]
        hosts.resolve = lambda host: {"proxyjump": "mini"}
        hops = H.route("web-01")
        check("route: via the jump host, two timed legs",
              [h[0] for h in hops] == ["mini", "web-01"]
              and all(h[1] is not None and h[2] is None for h in hops)
              and seen == ["mini", "web-01"], repr(hops))
        hosts.resolve = lambda host: {"proxyjump": ""}
        check("route: direct is one leg", [h[0] for h in H.route("web-01")] == ["web-01"])
        hosts.resolve = lambda host: {"proxyjump": "mini"}
        check("route: the gateway itself is one leg",
              [h[0] for h in H.route("mini", gateway="mini")] == ["mini"])
        hosts.resolve = lambda host: {"proxyjump": "you@10.0.0.1:6922,other"}
        seen.clear()
        H.route("web-01")
        check("route: user@host:port jump becomes an ssh:// destination",
              seen[0] == "ssh://you@10.0.0.1:6922", repr(seen))
        hosts.run_argv = lambda host, opts=None: (
            ["sh", "-c", "cat >/dev/null; echo 'Connection timed out' >&2; exit 255"]
            if host == "mini" else ["sh"])
        hosts.resolve = lambda host: {"proxyjump": "mini"}
        hops = H.route("web-01")
        check("route: a dead gateway is reported and the host still tried",
              hops[0][1] is None and "timed out" in hops[0][2]
              and hops[1][1] is not None, repr(hops))
        check("route: local is this machine", H.route("local")[0][0] == "this machine")
    finally:
        hosts.run_argv, hosts.resolve = real_argv, real_resolve


def test_fixes(tmp: Path) -> None:
    bin_, log = fake_bin(tmp)
    log.write_text("")
    home = tmp / "fix-home"
    home.mkdir()
    done = run_in(home, H.FIXES["mouse_on"], bin_, running=True)
    conf = home / ".tmux.conf"
    check("mouse_on: no config -> one is made with set -g mouse on",
          done.returncode == 0 and conf.read_text().count("set -g mouse on") == 1,
          done.stderr.decode())
    run_in(home, H.FIXES["mouse_on"], bin_, running=True)
    check("mouse_on: twice adds it once", conf.read_text().count("set -g mouse") == 1,
          conf.read_text())
    calls = log.read_text().splitlines()
    check("mouse_on: tmux was asked only show and set -g mouse on",
          set(calls) == {"show -gv mouse", "set -g mouse on"}, repr(calls))

    log.write_text("")
    conf.write_text("set -g status off\nset -g mouse off\n")
    done = run_in(home, H.FIXES["mouse_on"], bin_, running=False)
    check("mouse_on: a config that sets mouse itself is left alone",
          conf.read_text() == "set -g status off\nset -g mouse off\n"
          and "left as it is" in done.stdout.decode(), done.stdout.decode())
    check("mouse_on: no server -> no set sent",
          not any(c.startswith("set") for c in log.read_text().splitlines())
          and "no tmux server running" in done.stdout.decode())

    log.write_text("")
    conf.write_text("set -g status off")      # no newline at the end
    done = run_in(home, H.FIXES["history"], bin_, running=True)
    check("history: appended on a line of its own",
          conf.read_text().splitlines()[0] == "set -g status off"
          and "set -g history-limit 50000" in conf.read_text().splitlines(),
          conf.read_text())
    calls = log.read_text().splitlines()
    check("history: tmux was asked only show and set -g history-limit",
          set(calls) == {"show -gv history-limit", "set -g history-limit 50000"},
          repr(calls))

    xhome = tmp / "fix-xdg"
    (xhome / ".config" / "tmux").mkdir(parents=True)
    xconf = xhome / ".config" / "tmux" / "tmux.conf"
    xconf.write_text("set -g status on\n")
    run_in(xhome, H.FIXES["mouse_on"], bin_, running=False)
    check("mouse_on: an XDG config gets the line, no ~/.tmux.conf is made",
          "set -g mouse on" in xconf.read_text() and not (xhome / ".tmux.conf").exists())

    for name, script in H.FIXES.items():
        check(f"fix {name}: never makes, kills or renames sessions or sends keys",
              not any(w in script for w in ("new-session", "kill-", "rename-",
                                            "send-keys", "attach")))

    uhome = tmp / "fix-claude"
    (uhome / ".local" / "bin").mkdir(parents=True)
    calls = tmp / "update.log"
    fake = uhome / ".local" / "bin" / "claude"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {calls}\necho "Updated"\n')
    fake.chmod(0o755)
    done = run_in(uhome, H.FIXES["update_claude"], bin_, running=False)
    check("update_claude: runs claude update, says what it said",
          calls.read_text() == "update\n" and "Updated" in done.stdout.decode(),
          calls.read_text() if calls.exists() else "not run")

    real = hosts.run_argv
    try:
        hosts.run_argv = lambda host, opts=None: ["env", f"HOME={home}",
                                                  f"PATH={bin_}:{os.environ['PATH']}", "sh"]
        out = H.fix("box", "mouse_on")
        check("fix(): runs over run_argv and returns the output", "conf:" in out, out)
        for name in ("disk", "reboot", "nope"):
            try:
                H.fix("box", name)
                check(f"fix(): {name} is not a script", False)
            except ValueError:
                check(f"fix(): {name} is not a script", True)
    finally:
        hosts.run_argv = real


def test_capped(tmp: Path) -> None:
    """macOS has no timeout(1); the watchdog must cut a slow command off and
    must not hold the output open after a fast one."""
    bin_ = tmp / "notimeout"
    bin_.mkdir()
    for tool in ("sleep", "cat"):
        os.symlink(subprocess.run(["sh", "-c", f"command -v {tool}"],
                                  capture_output=True, text=True).stdout.strip(),
                   bin_ / tool)
    env = dict(os.environ, PATH=str(bin_))
    sh = subprocess.run(["sh", "-c", "command -v sh"], capture_output=True,
                        text=True).stdout.strip()
    started = time.monotonic()
    done = subprocess.run([sh], input=(H._CAPPED + "capped 1 sleep 10; echo rc=$?\n").encode(),
                          capture_output=True, env=env, timeout=20)
    took = time.monotonic() - started
    check("capped without timeout(1): a slow command is cut off",
          took < 4 and b"rc=0" not in done.stdout, f"{took:.1f}s {done.stdout!r}")
    started = time.monotonic()
    done = subprocess.run([sh], input=(H._CAPPED + "x=$(capped 5 cat /dev/null); echo ok\n").encode(),
                          capture_output=True, env=env, timeout=20)
    took = time.monotonic() - started
    check("capped without timeout(1): a fast command does not wait out the cap",
          took < 2 and done.stdout.strip() == b"ok", f"{took:.1f}s")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        os.environ["CONN_LOG"] = str(tmp / "log")
        test_parse_and_issues()
        test_script_here()
        test_script_fake_home(tmp)
        test_check_and_route(tmp)
        test_fixes(tmp)
        test_capped(tmp)
    print(f"\n{'all good' if not FAILURES else str(FAILURES) + ' failed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
