"""Server health for the Servers page: what each box is, how it is doing, and
what conn can put right on it.

One ssh round trip per server. SCRIPT is plain POSIX sh that reads files and
asks a few commands for their version -- nothing is written, nothing is
started -- and prints `key=value` lines that parse() turns into a dict.
issues() then judges that dict against a handful of rules and says, in words
fit for a row on the page, what is wrong and which fix would mend it. The
fixes are separate scripts, run only when asked (fix()).

No GTK in here, so the GUI can run all of it on worker threads and the
tests can run it as text.

Public API
----------
SCRIPT                      the read-only probe, fed to the host's sh
parse(text) -> dict         its output as {key: str | int | float | None}
issues(info, latest_claude=None) -> list[Issue]
                            what needs attention, worst first
check(host, timeout=20) -> dict
                            SCRIPT run on `host`, parsed, plus host and rtt_ms;
                            raises HealthError when the host cannot be read
route(host, gateway=None) -> list[(label, ms | None, error | None)]
                            how long each leg of the way to `host` takes
FIXES                       {fix name: script} for the fixes that are scripts
fix(host, name, timeout=None) -> str
                            run one of FIXES on `host`, return what it printed
newest(versions) -> str     the highest Claude Code version of those given
version_key(v) -> tuple     a version string as something that sorts right

Keys parse() returns (values are "" / None when the host could not say):
  os, platform ("Linux" / "Darwin"), kernel, uptime_s, cpus, load1,
  mem_total_kb, mem_avail_kb, disk_pct, disk_free_kb, disk_total_kb,
  claude (version, "" if not installed), claude_path, claude_account,
  tmux (version, "" if not installed), tmux_running (0/1),
  tmux_mouse ("on" / "off" / "conf-on" / ""), tmux_conf_mouse,
  tmux_history (int), tmux_history_src ("live" / "conf" / "default")
check() adds host and rtt_ms.
"""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass

import hosts


class HealthError(hosts.HostError):
    """A host whose health could not be read -- the message is for a person."""


# ---------------------------------------------------------------------------
# Shared shell pieces
# ---------------------------------------------------------------------------

# A non-interactive ssh gets a bare PATH: on the Mac that is /usr/bin:/bin,
# which has no Homebrew tmux, and on most servers ~/.local/bin is missing,
# which is where Claude Code installs itself. Adding them costs nothing where
# they do not exist.
_PATH = 'PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"\n'

# `capped SECS cmd...` runs cmd with stdin closed and gives up after SECS.
# GNU timeout where there is one; macOS has none, so there a background
# watchdog kills it. The watchdog's output goes to /dev/null so the ssh does
# not wait on it for the full SECS after the command has long finished.
# stdin is always /dev/null: these scripts arrive on stdin, and a command
# that read it would eat the rest of the script.
_CAPPED = r'''
capped() {
  if command -v timeout >/dev/null 2>&1; then
    timeout "$@" </dev/null 2>/dev/null
    return
  fi
  _s=$1; shift
  "$@" </dev/null 2>/dev/null &
  _p=$!
  ( sleep "$_s"; kill "$_p" 2>/dev/null ) >/dev/null 2>&1 &
  _w=$!
  wait "$_p"; _r=$?
  kill "$_w" 2>/dev/null
  return $_r
}
'''

# Where Claude Code is, in the order it is most likely to be: the native
# installer's ~/.local/bin, the old npm-local ~/.claude/local, whatever is on
# PATH, then a mise install ("latest" if mise keeps that link, otherwise the
# highest version by number -- a plain glob would rank 2.1.99 above 2.1.332).
# Last, the login shell, which is how starting.py finds it too: some servers
# only put it on PATH from a profile. That one can be slow, so it is capped
# and only asked when nothing cheaper answered.
_FIND_CLAUDE = r'''
c=""
for p in "$HOME/.local/bin/claude" "$HOME/.claude/local/claude"; do
  [ -x "$p" ] && { c=$p; break; }
done
[ -z "$c" ] && c=$(command -v claude 2>/dev/null)
m="$HOME/.local/share/mise/installs/claude"
if [ -z "$c" ] && [ -d "$m" ]; then
  if [ -x "$m/latest/claude" ]; then c="$m/latest/claude"
  else
    v=$(ls "$m" 2>/dev/null | grep -E '^[0-9]+(\.[0-9]+)*$' \
        | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)
    [ -n "$v" ] && [ -x "$m/$v/claude" ] && c="$m/$v/claude"
  fi
fi
if [ -z "$c" ]; then
  c=$(capped 5 "${SHELL:-/bin/sh}" -lc 'command -v claude' | tail -1)
  case $c in /*) ;; *) c="" ;; esac
fi
'''

