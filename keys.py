"""Keys: API keys and other secrets for projects, kept in 1Password and sent
into the servers' .env files.

Conn holds only the *names* of keys and where 1Password keeps them -- never a
value. A value lives in exactly two places: 1Password, and the .env files it
was sent to. It passes through this process in memory on its way between the
two and is never written to a file here, never put on a command line (ours or
the server's), never logged, and never put in an exception's text.

Three parts, one per section below:

  Config      ~/.config/conn/keys.toml -- which keys exist, which project and
              1Password account each belongs to, its op:// reference, and the
              "host:path" .env files it should be in.
  1Password   a thin wrapper over the `op` CLI (v2). Values go in on stdin
              and come out on stdout; every call names its account.
  Servers     one ssh round trip per operation. The script goes on ssh's
              stdin (hosts.run_argv), a value rides inside it as base64 in a
              heredoc, and the server hashes values itself so that checking
              whether a copy is current never brings the value back.

The .env format, as read and written here (one rule both ways, so a value we
send reads back as exactly the value we sent):

  NAME=value               unquoted: leading/trailing blanks dropped, and a
                           " #" starts a comment
  NAME="va\\"lue"          double quoted: a backslash makes the next
                           character literal (so \\" \\\\ \\$ \\`)
  NAME='value'             single quoted: literal, no escapes
  export NAME=...          the export is allowed and kept on rewrite
  # comment, blank lines   ignored, and left alone on rewrite
  CRLF line endings        tolerated, and kept on rewrite

A name that appears twice reads as its last line, like dotenv. Values with a
line break cannot be represented (dotenv dialects disagree on them) and are
refused. Note one known difference from some dotenv libraries: "\\n" inside
double quotes reads here as the letter n, not a newline -- such a key shows as
stale rather than being silently mangled.

Stdlib only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import hosts

CONFIG_DIR = Path("~/.config/conn").expanduser()
CONFIG_FILE = CONFIG_DIR / "keys.toml"

# What a variable name may be. Anything else is refused before it gets near a
# script, which is what makes it safe to splice names into one unquoted.
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

SERVER_TIMEOUT = 60      # seconds for any one server round trip
OP_TIMEOUT = 120         # op may sit waiting for a Touch ID / approval click

OK, STALE, MISS = "ok", "stale", "miss"


class KeysError(RuntimeError):
    """Base for everything here: a message fit to show the user as it is.
    No subclass ever carries a secret value in its text."""


class ConfigError(KeysError):
    """keys.toml is unreadable, or a key is missing something it needs."""


class OpError(KeysError):
    """The 1Password CLI refused or failed."""


class ServerError(KeysError):
    """A server could not be reached, or could not do what was asked."""


class NotFound(ServerError, KeyError):
    """The name is not in that .env file. A KeyError too, so callers can treat
    it like a missing dict key; __str__ is plain text rather than KeyError's
    quoted repr."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def check_name(name: str) -> str:
    """`name` if it is a plain variable name, else ValueError."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError(f"not a variable name: {name!r:.60}")
    return name


def check_value(value: str) -> str:
    """`value` if it can go on one .env line, else ValueError. The message
    never repeats the value."""
    if not isinstance(value, str):
        raise ValueError("a key's value must be text")
    if any(c in value for c in "\n\r\0"):
        raise ValueError("values with line breaks can't go in a .env file")
    return value


def sha256(value: str) -> str:
    """Hex SHA-256 of the value's UTF-8 bytes -- what the server scripts
    print in place of a value."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Config: ~/.config/conn/keys.toml
# ---------------------------------------------------------------------------

@dataclass
class Key:
    """One secret, by name. `account` empty means "the project's default"
    (Config.accounts). `targets` are "host:path" strings, path usually
    starting ~/."""
    name: str
    project: str = ""
    ref: str = ""
    account: str = ""
    why: str = ""
    targets: list[str] = field(default_factory=list)


