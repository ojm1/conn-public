"""An open chat read as a conversation, beside its terminal.

  ConversationView    the chat as messages: yours and Claude's, from its
                      transcript (transcript.fetch, the same read the phone
                      app uses), and the prompt it is stopped on with its
                      buttons. The header over it and the reply box under
                      it are sessionview.ChatChrome's, shared with the
                      terminal, which is one key away (ctrl-`) and is still
                      the real thing.
  git_context         the branch and uncommitted lines for the header.

It only reads: every action goes back to the window (answer_prompt), which
already knows how to do it.
"""

from __future__ import annotations

import html
import re
import shlex
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import agent_state  # noqa: E402
import chats  # noqa: E402
import hosts  # noqa: E402
import transcript  # noqa: E402

PILLS = {
    agent_state.NEEDS_YOU: ("Needs you", "amber"),
    agent_state.DRAFT: ("Draft", "amber"),
    agent_state.WORKING: ("Working", "blue"),
    agent_state.READY: ("Idle", "muted"),
    agent_state.UNKNOWN: ("Unknown", "muted"),
}

# Branch and uncommitted lines in a folder: one ssh, read-only. Prints
# "branch=<name>" and git's --shortstat line, or nothing outside a repo.
GIT_SCRIPT = r"""
cd %(path)s 2>/dev/null || exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0
printf 'branch=%%s\n' "$(git rev-parse --abbrev-ref HEAD 2>/dev/null)"
printf 'stat=%%s\n' "$(git diff --shortstat HEAD 2>/dev/null)"
"""


