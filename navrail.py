"""The navigation column at the far left of the window.

Conn's list column shows chats (or notes, or servers) and the terminal fills
the rest. This column sits before both and says *what* the list is showing:

  Inbox / Starred / Notes / Keys / Servers   the views
  Gateway                                    the Mac mini every server is
                                             reached through, on its own
  Machines                                   this laptop, then each server
                                             with its chats nested under it
  Projects                                   each project, as a filter

Everything here drives machinery that already exists -- the filters
(chats.Filters), the sidebar mode, open_session() -- rather than keeping a
second idea of what is selected. The column only reads the window's state
and paints it; what is highlighted is worked out from the filters, so the
two can never disagree.

Painting is cheap and frequent (every render): the rows are rebuilt only when
their shape changes (a chat appears, a server goes dark, a count moves);
otherwise nothing is touched, so a hover or a click is never pulled out from
under the pointer.
"""

from __future__ import annotations

import json
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import agent_state  # noqa: E402
import chats  # noqa: E402
import hosts  # noqa: E402
import paths  # noqa: E402

RAIL_WIDTH = 224
GATEWAY = "mini"
# The machines opened out in the column, remembered between runs.
EXPANDED_STATE = paths.STATE / "rail-expanded.json"


def read_expanded(path: Path = EXPANDED_STATE) -> set[str]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {hosts.LOCAL}
    return {h for h in data if isinstance(h, str)} if isinstance(data, list) \
        else {hosts.LOCAL}


def save_expanded(names: set[str], path: Path = EXPANDED_STATE) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(sorted(names)))
        tmp.replace(path)
    except OSError:
        pass


def machine_label(host: str) -> str:
    if hosts.is_local(host):
        return "This laptop"
    if host == GATEWAY:
        return "Mac mini"
    return host


def css(p, mono: str) -> str:
    """The column's rules, in the palette's colours (see Conn._style)."""
    from theming import legible, mix
    muted = legible(p.muted, tuple(p.surfaces))
    hover = mix(p.panel, p.foreground, 0.06)
    on = mix(p.panel, p.foreground, 0.11)
    return f"""
        .rail {{ background: {mix(p.panel, p.background, 0.35)};
                 border-right: 1px solid {p.surface}; }}
        .rail-head {{ color: {muted}; font-family: {mono}; font-size: 0.72em;
                      font-weight: 700; letter-spacing: 0.1em; }}
        .rail-row {{ background: transparent; border: none; box-shadow: none;
                     border-radius: 7px; padding: 4px 8px; min-height: 26px;
                     color: {mix(p.foreground, p.panel, 0.18)}; }}
        .rail-row:hover {{ background: {hover}; }}
        .rail-row.on {{ background: {on}; color: {p.foreground}; }}
        .rail-row.child {{ padding-left: 26px; min-height: 24px;
                           font-size: 0.93em; }}
        .rail-row.child.on {{ background: alpha({p.blue}, 0.22);
                              color: {p.foreground}; font-weight: 600;
                              box-shadow: inset 2px 0 {p.blue}; }}
        .rail-row.dim {{ opacity: 0.5; }}
        .rail-row .rail-count {{ color: {muted}; font-family: {mono};
                                 font-size: 0.8em; }}
        .rail-row .rail-count.amber {{ color: {legible(p.yellow, tuple(p.surfaces))}; }}
        .rail-row .rail-count.red {{ color: {legible(p.red, tuple(p.surfaces))}; }}
        .rail-row .mono {{ font-family: {mono}; font-size: 0.9em; }}
        .rail-icon {{ color: {muted}; }}
        .rail-dot {{ border-radius: 99px; min-width: 7px; min-height: 7px; }}
        .rail-dot.green {{ background: {p.green}; }}
        .rail-dot.amber {{ background: {p.yellow}; }}
        .rail-dot.blue {{ background: {p.blue}; }}
        .rail-dot.red {{ background: {p.red}; }}
        .rail-dot.muted {{ background: {mix(p.muted, p.panel, 0.4)}; }}
        .rail-dot.unknown {{ background: transparent;
                             border: 1px solid {p.muted}; }}
        .rail-gate {{ border: 1px solid {p.surface}; border-radius: 9px;
                      background: {p.background}; padding: 7px 9px;
                      box-shadow: none; }}
        .rail-gate:hover {{ background: {hover}; }}
        .rail-gate.on {{ background: {on}; }}
        .rail-gate.down {{ border-color: alpha({p.red}, 0.55);
                           background: alpha({p.red}, 0.07); }}
        .rail-gate .rail-name {{ color: {p.foreground}; font-weight: 700; }}
        .rail-gate .rail-sub {{ color: {muted}; font-family: {mono};
                                font-size: 0.78em; }}
        .rail-chev {{ color: {muted}; min-width: 12px; padding: 0;
                      background: none; border: none; box-shadow: none; }}
        .rail-fold {{ color: {muted}; }}
    """


