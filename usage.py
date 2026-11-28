"""Claude plan usage -- the 5-hour and weekly limits -- per Claude account.

There is no API conn can ask for this, but Claude Code hands it out: every
time it redraws its status line it runs the configured statusLine command
with a JSON blob on stdin, and that blob carries

    "rate_limits": {
      "five_hour": {"used_percentage": 23.5, "resets_at": 1764147600},
      "seven_day": {"used_percentage": 41,   "resets_at": 1764396000}
    }

`resets_at` is Unix epoch seconds (Claude Code's own statusline docs say so,
and its code multiplies it by 1000 into a JS Date). Each window is present
only while the API reports it and its reset has not passed, and the whole
"rate_limits" key is missing for API-key / Bedrock / Vertex sessions.

So conn installs a tiny statusLine command, STATUSLINE_SCRIPT, on a server:
it saves that blob to ~/.conn/usage.json and then runs whatever status line
the user had before, so their bar looks exactly as it did. read() fetches
the file over ssh; by_account() folds the fleet down to one reading per
Claude account, since several servers often share one subscription.

Servers may have neither python nor jq, so nothing JSON is done on them:
install() and uninstall() fetch settings.json, merge it here
(install_plan / uninstall_plan, pure functions) and write it back.

Public API
----------
STATUSLINE_SCRIPT           the statusLine command, ~/.conn/statusline.sh
COMMAND                     "~/.conn/statusline.sh", what settings.json names
install_plan(settings_text) -> (new_text, previous_command | None)
uninstall_plan(settings_text, previous) -> new_text
is_installed(settings_text) -> bool
install(host) -> str | None     put it on host; returns the previous command
uninstall(host) -> None         put the previous status line back
read(host) -> Usage | None      the latest reading on host, None if none
parse(raw_json, account="", at=0, host="") -> Usage | None
by_account(usages) -> {account: Usage}   newest reading per account
reset_text(epoch, now=None) -> str       "2h 48m" / "Mon 10:00"
Usage                       dataclass, see below; .five_now()/.week_now()
UsageError                  raised when a host cannot be read or written
"""

from __future__ import annotations

import base64
import json
import secrets
import subprocess
import time
from dataclasses import dataclass

import hosts

COMMAND = "~/.conn/statusline.sh"


class UsageError(hosts.HostError):
    """A host whose usage could not be read or set up -- for a person."""


# ---------------------------------------------------------------------------
# The statusLine command
# ---------------------------------------------------------------------------

# Runs on every status line redraw, so it does nothing slow: no network, one
# small write. The write is a temp file then mv, so read() never sees half a
# file. Only a blob that has rate_limits in it is kept -- a redraw without
# them (no subscription, or a window just reset) would otherwise wipe the
# last good reading. umask 077 because the blob also holds the chat's cwd
# and session id.
#
# The previous command is run by sh -c with the same stdin, from the same
# working directory Claude Code gave this one; its output is the status line. Without one this prints nothing and Claude shows no bar,
# exactly as before.
STATUSLINE_SCRIPT = r'''#!/bin/sh
# conn: saves Claude Code's plan usage for conn's Servers page, then runs
# the status line you had before (~/.conn/statusline-previous), if any.
# Put back with conn, or by restoring ~/.claude/settings.json.conn-bak.
umask 077
d="$HOME/.conn"
in=$(cat)
case $in in
  *'"rate_limits"'*)
    if mkdir -p "$d" 2>/dev/null; then
      t="$d/.usage.json.$$"
      if printf '%s\n' "$in" > "$t" 2>/dev/null; then
        mv -f "$t" "$d/usage.json" 2>/dev/null || rm -f "$t"
      else
        rm -f "$t"
      fi
    fi
    ;;
esac
p="$d/statusline-previous"
if [ -s "$p" ]; then
  printf '%s\n' "$in" | sh -c "$(cat "$p")"
fi
exit 0
'''


# ---------------------------------------------------------------------------
# settings.json, merged here
# ---------------------------------------------------------------------------

