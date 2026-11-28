"""Files on any machine Conn reaches: list, copy between, change, edit.

The engine under the Files page. Everything remote goes over the same ssh
Conn already uses (hosts.py's options, the ControlMaster it keeps open, the
Mac mini as the jump host), so nothing here prompts or opens a second kind of
connection. "local" is this laptop and is done with plain Python.

  listdir(host, path)          [Entry], folders first; path "~" works
  home(host)                   the absolute home folder
  copy(src_host, src_paths, dst_host, dst_dir, progress, cancel)
                               files and folders, any machine to any machine,
                               streamed as tar with a byte count
  mkdir / rename / delete / chmod / exists
  Editor                       edit a remote file in a local editor; every
                               save goes back, the original kept as .conn-bak

Copies are tar streams: one pipe whatever the shape (a file, a folder of
thousands), permissions and times kept, and the bytes counted on their way
through this process -- that count is the progress bar. Both GNU tar (the
servers) and bsdtar (the Mac mini) are spoken; bsdtar is told not to add
macOS metadata a Linux tar would complain about.

Nothing here changes a file without being asked to by name: delete and
overwrite are the page's to confirm.
"""

from __future__ import annotations

import os
import shlex
import shutil
import stat as statmod
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import hosts

TIMEOUT = 30
CHUNK = 256 * 1024
# How many entries a listing returns: a folder of 50,000 is not browsed by
# eye, and drawing it would stall the window.
MAX_ENTRIES = 5000


class FilesError(RuntimeError):
    pass


@dataclass
class Entry:
    name: str
    kind: str           # "dir", "file", "link", "other"
    size: int
    mtime: int
    mode: int           # permission bits, e.g. 0o644
    target_dir: bool = False    # a link to a folder

    @property
    def is_dir(self) -> bool:
        return self.kind == "dir" or (self.kind == "link" and self.target_dir)


# -- running things ---------------------------------------------------------

def _argv(host: str, command: str) -> list[str]:
    """argv running `command` (POSIX sh) on host, stdin and stdout free for
    data. Remote: the command is handed to ssh as `exec sh -c '...'`, which
    every login shell (fish and tcsh too) reads the same way."""
    if hosts.is_local(host):
        return ["sh", "-c", command]
    ssh = hosts.run_argv(host)[:-1]          # drop the trailing "exec sh"
    return ssh + [f"exec sh -c {shlex.quote(command)}"]