class NavRail(Gtk.Box):
    """The column. `win` is the Conn window: everything is read from it and
    every click goes back to it (nav_go, open_session)."""

    def __init__(self, win, top: Gtk.Widget | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.add_css_class("rail")
        self.set_size_request(RAIL_WIDTH, -1)
        self.set_hexpand(False)
        self.expanded = read_expanded()
        self.show_quiet = False
        self.shape = None
        if top is not None:
            self.append(top)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1,
                            margin_start=8, margin_end=8, margin_bottom=10)
        scroller.set_child(self.body)
        self.append(scroller)

    # -- what is selected ----------------------------------------------------

    def current(self) -> tuple:
        """Which item is highlighted, worked out from the window's own state
        -- never stored here, so it cannot drift from what the list shows."""
        win = self.win
        page = getattr(win, "page", None)
        if page in ("keys", "servers", "files"):
            return (page,)
        if win.sidebar_mode == "notes":
            return ("notes",)
        if win.sidebar_mode == "servers":
            return ("servers-list",)
        f = win.filters
        if f.server:
            return ("machine", f.server)
        if f.project:
            return ("project", f.project)
        if getattr(f, "starred", False):
            return ("starred",)
        return ("inbox",)

    # -- the rows ------------------------------------------------------------

    def _chat_state(self, chat) -> str:
        if chat.offline:
            return "unknown"
        if chats.is_needs_you(chat):
            return "amber"
        if chat.state == agent_state.WORKING:
            return "blue"
        return "muted"

    def _host_tone(self, host: str) -> str:
        """A machine's dot: amber when one of its chats needs you, blue while
        one works, red when it will not answer, an empty ring before it has
        been heard from (or while the gateway in front of it is down), green
        otherwise."""
        win = self.win
        state = win.rows.get(host, {}).get("state", "unknown")
        if win.host_dark(host):
            return "red"
        if state != "up":
            return "unknown"
        mine = [c for c in win.chats if c.host == host and not c.offline]
        if any(chats.is_needs_you(c) for c in mine):
            return "amber"
        if any(c.state == agent_state.WORKING for c in mine):
            return "blue"
        return "green"

    def gateway_down(self) -> bool:
        return GATEWAY in self.win.rows and self.win.host_dark(GATEWAY)

    def describe(self) -> list[tuple]:
        """The column as (kind, ...) items -- its shape. Rebuilt only when
        this changes; see paint()."""
        win = self.win
        cur = self.current()
        needs = sum(1 for c in win.chats if chats.is_needs_you(c))
        starred = sum(1 for c in win.chats if c.starred)
        out: list[tuple] = [
            ("view", "inbox", "Inbox", "mail-inbox-symbolic",
             str(needs) if needs else "", "amber" if needs else "",
             cur == ("inbox",)),
            ("view", "starred", "Starred", "starred-symbolic",
             str(starred) if starred else "", "", cur == ("starred",)),
            ("view", "notes", "Notes", "text-x-generic-symbolic", "", "",
             cur == ("notes",)),
        ]
        keys_count = win.keys_attention() if hasattr(win, "keys_attention") \
            else 0
        out.append(("view", "keys", "Keys", "dialog-password-symbolic",
                    str(keys_count) if keys_count else "",
                    "amber" if keys_count else "", cur == ("keys",)))
        out.append(("view", "files", "Files", "folder-symbolic", "", "",
                    cur == ("files",)))
        dark = sum(1 for h in win.order if win.host_dark(h))
        out.append(("view", "servers", "Servers", "network-server-symbolic",
                    str(dark) if dark else "", "red" if dark else "",
                    cur == ("servers",)))

        order = list(win.order)
        if GATEWAY in order:
            data = win.rows.get(GATEWAY, {})
            state = data.get("state", "unknown")
            down = win.host_dark(GATEWAY)
            up = (data.get("uptime") or "").split(",")[0].strip()
            behind = sum(1 for h in order
                         if h != GATEWAY and not hosts.is_local(h))
            sub = (f"unreachable · {behind} servers behind it" if down
                   else "jump host" + (f" · up {up}" if up else "")
                   if state == "up" else "checking")
            out.append(("head", "Gateway"))
            out.append(("gateway", down, state == "up", sub,
                        cur == ("machine", GATEWAY),
                        sum(1 for c in win.chats if c.host == GATEWAY)))

        out.append(("head", "Machines"))
        gate_down = self.gateway_down()
        machines = [h for h in order if h != GATEWAY]

        def rank(host):
            if hosts.is_local(host):
                return (0, 0)
            tone = self._host_tone(host)
            latest = max((c.last_event for c in win.chats if c.host == host),
                         default=0)
            return ({"amber": 1, "blue": 2, "red": 4}.get(tone, 3), -latest)
        busy = [h for h in machines
                if hosts.is_local(h) or win.host_dark(h)
                or any(c.host == h for c in win.chats)]
        quiet = [h for h in machines if h not in busy]
        busy.sort(key=rank)
        for host in busy:
            out.extend(self._machine_items(host, cur, gate_down))
        if quiet:
            out.append(("quiet", len(quiet), self.show_quiet))
            if self.show_quiet:
                for host in quiet:
                    out.extend(self._machine_items(host, cur, gate_down))

        if win.projects:
            out.append(("head", "Projects"))
            for project in win.projects:
                n = sum(1 for c in win.chats if c.project == project.id)
                out.append(("project", project.id, project.name,
                            str(n) if n else "",
                            cur == ("project", project.id)))
        return out

    def _machine_items(self, host: str, cur: tuple, gate_down: bool) -> list:
        win = self.win
        mine = sorted((c for c in win.chats if c.host == host),
                      key=chats.sort_key)
        needs = sum(1 for c in mine if chats.is_needs_you(c))
        behind = gate_down and not hosts.is_local(host)
        tone = "unknown" if behind else self._host_tone(host)
        if win.host_dark(host) and not behind:
            count, count_tone = "down", "red"
        elif behind:
            count, count_tone = "?", ""
        elif needs:
            count, count_tone = str(needs), "amber"
        else:
            count, count_tone = (str(len(mine)) if mine else ""), ""
        opened = host in self.expanded and bool(mine)
        items = [("machine", host, tone, count, count_tone, opened,
                  bool(mine), cur == ("machine", host), behind)]
        if opened:
            for chat in mine:
                showing = win.visible_chat() if hasattr(win, "visible_chat") \
                    else None
                items.append(("chat", chat.id, chat.title,
                              "unknown" if behind else self._chat_state(chat),
                              chat.host, chat.session, showing == chat.id))
        return items

    # -- painting ------------------------------------------------------------

    def paint(self) -> None:
        shape = self.describe()
        if shape == self.shape:
            return
        self.shape = shape
        child = self.body.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.body.remove(child)
            child = after
        for item in shape:
            self.body.append(self._build(item))

    def _row(self, on: bool, extra: str = "") -> Gtk.Button:
        button = Gtk.Button()
        button.set_has_frame(False)
        button.add_css_class("rail-row")
        if extra:
            button.add_css_class(extra)
        if on:
            button.add_css_class("on")
        return button

    @staticmethod
    def _count(text: str, tone: str = "") -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=1)
        label.add_css_class("rail-count")
        if tone:
            label.add_css_class(tone)
        return label

    @staticmethod
    def _dot(tone: str) -> Gtk.Box:
        dot = Gtk.Box()
        dot.add_css_class("rail-dot")
        dot.add_css_class(tone)
        dot.set_size_request(7, 7)
        dot.set_valign(Gtk.Align.CENTER)
        return dot

    def _build(self, item: tuple) -> Gtk.Widget:
        kind = item[0]
        if kind == "head":
            label = Gtk.Label(label=item[1].upper(), xalign=0, margin_top=14,
                              margin_bottom=4, margin_start=8)
            label.add_css_class("rail-head")
            return label
        if kind == "view":
            _k, view, title, icon, count, tone, on = item
            button = self._row(on)
            box = Gtk.Box(spacing=9)
            image = Gtk.Image.new_from_icon_name(icon)
            image.set_pixel_size(14)
            image.add_css_class("rail-icon")
            box.append(image)
            name = Gtk.Label(label=title, xalign=0, hexpand=True)
            box.append(name)
            box.append(self._count(count, tone))
            button.set_child(box)
            button.view = view
            button.connect("clicked", lambda _b, v=view: self.win.nav_go(v))
            return button
        if kind == "gateway":
            _k, down, up, sub, on, n = item
            button = Gtk.Button()
            button.set_has_frame(False)
            button.add_css_class("rail-gate")
            if down:
                button.add_css_class("down")
            if on:
                button.add_css_class("on")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            top = Gtk.Box(spacing=8)
            top.append(self._dot("red" if down else "green" if up
                                 else "unknown"))
            name = Gtk.Label(label="Mac mini", xalign=0, hexpand=True)
            name.add_css_class("rail-name")
            top.append(name)
            top.append(self._count("down" if down else (str(n) if n else ""),
                                   "red" if down else ""))
            box.append(top)
            line = Gtk.Label(label=sub, xalign=0, margin_start=15)
            line.add_css_class("rail-sub")
            line.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(line)
            button.set_child(box)
            button.set_tooltip_text(
                "Every server is reached through the Mac mini (ProxyJump). "
                "When it is down, the servers behind it are unknown, not "
                "down.")
            button.connect("clicked",
                           lambda _b: self.win.nav_go("machine", GATEWAY))
            return button
        if kind == "machine":
            (_k, host, tone, count, count_tone, opened, has, on,
             behind) = item
            button = self._row(on, "dim" if behind else "")
            box = Gtk.Box(spacing=6)
            chev = Gtk.Image.new_from_icon_name(
                "pan-down-symbolic" if opened else "pan-end-symbolic")
            chev.set_pixel_size(10)
            chev.add_css_class("rail-chev")
            chev.set_opacity(1 if has else 0)
            # The arrow folds and opens; the rest of the row filters.
            if has:
                click = Gtk.GestureClick()
                click.connect("pressed", lambda g, *_a, h=host: (
                    g.set_state(Gtk.EventSequenceState.CLAIMED),
                    self.toggle(h)))
                chev.add_controller(click)
            box.append(chev)
            box.append(self._dot(tone))
            name = Gtk.Label(label=machine_label(host), xalign=0,
                             hexpand=True)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            if not hosts.is_local(host):
                name.add_css_class("mono")
            box.append(name)
            box.append(self._count(count, count_tone))
            button.set_child(box)
            button.host = host
            button.set_tooltip_text(
                f"{machine_label(host)}: its chats in the list "
                "(the arrow opens them out here)")
            button.connect("clicked",
                           lambda _b, h=host: self.win.nav_go("machine", h))
            menu = Gtk.GestureClick()
            menu.set_button(3)
            menu.connect("pressed", lambda g, _n, x, y, h=host:
                         self.win.host_menu(g.get_widget(), h, x, y))
            button.add_controller(menu)
            return button
        if kind == "chat":
            _k, cid, title, tone, host, session, on = item
            button = self._row(on, "child")
            box = Gtk.Box(spacing=7)
            box.append(self._dot(tone))
            name = Gtk.Label(label=title, xalign=0, hexpand=True)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(name)
            button.set_child(box)
            button.chat = cid
            button.connect("clicked", lambda _b, h=host, s=session:
                           self.win.open_session(h, s))
            return button
        if kind == "quiet":
            _k, n, opened = item
            button = self._row(False)
            box = Gtk.Box(spacing=6)
            chev = Gtk.Image.new_from_icon_name(
                "pan-down-symbolic" if opened else "pan-end-symbolic")
            chev.set_pixel_size(10)
            box.append(chev)
            label = Gtk.Label(label=f"{n} quiet server{'s' if n != 1 else ''}",
                              xalign=0, hexpand=True)
            label.add_css_class("rail-fold")
            box.append(label)
            button.set_child(box)
            button.set_tooltip_text("Servers with no chats on them")
            button.connect("clicked", lambda _b: self.toggle_quiet())
            return button
        if kind == "project":
            _k, pid, name, count, on = item
            button = self._row(on)
            box = Gtk.Box(spacing=9)
            project = next((p for p in self.win.projects if p.id == pid), None)
            tile = self.win._tile(project, small=True)
            tile.set_size_request(16, 16)
            tile.set_valign(Gtk.Align.CENTER)
            box.append(tile)
            label = Gtk.Label(label=name, xalign=0, hexpand=True)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(label)
            box.append(self._count(count))
            button.set_child(box)
            button.project = pid
            button.connect("clicked",
                           lambda _b, p=pid: self.win.nav_go("project", p))
            return button
        return Gtk.Box()

    # -- actions that stay in the column -----------------------------------

    def toggle(self, host: str) -> None:
        if host in self.expanded:
            self.expanded.discard(host)
        else:
            self.expanded.add(host)
        save_expanded(self.expanded)
        self.paint()

    def toggle_quiet(self) -> None:
        self.show_quiet = not self.show_quiet
        self.paint()
