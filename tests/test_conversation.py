"""The Conversation view's Markdown: Claude's replies drawn as they read.

    python3 tests/test_conversation.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Pango  # noqa: E402

import conversation as C  # noqa: E402

FAILS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILS
    FAILS += not ok
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f"   {detail}" if detail and not ok else ""))


def parses(markup: str) -> bool:
    try:
        # Pango has no <a>; GTK labels do. Checked without them.
        return Pango.parse_markup(re.sub(r"</?a[^>]*>", "", markup), -1, "\0")[0]
    except Exception:
        return False


def main() -> int:
    md = ("## Result\nFixed **two** things in `gui.py`, see "
          "[the PR](https://github.com/x/y/pull/1).\n\n- a *thing* with a_b_c "
          "and 2*3*4\n- [x] done\n  - nested <tag> & stuff\n1. one\n> quoted\n\n"
          "| Key | Value |\n|---|---|\n| a | 1 |\n\n```py\nif a < b:\n"
          "    print(\"**not bold**\")\n```\n---\ndone ~~old~~")
    blocks = C.markdown_blocks(md)
    kinds = [k for k, _ in blocks]
    check("prose, a table, code and prose again, in order",
          kinds == ["prose", "table", "code", "prose"], str(kinds))
    check("every block is valid markup",
          all(parses(m) for k, m in blocks if k != "table")
          and all(parses(c) for k, m in blocks if k == "table"
                  for row in m for c in row),
          str([m for _, m in blocks if isinstance(m, str) and not parses(m)]))
    prose = blocks[0][1]
    check("headings, bold, italics and code spans are formatting, not marks",
          '<span size="large" weight="bold">Result</span>' in prose
          and "<b>two</b>" in prose and "<i>thing</i>" in prose
          and 'font_family="monospace"' in prose and "**" not in prose
          and "`" not in prose, prose)
    check("a link is a link", '<a href="https://github.com/x/y/pull/1">the PR</a>'
          in prose, prose)
    check("snake_case and arithmetic are left alone",
          "a_b_c" in prose and "2*3*4" in prose, prose)
    check("lists get bullets and ticks, nesting kept, < and & escaped",
          "\u2022 a" in prose and "\u2611 done" in prose
          and "   \u2022 nested &lt;tag&gt; &amp; stuff" in prose, prose)
    check("a quote is set off", "\u2502 quoted" in prose, prose)
    table = blocks[1][1]
    check("a table is rows of cells, the header bold, its rule gone",
          table == [["<b>Key</b>", "<b>Value</b>"], ["a", "1"]], str(table))
    cells = C.markdown_blocks("| **Acme** adds | `x` |\n|---|---|\n| a | b |")[0][1]
    check("and **bold** or `code` in a cell is formatting, not marks",
          "<b>Acme</b>" in cells[0][0] and "**" not in cells[0][0]
          and "monospace" in cells[0][1], str(cells))
    code = blocks[2][1]
    check("code is shown exactly as written, never formatted",
          code == 'if a &lt; b:\n    print("**not bold**")', code)
    check("rules and strikethrough", "\u2500" in blocks[3][1]
          and "<s>old</s>" in blocks[3][1], blocks[3][1])
    check("plain text stays plain",
          C.markdown_blocks("just words") == [("prose", "just words")])
    check("markup in Claude's words cannot inject tags",
          parses(C.markdown_blocks('<span foreground="red">x</span> & **y**')[0][1])
          and "&lt;span" in C.markdown_blocks("<span>x</span>")[0][1])
    check("an unclosed fence keeps the rest as code",
          C.markdown_blocks("a\n```\nb\nc")[1] == ("code", "b\nc"))
    scroll_check()
    print("\nall good" if not FAILS else f"\n{FAILS} failed")
    return 1 if FAILS else 0


def scroll_check() -> None:
    """A long chat in a real window: the newest message must be what is
    drawn, not only where the scroll value says. (Scrolling from inside
    notify::upper stored the value and never moved the content.)"""
    import os
    import time
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
            or os.environ.get("BROADWAY_DISPLAY")):
        print("skipped: the scroll check needs a display")
        return
    from gi.repository import GLib, Gtk
    import transcript

    class FakeWin:
        chat_index: dict = {}
        open: dict = {}

        def screen_of(self, *_a):
            return ""

        def prompt_of(self, *_a):
            return None

    history = []
    for i in range(30):
        history.append({"role": "you", "text": f"question {i}", "at": 0})
        history.append({"role": "claude", "text": (f"answer {i}\n\n"
                        "| a | b |\n|---|---|\n| one two three four five six "
                        "seven | eight nine ten eleven twelve |\n\n")
                        + "words " * 80, "at": 0})
    history.append({"role": "claude", "text": "THE NEWEST", "at": 0})
    real_fetch = transcript.fetch
    transcript.fetch = lambda host, session, timeout=0: transcript.Reply(
        text="x", history=list(history))
    try:
        view = C.ConversationView(FakeWin(), "h", "s")
        window = Gtk.Window()
        window.set_default_size(700, 500)
        window.set_child(view)
        window.present()
        view.history = list(history)
        view.draw()
        ctx = GLib.MainContext.default()
        adj = view.scroller.get_vadjustment()
        end = time.monotonic() + 4
        while time.monotonic() < end:
            ctx.iteration(False)
            time.sleep(0.01)
        offset = view._drawn_offset()
        at_bottom = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 2
        check("a long chat opens on its newest message, drawn there",
              adj.get_upper() > adj.get_page_size() * 3 and at_bottom
              and offset is not None and abs(offset + adj.get_value()) <= 2,
              f"value={adj.get_value()} page={adj.get_page_size()} "
              f"upper={adj.get_upper()} offset={offset}")
        window.destroy()
    finally:
        transcript.fetch = real_fetch


if __name__ == "__main__":
    sys.exit(main())