@dataclass
class Config:
    keys: dict[str, Key] = field(default_factory=dict)
    # project -> op account (sign-in address, shorthand or account id), for
    # keys that don't name their own.
    accounts: dict[str, str] = field(default_factory=dict)

    def account_for(self, key: Key | str) -> str:
        """The 1Password account a key lives in: its own, else its project's
        default. ConfigError when neither is set -- guessing would read from
        (or worse, write into) the wrong account."""
        key = self.keys[key] if isinstance(key, str) else key
        account = key.account or self.accounts.get(key.project, "")
        if not account:
            raise ConfigError(
                f"{key.name} has no 1Password account: set account on the key"
                f" or add {key.project or 'its project'} under [accounts]")
        return account


def parse_target(target: str) -> tuple[str, str]:
    """"host:path" -> (host, path). The first colon splits, so a path may
    hold colons; a host may not."""
    host, sep, path = target.partition(":")
    if not sep or not host or not path:
        raise ValueError(f"a target is host:path, not {target!r}")
    return host, path


def load(path: Path | None = None) -> Config:
    """Read keys.toml. A missing file is an empty Config, not an error --
    nobody has added a key yet."""
    path = path or CONFIG_FILE
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Config()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"can't read {path}: {exc}") from None
    cfg = Config()
    accounts = data.get("accounts", {})
    if isinstance(accounts, dict):
        cfg.accounts = {str(k): str(v) for k, v in accounts.items()
                        if isinstance(v, str)}
    for name, entry in (data.get("keys") or {}).items():
        if not isinstance(entry, dict) or not NAME_RE.fullmatch(name):
            continue        # a hand edit we can't use; skip it, keep the rest
        targets = entry.get("targets", [])
        cfg.keys[name] = Key(
            name=name,
            project=str(entry.get("project", "")),
            ref=str(entry.get("ref", "")),
            account=str(entry.get("account", "")),
            why=str(entry.get("why", "")),
            targets=[str(t) for t in targets] if isinstance(targets, list)
            else [])
    return cfg


def _toml_str(s: str) -> str:
    # A JSON string is a valid TOML basic string for everything json.dumps
    # emits (\" \\ \n \t \uXXXX), which saves writing an escaper.
    return json.dumps(s, ensure_ascii=False)


def _toml_key(s: str) -> str:
    return s if re.fullmatch(r"[A-Za-z0-9_-]+", s) else _toml_str(s)


def dumps(cfg: Config) -> str:
    """keys.toml text for `cfg`. Written by hand because tomllib only reads."""
    out = ["# Conn's keys: names and 1Password references only, never values.",
           "# Edited by conn; a .bak of the previous version sits beside it.",
           ""]
    if cfg.accounts:
        out.append("[accounts]")
        for project in sorted(cfg.accounts):
            out.append(f"{_toml_key(project)} = {_toml_str(cfg.accounts[project])}")
        out.append("")
    for name in sorted(cfg.keys):
        key = cfg.keys[name]
        out.append(f"[keys.{check_name(name)}]")
        for attr in ("project", "account", "ref", "why"):
            if getattr(key, attr):
                out.append(f"{attr} = {_toml_str(getattr(key, attr))}")
        out.append("targets = [" + ", ".join(_toml_str(t) for t in key.targets) + "]")
        out.append("")
    return "\n".join(out)


def save(cfg: Config, path: Path | None = None) -> Path:
    """Write keys.toml atomically (temp file + rename, so a crash leaves the
    old file whole), keeping the previous version as keys.toml.bak."""
    path = path or CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = dumps(cfg)
    tomllib.loads(text)     # never replace a good file with one we can't read
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            bak = path.with_name(path.name + ".bak")
            bak.write_bytes(path.read_bytes())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def set_key(cfg: Config, key: Key) -> Key:
    """Add or replace a key by name (in memory; call save())."""
    check_name(key.name)
    cfg.keys[key.name] = key
    return key


def remove_key(cfg: Config, name: str) -> bool:
    """Forget a key. Its value stays in 1Password and on servers."""
    return cfg.keys.pop(name, None) is not None


def add_target(cfg: Config, name: str, target: str) -> bool:
    """Record that `name` belongs in `target` ("host:path"). False if it was
    already there."""
    parse_target(target)
    key = cfg.keys[name]
    if target in key.targets:
        return False
    key.targets.append(target)
    return True