def git_context(host: str, path: str, timeout: float = 15) -> dict:
    """{"branch": str, "added": int, "removed": int} for the folder, or {}.
    Blocking -- never on the main loop. Never raises."""
    if not path:
        return {}
    quoted = shlex.quote(path) if not path.startswith("~") \
        else '"$HOME"' + shlex.quote(path[1:])
    try:
        done = subprocess.run(hosts.run_argv(host),
                              input=(GIT_SCRIPT % {"path": quoted}).encode(),
                              capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    out: dict = {}
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        key, _, value = line.partition("=")
        if key == "branch" and value and value != "HEAD":
            out["branch"] = value
        elif key == "stat":
            added = removed = 0
            for part in value.split(","):
                part = part.strip()
                if "insertion" in part:
                    added = int(part.split()[0])
                elif "deletion" in part:
                    removed = int(part.split()[0])
            out["added"], out["removed"] = added, removed
    return out


def short_path(path: str, home: str) -> str:
    home = (home or "").rstrip("/")
    if home and path == home:
        return "~"
    if home and path.startswith(home + "/"):
        return "~" + path[len(home):]
    return path


class ConversationView(Gtk.Box):
    """The chat as messages, with the prompt and a reply box under them."""

    REFRESH_WORKING = 2.0     # seconds between reads while Claude works
    REFRESH_IDLE = 10.0
    TICK_MS = 1000            # the working line and the reads, while shown

    def __init__(self, win, host: str, session: str):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.host = host
        self.session = session
        self.add_css_class("conversation")
        self.history: list[dict] = []
        self.fetched = 0.0
        self.fetching = False
        self.failed = False
        self.seen_event = None
        # What you sent that the transcript does not show yet -- sent while
        # Claude was mid-turn, Claude Code holds it in its queue and writes
        # it only when it takes it in. {"text", "at", "state"}: sending,
        # queued, sent, failed.
        self.pending: list[dict] = []
        # Follow the bottom, as a chat does, unless you have scrolled up.
        self.stick = True
        self.timer = 0
        # What is drawn, so a reread adds only what is new instead of
        # rebuilding every message (which jumped the view about).
        self.drawn: list[tuple] = []
        self.drawn_widgets: list[Gtk.Widget] = []
        self.tail_widgets: list[Gtk.Widget] = []
        self.user_scrolled = 0.0

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER,
                                 Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_vexpand(True)
        self.column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                              spacing=12, margin_top=18, margin_bottom=18,
                              margin_start=24, margin_end=24)
        self.scroller.set_child(self.column)
        self.append(self.scroller)
        adj = self.scroller.get_vadjustment()
        # Never scroll *inside* notify::upper: it fires in the middle of the
        # viewport's layout, where a new value is stored but never applied
        # -- the view then claimed to be at the bottom while showing the top.
        # It only schedules the scroll, for just after layout.
        adj.connect("notify::upper", lambda _a, _p: self._follow_soon())
        adj.connect("value-changed", lambda a: self._moved(a))
        # Only your own scrolling takes the view off the bottom: the
        # adjustment also moves when messages are added or wrapped, and
        # reading that as "scrolled up" is what left you scrolling down.
        wheel = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.connect("scroll", self._wheel)
        self.scroller.add_controller(wheel)
        # And kept there frame by frame: a long reply's wrapped lines are
        # measured over several frames after it is added, so one scroll at
        # the moment it lands stops short of the end.
        self.scroller.add_tick_callback(self._tick_follow)
        # The working line: what Claude is doing right now, under the last
        # message, read off its screen like the list's preview.
        self.working = Gtk.Box(spacing=8)
        self.working.add_css_class("working-line")
        self.spinner = Gtk.Spinner()
        self.working.append(self.spinner)
        self.working_text = Gtk.Label(xalign=0, hexpand=True)
        self.working_text.set_ellipsize(Pango.EllipsizeMode.END)
        self.working.append(self.working_text)
        self.working.set_visible(False)
        self.connect("map", lambda _w: self._start())
        self.connect("unmap", lambda _w: self._stop())

        self.bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                              spacing=6, margin_start=16, margin_end=16,
                              margin_bottom=12, margin_top=6)
        self.prompt_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.bottom.append(self.prompt_slot)
        self.append(self.bottom)
        self.empty = Gtk.Label(label="Reading the conversation…")
        self.empty.add_css_class("conv-empty")
        self.column.append(self.empty)
        self.prompt_sig = None

    # -- following -----------------------------------------------------------

    def _follow_soon(self) -> None:
        if self.stick and not getattr(self, "follow_queued", False):
            self.follow_queued = True

            def go():
                self.follow_queued = False
                self._to_bottom()
                return False
            GLib.idle_add(go, priority=GLib.PRIORITY_DEFAULT_IDLE)

    def _tick_follow(self, _widget, _clock) -> bool:
        if self.stick:
            adj = self.scroller.get_vadjustment()
            bottom = adj.get_upper() - adj.get_page_size()
            if adj.get_value() < bottom - 1:
                adj.set_value(bottom)
            elif self._drawn_offset() is not None and \
                    abs(self._drawn_offset() + adj.get_value()) > 2:
                # The value is right but the content was never moved to it:
                # have the viewport lay itself out again.
                self.scroller.get_child().queue_allocate()
        return GLib.SOURCE_CONTINUE

    def _drawn_offset(self):
        """Where the content actually sits in the viewport (0 at the top,
        -N scrolled down N), or None if it can't be told."""
        viewport = self.scroller.get_child()
        if viewport is None:
            return None
        try:
            got = self.column.translate_coordinates(viewport, 0, 0)
        except TypeError:
            return None
        if not got:
            return None
        if len(got) == 3:
            return got[2] - self.column.get_margin_top() if got[0] else None
        return got[1] - self.column.get_margin_top()

    def _wheel(self, _ctl, _dx, dy) -> bool:
        self.user_scrolled = time.monotonic()
        if dy < 0:
            self.stick = False
        return False

    def _moved(self, adj) -> None:
        at_bottom = adj.get_value() + adj.get_page_size() \
            >= adj.get_upper() - 48
        if at_bottom:
            self.stick = True
        elif time.monotonic() - self.user_scrolled < 0.6:
            self.stick = False

    def to_bottom_soon(self) -> None:
        """Land on the last message once the new ones have their height:
        wrapped labels are measured over the next few frames."""
        if not self.stick:
            return
        for delay in (0, 40, 120, 300, 700):
            GLib.timeout_add(delay, self._to_bottom)

    def _start(self) -> None:
        """Shown again (back from another chat): on the latest message,
        whatever the view was left at, and read again at once."""
        if not self.timer:
            self.timer = GLib.timeout_add(self.TICK_MS, self._tick)
        self.stick = True
        self.to_bottom_soon()
        self.refresh(force=True)

    def _stop(self) -> None:
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def _tick(self) -> bool:
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def paint_working(self, chat) -> None:
        busy = chat is not None and not chat.offline \
            and chat.state == agent_state.WORKING
        if busy:
            # What the screen says it is on now (the spinner's words, the
            # tool running), not the chat's title.
            doing = chat.preview or chats.doing(chat) or "Working"
            took = int(time.time() - chat.last_event) if chat.last_event else 0
            when = (f"{took // 60}m {took % 60:02d}s" if took >= 60
                    else f"{took}s") if took > 0 else ""
            text = f"\u2733 {doing}" + (f"  \u00b7  {when}" if when else "")
            if self.working_text.get_text() != text:
                self.working_text.set_text(text)
            self.spinner.start()
        else:
            self.spinner.stop()
        if self.working.get_visible() != busy:
            self.working.set_visible(busy)

    # -- what you sent ---------------------------------------------------------

    def add_pending(self, text: str) -> dict:
        # Whether Claude was mid-turn is judged as you press send: that is
        # when it decides whether your message waits in its queue.
        chat = self.win.chat_index.get(chats.chat_id(self.host, self.session))
        item = {"text": text, "at": time.time(), "state": "sending",
                "busy": chat is not None
                and chat.state == agent_state.WORKING}
        self.pending.append(item)
        self.stick = True
        self.draw()
        return item

    def pending_sent(self, item: dict, error: str = "") -> None:
        chat = self.win.chat_index.get(chats.chat_id(self.host, self.session))
        if error:
            item["state"] = "failed"
        else:
            busy = item.get("busy") or (chat is not None
                                        and chat.state == agent_state.WORKING)
            item["state"] = "queued" if busy else "sent"
        self.draw()
        self.refresh(force=True)

    def _settle_pending(self) -> bool:
        """Drop what the transcript now shows. True if anything went."""
        said = [(h.get("text", "").strip(), h.get("at") or 0)
                for h in self.history if h.get("role") == "you"]
        before = len(self.pending)
        keep = []
        for item in self.pending:
            text = item["text"].strip()
            landed = any(t == text or (text and text in t)
                         for t, at in said if not at or at >= item["at"] - 120)
            if not landed or item["state"] == "failed":
                keep.append(item)
        self.pending = keep
        return len(keep) != before

    # -- reading -----------------------------------------------------------

    def refresh(self, force: bool = False) -> None:
        """Read the transcript again if it is due: often while Claude works,
        now and then otherwise, at once when the chat has moved on."""
        chat = self.win.chat_index.get(chats.chat_id(self.host, self.session))
        self.paint_working(chat)
        if chat is None or chat.offline or self.fetching:
            self.paint_prompt(chat)
            return
        moved = chat.last_event != self.seen_event
        wait = (self.REFRESH_WORKING if chat.state == agent_state.WORKING
                or self.pending else self.REFRESH_IDLE)
        if not force and not moved and time.monotonic() - self.fetched < wait:
            self.paint_prompt(chat)
            return
        self.seen_event = chat.last_event
        self.fetching = True
        host, session = self.host, self.session

        def work():
            got = transcript.fetch(host, session)

            def done():
                self.fetching = False
                self.fetched = time.monotonic()
                if got is not None and (got.timeline or got.history):
                    self.failed = False
                    fresh = list(got.timeline or got.history)
                    changed = fresh != self.history
                    self.history = fresh
                    if self._settle_pending() or changed:
                        self.draw()
                elif not self.history:
                    self.failed = True
                    self.draw()
                self.paint_prompt(self.win.chat_index.get(
                    chats.chat_id(host, session)))
                return False
            GLib.idle_add(done)
        threading.Thread(target=work, name="conversation",
                         daemon=True).start()

    def draw(self) -> None:
        if self.history:
            self._draw_messages()
            return
        self.drawn, self.drawn_widgets = [], []
        child = self.column.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.column.remove(child)
            child = after
        self.tail_widgets = []
        if not self.history and self.pending:
            self._draw_tail(time.time())
            return
        if not self.history:
            screen = self.win.screen_of(self.host, self.session)
            text = transcript.latest_reply(screen) if screen else ""
            label = Gtk.Label(
                label=("No transcript to read here -- this is the last reply "
                       "on screen. The terminal has everything."
                       if text else
                       "Nothing to show as a conversation. The terminal "
                       "(ctrl-`) has everything."), xalign=0, wrap=True)
            label.add_css_class("conv-empty")
            self.column.append(label)
            if text:
                self.column.append(self._claude(text, 0))
            return
        self._draw_tail(time.time())

    def _draw_messages(self) -> None:
        """Keep what is already drawn and still the same; add the rest."""
        now = time.time()
        want = [(h.get("role"), h.get("text", ""), h.get("at", 0),
                 tuple(h.get("tools", ())) if h.get("step") else None)
                for h in self.history]
        # The transcript is read from its end, so as the chat grows the
        # oldest messages slide out of the window read. Whatever of what is
        # drawn still lines up with the start of what came back stays put;
        # only what slid out goes from the top and only what is new is
        # added -- a rebuild jumped the view and lost your place.
        drop = next((o for o in range(len(self.drawn) + 1)
                     if self.drawn[o:o + len(want)] == want[:len(self.drawn) - o]
                     and len(self.drawn) - o > 0), None)
        if drop is not None and drop:
            for widget in self.drawn_widgets[:drop]:
                if widget.get_parent() is self.column:
                    self.column.remove(widget)
            self.drawn = self.drawn[drop:]
            self.drawn_widgets = self.drawn_widgets[drop:]
        keep = 0
        while keep < min(len(want), len(self.drawn)) \
                and want[keep] == self.drawn[keep]:
            keep += 1
        if not self.drawn_widgets:
            child = self.column.get_first_child()
            while child is not None:
                after = child.get_next_sibling()
                self.column.remove(child)
                child = after
        for widget in self.drawn_widgets[keep:] + self.tail_widgets:
            if widget.get_parent() is self.column:
                self.column.remove(widget)
        self.drawn = self.drawn[:keep]
        self.drawn_widgets = self.drawn_widgets[:keep]
        self.tail_widgets = []
        for role, text, at, tools in want[keep:]:
            widget = (self._you(text, at, now) if role == "you"
                      else self._step(text, tools) if tools is not None
                      else self._claude(text, at, now))
            self.column.append(widget)
            self.drawn.append((role, text, at, tools))
            self.drawn_widgets.append(widget)
        # A message of yours or Claude's that has just landed is worth
        # seeing: back to the bottom even if you had scrolled up.
        if len(want) > keep and want[-1:] and want[-1][1]:
            self.stick = True
        self._draw_tail(now)

    def _draw_tail(self, now: float) -> None:
        """Your messages not in the transcript yet, then the working line."""
        for widget in self.tail_widgets:
            if widget.get_parent() is self.column:
                self.column.remove(widget)
        self.tail_widgets = []
        for item in self.pending:
            note = {"sending": "sending\u2026",
                    "queued": "queued \u2014 Claude reads it when it finishes "
                              "this step",
                    "sent": "sent",
                    "failed": "not sent"}.get(item["state"], "")
            bubble = self._you(item["text"], item["at"], now, note=note)
            bubble.add_css_class("pending")
            if item["state"] == "failed":
                bubble.add_css_class("failed")
            self.column.append(bubble)
            self.tail_widgets.append(bubble)
        if self.working.get_parent() is not None:
            self.working.get_parent().remove(self.working)
        self.column.append(self.working)
        self.tail_widgets.append(self.working)
        self.paint_working(self.win.chat_index.get(
            chats.chat_id(self.host, self.session)))
        self.to_bottom_soon()

    def _to_bottom(self) -> bool:
        # From a timeout, never from inside layout; the tick does the rest.
        if self.stick:
            adj = self.scroller.get_vadjustment()
            adj.set_value(adj.get_upper() - adj.get_page_size())
            child = self.scroller.get_child()
            if child is not None:
                child.queue_allocate()
        return False

    @staticmethod
    def _when(at: float, now: float) -> str:
        return chats.relative_time(at, now) if at else ""

    def _you(self, text: str, at: float, now: float = 0,
             note: str = "") -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_halign(Gtk.Align.END)
        box.add_css_class("bubble-you")
        who = Gtk.Label(label="You" + (f" · {note}" if note else
                                       f" · {self._when(at, now)}"
                                       if at else ""), xalign=1)
        who.add_css_class("who")
        box.append(who)
        body = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True)
        body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        body.set_max_width_chars(80)
        box.append(body)
        return box

    def _step(self, text: str, tools) -> Gtk.Widget:
        """A step on the way: what Claude said before a tool call, quieter
        than an answer, and the tools it ran, one short line each."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_halign(Gtk.Align.START)
        box.add_css_class("step")
        if text.strip():
            for kind, markup in markdown_blocks(text):
                if kind != "prose":
                    continue
                said = Gtk.Label(xalign=0, wrap=True, selectable=True)
                said.set_markup(markup)
                said.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                said.set_max_width_chars(100)
                said.add_css_class("step-text")
                box.append(said)
        shown = list(tools or ())[:12]
        for line in shown:
            tool = Gtk.Label(label=f"\u23bf {line}", xalign=0)
            tool.set_ellipsize(Pango.EllipsizeMode.END)
            tool.set_max_width_chars(110)
            tool.add_css_class("step-tool")
            box.append(tool)
        more = len(tools or ()) - len(shown)
        if more > 0:
            tail = Gtk.Label(label=f"\u23bf \u2026and {more} more", xalign=0)
            tail.add_css_class("step-tool")
            box.append(tail)
        return box

    def _claude(self, text: str, at: float, now: float = 0) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_halign(Gtk.Align.START)
        box.add_css_class("bubble-claude")
        who = Gtk.Label(label="✳ Claude" + (f" · {self._when(at, now)}"
                                                 if at else ""), xalign=0)
        who.add_css_class("who")
        box.append(who)
        # Claude writes Markdown: drawn as it reads, not as typed.
        for kind, markup in markdown_blocks(text):
            if kind == "table":
                box.append(self._table(markup))
                continue
            body = Gtk.Label(xalign=0, wrap=kind == "prose", selectable=True)
            body.set_markup(markup)
            body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            body.set_max_width_chars(100)
            if kind == "code":
                body.add_css_class("code")
                body.set_wrap(False)
                holder = Gtk.ScrolledWindow()
                holder.set_policy(Gtk.PolicyType.AUTOMATIC,
                                  Gtk.PolicyType.NEVER)
                holder.set_propagate_natural_height(True)
                holder.set_propagate_natural_width(True)
                holder.set_max_content_width(900)
                holder.set_child(body)
                box.append(holder)
            else:
                box.append(body)
        return box

    @staticmethod
    def _table(rows: list[list[str]]) -> Gtk.Widget:
        """A Markdown table as rows of equal-width columns, each cell
        wrapping on its own. Boxes, not a Gtk.Grid: a Grid of wrapping
        labels reports less height than it draws, and the overflow spilled
        over the messages under it -- the newest reply ended up buried."""
        table = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        table.add_css_class("md-table")
        width = max((len(r) for r in rows), default=0)
        for y, row in enumerate(rows):
            line = Gtk.Box(spacing=14, homogeneous=True)
            if y == 0:
                line.add_css_class("md-head")
            for x in range(width):
                cell = Gtk.Label(xalign=0, wrap=True, selectable=True)
                cell.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                cell.set_markup(row[x] if x < len(row) else "")
                cell.set_valign(Gtk.Align.START)
                cell.set_hexpand(True)
                # Wrapping labels ask for no width of their own, so the
                # columns share whatever the bubble has.
                cell.set_width_chars(1)
                cell.set_max_width_chars(1)
                line.append(cell)
            table.append(line)
        return table

    # -- the prompt it is stopped on ---------------------------------------

    def paint_prompt(self, chat) -> None:
        ask = self.win.prompt_of(chat) if chat is not None else None
        sig = None if ask is None else (ask.get("kind"), ask.get("command"),
                                        tuple(o["key"] for o in
                                              ask.get("options", [])))
        if sig == self.prompt_sig:
            return
        self.prompt_sig = sig
        child = self.prompt_slot.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.prompt_slot.remove(child)
            child = after
        if ask is None:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("ask")
        head = Gtk.Label(label=("Wants to run" if ask.get("kind") ==
                                "permission" else "Asks you"), xalign=0)
        head.add_css_class("ask-head")
        box.append(head)
        what = Gtk.Label(label=ask.get("command") or ask.get("question", ""),
                         xalign=0, wrap=True, selectable=True)
        what.add_css_class("ask-what")
        box.append(what)
        row = Gtk.Box(spacing=6)
        options = ask.get("options", [])
        for index, option in enumerate(options):
            word = (self.win.option_word(index, len(options), option["label"])
                    if ask.get("kind") == "permission" else option["label"])
            button = Gtk.Button(label=f"{word}")
            button.add_css_class("ask-btn")
            if index == 0:
                button.add_css_class("ask-yes")
            button.set_tooltip_text(f"{option['key']}. {option['label']}")
            button.connect("clicked", lambda _b, k=option["key"], w=word:
                           self.win.answer_prompt(chat, k, w))
            row.append(button)
        box.append(row)
        self.prompt_slot.append(box)

    def focus(self) -> None:
        """The reply box is the chrome's, under both views."""
        chrome = getattr(self.win.open.get((self.host, self.session)),
                         "chrome", None)
        if chrome is not None:
            chrome.reply_view.grab_focus()


