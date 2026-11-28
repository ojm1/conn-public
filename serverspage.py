"""Servers: every machine Conn reaches, and whether it is healthy.

Down the left, the machines grouped the way they are used -- the gateway
(the Mac mini everything goes through), this laptop, then each project's
servers -- with a health dot and a round-trip time. On the right, the one
picked:

  Overview     status, round trip, disk, load, Claude Code and its account,
               then Health: each problem with the button that fixes it
               (tmux mouse off, Claude Code behind, disk nearly full, the
               Mac mini due a restart), and the route there hop by hop.
  Connection   what ~/.ssh/config says -- address, user, port, connect
               through -- with Save, plus the sign-in key and Watch live.
  Chats        the chats and shells on it.

The settings form is the Site Manager's own machinery (hosts.update_host
and friends via the window), not a second copy; the health is health.py,
asked when a server is picked and cached a minute.
"""

from __future__ import annotations

import threading
import time

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import chats  # noqa: E402
import connlog  # noqa: E402
import hosts  # noqa: E402
import navrail  # noqa: E402

try:
    import health
except ImportError:         # the page still lists and edits without it
    health = None

FIX_WORDS = {"mouse_on": "Turn on", "history": "Raise it",
             "update_claude": "Update", "install_claude": "Install",
             "disk": "Ask Claude", "reboot": "How"}


def run(work, done):
    def body():
        try:
            got = work()
        except Exception as exc:        # noqa: BLE001 -- handed to done
            got = exc
        GLib.idle_add(lambda: (done(got), False)[-1])
    threading.Thread(target=body, name="servers", daemon=True).start()


class ServersPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.win = win
        self.add_css_class("page")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.host = navrail.GATEWAY if navrail.GATEWAY in win.order else \
            (win.order[0] if win.order else "")
        self.tab = "overview"
        self.info: dict[str, dict] = {}
        self.info_at: dict[str, float] = {}
        self.info_err: dict[str, str] = {}
        self.routes: dict[str, list] = {}
        self.busy: set[str] = set()

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.add_css_class("page-list")
        left.set_size_request(290, -1)
        head = Gtk.Box(spacing=8, margin_top=16, margin_start=16,
                       margin_end=12)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        title = Gtk.Label(label="Servers", xalign=0)
        title.add_css_class("page-title")
        titles.append(title)
        self.summary = Gtk.Label(label="", xalign=0)
        self.summary.add_css_class("page-sub")
        titles.append(self.summary)
        head.append(titles)
        add = Gtk.Button(label="Add server")
        add.add_css_class("primary-btn")
        add.set_valign(Gtk.Align.CENTER)
        add.connect("clicked", lambda _b: win.prompt_add_host())
        head.append(add)
        left.append(head)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1,
                            margin_start=8, margin_end=8, margin_top=8,
                            margin_bottom=12)
        scroller.set_child(self.list)
        left.append(scroller)
        self.append(left)

        scroller = Gtk.ScrolledWindow()
        scroller.set_hexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                              spacing=10, margin_top=18, margin_start=26,
                              margin_end=26, margin_bottom=30)
        scroller.set_child(self.detail)
        self.append(scroller)

    # -- data --------------------------------------------------------------

    def refresh(self) -> None:
        if self.host not in self.win.order and self.win.order:
            self.host = self.win.order[0]
        self.draw()
        self.ask(self.host)

    def ask(self, host: str, force: bool = False) -> None:
        """Health for one server, at most once a minute unless forced."""
        if health is None or not host or host in self.busy:
            return
        if not force and time.monotonic() - self.info_at.get(host, -1e9) < 60:
            return
        if self.win.rows.get(host, {}).get("state") != "up":
            return
        self.busy.add(host)

        def work():
            info = health.check(host)
            route = health.route(host) if not hosts.is_local(host) else []
            return info, route

        def done(got):
            self.busy.discard(host)
            self.info_at[host] = time.monotonic()
            if isinstance(got, Exception):
                self.info_err[host] = str(got)
            else:
                self.info[host], self.routes[host] = got
                self.info_err.pop(host, None)
            self.draw()
        run(work, done)

    def latest_claude(self) -> str | None:
        versions = [i.get("claude", "") for i in self.info.values()
                    if i.get("claude")]
        return health.newest(versions) if versions else None

    def issues(self, host: str) -> list:
        if health is None or host not in self.info:
            return []
        try:
            return health.issues(self.info[host], self.latest_claude())
        except Exception:       # noqa: BLE001
            return []

    # -- drawing -------------------------------------------------------------

    @staticmethod
    def _clear(box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            box.remove(child)
            child = after

    def draw(self) -> None:
        win = self.win
        up = sum(1 for h in win.order if win.rows.get(h, {}).get("state") == "up")
        down = sum(1 for h in win.order if win.host_dark(h))
        fixes = sum(len([i for i in self.issues(h) if i.level != "info"])
                    for h in win.order)
        bits = [f"{up} up"]
        if down:
            bits.append(f"{down} down")
        if fixes:
            bits.append(f"{fixes} thing{'s' if fixes != 1 else ''} to fix")
        self.summary.set_text(" · ".join(bits))
        self._clear(self.list)
        groups: list[tuple[str, list[str]]] = []
        if navrail.GATEWAY in win.order:
            groups.append(("Gateway", [navrail.GATEWAY]))
        local = [h for h in win.order if hosts.is_local(h)]
        if local:
            groups.append(("This laptop", local))
        placed = {navrail.GATEWAY, *local}
        for project in win.projects:
            members = [h for h in project.servers if h in win.order
                       and h not in placed]
            if members:
                groups.append((project.name, members))
                placed.update(members)
        rest = [h for h in win.order if h not in placed]
        if rest:
            groups.append(("Other", rest))
        for label, members in groups:
            head = Gtk.Label(label=label.upper(), xalign=0, margin_top=12,
                             margin_bottom=4, margin_start=8)
            head.add_css_class("rail-head")
            self.list.append(head)
            for host in members:
                self.list.append(self._server_row(host))
        self.draw_detail()

    def _tone(self, host: str) -> str:
        win = self.win
        if win.host_dark(host):
            return "red"
        if win.rows.get(host, {}).get("state") != "up":
            return "unknown"
        if any(i.level in ("warn", "bad") for i in self.issues(host)):
            return "amber"
        return "green"

    def _server_row(self, host: str) -> Gtk.Widget:
        button = Gtk.Button()
        button.set_has_frame(False)
        button.add_css_class("rail-row")
        if host == self.host:
            button.add_css_class("on")
        box = Gtk.Box(spacing=8)
        dot = Gtk.Box()
        dot.add_css_class("rail-dot")
        dot.add_css_class(self._tone(host))
        dot.set_size_request(7, 7)
        dot.set_valign(Gtk.Align.CENTER)
        box.append(dot)
        name = Gtk.Label(label=navrail.machine_label(host), xalign=0,
                         hexpand=True)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        if not hosts.is_local(host) and host != navrail.GATEWAY:
            name.add_css_class("mono")
        box.append(name)
        n = len([i for i in self.issues(host) if i.level != "info"])
        if n:
            warn = Gtk.Label(label=str(n))
            warn.add_css_class("rail-count")
            warn.add_css_class("amber")
            box.append(warn)
        rtt = self.info.get(host, {}).get("rtt_ms")
        state = self.win.rows.get(host, {}).get("state", "unknown")
        meta = ("down" if self.win.host_dark(host) else
                f"{rtt}ms" if rtt is not None and not hosts.is_local(host)
                else "" if state == "up" else "…")
        label = Gtk.Label(label=meta)
        label.add_css_class("rail-count")
        if self.win.host_dark(host):
            label.add_css_class("red")
        box.append(label)
        button.set_child(box)
        button.connect("clicked", lambda _b, h=host: self.pick(h))
        return button

    def pick(self, host: str) -> None:
        self.host = host
        self.draw()
        self.ask(host)

    def draw_detail(self) -> None:
        self._clear(self.detail)
        host = self.host
        if not host:
            return
        win = self.win
        data = win.rows.get(host, {})
        info = self.info.get(host, {})
        project = next((p.name for p in win.projects if host in p.servers),
                       "")
        head = Gtk.Box(spacing=8)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        titles.set_hexpand(True)
        name = Gtk.Label(label=navrail.machine_label(host), xalign=0)
        name.add_css_class("detail-title")
        titles.append(name)
        bits = [b for b in (project, info.get("os", ""),
                            data.get("target", "")) if b]
        if not hosts.is_local(host) and host != navrail.GATEWAY:
            bits.append("through the Mac mini")
        sub = Gtk.Label(label=" · ".join(bits), xalign=0)
        sub.add_css_class("page-note")
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        titles.append(sub)
        head.append(titles)
        for label, handler, primary in (
                ("$ Shell", lambda: win.open_server_shell(host), False),
                ("Files", lambda: win.open_files(host), False),
                ("Chats", lambda: win.nav_go("machine", host), False),
                ("Check again", lambda: (win.recheck(host),
                                         self.ask(host, force=True)), False),
                ("New chat", lambda: self._new_chat(host), True)):
            button = Gtk.Button(label=label)
            button.add_css_class("primary-btn" if primary else "page-btn")
            button.set_valign(Gtk.Align.START)
            button.connect("clicked", lambda _b, h=handler: h())
            head.append(button)
        self.detail.append(head)

        tabs = Gtk.Box(spacing=2)
        tabs.add_css_class("tabs")
        for key, label in (("overview", "Overview"),
                           ("connection", "Connection"), ("chats", "Chats")):
            tab = Gtk.ToggleButton(label=label)
            tab.add_css_class("tab")
            tab.set_active(self.tab == key)
            tab.connect("clicked", lambda _b, k=key: self._tab(k))
            tabs.append(tab)
        self.detail.append(tabs)
        {"overview": self._overview, "connection": self._connection,
         "chats": self._chats}[self.tab](host)

    def _tab(self, key: str) -> None:
        self.tab = key
        self.draw_detail()

    def _new_chat(self, host: str) -> None:
        self.win.nav_go("machine", host)
        self.win.new_chat()

    # -- tabs ----------------------------------------------------------------

    def _stat(self, key: str, value: str, small: str = "",
              bar: int | None = None) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("stat")
        k = Gtk.Label(label=key, xalign=0)
        k.add_css_class("page-note")
        box.append(k)
        v = Gtk.Label(xalign=0)
        v.set_markup(GLib.markup_escape_text(value) + (
            f' <span size="small">{GLib.markup_escape_text(small)}</span>'
            if small else ""))
        v.add_css_class("stat-value")
        box.append(v)
        if bar is not None:
            level = Gtk.LevelBar(min_value=0, max_value=100)
            level.set_value(max(0, min(100, bar)))
            level.add_css_class("warn" if bar >= 80 else "ok")
            box.append(level)
        return box

    def _overview(self, host: str) -> None:
        win = self.win
        data = win.rows.get(host, {})
        info = self.info.get(host, {})
        dark = win.host_dark(host)
        state = data.get("state", "unknown")
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(6)
        flow.set_min_children_per_line(2)
        flow.set_column_spacing(10)
        flow.set_row_spacing(10)
        uptime = (data.get("uptime") or "").split(",")[0].strip()
        flow.append(self._stat("Status", "down" if dark else state,
                               uptime if state == "up" else ""))
        rtt = info.get("rtt_ms")
        flow.append(self._stat("Round trip", "local" if hosts.is_local(host)
                               else f"{rtt} ms" if rtt is not None else
                               "—"))
        disk = info.get("disk_pct")
        try:
            disk_n = int(str(disk).rstrip("%")) if disk not in (None, "") \
                else None
        except ValueError:
            disk_n = None
        flow.append(self._stat("Disk", f"{disk_n}%" if disk_n is not None
                               else (data.get("disk") or "—"),
                               bar=disk_n))
        flow.append(self._stat("Load", str(info.get("load1") or
                                           data.get("load") or "—")))
        flow.append(self._stat("Claude Code", info.get("claude") or "—",
                               info.get("claude_account", "")))
        flow.append(self._stat("Chats", str(sum(1 for c in win.chats
                                                if c.host == host))))
        self.detail.append(flow)

        head = Gtk.Label(label="HEALTH", xalign=0, margin_top=10)
        head.add_css_class("rail-head")
        self.detail.append(head)
        if dark:
            self.detail.append(self._check(
                "bad", "Not answering", data.get("error") or
                "ssh could not reach it", "Check again",
                lambda: win.recheck(host)))
        elif host in self.busy and host not in self.info:
            self.detail.append(self._check("info", "Checking…", "", "",
                                           None))
        elif host in self.info_err:
            self.detail.append(self._check("warn", "Couldn't check its health",
                                           self.info_err[host], "Try again",
                                           lambda: self.ask(host, True)))
        elif health is None:
            self.detail.append(self._check("info", "Health checks aren't "
                                           "installed", "", "", None))
        else:
            issues = self.issues(host)
            if not issues and host in self.info:
                self.detail.append(self._check(
                    "ok", "All good", "Reachable, Claude Code current, tmux "
                    "scrolls, disk fine", "", None))
            for issue in issues:
                fix = issue.fix
                word = FIX_WORDS.get(fix, "")
                self.detail.append(self._check(
                    issue.level, issue.title, issue.detail, word,
                    (lambda f=fix: self.do_fix(host, f)) if word else None))
        keys_page = win.pages.get("keys")
        if keys_page is not None:
            waiting = [(k, t) for (k, t), m in keys_page.status.items()
                       if t.startswith(host + ":") and m in ("miss", "stale")]
            if waiting:
                self.detail.append(self._check(
                    "warn", f"{len(waiting)} key(s) missing or out of date",
                    ", ".join(sorted({k for k, _t in waiting})), "Open Keys",
                    lambda: win.nav_go("keys")))

        if not hosts.is_local(host):
            head = Gtk.Label(label="ROUTE", xalign=0, margin_top=10)
            head.add_css_class("rail-head")
            self.detail.append(head)
            self.detail.append(self._route(host))

    def _check(self, level: str, title: str, detail: str, word: str,
               action) -> Gtk.Widget:
        box = Gtk.Box(spacing=10)
        box.add_css_class("check")
        box.add_css_class(level)
        icon = Gtk.Label(label={"ok": "✓", "bad": "✕",
                                "warn": "!", "info": "·"}.get(level, "!"))
        icon.add_css_class("check-icon")
        box.append(icon)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        words.set_hexpand(True)
        t = Gtk.Label(label=title, xalign=0, wrap=True)
        words.append(t)
        if detail:
            d = Gtk.Label(label=detail, xalign=0, wrap=True)
            d.add_css_class("page-note")
            words.append(d)
        box.append(words)
        if word and action is not None:
            button = Gtk.Button(label=word)
            button.add_css_class("page-btn")
            button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda _b: action())
            box.append(button)
        return box

    def _route(self, host: str) -> Gtk.Widget:
        box = Gtk.Box(spacing=8)
        box.add_css_class("route")
        hops = self.routes.get(host)
        if not hops:
            via = "" if host == navrail.GATEWAY else "Mac mini → "
            label = Gtk.Label(label=f"this laptop → {via}{host}", xalign=0)
            label.add_css_class("mono")
            box.append(label)
            return box
        first = Gtk.Label(label="this laptop")
        first.add_css_class("hop")
        box.append(first)
        for hop in hops:
            label, ms, error = (list(hop) + [None, None])[:3]
            arrow = Gtk.Label(label=f"── {'%d ms' % ms if ms is not None else '✕ ' + (error or 'no answer')} ─▶")
            arrow.add_css_class("ok" if ms is not None else "bad")
            arrow.add_css_class("mono")
            box.append(arrow)
            name = Gtk.Label(label=navrail.machine_label(label) if label
                             in (navrail.GATEWAY,) else str(label))
            name.add_css_class("hop")
            box.append(name)
        return box

    def do_fix(self, host: str, fix: str) -> None:
        win = self.win
        if fix == "disk":
            win.nav_go("machine", host)
            win.new_chat()
            win.notice(f"Ask Claude on {host} what is filling the disk")
            return
        if fix == "reboot":
            win.notice("The Mac mini hangs at 49.7 days up: restart it from "
                       "its screen (or `sudo shutdown -r now` there) -- Conn "
                       "won't do that for you.")
            return
        if health is None:
            return
        if fix in ("update_claude", "install_claude") and \
                not getattr(self, "_confirmed", False):
            words = ("Update Claude Code" if fix == "update_claude"
                     else "Install Claude Code (Anthropic's installer)")

            def go(_values):
                self._confirmed = True
                try:
                    self.do_fix(host, fix)
                finally:
                    self._confirmed = False
            win.ask("Claude Code", [], go, heading=host, lead=f"{words} on",
                    allow_empty=True,
                    hint="Chats already running keep their version until "
                         "they restart.")
            return
        win.notice(f"{FIX_WORDS.get(fix, fix)} on {host}…")
        connlog.event(f"servers: fix {fix} on {host}")

        def done(got):
            if isinstance(got, Exception):
                win.notice(f"Couldn't fix it on {host}: {got}")
            else:
                win.notice(f"Done on {host}")
            self.ask(host, force=True)
        run(lambda: health.fix(host, fix), done)

    def _connection(self, host: str) -> None:
        """What ~/.ssh/config has for it, editable -- the Site Manager's
        fields, saved the way it saves them."""
        win = self.win
        resolved = {}
        try:
            resolved = hosts.resolve(host) if hasattr(hosts, "resolve") else {}
        except Exception:       # noqa: BLE001
            resolved = {}
        note = Gtk.Label(label="The full editor -- aliases, connect through, "
                               "passwords and keys -- is the Site Manager.",
                         xalign=0, wrap=True)
        note.add_css_class("page-note")
        grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        rows = [("Address", resolved.get("hostname") or
                 win.rows.get(host, {}).get("target", "")),
                ("User", resolved.get("user", "")),
                ("Port", str(resolved.get("port", "") or "")),
                ("Connect through", resolved.get("proxyjump", "") or
                 ("direct" if host in (navrail.GATEWAY,) or hosts.is_local(host)
                  else "the default"))]
        for row, (key, value) in enumerate(rows):
            k = Gtk.Label(label=key, xalign=0)
            k.add_css_class("page-note")
            grid.attach(k, 0, row, 1, 1)
            v = Gtk.Label(label=value or "—", xalign=0, selectable=True)
            v.add_css_class("mono")
            grid.attach(v, 1, row, 1, 1)
        watch = Gtk.CheckButton(label="Watch live (updates the moment "
                                      "something changes)")
        watch.set_active(host in win.starred or host in win.auto_live)
        watch.connect("toggled", lambda _b: win.toggle_star(host))
        self.detail.append(grid)
        self.detail.append(watch)
        buttons = Gtk.Box(spacing=8, margin_top=8)
        for label, handler in (
                ("Edit in Site Manager…", lambda: win.open_manager(host)),
                ("Passwords and keys…", lambda: win.show_secrets(host)),
                ("Rename…", lambda: win.prompt_rename(host)),
                ("Forget…", lambda: win.confirm_forget(host))):
            button = Gtk.Button(label=label)
            button.add_css_class("page-btn")
            button.connect("clicked", lambda _b, h=handler: h())
            buttons.append(button)
        self.detail.append(buttons)
        self.detail.append(note)

    def _chats(self, host: str) -> None:
        win = self.win
        mine = sorted((c for c in win.chats if c.host == host),
                      key=chats.sort_key)
        if not mine:
            empty = Gtk.Label(label=f"No chats on {navrail.machine_label(host)}.",
                              xalign=0)
            empty.add_css_class("page-note")
            self.detail.append(empty)
        for chat in mine:
            button = Gtk.Button()
            button.set_has_frame(False)
            button.add_css_class("rail-row")
            box = Gtk.Box(spacing=8)
            title = Gtk.Label(label=chat.title, xalign=0, hexpand=True)
            box.append(title)
            when = Gtk.Label(label=chats.relative_time(chat.last_event,
                                                       time.time()))
            when.add_css_class("rail-count")
            box.append(when)
            button.set_child(box)
            button.connect("clicked", lambda _b, c=chat: win.open_session(
                c.host, c.session))
            self.detail.append(button)
        shells = [s["name"] for s in win.rows.get(host, {}).get("sessions", [])
                  if s["agent"]["state"] == "shell"]
        if shells:
            head = Gtk.Label(label="SHELLS", xalign=0, margin_top=10)
            head.add_css_class("rail-head")
            self.detail.append(head)
            for name in shells:
                button = Gtk.Button(label=name)
                button.set_has_frame(False)
                button.add_css_class("rail-row")
                button.connect("clicked", lambda _b, n=name: win.open_session(
                    host, n))
                self.detail.append(button)