def remove_target(cfg: Config, name: str, target: str) -> bool:
    """Stop tracking `target` for `name` (the server's copy is not touched;
    see remove())."""
    key = cfg.keys[name]
    if target not in key.targets:
        return False
    key.targets.remove(target)
    return True


# ---------------------------------------------------------------------------
# 1Password: the op CLI
# ---------------------------------------------------------------------------

# The op executable. Module-level so tests (and anyone with op elsewhere) can
# point it at another program; every function also takes op= for one call.
OP = "op"

INTEGRATION_HINT = (
    "1Password CLI can't see any accounts. In the 1Password app, turn on "
    "Settings → Developer → Integrate with 1Password CLI, then try again.")

# What op says when it has no account to talk to, in its various phrasings.
_NO_ACCOUNT = re.compile(
    r"no accounts configured|account is not signed in|not currently signed in"
    r"|connecting to desktop app|app integration|integrate with 1password cli",
    re.I)

# A secret reference: op://vault/item/field or op://vault/item/section/field.
_REF_RE = re.compile(r"op://([^/?]+)/([^/?]+)/(?:([^/?]+)/)?([^/?]+)")


def parse_ref(ref: str) -> tuple[str, str, str, str]:
    """op://vault/item[/section]/field -> (vault, item, section, field), with
    section "" when absent. Query parameters (?attribute=...) are refused:
    those read derived values, not something we could write back."""
    m = _REF_RE.fullmatch(ref or "")
    if not m:
        raise ValueError(f"not a 1Password reference: {ref!r:.80}")
    vault, item, section, fld = m.groups()
    return vault, item, section or "", fld


def _check_account(account: str) -> str:
    if not account or not isinstance(account, str) or account.startswith("-"):
        raise OpError("no 1Password account given")
    return account


def _scrub(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "•••")
    return text


def _op(args: list[str], *, stdin: str | None = None,
        secret: str | None = None, op: str | None = None) -> str:
    """Run op, return its stdout. `secret` is the value this call is carrying
    (on stdin, or coming back on stdout): it is checked never to be in argv
    and scrubbed from any error text."""
    argv = [op or OP, *args]
    if secret and any(secret in a for a in argv):
        # A programming error, but the one that would leak: refuse outright.
        raise OpError("refusing to put a secret value on op's command line")
    try:
        done = subprocess.run(
            argv,
            input=stdin.encode("utf-8") if stdin is not None else None,
            # No input: /dev/null rather than our stdin. op treats piped
            # stdin as a template or item list on some commands.
            stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True, timeout=OP_TIMEOUT)
    except FileNotFoundError:
        raise OpError("the 1Password CLI (op) is not installed") from None
    except subprocess.TimeoutExpired:
        raise OpError("1Password did not answer -- is the app locked, or "
                      "waiting for you to approve?") from None
    except OSError as exc:
        raise OpError(f"could not run op: {exc.strerror}") from None
    if done.returncode:
        err = _scrub(done.stderr.decode("utf-8", "replace"), secret).strip()
        if _NO_ACCOUNT.search(err):
            raise OpError(INTEGRATION_HINT)
        # op prefixes errors with "[ERROR] 2026/11/26 10:00:00 "; drop that.
        err = re.sub(r"^\[ERROR\]\s+\S+\s+\S+\s+", "", err.splitlines()[-1]
                     if err else "")
        raise OpError(f"1Password: {err or 'op failed'}")
    return done.stdout.decode("utf-8", "replace")


def accounts(*, op: str | None = None) -> list[dict]:
    """The accounts op can use, as `op account list --format json` gives
    them (keys like url, email, user_uuid, account_uuid). OpError with
    INTEGRATION_HINT when there are none -- the usual cause is the desktop
    app's CLI integration being off."""
    out = _op(["account", "list", "--format", "json"], op=op)
    try:
        found = json.loads(out or "[]")
    except json.JSONDecodeError:
        raise OpError("1Password: could not read the account list") from None
    if not isinstance(found, list) or not found:
        raise OpError(INTEGRATION_HINT)
    return [a for a in found if isinstance(a, dict)]