# The tmux config files tmux itself reads (3.2+ reads both when both exist),
# with comments stripped, so "last line that sets X" can be found with grep.
_TMUX_CONF = r'''
xconf="${XDG_CONFIG_HOME:-$HOME/.config}/tmux/tmux.conf"
tconf() {
  for f in "$HOME/.tmux.conf" "$xconf"; do
    [ -r "$f" ] && sed 's/#.*//' "$f"
  done
}
# confset OPTION -> the value the last line setting OPTION gives it, or ""
confset() {
  tconf | grep -E "^[[:space:]]*(set|set-option|setw|set-window-option)[[:space:]]+(-[a-zA-Z]+[[:space:]]+)*$1[[:space:]]" \
    | tail -1 | awk '{print $NF}' | tr -d "\"'"
}
'''


# ---------------------------------------------------------------------------
# The probe
# ---------------------------------------------------------------------------

SCRIPT = _PATH + _CAPPED + _FIND_CLAUDE + _TMUX_CONF + r'''
kv() { printf '%s=%s\n' "$1" "$(printf '%s' "$2" | tr '\n\r' '  ')"; }
echo health=1

os=""
[ -r /etc/os-release ] && os=$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release | head -1 | sed 's/^"//; s/"$//')
if [ -z "$os" ] && command -v sw_vers >/dev/null 2>&1; then
  os="$(sw_vers -productName 2>/dev/null) $(sw_vers -productVersion 2>/dev/null)"
fi
kv os "$os"
kv platform "$(uname -s 2>/dev/null)"
kv kernel "$(uname -r 2>/dev/null)"

now=$(date +%s)
up=""
if [ -r /proc/uptime ]; then
  up=$(cut -d. -f1 /proc/uptime)
else
  # "{ sec = 1730000000, usec = 123456 } Thu Oct ..." -- anchored on the
  # brace so it is sec and not usec that is taken.
  b=$(sysctl -n kern.boottime 2>/dev/null | sed -n 's/^{ *sec = \([0-9][0-9]*\).*/\1/p')
  [ -n "$b" ] && up=$((now - b))
fi
kv uptime_s "$up"

kv cpus "$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null)"
if [ -r /proc/loadavg ]; then l=$(cut -d' ' -f1 /proc/loadavg)
else l=$(sysctl -n vm.loadavg 2>/dev/null | tr -d '{}' | awk '{print $1}'); fi
kv load1 "$l"

if [ -r /proc/meminfo ]; then
  # MemAvailable is the kernel's own estimate; kernels before 3.14 lack it,
  # and free + buffers + cache is the old rough equivalent.
  eval "$(awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} /^MemFree:/{f=$2}
    /^Buffers:/{b=$2} /^Cached:/{c=$2}
    END{if (a == "") a = f + b + c; print "mt=" t "; ma=" a}' /proc/meminfo)"
else
  # macOS: free + inactive + speculative pages is roughly what Activity
  # Monitor would hand out without swapping. Best effort.
  mt=$(sysctl -n hw.memsize 2>/dev/null); [ -n "$mt" ] && mt=$((mt / 1024))
  ma=$(vm_stat 2>/dev/null | awk '/page size of/{for (i = 1; i <= NF; i++) if ($i == "of") ps = $(i+1)}
    /^Pages free:/{f=$3} /^Pages inactive:/{n=$3} /^Pages speculative:/{s=$3}
    END{if (ps) printf "%d", (f + n + s) * ps / 1024}')
fi
kv mem_total_kb "$mt"
kv mem_avail_kb "$ma"

# -P keeps each filesystem on one line, -k makes the blocks KiB on both GNU
# and BSD df.
set -- $(df -Pk "$HOME" 2>/dev/null | awk 'NR==2{gsub("%", "", $5); print $5, $4, $2}')
kv disk_pct "${1:-}"
kv disk_free_kb "${2:-}"
kv disk_total_kb "${3:-}"

cv=""
[ -n "$c" ] && cv=$(capped 5 "$c" --version | sed -n 's/^\([0-9][0-9.]*\).*/\1/p' | head -1)
kv claude "$cv"
kv claude_path "$c"
acct=""
[ -r "$HOME/.claude.json" ] && acct=$(sed -n 's/.*"organizationName"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$HOME/.claude.json" | head -1)
kv claude_account "$acct"

tv=""; running=0; mouse=""; hist=""; hsrc=""
command -v tmux >/dev/null 2>&1 && tv=$(tmux -V </dev/null 2>/dev/null | sed 's/^tmux //')
cmouse=$(confset mouse)
if [ -n "$tv" ]; then
  # show-options never starts a server: with none running it just fails,
  # which is how "running" is told apart from "not".
  if live=$(tmux show -gv mouse </dev/null 2>/dev/null); then
    running=1; mouse=$live
    hist=$(tmux show -gv history-limit </dev/null 2>/dev/null); hsrc=live
  else
    if [ "$cmouse" = on ]; then mouse=conf-on; else mouse=off; fi
  fi
  if [ -z "$hist" ]; then
    hist=$(confset history-limit); hsrc=conf
    [ -z "$hist" ] && { hist=2000; hsrc=default; }
  fi
fi
kv tmux "$tv"
kv tmux_running "$running"
kv tmux_mouse "$mouse"
kv tmux_conf_mouse "$cmouse"
kv tmux_history "$hist"
kv tmux_history_src "$hsrc"
echo end=1
'''

