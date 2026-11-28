#!/usr/bin/env python3
"""usage.py: Claude plan usage, saved by a statusLine command and read back.

    python3 tests/test_usage.py

The statusLine script runs for real through sh with HOME pointed at a folder
of the test's own, fed a sample of the JSON Claude Code sends. install(),
uninstall() and read() run their real scripts the same way, through a fake
hosts.run_argv -- never against a server or the real ~/.claude/settings.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import hosts  # noqa: E402
import usage as U  # noqa: E402

FAILURES = 0


def check(name: str, passed: bool, detail: str = "") -> None:
    global FAILURES
    FAILURES += not passed
    print(f"{'ok  ' if passed else 'FAIL'} {name}"
          + (f"   {detail}" if detail and not passed else ""))


NOW = 1764140000

# The shape Claude Code 2.1.332 sends a statusLine command (trimmed): note
# context_window has a used_percentage of its own, which is not a limit.
SAMPLE = {
    "session_id": "abc", "cwd": "/home/x/proj",
    "model": {"id": "claude-opus-5-5", "display_name": "Opus"},
    "context_window": {"used_percentage": 12, "remaining_percentage": 88},
    "rate_limits": {
        "five_hour": {"used_percentage": 23.5, "resets_at": NOW + 2 * 3600 + 48 * 60},
        "seven_day": {"used_percentage": 41, "resets_at": NOW + 3 * 86400},
    },
}
NO_LIMITS = {"session_id": "abc", "context_window": {"used_percentage": 5}}


def write_script(home: Path) -> Path:
    path = home / ".conn" / "statusline.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(U.STATUSLINE_SCRIPT)
    path.chmod(0o700)
    return path


def run_line(home: Path, blob: dict) -> subprocess.CompletedProcess:
    script = home / ".conn" / "statusline.sh"
    return subprocess.run([str(script)], input=json.dumps(blob).encode(),
                          capture_output=True, env=dict(os.environ, HOME=str(home)),
                          cwd=home, timeout=10)


def test_statusline(tmp: Path) -> None:
    home = tmp / "sl"
    home.mkdir()
    write_script(home)
    saved = home / ".conn" / "usage.json"
    started = time.monotonic()
    done = run_line(home, SAMPLE)
    took = time.monotonic() - started
    check("statusline: usage.json is written", saved.exists()
          and json.loads(saved.read_text()) == SAMPLE, done.stderr.decode())
    check("statusline: no previous command -> prints nothing",
          done.stdout == b"" and done.returncode == 0, repr(done.stdout))
    check("statusline: quick", took < 0.5, f"{took:.2f}s")
    check("statusline: usage.json is private",
          (saved.stat().st_mode & 0o777) == 0o600, oct(saved.stat().st_mode))
    check("statusline: no temp file left", not list((home / ".conn").glob(".usage.json.*")))

    run_line(home, NO_LIMITS)
    check("statusline: a redraw without rate_limits keeps the last reading",
          json.loads(saved.read_text()) == SAMPLE)

    (home / ".conn" / "statusline-previous").write_text(
        'cat > "$HOME/prev-stdin"; printf "my bar %s" "$(pwd)"\n')
    done = run_line(home, SAMPLE)
    check("statusline: the previous command's output is the status line",
          done.stdout.decode() == f"my bar {home}", repr(done.stdout))
    check("statusline: the previous command got the same stdin",
          json.loads((home / "prev-stdin").read_text()) == SAMPLE)

    (home / ".conn" / "statusline-previous").write_text("exit 7\n")
    done = run_line(home, SAMPLE)
    check("statusline: a failing previous command does not fail ours",
          done.returncode == 0)

    fresh = tmp / "sl-fresh"
    fresh.mkdir()
    script = write_script(tmp / "elsewhere")
    done = subprocess.run([str(script)], input=json.dumps(SAMPLE).encode(),
                          env=dict(os.environ, HOME=str(fresh)), capture_output=True)
    check("statusline: makes ~/.conn when it is missing",
          (fresh / ".conn" / "usage.json").exists(), done.stderr.decode())


def test_install_plan() -> None:
    text, prev = U.install_plan(None)
    check("plan: no settings -> just the status line",
          json.loads(text) == {"statusLine": {"type": "command",
                                              "command": "~/.conn/statusline.sh"}}
          and prev is None, text)
    text, prev = U.install_plan("")
    check("plan: an empty file is no settings", prev is None
          and json.loads(text)["statusLine"]["command"] == U.COMMAND)

    other = json.dumps({"model": "opus", "permissions": {"allow": ["Bash(ls)"]},
                        "env": {"A": "1"}})
    text, prev = U.install_plan(other)
    got = json.loads(text)
    check("plan: every other key kept, in order",
          list(got) == ["model", "permissions", "env", "statusLine"]
          and got["permissions"] == {"allow": ["Bash(ls)"]} and prev is None, text)

    had = json.dumps({"statusLine": {"type": "command",
                                     "command": "bash ~/.claude/bar.sh",
                                     "padding": 1}, "theme": "dark"})
    text, prev = U.install_plan(had)
    got = json.loads(text)
    check("plan: an existing status line is returned as previous",
          prev == "bash ~/.claude/bar.sh", repr(prev))
    check("plan: its other settings stay",
          got["statusLine"] == {"type": "command", "command": U.COMMAND, "padding": 1}
          and got["theme"] == "dark", text)
    check("plan: is_installed after", U.is_installed(text) and not U.is_installed(had))

    again, prev = U.install_plan(text)
    check("plan: installing twice never makes ours its own previous",
          prev is None and json.loads(again) == got)

    for bad in ("{not json", "[1, 2]"):
        try:
            U.install_plan(bad)
            check(f"plan: {bad!r} is refused, not overwritten", False)
        except ValueError:
            check(f"plan: {bad!r} is refused, not overwritten", True)

    back = U.uninstall_plan(text, "bash ~/.claude/bar.sh\n")
    check("unplan: the previous command comes back, padding kept",
          json.loads(back) == json.loads(had), back)
    back = U.uninstall_plan(U.install_plan(other)[0], None)
    check("unplan: no previous -> no statusLine", json.loads(back) == json.loads(other))
    hand = json.dumps({"statusLine": {"type": "command", "command": "mine"}})
    check("unplan: a status line changed by hand is left alone",
          U.uninstall_plan(hand, "old") == hand)


def fake_host(home: Path):
    return lambda host, opts=None: ["env", f"HOME={home}", "sh"]


def test_install_roundtrip(tmp: Path) -> None:
    home = tmp / "inst"
    (home / ".claude").mkdir(parents=True)
    settings = home / ".claude" / "settings.json"
    original = json.dumps({"model": "opus",
                           "statusLine": {"type": "command", "command": "echo OLD-BAR"}},
                          indent=2) + "\n"
    settings.write_text(original)
    settings.chmod(0o640)
    real = hosts.run_argv
    hosts.run_argv = fake_host(home)
    try:
        prev = U.install("box")
        got = json.loads(settings.read_text())
        check("install: settings.json points at conn's status line",
              got["statusLine"]["command"] == U.COMMAND and got["model"] == "opus")
        check("install: returns and saves the previous command",
              prev == "echo OLD-BAR"
              and (home / ".conn" / "statusline-previous").read_text().strip() == "echo OLD-BAR")
        check("install: backup kept", (home / ".claude" / "settings.json.conn-bak")
              .read_text() == original)
        check("install: settings.json keeps its mode",
              (settings.stat().st_mode & 0o777) == 0o640, oct(settings.stat().st_mode))
        script = home / ".conn" / "statusline.sh"
        check("install: the script is there and executable",
              script.read_text() == U.STATUSLINE_SCRIPT and os.access(script, os.X_OK))
        check("install: no temp files left",
              not list(home.rglob("*.conn-tmp*")) and not list(home.rglob("*.b64"))
              and not (home / ".conn" / ".settings-was").exists())
        done = run_line(home, SAMPLE)
        check("install: the installed line chains to the old one",
              done.stdout.decode().strip() == "OLD-BAR", repr(done.stdout))

        prev = U.install("box")
        check("install twice: still chains to the original, not to itself",
              prev == "echo OLD-BAR"
              and (home / ".conn" / "statusline-previous").read_text().strip() == "echo OLD-BAR")

        (home / ".claude.json").write_text('{"oauthAccount": {"organizationName": "Acme"}}')
        got = U.read("box")
        check("read: the reading, the account and when",
              got is not None and got.account == "Acme" and got.five_pct == 23.5
              and got.week_pct == 41.0 and got.five_resets == NOW + 2 * 3600 + 48 * 60
              and got.host == "box" and abs(got.at - time.time()) < 60, repr(got))

        U.uninstall("box")
        check("uninstall: the old status line is back",
              json.loads(settings.read_text()) == json.loads(original), settings.read_text())
        check("uninstall: conn's files are gone",
              not any((home / ".conn" / n).exists()
                      for n in ("statusline.sh", "statusline-previous", "usage.json")))
        check("read: nothing saved -> None", U.read("box") is None)

        settings.unlink()
        prev = U.install("box")
        check("install: no settings.json at all -> made, nothing to chain",
              prev is None and json.loads(settings.read_text())["statusLine"]["command"]
              == U.COMMAND and not (home / ".conn" / "statusline-previous").exists())
        U.uninstall("box")
        check("uninstall: back to no status line", json.loads(settings.read_text()) == {})

        # Claude Code rewrites settings.json itself; an edit landing between
        # conn's fetch and its write must win.
        settings.write_text('{"model": "opus"}\n')
        real_fetch = U._fetch

        def racing(host):
            got = real_fetch(host)
            settings.write_text('{"model": "sonnet"}\n')
            return got
        U._fetch = racing
        try:
            U.install("box")
            check("install: a settings.json changed meanwhile is not overwritten", False)
        except U.UsageError as exc:
            check("install: a settings.json changed meanwhile is not overwritten",
                  "changed" in str(exc) and json.loads(settings.read_text())
                  == {"model": "sonnet"}, str(exc))
        finally:
            U._fetch = real_fetch

        settings.write_text("{broken")
        try:
            U.install("box")
            check("install: broken settings.json refused", False)
        except U.UsageError:
            check("install: broken settings.json refused",
                  settings.read_text() == "{broken")
    finally:
        hosts.run_argv = real


def test_parse_and_fold() -> None:
    got = U.parse(json.dumps(SAMPLE), "Acme", 100, "web")
    check("parse: both windows", got == U.Usage("Acme", 23.5, NOW + 10080, 41.0,
                                                NOW + 3 * 86400, 100, "web"), repr(got))
    check("parse: no rate_limits -> None", U.parse(json.dumps(NO_LIMITS)) is None)
    check("parse: not JSON -> None", U.parse("{nope") is None)
    only = U.parse(json.dumps({"rate_limits": {"seven_day": {"used_percentage": 9,
                                                             "resets_at": NOW}}}))
    check("parse: one window", only is not None and only.five_pct is None
          and only.week_pct == 9.0)
    iso = U.parse(json.dumps({"rate_limits": {"five_hour": {
        "used_percentage": 1, "resets_at": "2025-11-26T07:13:20Z"}}}))
    check("parse: an ISO time is taken too", iso.five_resets == 1764141200, repr(iso))
    ms = U.parse(json.dumps({"rate_limits": {"five_hour": {
        "used_percentage": 1, "resets_at": NOW * 1000}}}))
    check("parse: milliseconds are brought back to seconds", ms.five_resets == NOW)
    check("now: a window past its reset reads 0",
          got.five_now(NOW + 3 * 3600) == 0.0 and got.five_now(NOW) == 23.5
          and got.week_now(NOW + 3 * 3600) == 41.0)

    a1 = U.Usage("Acme", 10, None, 20, None, 100, "a")
    a2 = U.Usage("Acme", 30, None, 40, None, 200, "b")
    b1 = U.Usage("Other", 1, None, 2, None, 50, "c")
    folded = U.by_account([a1, None, a2, b1])
    check("by_account: newest per account", folded == {"Acme": a2, "Other": b1}, repr(folded))
    check("by_account: order does not matter", U.by_account([a2, a1])["Acme"] is a2)


def test_reset_text() -> None:
    check("reset: 2h 48m", U.reset_text(NOW + 2 * 3600 + 48 * 60 + 30, NOW) == "2h 48m")
    check("reset: under an hour", U.reset_text(NOW + 300, NOW) == "5m")
    check("reset: under a minute is 1m, not 0m", U.reset_text(NOW + 20, NOW) == "1m")
    check("reset: passed", U.reset_text(NOW - 5, NOW) == "now")
    check("reset: unknown", U.reset_text(None, NOW) == "")
    later = NOW + 3 * 86400
    check("reset: days away is weekday and time",
          U.reset_text(later, NOW) == time.strftime("%a %H:%M", time.localtime(later)))
    far = NOW + 9 * 86400
    tm = time.localtime(far)
    check("reset: over 6 days names the date",
          U.reset_text(far, NOW) == f"{tm.tm_mday} {time.strftime('%b %H:%M', tm)}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        os.environ["CONN_LOG"] = str(tmp / "log")
        test_statusline(tmp)
        test_install_plan()
        test_install_roundtrip(tmp)
        test_parse_and_fold()
        test_reset_text()
    print(f"\n{'all good' if not FAILURES else str(FAILURES) + ' failed'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