def read(ref: str, account: str, *, op: str | None = None) -> str:
    """The value at `ref` in `account`. In memory only -- hand it straight
    to send() or sha256()."""
    parse_ref(ref)
    out = _op(["read", "--no-newline", "--account", _check_account(account),
               "--", ref], op=op)
    return out


def create(account: str, vault: str, title: str, field: str, value: str, *,
           notes: str = "", op: str | None = None) -> str:
    """Save `value` as a new API Credential item and return its reference.

    The value goes in an item JSON template on op's stdin (`op item create
    -`), the route op's help gives for sensitive values; assignment
    arguments (field=value) would put it on the command line. The returned
    reference names the item by its id rather than its title, because
    titles need not be unique and a reference that matches two items fails.
    """
    check_value(value)
    if not vault or not title or not field or "/" in field:
        raise OpError("a new item needs a vault, a title and a field name")
    fields = [{"id": field, "label": field, "type": "CONCEALED",
               "value": value}]
    if notes:
        fields.append({"id": "notesPlain", "label": "notesPlain",
                       "type": "STRING", "purpose": "NOTES", "value": notes})
    template = {"title": title, "category": "API_CREDENTIAL", "fields": fields}
    out = _op(["item", "create", "--account", _check_account(account),
               "--vault", vault, "--format", "json", "-"],
              stdin=json.dumps(template), secret=value, op=op)
    try:
        item = json.loads(out)
        item_id = item["id"]
        vault_name = (item.get("vault") or {}).get("name") or vault
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        raise OpError("1Password saved the item but its reply could not be "
                      "read; look for it in the app") from None
    return f"op://{vault_name}/{item_id}/{field}"