def _load(text: str | None) -> dict:
    if text is None or not text.strip():
        return {}
    try:
        settings = json.loads(text)
    except json.JSONDecodeError as exc:
        # Never overwrite a file we could not read: whatever is in it is
        # the user's, and rewriting it from {} would lose all of it.
        raise ValueError(f"settings.json is not valid JSON ({exc})")
    if not isinstance(settings, dict):
        raise ValueError("settings.json is not a JSON object")
    return settings


def _dump(settings: dict) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def _ours(line) -> bool:
    return (isinstance(line, dict)
            and str(line.get("command", "")).strip() == COMMAND)


def is_installed(settings_text: str | None) -> bool:
    """Whether settings.json already points the status line at conn's."""
    return _ours(_load(settings_text).get("statusLine"))


def install_plan(settings_text: str | None) -> tuple[str, str | None]:
    """settings.json with the status line pointed at COMMAND, and the
    command it replaced (to be saved and chained to), or None.

    Every other key is kept, in order, and so are the statusLine's own other
    settings (padding, refreshInterval). Installing twice returns None the
    second time -- conn's own command is never its own "previous", which
    would make it run itself forever. ValueError if the text is not JSON."""
    settings = _load(settings_text)
    old = settings.get("statusLine")
    previous = None
    extra: dict = {}
    if isinstance(old, dict):
        extra = {k: v for k, v in old.items() if k not in ("type", "command")}
        command = str(old.get("command", "")).strip()
        if old.get("type", "command") == "command" and command and not _ours(old):
            previous = command
    settings["statusLine"] = {"type": "command", "command": COMMAND, **extra}
    return _dump(settings), previous


def uninstall_plan(settings_text: str | None, previous: str | None) -> str:
    """settings.json with conn's status line taken out: back to `previous`
    if there was one, otherwise no statusLine at all. A statusLine that is
    not conn's -- changed by hand since -- is left alone."""
    settings = _load(settings_text)
    old = settings.get("statusLine")
    if not _ours(old):
        return settings_text or ""
    if previous and previous.strip():
        extra = {k: v for k, v in old.items() if k not in ("type", "command")}
        settings["statusLine"] = {"type": "command",
                                  "command": previous.strip(), **extra}
    else:
        del settings["statusLine"]
    return _dump(settings)


# ---------------------------------------------------------------------------
# On a host
# ---------------------------------------------------------------------------

def _argv(host: str) -> list[str]:
    return ["sh"] if hosts.is_local(host) else hosts.run_argv(host)