_INTS = {"uptime_s", "cpus", "mem_total_kb", "mem_avail_kb", "disk_pct",
         "disk_free_kb", "disk_total_kb", "tmux_running", "tmux_history"}
_FLOATS = {"load1"}


def parse(text: str) -> dict:
    """SCRIPT's output as a dict. Numbers come back as int/float, blanks and
    anything unreadable as None; everything else is a stripped string. Only
    the first "=" splits, so an organisation name with one in it survives.
    A line that is not key=value (a motd, a shell warning) is skipped."""
    info: dict = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[a-z0-9_]+", key):
            continue
        value = value.strip()
        if key in _INTS or key in _FLOATS:
            try:
                info[key] = (float(value) if key in _FLOATS
                             else int(float(value)))
            except ValueError:
                info[key] = None
        else:
            info[key] = value
    return info


# ---------------------------------------------------------------------------
# Judging it
# ---------------------------------------------------------------------------

@dataclass
class Issue:
    """One thing a server row should say. `fix` names an entry of FIXES the
    page can offer as a button, or "disk"/"reboot" for advice conn cannot
    act on itself, or "" for nothing to offer."""
    level: str      # "bad" | "warn" | "info"
    title: str
    detail: str
    fix: str = ""


_ORDER = {"bad": 0, "warn": 1, "info": 2}

DISK_WARN = 80
DISK_BAD = 95
HISTORY_MIN = 10000
HISTORY_FIX = 50000
# The Mac mini locks up at 49.7 days of uptime (2^32 ms -- a 32-bit
# millisecond counter wraps). 40 days leaves over a week to pick a moment.
MAC_REBOOT_DAYS = 40


def version_key(version: str) -> tuple:
    """"2.1.332" as (2, 1, 332) so 2.1.332 sorts above 2.1.99. Anything that
    is not dotted numbers sorts lowest."""
    try:
        return tuple(int(p) for p in version.strip().split("."))
    except (ValueError, AttributeError):
        return ()


def newest(versions) -> str:
    """The highest of these Claude Code versions, or "" -- what the page can
    pass as latest_claude when it has checked the whole fleet."""
    found = [v for v in versions if v and version_key(v)]
    return max(found, key=version_key) if found else ""


def _size(kb) -> str:
    if kb is None:
        return "?"
    for unit, scale in (("TB", 1 << 30), ("GB", 1 << 20), ("MB", 1 << 10)):
        if kb >= scale:
            return f"{kb / scale:.1f} {unit}"
    return f"{kb} KB"