def _run(host: str, command: str, timeout: float = TIMEOUT,
         data: bytes | None = None) -> str:
    try:
        done = subprocess.run(_argv(host, command), input=data,
                              capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise FilesError(f"{host} did not answer in {int(timeout)}s")
    except OSError as exc:
        raise FilesError(str(exc))
    if done.returncode:
        err = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise FilesError(err[-1] if err else f"failed on {host}")
    return done.stdout.decode("utf-8", "replace")


def _q(path: str) -> str:
    """A path for a remote shell: ~ and ~/x expand there, the rest quoted."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def _local(path: str) -> Path:
    return Path(os.path.expanduser(path))


# -- reading ------------------------------------------------------------------

# One line per entry: kind|size|mtime|mode(octal)|isdirtarget|name. GNU stat
# on Linux, BSD stat on the Mac; names with a newline in them are skipped.
LIST_SCRIPT = r'''
d=%(dir)s
cd "$d" 2>/dev/null || { echo "no such folder: $d" >&2; exit 2; }
printf 'cwd|%%s\n' "$(pwd -P)"
if stat --version >/dev/null 2>&1; then gnu=1; else gnu=0; fi
n=0
for f in .* *; do
  [ "$f" = . ] || [ "$f" = .. ] && continue
  [ -e "$f" ] || [ -L "$f" ] || continue
  case "$f" in *'
'*) continue ;; esac
  n=$((n + 1)); [ "$n" -gt %(max)d ] && { echo 'more|'; break; }
  if [ -L "$f" ]; then k=link; elif [ -d "$f" ]; then k=dir; elif [ -f "$f" ]; then k=file; else k=other; fi
  t=0; [ -L "$f" ] && [ -d "$f" ] && t=1
  if [ "$gnu" = 1 ]; then s=$(stat -c '%%s|%%Y|%%a' -- "$f" 2>/dev/null)
  else s=$(stat -f '%%z|%%m|%%Lp' -- "$f" 2>/dev/null); fi
  [ -n "$s" ] || s="0|0|0"
  printf '%%s|%%s|%%s|%%s\n' "$k" "$s" "$t" "$f"
done
'''


def listdir(host: str, path: str) -> tuple[str, list[Entry], bool]:
    """(absolute path, entries, truncated). Folders first, then by name,
    case-insensitively. Raises FilesError for a folder that is not there."""
    if hosts.is_local(host):
        return _listdir_local(path)
    out = _run(host, LIST_SCRIPT % {"dir": _q(path), "max": MAX_ENTRIES})
    cwd = path
    entries: list[Entry] = []
    more = False
    for line in out.splitlines():
        if line.startswith("cwd|"):
            cwd = line[4:]
            continue
        if line == "more|":
            more = True
            continue
        parts = line.split("|", 5)
        if len(parts) != 6:
            continue
        kind, size, mtime, mode, target, name = parts
        try:
            entries.append(Entry(name, kind, int(size or 0), int(mtime or 0),
                                 int(mode or "0", 8), target == "1"))
        except ValueError:
            continue
    return cwd, sort_entries(entries), more


def _listdir_local(path: str) -> tuple[str, list[Entry], bool]:
    where = _local(path)
    try:
        where = where.resolve(strict=True)
        names = os.listdir(where)
    except OSError as exc:
        raise FilesError(f"no such folder: {path}" if isinstance(
            exc, FileNotFoundError) else str(exc))
    entries = []
    for name in names[:MAX_ENTRIES]:
        full = where / name
        try:
            st = full.lstat()
        except OSError:
            continue
        if statmod.S_ISLNK(st.st_mode):
            kind = "link"
        elif statmod.S_ISDIR(st.st_mode):
            kind = "dir"
        elif statmod.S_ISREG(st.st_mode):
            kind = "file"
        else:
            kind = "other"
        target = kind == "link" and full.is_dir()
        entries.append(Entry(name, kind, st.st_size, int(st.st_mtime),
                             statmod.S_IMODE(st.st_mode), target))
    return str(where), sort_entries(entries), len(names) > MAX_ENTRIES


def sort_entries(entries: list[Entry]) -> list[Entry]:
    return sorted(entries, key=lambda e: (not e.is_dir, e.name.casefold()))


def home(host: str) -> str:
    if hosts.is_local(host):
        return str(Path.home())
    return _run(host, 'printf "%s" "$HOME"').strip()


def join(folder: str, name: str) -> str:
    return folder.rstrip("/") + "/" + name if folder != "/" else "/" + name


def parent(path: str) -> str:
    path = path.rstrip("/") or "/"
    if path == "/":
        return "/"
    return path.rsplit("/", 1)[0] or "/"


def exists(host: str, folder: str, names: list[str]) -> list[str]:
    """Which of `names` are already in `folder` -- for the overwrite ask."""
    if not names:
        return []
    if hosts.is_local(host):
        base = _local(folder)
        return [n for n in names if (base / n).exists() or (base / n).is_symlink()]
    checks = " ".join(shlex.quote(n) for n in names)
    out = _run(host, f'cd {_q(folder)} || exit 2; for f in {checks}; do '
                     f'{{ [ -e "$f" ] || [ -L "$f" ]; }} && printf "%s\\n" "$f"; '
                     'done; true')
    return [line for line in out.splitlines() if line in names]


def size_of(host: str, paths: list[str]) -> int:
    """Bytes under these paths (folders summed), for the progress bar's end.
    Best effort: 0 when it cannot tell."""
    if hosts.is_local(host):
        total = 0
        for p in paths:
            p = _local(p)
            if p.is_dir() and not p.is_symlink():
                for root, _dirs, files in os.walk(p):
                    for f in files:
                        try:
                            total += (Path(root) / f).lstat().st_size
                        except OSError:
                            pass
            else:
                try:
                    total += p.lstat().st_size
                except OSError:
                    pass
        return total
    args = " ".join(_q(p) for p in paths)
    try:
        out = _run(host, f"du -sk {args} 2>/dev/null | awk '{{s+=$1}} END "
                         "{print s+0}'", timeout=60)
        return int(out.strip() or 0) * 1024
    except (FilesError, ValueError):
        return 0


# -- changing -----------------------------------------------------------------

def mkdir(host: str, folder: str, name: str) -> None:
    if "/" in name or name in ("", ".", ".."):
        raise FilesError("a folder name, without slashes")
    if hosts.is_local(host):
        try:
            (_local(folder) / name).mkdir()
        except OSError as exc:
            raise FilesError(str(exc))
        return
    _run(host, f"mkdir -- {_q(join(folder, name))}")


def rename(host: str, folder: str, old: str, new: str) -> None:
    if "/" in new or new in ("", ".", ".."):
        raise FilesError("a name, without slashes")
    if hosts.is_local(host):
        dst = _local(folder) / new
        if dst.exists():
            raise FilesError(f"{new} is already there")
        try:
            (_local(folder) / old).rename(dst)
        except OSError as exc:
            raise FilesError(str(exc))
        return
    a, b = _q(join(folder, old)), _q(join(folder, new))
    _run(host, f'[ -e {b} ] && {{ echo "{new} is already there" >&2; exit 1; }}; '
               f"mv -- {a} {b}")


def delete(host: str, folder: str, names: list[str]) -> None:
    """Gone for good -- the page asks first. Never the folder itself, never
    a name with a slash, never . or .."""
    for n in names:
        if "/" in n or n in ("", ".", ".."):
            raise FilesError(f"won't delete {n!r}")
    if hosts.is_local(host):
        for n in names:
            p = _local(folder) / n
            try:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p)
                else:
                    p.unlink()
            except OSError as exc:
                raise FilesError(str(exc))
        return
    args = " ".join(_q(join(folder, n)) for n in names)
    _run(host, f"rm -rf -- {args}", timeout=120)


def chmod(host: str, folder: str, names: list[str], mode: int) -> None:
    if hosts.is_local(host):
        for n in names:
            try:
                os.chmod(_local(folder) / n, mode)
            except OSError as exc:
                raise FilesError(str(exc))
        return
    args = " ".join(_q(join(folder, n)) for n in names)
    _run(host, f"chmod {mode:o} -- {args}")


# -- copying ------------------------------------------------------------------

# bsdtar (the Mac) adds AppleDouble files and extended headers a GNU tar
# warns about; told not to. GNU tar takes none of these flags.
TAR_FLAGS = ('if tar --version 2>/dev/null | grep -q bsdtar; then '
             'export COPYFILE_DISABLE=1; tf="--no-mac-metadata --no-xattrs"; '
             'else tf=""; fi; ')


def _pack_cmd(folder: str, names: list[str]) -> str:
    args = " ".join(shlex.quote(n) for n in names)
    return (TAR_FLAGS + f"cd {_q(folder)} && exec tar $tf -cf - -- {args}")


def _unpack_cmd(folder: str) -> str:
    return (TAR_FLAGS + f"mkdir -p {_q(folder)} && cd {_q(folder)} && "
            "exec tar $tf -xf - --no-same-owner")


class Cancelled(FilesError):
    pass


def copy(src_host: str, src_folder: str, names: list[str], dst_host: str,
         dst_folder: str, progress=None, cancel: threading.Event | None = None
         ) -> int:
    """Copy `names` (files or folders) from src_folder on src_host into
    dst_folder on dst_host. Returns the bytes moved. progress(done_bytes)
    is called as they go; setting `cancel` stops it (the partial copy at
    the far end is left -- tar writes file by file)."""
    for n in names:
        if "/" in n or n in ("", ".", ".."):
            raise FilesError(f"won't copy {n!r}")
    pack = subprocess.Popen(_argv(src_host, _pack_cmd(src_folder, names)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL)
    unpack = subprocess.Popen(_argv(dst_host, _unpack_cmd(dst_folder)),
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE)
    moved = 0
    last = 0.0
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled("cancelled")
            chunk = pack.stdout.read1(CHUNK) if hasattr(pack.stdout, "read1") \
                else pack.stdout.read(CHUNK)
            if not chunk:
                break
            unpack.stdin.write(chunk)
            moved += len(chunk)
            now = time.monotonic()
            if progress is not None and now - last > 0.1:
                progress(moved)
                last = now
        unpack.stdin.close()
        if unpack.wait(timeout=120) != 0:
            raise FilesError(_last(unpack.stderr.read()) or "unpacking failed")
        if pack.wait(timeout=30) != 0:
            raise FilesError(_last(pack.stderr.read()) or "reading failed")
    except BrokenPipeError:
        unpack.wait(timeout=30)
        raise FilesError(_last(unpack.stderr.read()) or "the far end stopped")
    except BaseException:
        for proc in (pack, unpack):
            if proc.poll() is None:
                proc.kill()
        raise
    finally:
        for stream in (pack.stdout, pack.stderr, unpack.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    if progress is not None:
        progress(moved)
    return moved


def _last(err: bytes) -> str:
    lines = [l for l in err.decode("utf-8", "replace").splitlines()
             if l.strip() and "Ignoring unknown extended header" not in l]
    return lines[-1] if lines else ""


# -- editing in place ---------------------------------------------------------

EDIT_ROOT = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() \
    / "conn" / "edit"


def editor_argv(path: str) -> list[str]:
    """Sublime if it is here (You's editor), else the desktop's choice."""
    for name in ("subl", "sublime_text"):
        found = shutil.which(name)
        if found:
            return [found, path]
    return ["xdg-open", path]


class Editor:
    """A remote file opened in a local editor. fetch() brings it down,
    push() sends the local copy back -- the first push keeps the server's
    original beside it as <name>.conn-bak. The page watches the local file
    and calls push() on each save."""

    def __init__(self, host: str, folder: str, name: str):
        self.host, self.folder, self.name = host, folder, name
        safe = host.replace("/", "_")
        self.local = EDIT_ROOT / safe / folder.strip("/").replace("/", "__") / name
        self.backed_up = False
        self.pushed_mtime = 0.0

    def fetch(self) -> Path:
        self.local.parent.mkdir(parents=True, exist_ok=True)
        if hosts.is_local(self.host):
            raise FilesError("a file on this laptop: open it directly")
        data = subprocess.run(
            _argv(self.host, f"exec cat -- {_q(join(self.folder, self.name))}"),
            capture_output=True, timeout=120)
        if data.returncode:
            raise FilesError(_last(data.stderr) or "could not read it")
        tmp = self.local.with_name(self.local.name + ".part")
        tmp.write_bytes(data.stdout)
        os.chmod(tmp, 0o600)
        tmp.replace(self.local)
        self.pushed_mtime = self.local.stat().st_mtime
        return self.local

    def changed(self) -> bool:
        try:
            return self.local.stat().st_mtime != self.pushed_mtime
        except OSError:
            return False

    def push(self) -> None:
        data = self.local.read_bytes()
        target = _q(join(self.folder, self.name))
        backup = "" if self.backed_up else (
            f"[ -e {target} ] && [ ! -e {target}.conn-bak ] && "
            f"cp -p -- {target} {target}.conn-bak; ")
        # Written beside it and moved over, so a dropped connection never
        # leaves the server with half a file; the mode is kept.
        _run(self.host, backup +
             f"t={target}.conn-part; cat > \"$t\" && "
             f"{{ chmod --reference={target} \"$t\" 2>/dev/null || "
             f"chmod $(stat -f %Lp {target} 2>/dev/null || echo 644) \"$t\"; }}; "
             f"mv -f \"$t\" {target}", timeout=120, data=data)
        self.backed_up = True
        self.pushed_mtime = self.local.stat().st_mtime