def _run(host: str, script: str, timeout: float = 20) -> str:
    try:
        done = subprocess.run(_argv(host), input=script.encode(),
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UsageError(f"{host} did not answer within {timeout:g}s")
    except OSError as exc:
        raise UsageError(f"could not run ssh for {host}: {exc}")
    if done.returncode:
        why = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise UsageError(f"{host}: {why[-1] if why else f'exit {done.returncode}'}")
    return done.stdout.decode("utf-8", "replace")


_FETCH = r'''
f="$HOME/.claude/settings.json"
p="$HOME/.conn/statusline-previous"
if [ -f "$f" ]; then echo "settings=1"; base64 < "$f" || exit 1; else echo "settings=0"; fi
echo "--conn-previous--"
if [ -f "$p" ]; then base64 < "$p" || exit 1; fi
echo "--conn-end--"
'''


def _fetch(host: str) -> tuple[str | None, str | None]:
    """(settings.json text or None if absent, saved previous or None)."""
    out = _run(host, _FETCH)
    head, sep, rest = out.partition("--conn-previous--\n")
    prev_b64, sep2, _ = rest.partition("--conn-end--")
    if not sep or not sep2:
        raise UsageError(f"{host}: could not read ~/.claude/settings.json")
    first, _, body = head.partition("\n")
    settings = (base64.b64decode(body).decode("utf-8")
                if first.strip() == "settings=1" else None)
    previous = base64.b64decode(prev_b64).decode("utf-8") if prev_b64.strip() else None
    return settings, previous


def _b64(text: str) -> str:
    return base64.encodebytes(text.encode("utf-8")).decode("ascii")


def _put(target: str, text: str, mode: str) -> str:
    """Shell that writes `text` to `target` (a shell word, $HOME allowed)
    through a temp file and mv, decoded from base64 so nothing in it is ever
    read by a shell. The end marker is random so the text cannot end it."""
    end = "CONN_" + secrets.token_hex(8)
    return (f't={target}.conn-tmp\n'
            f"cat > \"$t.b64\" <<'{end}'\n{_b64(text)}{end}\n"
            # GNU and current macOS take -d; older macOS only -D.
            '{ base64 -d < "$t.b64" > "$t" 2>/dev/null || base64 -D < "$t.b64" > "$t"; } '
            '|| { rm -f "$t" "$t.b64"; echo "could not decode" >&2; exit 1; }\n'
            f'rm -f "$t.b64"; chmod {mode} "$t" && mv -f "$t" {target} || exit 1\n')


def _write_settings(original: str | None, new_text: str) -> str:
    """Shell that backs settings.json up and replaces it -- but only if it is
    still what was fetched. Claude Code writes that file itself (a /model, a
    permission granted) and an edit that landed between fetch and write
    must not be lost; the page can simply try again."""
    s = ('f="$HOME/.claude/settings.json"\n'
         'mkdir -p "$HOME/.claude" "$HOME/.conn" || exit 1\n')
    if original is None:
        s += ('[ -e "$f" ] && { echo "settings.json appeared while conn was '
              'editing it; try again" >&2; exit 3; }\n')
    else:
        s += _put('"$HOME/.conn/.settings-was"', original, "600")
        s += ('cmp -s "$f" "$HOME/.conn/.settings-was" || { rm -f "$HOME/.conn/.settings-was"; '
              'echo "settings.json changed while conn was editing it; try again" >&2; exit 3; }\n'
              'rm -f "$HOME/.conn/.settings-was"\n'
              'cp -p "$f" "$f.conn-bak" || exit 1\n')
    s += _put('"$f"', new_text, "600" if original is None else "644")
    if original is not None:
        # Keep the mode the file had, whatever it was.
        s += ('chmod "$(stat -c %a "$f.conn-bak" 2>/dev/null '
              '|| stat -f %Lp "$f.conn-bak" 2>/dev/null || echo 644)" "$f"\n')
    return s


def install(host: str) -> str | None:
    """Install the usage status line on `host` and return the status line
    command it now chains to (None if there was none). Safe to repeat: a
    second install refreshes the script and keeps the saved previous one.
    settings.json is backed up to settings.json.conn-bak first."""
    settings, saved = _fetch(host)
    try:
        new_text, previous = install_plan(settings)
    except ValueError as exc:
        raise UsageError(f"{host}: {exc}")
    already = is_installed(settings)
    script = ('umask 077\nmkdir -p "$HOME/.conn" || exit 1\n'
              + _put('"$HOME/.conn/statusline.sh"', STATUSLINE_SCRIPT, "700"))
    if not already:
        if previous:
            script += _put('"$HOME/.conn/statusline-previous"', previous + "\n", "600")
        else:
            script += 'rm -f "$HOME/.conn/statusline-previous"\n'
        script += _write_settings(settings, new_text)
    _run(host, script, timeout=30)
    if already:
        return (saved or "").strip() or None
    return previous


def uninstall(host: str) -> None:
    """Put `host`'s status line back as it was before install(), and remove
    conn's script, saved command and last reading. A statusLine changed by
    hand since is left as it is; the script still goes."""
    settings, saved = _fetch(host)
    script = ""
    if is_installed(settings):
        try:
            new_text = uninstall_plan(settings, saved)
        except ValueError as exc:
            raise UsageError(f"{host}: {exc}")
        script += _write_settings(settings, new_text)
    script += ('rm -f "$HOME/.conn/statusline.sh" "$HOME/.conn/statusline-previous" '
               '"$HOME/.conn/usage.json"\n')
    _run(host, script, timeout=30)


# ---------------------------------------------------------------------------
# Reading it back
# ---------------------------------------------------------------------------

@dataclass
class Usage:
    """One reading. Percentages are 0-100 (None if that window was not in
    the blob); *_resets and `at` are Unix epoch seconds. `at` is when the
    server last saved the blob, by its own clock."""
    account: str
    five_pct: float | None
    five_resets: int | None
    week_pct: float | None
    week_resets: int | None
    at: int
    host: str = ""

    def five_now(self, now: float | None = None) -> float | None:
        """five_pct as it stands now: 0 once its reset time has passed,
        since the window has started over even if no redraw said so."""
        return _current(self.five_pct, self.five_resets, now)

    def week_now(self, now: float | None = None) -> float | None:
        return _current(self.week_pct, self.week_resets, now)


def _current(pct, resets, now):
    if pct is None:
        return None
    now = time.time() if now is None else now
    return 0.0 if resets is not None and resets <= now else pct


def _window(limits: dict, name: str) -> tuple[float | None, int | None]:
    w = limits.get(name)
    if not isinstance(w, dict):
        return None, None
    pct, resets = w.get("used_percentage"), w.get("resets_at")
    pct = float(pct) if isinstance(pct, (int, float)) else None
    if isinstance(resets, str):
        # Epoch seconds is what Claude Code sends; an ISO string is taken
        # too, in case a future version changes its mind.
        try:
            from datetime import datetime
            resets = datetime.fromisoformat(resets.replace("Z", "+00:00")).timestamp()
        except ValueError:
            resets = None
    resets = int(resets) if isinstance(resets, (int, float)) else None
    # Milliseconds would put the reset in the year 50000-odd.
    if resets is not None and resets > 10**11:
        resets //= 1000
    return pct, resets


def parse(raw: str, account: str = "", at: int = 0, host: str = "") -> Usage | None:
    """A saved statusLine blob as a Usage, or None if it holds no limits."""
    try:
        blob = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    limits = blob.get("rate_limits") if isinstance(blob, dict) else None
    if not isinstance(limits, dict):
        return None
    five, five_r = _window(limits, "five_hour")
    week, week_r = _window(limits, "seven_day")
    if five is None and week is None:
        return None
    return Usage(account, five, five_r, week, week_r, int(at), host)


# One ssh: the account name (same sed as health.SCRIPT's), the file's mtime
# (GNU stat, then BSD), then the file itself after a marker line.
_READ = r'''
a=""
[ -r "$HOME/.claude.json" ] && a=$(sed -n 's/.*"organizationName"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$HOME/.claude.json" | head -1)
printf 'account=%s\n' "$a"
f="$HOME/.conn/usage.json"
if [ -f "$f" ]; then
  printf 'mtime=%s\n' "$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f" 2>/dev/null)"
  echo "--conn-usage--"
  cat "$f"
fi
'''


def read(host: str, timeout: float = 15) -> Usage | None:
    """The latest reading on `host`: None when there is none yet (not
    installed, no subscription, or no chat has drawn its status line since).
    UsageError when the host cannot be reached."""
    out = _run(host, _READ, timeout)
    head, sep, body = out.partition("--conn-usage--\n")
    if not sep:
        return None
    fields = dict(line.partition("=")[::2] for line in head.splitlines() if "=" in line)
    try:
        at = int(fields.get("mtime", "").strip())
    except ValueError:
        at = 0
    return parse(body, fields.get("account", "").strip(), at, host)


def by_account(usages) -> dict[str, Usage]:
    """One Usage per account, the newest by `at`. Servers on the same
    subscription share its limits, so the freshest reading speaks for all
    of them. None entries (hosts with no reading) are skipped."""
    best: dict[str, Usage] = {}
    for u in usages:
        if u is None:
            continue
        if u.account not in best or u.at > best[u.account].at:
            best[u.account] = u
    return best


def reset_text(epoch: float | None, now: float | None = None) -> str:
    """When a window resets, the way a person says it: "48m" or "2h 48m"
    inside a day, "Mon 10:00" (local time) within the week, "3 Dec 10:00"
    beyond that, "now" once passed, "" when unknown."""
    if epoch is None:
        return ""
    now = time.time() if now is None else now
    left = int(epoch - now)
    if left <= 0:
        return "now"
    if left < 86400:
        hours, minutes = divmod(left // 60, 60)
        return f"{hours}h {minutes}m" if hours else f"{max(minutes, 1)}m"
    tm = time.localtime(epoch)
    if left < 6 * 86400:
        return time.strftime("%a %H:%M", tm)
    return f"{tm.tm_mday} {time.strftime('%b %H:%M', tm)}"