def issues(info: dict, latest_claude: str | None = None) -> list[Issue]:
    """What about this server needs attention, worst first. `latest_claude`
    is the version to measure against (newest() over the fleet, or a known
    release); without it only a missing Claude Code is reported."""
    found: list[Issue] = []

    pct = info.get("disk_pct")
    if pct is not None and pct >= DISK_WARN:
        found.append(Issue(
            "bad" if pct >= DISK_BAD else "warn", f"Disk {pct}% full",
            f"{_size(info.get('disk_free_kb'))} free on the disk holding home",
            "disk"))

    if not info.get("tmux"):
        found.append(Issue("warn", "tmux is not installed",
                           "Conn keeps every chat in tmux"))
    else:
        if info.get("tmux_mouse") == "off":
            found.append(Issue("warn", "tmux mouse is off",
                               "Scrolling in chats won't work", "mouse_on"))
        hist = info.get("tmux_history")
        if hist is not None and hist < HISTORY_MIN:
            found.append(Issue(
                "info", f"tmux keeps {hist:,} lines of scrollback",
                f"Long chats lose their start; {HISTORY_FIX:,} is plenty",
                "history"))

    claude = info.get("claude") or ""
    if not claude:
        if info.get("claude_path"):
            found.append(Issue("warn", "Claude Code did not say its version",
                               info["claude_path"]))
        else:
            found.append(Issue("warn", "Claude Code is not installed",
                               "No claude in ~/.local/bin, mise or the PATH",
                               "install_claude"))
    elif latest_claude and version_key(claude) < version_key(latest_claude):
        found.append(Issue("warn", f"Claude Code {claude} is out of date",
                           f"{latest_claude} is out", "update_claude"))

    up = info.get("uptime_s")
    mac = (info.get("platform") == "Darwin"
           or str(info.get("os", "")).startswith("macOS"))
    if mac and up is not None and up > MAC_REBOOT_DAYS * 86400:
        found.append(Issue(
            "warn", "Reboot before 49 days",
            f"Up {up // 86400} days; this Mac hangs at 49.7 days of uptime",
            "reboot"))

    load, cpus = info.get("load1"), info.get("cpus")
    if load is not None and cpus and load > 2 * cpus:
        found.append(Issue("warn", "Load is high",
                           f"Load {load:g} on {cpus} CPU{'s' * (cpus != 1)}"))

    found.sort(key=lambda i: _ORDER.get(i.level, 9))
    return found


# ---------------------------------------------------------------------------
# Running things on a host
# ---------------------------------------------------------------------------

def _argv(host: str) -> list[str]:
    # Locally the scripts go to plain sh, the same shell they meet on a
    # server, so a bashism shows up here first rather than on a box.
    return ["sh"] if hosts.is_local(host) else hosts.run_argv(host)