# -- Markdown -------------------------------------------------------------

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BARE_URL = re.compile(r"(?<![\"'=>])(https?://[^\s<]+[^\s<.,;:!?)\]'\"])")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])"
                     r"|(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")


def inline_markup(text: str) -> str:
    """One line of Markdown as Pango markup: `code`, **bold**, *italic*,
    ~~struck~~ and links. Escaped first, so nothing Claude writes can
    become markup by accident; code spans are set aside so nothing inside
    them is read as formatting."""
    stash: list[str] = []

    def keep(markup: str) -> str:
        stash.append(markup)
        return f"\x00{len(stash) - 1}\x00"

    text = _INLINE_CODE.sub(lambda m: keep(
        f'<span font_family="monospace" background="#8888882a">'
        f'{html.escape(m.group(1), quote=False)}</span>'), text)
    text = _LINK.sub(lambda m: keep(
        f'<a href="{html.escape(m.group(2))}">'
        f'{html.escape(m.group(1), quote=False)}</a>'), text)
    text = _BARE_URL.sub(lambda m: keep(
        f'<a href="{html.escape(m.group(1))}">'
        f'{html.escape(m.group(1), quote=False)}</a>'), text)
    text = html.escape(text, quote=False)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = _ITALIC.sub(lambda m: f"<i>{m.group(1) or m.group(2)}</i>", text)
    text = _STRIKE.sub(lambda m: f"<s>{m.group(1)}</s>", text)
    return re.sub("\x00(\\d+)\x00", lambda m: stash[int(m.group(1))], text)