def update(ref: str, account: str, value: str, *,
           op: str | None = None) -> None:
    """Replace the value at `ref`. The item is fetched as JSON, the one field
    changed, and the whole item piped back to `op item edit` -- the
    template route, so the value never reaches argv."""
    check_value(value)
    vault, item_name, section, fld = parse_ref(ref)
    account = _check_account(account)
    where = ["--vault", vault, "--account", account]
    out = _op(["item", "get", item_name, *where, "--format", "json"], op=op)
    try:
        item = json.loads(out)
        fields = item["fields"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise OpError("1Password: could not read that item") from None

    def in_section(f: dict) -> bool:
        if not section:
            return True
        s = f.get("section") or {}
        return section in (s.get("id"), s.get("label"))

    match = [f for f in fields if isinstance(f, dict) and in_section(f)
             and fld in (f.get("id"), f.get("label"))]
    if not match:
        raise OpError(f"1Password: the item has no field {fld!r}")
    match[0]["value"] = value
    # No --format json here: the reply would be the item again, value and
    # all, on a stdout we have no use for.
    _op(["item", "edit", item_name, *where],
        stdin=json.dumps(item), secret=value, op=op)


# ---------------------------------------------------------------------------
# Servers: .env files, one ssh round trip each
# ---------------------------------------------------------------------------

# One awk program does every read and rewrite, so "what the value is" has a
# single definition (see the module docstring). POSIX awk only: it runs
# under mawk on Ubuntu and the BSD awk on macOS. Run with LC_ALL=C so length
# and substr count bytes and no locale can choke on a byte.
#   mode=names  print each assigned name
#   mode=has    exit 0 if `want` is assigned, else 1
#   mode=get    print want's value (no newline); exit 1 if absent
#   mode=put    copy the file, replacing want's line with the line read from
#               /dev/stdin (appending it if absent); later duplicates dropped
#   mode=del    copy the file without want's lines; exit 1 if there were none
# It contains no single quote, so it can sit in one shell word.
_AWK = r'''
function parse(raw,   line) {
  line = raw
  if (substr(line, length(line), 1) == CR) line = substr(line, 1, length(line) - 1)
  sub(/^[ \t]+/, "", line)
  EXPORTED = 0
  if (line ~ /^export[ \t]+/) { EXPORTED = 1; sub(/^export[ \t]+/, "", line) }
  if (line !~ /^[A-Za-z_][A-Za-z0-9_]*[ \t]*=/) return 0
  eq = index(line, "=")
  NAME = substr(line, 1, eq - 1)
  sub(/[ \t]+$/, "", NAME)
  REST = substr(line, eq + 1)
  return 1
}
function value(rest,   c, v, i, n, ch, j) {
  sub(/^[ \t]+/, "", rest)
  c = substr(rest, 1, 1)
  if (c == "\"") {
    v = ""
    n = length(rest)
    for (i = 2; i <= n; i++) {
      ch = substr(rest, i, 1)
      if (ch == "\\" && i < n) { i++; v = v substr(rest, i, 1) }
      else if (ch == "\"") break
      else v = v ch
    }
    return v
  }
  if (c == SQ) {
    rest = substr(rest, 2)
    j = index(rest, SQ)
    return j ? substr(rest, 1, j - 1) : rest
  }
  if (c == "#") return ""
  sub(/[ \t]+#.*$/, "", rest)
  sub(/[ \t]+$/, "", rest)
  return rest
}
BEGIN {
  CR = sprintf("%c", 13); SQ = sprintf("%c", 39)
  found = 0; done = 0; lastcr = 0; NEW = ""
  if (mode == "put" && (getline NEW < "/dev/stdin") <= 0) NEW = ""
}
{
  is = parse($0)
  if (mode == "names") { if (is) print NAME; next }
  if (mode == "has" || mode == "get") {
    if (is && NAME == want) { found = 1; val = value(REST) }
    next
  }
  cr = (substr($0, length($0), 1) == CR)
  lastcr = cr
  if (is && NAME == want) {
    found = 1
    if (mode == "put" && !done) {
      printf "%s%s%s\n", (EXPORTED ? "export " : ""), NEW, (cr ? CR : "")
      done = 1
    }
    next
  }
  print
}
END {
  if (mode == "put" && !done) printf "%s%s\n", NEW, (lastcr ? CR : "")
  if (mode == "get" && found) printf "%s", val
  if (mode == "has" || mode == "get" || mode == "del") exit (found ? 0 : 1)
}
'''

# Shared top of every script. umask 077 so anything created is the user's
# alone; tools found once, because macOS has shasum where Linux has
# sha256sum, and older macOS base64 decodes with -D, not -d.
_PRELUDE = f"""umask 077
LC_ALL=C; export LC_ALL
P={shlex.quote(_AWK)}
kawk() {{ awk -v mode="$1" -v want="$2" "$P" "$3" </dev/null; }}
if command -v sha256sum >/dev/null 2>&1; then sha() {{ sha256sum | awk '{{print $1}}'; }}
elif command -v shasum >/dev/null 2>&1; then sha() {{ shasum -a 256 | awk '{{print $1}}'; }}
elif command -v openssl >/dev/null 2>&1; then sha() {{ openssl dgst -sha256 | awk '{{print $NF}}'; }}
else sha() {{ return 1; }}
fi
if printf 'YQ==' | base64 -d >/dev/null 2>&1; then b64d() {{ base64 -d; }}
else b64d() {{ base64 -D; }}
fi
"""

_DONE = "CONN_KEYS_DONE"

# Exit codes the scripts use, and what each tells the user.
_STEPS = {
    3: "it has no sha256 tool (sha256sum, shasum or openssl)",
    4: "the file could not be read",
    5: "the folder could not be created",
    6: "the new file could not be written",
    7: "the .bak copy could not be made",
    8: "the new file could not be put in place",
}


def _sh_path(path: str) -> str:
    """A shell expression for `path` on the server: ~/x as "$HOME"/'x' (so
    ~ is the server's home, not ours), relative paths from home too, and
    everything quoted."""
    if not path or any(c in path for c in "\n\r\0"):
        raise ValueError("not a usable path")
    if path == "~":
        raise ValueError("the path names a folder, not a .env file")
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    if path.startswith("~"):
        raise ValueError("~user paths aren't supported; use ~/ or a full path")
    if path.startswith("/"):
        return shlex.quote(path)
    return '"$HOME"/' + shlex.quote(path)


def _run(host: str, script: str, what: str,
         secret: str | None = None) -> list[str]:
    """Run `script` on `host`; return stdout's lines before the done marker.
    ServerError, worded for the user, on any failure. `secret` is scrubbed
    from anything we quote back (the scripts never print one, but ssh's own
    messages go into the error text and we take no chances)."""
    try:
        done = subprocess.run(hosts.run_argv(host), input=script.encode(),
                              capture_output=True, timeout=SERVER_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ServerError(f"{host} did not answer within {SERVER_TIMEOUT}s"
                          ) from None
    except (OSError, subprocess.SubprocessError):
        raise ServerError(f"{host} did not answer") from None
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if done.returncode or _DONE not in lines:
        reason = _STEPS.get(done.returncode)
        if not reason:
            err = _scrub(done.stderr.decode("utf-8", "replace"), secret)
            err = err.strip().splitlines()
            reason = err[-1][:200] if err else f"exit {done.returncode}"
        raise ServerError(f"{host}: could not {what}: {reason}")
    return lines[:lines.index(_DONE)]


def env_names(host: str, path: str) -> list[str]:
    """The variable names assigned in `path` on `host`, in file order, each
    once. Empty if the file doesn't exist. Values never leave the server."""
    script = (_PRELUDE + f"f={_sh_path(path)}\n"
              'if [ -e "$f" ]; then [ -r "$f" ] || exit 4; '
              'kawk names "" "$f" || exit 4; fi\n'
              f"echo {_DONE}\n")
    seen: list[str] = []
    for line in _run(host, script, f"read {path}"):
        if NAME_RE.fullmatch(line) and line not in seen:
            seen.append(line)
    return seen


def env_status(host: str, path: str, wanted: dict[str, str]) -> dict[str, str]:
    """{name: "ok" | "stale" | "miss"} for each name in `wanted` (name ->
    sha256 hex of the value it should have). The server hashes its own copy
    and prints only names and hashes. A missing file is all "miss"."""
    names = [check_name(n) for n in wanted]
    if not names:
        return {}
    script = (_PRELUDE + f"f={_sh_path(path)}\n"
              f"if [ ! -e \"$f\" ]; then echo {_DONE}; exit 0; fi\n"
              '[ -r "$f" ] || exit 4\n'
              "printf '' | sha >/dev/null 2>&1 || exit 3\n"
              f"for n in {' '.join(names)}; do\n"
              '  if kawk has "$n" "$f"; then\n'
              "    printf 'H %s %s\\n' \"$n\" \"$(kawk get \"$n\" \"$f\" | sha)\"\n"
              "  fi\n"
              "done\n"
              f"echo {_DONE}\n")
    have: dict[str, str] = {}
    for line in _run(host, script, f"check {path}"):
        parts = line.split()
        if len(parts) == 3 and parts[0] == "H":
            have[parts[1]] = parts[2].lower()
    return {n: (MISS if n not in have else
                OK if have[n] == wanted[n].lower() else STALE)
            for n in names}


def env_line(name: str, value: str) -> str:
    """The NAME=value line send() writes. Bare when the value is plain;
    double quoted, with \\ " $ and ` backslash-escaped, when it holds
    blanks, #, quotes, $, a backslash or a backtick -- quoted values read
    back the same here, in a shell that sources the file, and in
    phpdotenv."""
    check_name(name)
    check_value(value)
    if re.search(r"[\s#\"'$\\`]", value):
        value = '"' + re.sub(r'([\\"$`])', r"\\\1", value) + '"'
    return f"{name}={value}"


def _rewrite(host: str, path: str, name: str, mode: str,
             line: str = "") -> bool:
    """Shared body of send() and remove(): rewrite the file through awk into
    a temp file beside it, keep the old one as .bak, then rename into
    place. A symlinked .env (deploy tools share one between releases) is
    written through the link rather than replaced by a plain file."""
    encoded = base64.b64encode(line.encode("utf-8")).decode("ascii")
    # Newlines every 76 characters, like base64(1); both decoders take it.
    encoded = "\n".join(encoded[i:i + 76] for i in range(0, len(encoded), 76))
    script = (_PRELUDE + f"f={_sh_path(path)}\n"
              f"n={name}\n"
              'd="${f%/*}"; [ -n "$d" ] || d=/\n')
    if mode == "put":
        script += ('mkdir -p "$d" || exit 5\n'
                   'if [ -e "$f" ]; then [ -r "$f" ] || exit 4; src="$f"; '
                   'else src=/dev/null; fi\n')
    else:
        script += (f'if [ ! -e "$f" ]; then echo absent; echo {_DONE}; exit 0; fi\n'
                   '[ -r "$f" ] || exit 4\n'
                   'src="$f"\n'
                   f'if ! kawk has "$n" "$src"; then echo absent; echo {_DONE}; exit 0; fi\n')
    script += ('t="$d/.conn-keys.$$.tmp"\n'
               "trap 'rm -f \"$t\"' EXIT\n")
    if mode == "put":
        script += ('b64d <<\'CONN_KEYS_END\' | awk -v mode=put -v want="$n" '
                   '"$P" "$src" > "$t" || exit 6\n'
                   f"{encoded}\n"
                   "CONN_KEYS_END\n")
    else:
        script += ('awk -v mode=del -v want="$n" "$P" "$src" </dev/null '
                   '> "$t" || exit 6\n')
    script += ('if [ -e "$f" ]; then cp "$f" "$f.bak" && chmod 600 "$f.bak" '
               '|| exit 7; fi\n'
               'if [ -L "$f" ]; then cat "$t" > "$f" || exit 8\n'
               'else chmod 600 "$t" && mv -f "$t" "$f" || exit 8; fi\n'
               'chmod 600 "$f" || exit 8\n'
               "echo changed\n"
               f"echo {_DONE}\n")
    what = f"update {path}" if mode == "put" else f"remove {name} from {path}"
    out = _run(host, script, what)
    return "changed" in out


def send(host: str, path: str, name: str, value: str) -> None:
    """Put NAME=value in `path` on `host`: its line replaced where it is (an
    `export ` prefix and CRLF ending kept), or appended when absent. Every
    other line is left byte for byte. The previous file is kept as .env.bak;
    the folder and file are created if missing; the file ends up mode 600.
    The line travels base64 inside the script and reaches awk on stdin --
    never a command-line argument on either machine."""
    line = env_line(name, value)
    try:
        _rewrite(host, path, name, "put", line)
    except ServerError as exc:
        # The scripts never print the value, but be certain.
        raise ServerError(_scrub(str(exc), value)) from None


def remove(host: str, path: str, name: str) -> bool:
    """Delete NAME's line(s) from `path` on `host`, keeping a .bak. False if
    it wasn't there (nothing is touched then)."""
    return _rewrite(host, path, check_name(name), "del")


def read_value(host: str, path: str, name: str) -> str:
    """NAME's value from `path` on `host`, in memory -- for importing into
    1Password (import_key). It comes back base64 so no byte is mangled on
    the way. NotFound when the name (or the file) isn't there."""
    check_name(name)
    script = (_PRELUDE + f"f={_sh_path(path)}\n"
              f"if [ ! -e \"$f\" ]; then echo absent; echo {_DONE}; exit 0; fi\n"
              '[ -r "$f" ] || exit 4\n'
              f'if ! kawk has {name} "$f"; then echo absent; echo {_DONE}; exit 0; fi\n'
              "echo found\n"
              # The echo: some base64s (macOS) end without a newline, which
              # would glue the marker onto the last line.
              f'kawk get {name} "$f" | base64; echo\n'
              f"echo {_DONE}\n")
    out = _run(host, script, f"read {path}")
    if not out or out[0] != "found":
        raise NotFound(f"{name} is not in {path} on {host}")
    try:
        return base64.b64decode("".join(out[1:]), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ServerError(f"{host}: {name} in {path} is not readable text"
                          ) from None


# Folders not worth descending: dependencies, caches, and macOS's Library.
_SKIP_DIRS = ("node_modules", "vendor", ".git", ".cache", "Library", ".Trash",
              ".npm", ".cargo", ".rustup", ".local", "__pycache__", ".venv")
# .env.* files that are templates or our own leftovers, not live config.
_SKIP_SUFFIX = (".bak", ".example", ".sample", ".dist", ".template", ".tmp",
                ".orig", ".swp")


def find_env_files(host: str, depth: int = 4) -> list[str]:
    """.env and .env.* files under ~ on `host`, as ~/... paths, sorted.
    At most `depth` levels down, skipping _SKIP_DIRS and template copies
    like .env.example."""
    prune = " -o ".join(f"-name {shlex.quote(d)}" for d in _SKIP_DIRS)
    script = ('printf "%s\\n" "$HOME"\n'
              f'find "$HOME" -maxdepth {int(depth)} \\( {prune} \\) -prune -o '
              "\\( -type f -o -type l \\) \\( -name .env -o -name '.env.*' \\) "
              "-print </dev/null 2>/dev/null\n"
              f"echo {_DONE}\n")
    out = _run(host, script, "look for .env files")
    if not out:
        return []
    home = out[0].rstrip("/")
    found = []
    for line in out[1:]:
        base = line.rsplit("/", 1)[-1]
        if base.endswith(_SKIP_SUFFIX) or not line.startswith(home + "/"):
            continue
        found.append("~/" + line[len(home) + 1:])
    return sorted(found)


# ---------------------------------------------------------------------------
# Putting the two together
# ---------------------------------------------------------------------------

def target_status(key: Key, value: str) -> dict[str, str | ServerError]:
    """For each of the key's targets, "ok" / "stale" / "miss", or the
    ServerError that stopped us finding out. `value` is the current value
    from read(); only its hash goes to the servers. Serial; a GUI wanting
    speed can call env_status per target on its own threads."""
    want = {key.name: sha256(value)}
    result: dict[str, str | ServerError] = {}
    for target in key.targets:
        host, path = parse_target(target)
        try:
            result[target] = env_status(host, path, want)[key.name]
        except ServerError as exc:
            result[target] = exc
    return result


def import_key(host: str, path: str, name: str, account: str, vault: str,
               title: str | None = None, field: str = "credential", *,
               op: str | None = None) -> str:
    """Copy NAME's value from a server's .env into a new 1Password item and
    return its reference. The value goes server -> memory -> op's stdin."""
    value = read_value(host, path, name)
    return create(account, vault, title or name, field, value, op=op)


# ---------------------------------------------------------------------------
# Import helper: which names look secret
# ---------------------------------------------------------------------------

SECRET, PLAIN, UNSURE = "secret", "plain", "unsure"

# Settings everyone's .env has that are config, not credentials.
_PLAIN_NAMES = {
    "APP_ENV", "APP_DEBUG", "APP_URL", "APP_NAME", "APP_LOCALE",
    "APP_TIMEZONE", "DB_HOST", "DB_PORT", "DB_DATABASE", "MAIL_HOST",
    "MAIL_PORT", "MAIL_ENCRYPTION", "TZ", "NODE_ENV", "PORT", "HOST",
    "DEBUG",
}
_PLAIN_PATTERNS = re.compile(
    r"LOG_.*|MAIL_FROM_.*|.*_DRIVER|.*_CONNECTION|.*_HOST|.*_PORT")
# Words that mark a credential. Matched against each _-separated part of
# the name, as a whole word or a word's ending (APIKEY, PRIVATEKEY).
_SECRET_WORDS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASS", "PASSWD",
                 "PRIVATE", "CREDENTIAL", "CREDENTIALS", "DSN", "AUTH",
                 "PWD", "SALT", "CERT", "SIGNATURE")


def classify(name: str) -> str:
    """"secret", "plain" or "unsure" for one variable name -- a hint for the
    import list's checkboxes, not a security decision. Known plain settings
    win, then any credential-looking word, then the plain patterns
    (*_HOST, *_PORT, LOG_* ...)."""
    upper = name.upper()
    if upper in _PLAIN_NAMES:
        return PLAIN
    parts = [p for p in upper.split("_") if p]
    if any(p.endswith(w) for p in parts for w in _SECRET_WORDS):
        return SECRET
    if _PLAIN_PATTERNS.fullmatch(upper):
        return PLAIN
    return UNSURE


def classify_all(names: list[str]) -> dict[str, str]:
    """classify() for each name, in order."""
    return {n: classify(n) for n in names}