def _run(host: str, script: str, timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(_argv(host), input=script.encode(),
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HealthError(f"{host} did not answer within {timeout:g}s")
    except OSError as exc:
        raise HealthError(f"could not run ssh for {host}: {exc}")


def _why(done: subprocess.CompletedProcess) -> str:
    lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else f"exit {done.returncode}"


def check(host: str, timeout: float = 20) -> dict:
    """Run SCRIPT on `host` and return parse()'s dict plus `host` and
    `rtt_ms` -- the wall time of the whole round trip, script included.
    Raises HealthError with a readable reason when the host cannot be
    reached or answers with something that is not the probe's output."""
    started = time.monotonic()
    done = _run(host, SCRIPT, timeout)
    rtt = round((time.monotonic() - started) * 1000)
    text = done.stdout.decode("utf-8", "replace")
    info = parse(text)
    # ssh's own failures are exit 255; anything else the script printed is
    # still worth having, but only if it got to the end.
    if done.returncode == 255 or info.get("health") != "1":
        raise HealthError(f"{host}: {_why(done)}")
    if info.get("end") != "1":
        raise HealthError(f"{host}: the health check stopped part way ({_why(done)})")
    info.pop("health", None)
    info.pop("end", None)
    return info | {"host": host, "rtt_ms": rtt}


def _time_true(host: str, timeout: float) -> tuple[float | None, str | None]:
    """How long `true` takes on host over its usual transport, in ms."""
    started = time.monotonic()
    try:
        done = subprocess.run(_argv(host), input=b"true\n",
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"no answer in {timeout:g}s"
    except OSError as exc:
        return None, str(exc)
    ms = round((time.monotonic() - started) * 1000, 1)
    if done.returncode:
        return None, _why(done)
    return ms, None


def _jump_of(host: str) -> str:
    """The first hop ssh will take to `host`, as something run_argv can be
    handed, or "" for direct. ssh -G knows Match blocks and the Host * route
    conn writes, so it is asked rather than the config re-read."""
    jump = hosts.resolve(host).get("proxyjump", "")
    if not jump or jump == "none":
        return ""
    first = jump.split(",")[0].strip()
    # user@host:port is not a destination ssh accepts as written; the URI
    # form of the same thing is.
    if ":" in first.rsplit("@", 1)[-1]:
        return "ssh://" + first
    return first


def route(host: str, gateway: str | None = None,
          timeout: float = 15) -> list[tuple[str, float | None, str | None]]:
    """The legs of the way to `host`, each timed with a `true` over the same
    ssh (and the same ControlMaster, if one is up) that conn uses:

        [(gateway, ms, None), (host, ms, None)]    via a jump host
        [(host, ms, None)]                         direct, or the gateway itself
        [("this machine", ms, None)]               local

    `ms` is the full time from this laptop, so the host's leg includes the
    gateway's; the difference is the far leg. A leg that failed has ms None
    and the error's last line. The host is tried even when the gateway
    fails -- a direct-only route may still get through.

    `gateway` None asks ssh -G which jump the host really uses; naming one
    times that instead."""
    if hosts.is_local(host):
        ms, err = _time_true(host, timeout)
        return [("this machine", ms, err)]
    jump = _jump_of(host) if gateway is None else gateway
    hops: list[tuple[str, float | None, str | None]] = []
    if jump and jump != host:
        ms, err = _time_true(jump, timeout)
        hops.append((jump.removeprefix("ssh://"), ms, err))
    ms, err = _time_true(host, timeout)
    hops.append((host, ms, err))
    return hops


# ---------------------------------------------------------------------------
# Fixes
# ---------------------------------------------------------------------------

def _tmux_option_fix(option: str, value: str, why: str, live_note: str) -> str:
    """A fix that makes a tmux global option stick: one line in the config
    (only if no line already sets it -- a user's own choice is left for them
    to change), and the running server told the same with `set -g`. Nothing
    else is sent to tmux: no session is made, killed or renamed, no keys."""
    return _PATH + _TMUX_CONF + f'''
conf="$HOME/.tmux.conf"
[ ! -e "$conf" ] && [ -e "$xconf" ] && conf=$xconf
if [ -n "$(confset {option})" ]; then
  echo "conf: already sets {option}, left as it is"
else
  mkdir -p "$(dirname "$conf")" &&
  printf '\\n# conn: {why}\\nset -g {option} {value}\\n' >> "$conf" &&
  echo "conf: added set -g {option} {value} to $conf" || exit 1
fi
if command -v tmux >/dev/null 2>&1 && tmux show -gv {option} </dev/null >/dev/null 2>&1; then
  tmux set -g {option} {value} </dev/null && echo "live: {live_note}" || exit 1
else
  echo "live: no tmux server running"
fi
'''


FIXES: dict[str, str] = {
    "mouse_on": _tmux_option_fix(
        "mouse", "on", "scroll chats with the mouse wheel",
        "mouse on in every session"),
    "history": _tmux_option_fix(
        "history-limit", str(HISTORY_FIX), "keep long chats scrollable",
        f"new windows keep {HISTORY_FIX} lines; open ones keep their old limit"),
    # A mise-managed claude may answer that mise owns its updates; what it
    # says comes back for the page to show.
    "update_claude": _PATH + _CAPPED + _FIND_CLAUDE + r'''
[ -n "$c" ] || { echo "Claude Code is not installed" >&2; exit 1; }
capped 300 "$c" update 2>&1
''',
    # Anthropic's own installer, which puts claude in ~/.local/bin.
    "install_claude": _PATH + _CAPPED + r'''
command -v curl >/dev/null 2>&1 || { echo "curl is not installed" >&2; exit 1; }
command -v bash >/dev/null 2>&1 || { echo "bash is not installed" >&2; exit 1; }
curl -fsSL https://claude.ai/install.sh -o "${TMPDIR:-/tmp}/conn-claude-install.$$" &&
capped 300 bash "${TMPDIR:-/tmp}/conn-claude-install.$$" 2>&1
r=$?
rm -f "${TMPDIR:-/tmp}/conn-claude-install.$$"
exit $r
''',
}

_FIX_TIMEOUT = {"update_claude": 320, "install_claude": 320}


def fix(host: str, name: str, timeout: float | None = None) -> str:
    """Run FIXES[name] on `host` and return what it printed. "disk" and
    "reboot" are advice, not scripts: they raise ValueError, as does a name
    that is not a fix. A failure raises HealthError with the script's last
    words."""
    if name not in FIXES:
        raise ValueError(f"no script for fix {name!r}")
    timeout = timeout or _FIX_TIMEOUT.get(name, 30)
    done = _run(host, FIXES[name], timeout)
    out = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode:
        raise HealthError(f"{host}: {_why(done) if done.stderr.strip() else out or 'the fix failed'}")
    return out