def _table(lines: list[str]) -> list[list[str]]:
    """A Markdown table's rows, each cell as Pango markup (so **bold** and
    `code` in a cell are formatting too); the header first, bold."""
    rows = []
    for line in lines:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue        # the |---|---| under the header
        rows.append(cells)
    out = []
    for n, row in enumerate(rows):
        marked = [inline_markup(c) for c in row]
        out.append([f"<b>{m}</b>" if n == 0 and m else m for m in marked])
    return out


def markdown_blocks(text: str) -> list[tuple[str, str]]:
    """Markdown as [(kind, pango markup)]: "prose" (headings, lists, quotes,
    rules, paragraphs), "code" (a fenced block, as written) and "table"."""
    blocks: list[tuple[str, str]] = []
    prose: list[str] = []

    def flush():
        while prose and not prose[-1].strip():
            prose.pop()
        while prose and not prose[0].strip():
            prose.pop(0)
        if prose:
            blocks.append(("prose", "\n".join(prose)))
        prose.clear()

    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1      # the closing fence
            blocks.append(("code", html.escape("\n".join(code).rstrip("\n"),
                                               quote=False)))
            continue
        if stripped.startswith("|") and stripped.count("|") >= 2:
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i])
                i += 1
            blocks.append(("table", _table(rows)))
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            size = {1: "x-large", 2: "large"}.get(len(heading.group(1)),
                                                 "medium")
            prose.append(f'<span size="{size}" weight="bold">'
                         f"{inline_markup(heading.group(2))}</span>")
        elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            prose.append("\u2500" * 24)
        elif re.match(r"^\s*[-*+]\s+", line):
            depth = (len(line) - len(line.lstrip())) // 2
            body = re.sub(r"^\s*[-*+]\s+", "", line)
            box = re.match(r"\[( |x|X)\]\s+", body)
            mark = "\u2022"
            if box:
                mark = "\u2611" if box.group(1).lower() == "x" else "\u2610"
                body = body[box.end():]
            prose.append("   " * depth + f"{mark} {inline_markup(body)}")
        elif re.match(r"^\s*\d+[.)]\s+", line):
            depth = (len(line) - len(line.lstrip())) // 2
            num = re.match(r"^\s*(\d+[.)])\s+", line)
            prose.append("   " * depth + f"{num.group(1)} "
                         f"{inline_markup(line[num.end():])}")
        elif stripped.startswith(">"):
            prose.append(f'<span alpha="70%">\u2502 '
                         f"{inline_markup(stripped.lstrip('>').strip())}</span>")
        else:
            prose.append(inline_markup(line))
        i += 1
    flush()
    return [(k, m) for k, m in blocks if (m if k == "table" else m.strip())]


def _split_fences(text: str) -> list[tuple[str, bool]]:
    """Text cut at ``` fences: [(part, is_code)]."""
    out: list[tuple[str, bool]] = []
    code = False
    buf: list[str] = []
    for line in text.splitlines():
        if line.strip().startswith("```"):
            out.append(("\n".join(buf), code))
            buf, code = [], not code
            continue
        buf.append(line)
    out.append(("\n".join(buf), code))
    return out
