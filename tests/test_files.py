"""files.py: listing, copying, changing and editing files on any machine.

A "far" host is faked the way the other tests do it -- its commands run
through a local sh with HOME pointed at a temp folder -- so every script
here is the real one, run for real, and nothing leaves this machine.

    python3 tests/test_files.py
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import files as F  # noqa: E402

FAILS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILS
    FAILS += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f"   {detail}" if detail and not ok else ""))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        far_home = tmp / "far"
        far_home.mkdir()
        mine = tmp / "mine"
        mine.mkdir()
        real_argv = F._argv
        F._argv = lambda host, cmd: (["env", f"HOME={far_home}", "sh", "-c", cmd]
                                     if host == "far" else real_argv(host, cmd))
        try:
            run(tmp, far_home, mine)
        finally:
            F._argv = real_argv
    print("\nall good" if not FAILS else f"\n{FAILS} failed")
    return 1 if FAILS else 0


def run(tmp: Path, far_home: Path, mine: Path) -> None:
    site = far_home / "site"
    (site / "public").mkdir(parents=True)
    (site / ".env").write_text("A=1\n")
    (site / "read me.txt").write_text("hello\n")
    (site / "public" / "index.php").write_text("<?php echo 1;\n")
    os.symlink(site / "public", site / "web")
    os.chmod(site / "read me.txt", 0o640)

    cwd, entries, more = F.listdir("far", "~/site")
    names = [e.name for e in entries]
    check("a far folder is listed, folders first, dotfiles included",
          names == ["public", "web", ".env", "read me.txt"] and not more
          and cwd == str(site.resolve()), f"names={names} cwd={cwd}")
    by = {e.name: e for e in entries}
    check("with kinds, sizes, times and permissions",
          by["public"].kind == "dir" and by["web"].kind == "link"
          and by["web"].is_dir and by["read me.txt"].size == 6
          and by["read me.txt"].mode == 0o640 and by[".env"].mtime > 0,
          str(by["read me.txt"]))
    try:
        F.listdir("far", "~/nope")
        check("a missing folder says so", False)
    except F.FilesError as exc:
        check("a missing folder says so", "no such folder" in str(exc), str(exc))
    lcwd, lentries, _ = F.listdir("local", str(site))
    check("this laptop lists the same folder the same way",
          [e.name for e in lentries] == names and lcwd == str(site.resolve()),
          str([e.name for e in lentries]))
    check("home is the far HOME", F.home("far") == str(far_home))
    check("parent and join", F.parent("/a/b") == "/a" and F.parent("/a") == "/"
          and F.parent("/") == "/" and F.join("/", "x") == "/x"
          and F.join("/a/", "x") == "/a/x")

    # -- copying ---------------------------------------------------------
    seen = []
    moved = F.copy("far", str(site), ["read me.txt", "public"], "local",
                   str(mine / "down"), progress=seen.append)
    check("a file and a folder come down, made where they go",
          (mine / "down" / "read me.txt").read_text() == "hello\n"
          and (mine / "down" / "public" / "index.php").exists()
          and moved > 0 and seen and seen[-1] == moved, f"moved={moved}")
    check("permissions come with them",
          stat.S_IMODE((mine / "down" / "read me.txt").stat().st_mode) == 0o640)
    (mine / "up").mkdir()
    (mine / "up" / "new.txt").write_text("up\n")
    F.copy("local", str(mine / "up"), ["new.txt"], "far", "~/site/uploads")
    check("and go up into a far folder, made if missing",
          (site / "uploads" / "new.txt").read_text() == "up\n")
    F.copy("far", "~/site", ["public"], "far", "~/site-copy")
    check("far to far works too",
          (far_home / "site-copy" / "public" / "index.php").exists())
    cancel = threading.Event()
    cancel.set()
    try:
        F.copy("far", str(site), ["public"], "local", str(mine / "x"),
               cancel=cancel)
        check("a cancelled copy stops", False)
    except F.Cancelled:
        check("a cancelled copy stops", True)
    for bad in (["../etc"], ["a/b"], [".."]):
        try:
            F.copy("far", str(site), bad, "local", str(mine))
            check(f"won't copy {bad}", False)
        except F.FilesError:
            check(f"won't copy {bad}", True)

    # -- the overwrite ask's question, and sizes ----------------------------
    check("which names are already there",
          F.exists("far", "~/site", ["read me.txt", "nope", ".env"])
          == ["read me.txt", ".env"]
          and F.exists("local", str(site), ["web", "x"]) == ["web"])
    check("a folder's size is summed",
          F.size_of("local", [str(site / "public")]) == len("<?php echo 1;\n")
          and F.size_of("far", ["~/site"]) > 0)

    # -- changing --------------------------------------------------------------
    F.mkdir("far", "~/site", "logs")
    F.rename("far", "~/site", "logs", "old logs")
    check("make a folder and rename it", (site / "old logs").is_dir()
          and not (site / "logs").exists())
    try:
        F.rename("far", "~/site", "old logs", ".env")
        check("renaming over something that is there is refused", False)
    except F.FilesError as exc:
        check("renaming over something that is there is refused",
              "already there" in str(exc), str(exc))
    F.chmod("far", "~/site", ["read me.txt"], 0o600)
    check("permissions change", stat.S_IMODE((site / "read me.txt").stat().st_mode)
          == 0o600)
    F.delete("far", "~/site", ["old logs", "uploads"])
    check("delete takes what was named and nothing else",
          not (site / "old logs").exists() and not (site / "uploads").exists()
          and (site / ".env").exists())
    for bad in ([".."], ["."], ["x/.."], [""]):
        try:
            F.delete("far", "~/site", bad)
            check(f"delete refuses {bad}", False)
        except F.FilesError:
            check(f"delete refuses {bad}", True)
    check("and refusing touched nothing", (site / "public").is_dir())

    # -- editing ---------------------------------------------------------------
    F.EDIT_ROOT = tmp / "edit"
    ed = F.Editor("far", str(site), "read me.txt")
    local = ed.fetch()
    check("a far file comes down to edit",
          local.read_text() == "hello\n" and not ed.changed())
    local.write_text("hello again\n")
    os.utime(local, (1, 1))
    check("a save is noticed", ed.changed())
    ed.push()
    check("and goes back, the original kept beside it, the mode kept",
          (site / "read me.txt").read_text() == "hello again\n"
          and (site / "read me.txt.conn-bak").read_text() == "hello\n"
          and stat.S_IMODE((site / "read me.txt").stat().st_mode) == 0o600
          and not ed.changed())
    local.write_text("third\n")
    ed.push()
    check("a second save keeps the first backup",
          (site / "read me.txt.conn-bak").read_text() == "hello\n"
          and (site / "read me.txt").read_text() == "third\n")
    check("no half-written file is left behind",
          not list(site.glob("*.conn-part")))
    check("Sublime when it is here", F.editor_argv("/x")[-1] == "/x")


if __name__ == "__main__":
    sys.exit(main())
