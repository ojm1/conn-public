"""Keys: the API keys each project's servers need, kept in 1Password and sent
into the servers' .env files by Conn -- never through a chat.

The page is a grid per project: its keys down the side, the .env files they
go in across the top, and in each cell whether that file has the key:

  ✓   there, and (once checked against 1Password) the same value
  ↻   there, but 1Password has changed since it was sent
  ✕   missing
  ·   not needed in that file

Opening the page asks the servers only for the *names* in each file (one ssh
each, no 1Password). "Check against 1Password" reads the values -- the
1Password app asks you first -- and compares hashes on the servers, so a
value never travels back. Everything that changes something says so first.

All the work is keys.py; this is only the page. Values pass through this
process in memory on their way between 1Password and a server, and are never
drawn, logged or put on a command line.
"""

from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import connlog  # noqa: E402
import keys  # noqa: E402

MARKS = {keys.OK: ("✓", "ok"), keys.STALE: ("↻", "stale"),
         keys.MISS: ("✕", "miss"), "present": ("✓", "present"),
         "": ("·", "na"), "error": ("!", "err"), "checking": ("…", "na")}


def run(work, done):
    """work() on a thread, done(result_or_exception) back on the main loop."""
    def body():
        try:
            got = work()
        except Exception as exc:        # noqa: BLE001 -- handed to done
            got = exc
        GLib.idle_add(lambda: (done(got), False)[-1])
    threading.Thread(target=body, name="keys", daemon=True).start()


class KeysPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.win = win
        self.add_css_class("page")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.cfg = keys.Config(keys={}, accounts={})
        self.status: dict[tuple[str, str], str] = {}     # (key, target) -> mark
        self.checked: set[str] = set()      # keys compared against 1Password
        self.selected: str | None = None
        self.project: str | None = None
        self.op_accounts: list[dict] | None = None
        self.op_problem = ""

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.set_hexpand(True)
        head = Gtk.Box(spacing=10, margin_top=16, margin_start=22,
                       margin_end=22)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        titles.set_hexpand(True)
        title = Gtk.Label(label="Keys", xalign=0)
        title.add_css_class("page-title")
        titles.append(title)
        self.summary = Gtk.Label(label="", xalign=0)
        self.summary.add_css_class("page-sub")
        titles.append(self.summary)
        head.append(titles)
        for label, handler, primary in (
                ("Check against 1Password", self.check_all, False),
                ("Import from a server…", self.open_import, False),
                ("Add key…", self.open_add, True)):
            button = Gtk.Button(label=label)
            button.add_css_class("page-btn")
            if primary:
                button.add_css_class("primary-btn")
            button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda _b, h=handler: h())
            head.append(button)
        main.append(head)

        self.banner = Gtk.Label(label="", xalign=0, wrap=True,
                                margin_start=22, margin_end=22, margin_top=10)
        self.banner.add_css_class("page-banner")
        self.banner.set_visible(False)
        main.append(self.banner)

        self.chips = Gtk.Box(spacing=6, margin_start=22, margin_top=12)
        main.append(self.chips)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                            margin_start=22, margin_end=22, margin_top=8,
                            margin_bottom=22)
        scroller.set_child(self.body)
        main.append(scroller)
        note = Gtk.Label(
            label="✓ there · ↻ changed in 1Password since it "
                  "was sent · ✕ missing.  Values are never shown "
                  "here or given to Claude.", xalign=0, wrap=True,
            margin_start=22, margin_end=22, margin_bottom=10)
        note.add_css_class("page-note")
        main.append(note)
        self.append(main)

        self.side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.side.add_css_class("page-side")
        self.side.set_size_request(320, -1)
        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        side_scroll.set_child(self.side)
        side_scroll.set_size_request(330, -1)
        self.append(side_scroll)

    # -- loading -----------------------------------------------------------

    def refresh(self) -> None:
        try:
            self.cfg = keys.load()
        except keys.KeysError as exc:
            self.cfg = keys.Config(keys={}, accounts={})
            self.show_banner(f"keys.toml could not be read: {exc}")
        if self.selected not in self.cfg.keys:
            self.selected = next(iter(self.cfg.keys), None)
        self.draw()
        self.load_presence()
        run(keys.accounts, self._accounts)

    def _accounts(self, got) -> None:
        if isinstance(got, Exception):
            self.op_accounts, self.op_problem = [], str(got)
            self.show_banner(str(got))
        else:
            self.op_accounts, self.op_problem = got, ""
            if not self.banner.get_text().startswith("keys.toml"):
                self.banner.set_visible(False)
        self.draw_side()

    def show_banner(self, text: str) -> None:
        self.banner.set_text(text)
        self.banner.set_visible(bool(text))

    def targets(self) -> list[tuple[str, str]]:
        """Every (key, target) pair in the config."""
        return [(k.name, t) for k in self.cfg.keys.values() for t in k.targets]

    def load_presence(self) -> None:
        """Which files have which names: ssh only, no 1Password."""
        files: dict[str, list[str]] = {}
        for name, target in self.targets():
            files.setdefault(target, []).append(name)
            if (name, target) not in self.status:
                self.status[(name, target)] = "checking"
        for target, names in files.items():
            host, path = keys.parse_target(target)

            def done(got, target=target, names=names):
                for name in names:
                    if name in self.checked:
                        continue
                    if isinstance(got, Exception):
                        self.status[(name, target)] = "error"
                    else:
                        self.status[(name, target)] = (
                            "present" if name in got else keys.MISS)
                self.draw()
            run(lambda h=host, p=path: keys.env_names(h, p), done)
        self.draw()

    def attention(self) -> int:
        return sum(1 for mark in self.status.values()
                   if mark in (keys.MISS, keys.STALE))

    # -- drawing -------------------------------------------------------------

    def draw(self) -> None:
        cfg = self.cfg
        n = len(cfg.keys)
        miss = sum(1 for m in self.status.values() if m == keys.MISS)
        stale = sum(1 for m in self.status.values() if m == keys.STALE)
        unsent = sum(1 for k in cfg.keys.values() if not k.targets)
        bits = [f"{n} key{'s' if n != 1 else ''}"]
        if miss:
            bits.append(f"{miss} missing")
        if stale:
            bits.append(f"{stale} out of date")
        if unsent:
            bits.append(f"{unsent} not sent anywhere")
        self.summary.set_text(" · ".join(bits))

        child = self.chips.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.chips.remove(child)
            child = after
        projects = [p for p in self.win.projects
                    if any(k.project == p.id for k in cfg.keys.values())]
        for pid, name in [(None, "All")] + [(p.id, p.name) for p in projects]:
            chip = Gtk.ToggleButton(label=name)
            chip.add_css_class("chip")
            chip.set_active(self.project == pid)
            chip.connect("clicked", lambda _b, p=pid: self._pick_project(p))
            self.chips.append(chip)

        child = self.body.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.body.remove(child)
            child = after
        if not cfg.keys:
            empty = Gtk.Label(
                label="No keys yet. Add one, or import the ones already in a "
                      "server's .env -- Conn keeps names and 1Password "
                      "references only, never the values.", xalign=0,
                wrap=True, margin_top=20)
            empty.add_css_class("page-note")
            self.body.append(empty)
        known = {p.id: p.name for p in self.win.projects}
        groups: dict[str, list[keys.Key]] = {}
        for key in cfg.keys.values():
            groups.setdefault(key.project or "", []).append(key)
        for pid, members in groups.items():
            if self.project and pid != self.project:
                continue
            self.body.append(self._project_grid(pid, known.get(pid, pid or
                                                               "No project"),
                                                members))
        self.draw_side()
        if hasattr(self.win, "rail"):
            self.win.rail.paint()

    def _pick_project(self, pid) -> None:
        self.project = pid
        self.draw()

    def _project_grid(self, pid: str, name: str, members) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                      margin_top=10)
        head = Gtk.Box(spacing=8)
        project = next((p for p in self.win.projects if p.id == pid), None)
        if project is not None:
            tile = self.win._tile(project, small=True)
            head.append(tile)
        label = Gtk.Label(label=name, xalign=0)
        label.add_css_class("grid-project")
        head.append(label)
        account = self.cfg.accounts.get(pid, "")
        acct = Gtk.Label(label=f"1Password: {account}" if account else
                         "1Password: choose an account per key", xalign=0)
        acct.add_css_class("page-note")
        head.append(acct)
        box.append(head)

        targets: list[str] = []
        for key in members:
            for target in key.targets:
                if target not in targets:
                    targets.append(target)
        grid = Gtk.Grid(column_spacing=0, row_spacing=0)
        grid.add_css_class("key-grid")
        corner = Gtk.Label(label="KEY", xalign=0)
        corner.add_css_class("grid-head")
        grid.attach(corner, 0, 0, 1, 1)
        for col, target in enumerate(targets, start=1):
            host, path = keys.parse_target(target)
            head = Gtk.Label(label=f"{host}\n{path}", justify=Gtk.Justification.CENTER)
            head.add_css_class("grid-head")
            head.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            head.set_max_width_chars(22)
            head.set_tooltip_text(target)
            grid.attach(head, col, 0, 1, 1)
        if not targets:
            none = Gtk.Label(label="WHERE IT GOES", xalign=0.5)
            none.add_css_class("grid-head")
            grid.attach(none, 1, 0, 1, 1)
        for row, key in enumerate(sorted(members, key=lambda k: k.name),
                                  start=1):
            name_button = Gtk.Button()
            name_button.set_has_frame(False)
            name_button.add_css_class("grid-key")
            if key.name == self.selected:
                name_button.add_css_class("on")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            n = Gtk.Label(label=key.name, xalign=0)
            n.add_css_class("mono")
            inner.append(n)
            if key.why:
                why = Gtk.Label(label=key.why, xalign=0)
                why.add_css_class("page-note")
                why.set_ellipsize(Pango.EllipsizeMode.END)
                inner.append(why)
            name_button.set_child(inner)
            name_button.set_hexpand(True)
            name_button.connect("clicked", lambda _b, k=key.name:
                                self.select(k))
            grid.attach(name_button, 0, row, 1, 1)
            if not targets or not key.targets:
                cell = Gtk.Label(label="not sent anywhere yet")
                cell.add_css_class("page-note")
                grid.attach(cell, 1, row, max(1, len(targets)), 1)
                continue
            for col, target in enumerate(targets, start=1):
                mark = self.status.get((key.name, target), "") \
                    if target in key.targets else ""
                glyph, css = MARKS.get(mark, MARKS[""])
                cell = Gtk.Label(label=glyph)
                cell.add_css_class("cell")
                cell.add_css_class(css)
                cell.set_size_request(120, 40)
                cell.set_tooltip_text({
                    "ok": "Current", "present": "There (not yet compared "
                    "with 1Password)", "stale": "Changed in 1Password since "
                    "it was sent", "miss": "Missing from this file",
                    "err": "Couldn't read this file", "na": ""}.get(css, ""))
                grid.attach(cell, col, row, 1, 1)
        box.append(grid)
        return box

    def select(self, name: str) -> None:
        self.selected = name
        self.draw()

    def draw_side(self) -> None:
        child = self.side.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.side.remove(child)
            child = after
        key = self.cfg.keys.get(self.selected or "")
        if key is None:
            hint = Gtk.Label(label="Pick a key to see where it goes.",
                             xalign=0, wrap=True)
            hint.add_css_class("page-note")
            self.side.append(hint)
            return
        name = Gtk.Label(label=key.name, xalign=0)
        name.add_css_class("side-title")
        self.side.append(name)
        project = next((p.name for p in self.win.projects
                        if p.id == key.project), key.project or "No project")
        sub = Gtk.Label(label=f"{project}" + (f" · {key.why}"
                                             if key.why else ""),
                        xalign=0, wrap=True)
        sub.add_css_class("page-note")
        self.side.append(sub)
        try:
            account = self.cfg.account_for(key)
        except keys.KeysError:
            account = ""
        ref = Gtk.Label(label=key.ref or "no 1Password item yet", xalign=0,
                        wrap=True, selectable=True)
        ref.add_css_class("ref")
        self.side.append(ref)
        acct = Gtk.Label(label=f"1Password account: {account or 'not set'}",
                         xalign=0, wrap=True)
        acct.add_css_class("page-note")
        self.side.append(acct)

        head = Gtk.Label(label="GOES TO", xalign=0, margin_top=10)
        head.add_css_class("rail-head")
        self.side.append(head)
        for target in key.targets:
            line = Gtk.Box(spacing=6)
            t = Gtk.Label(label=target, xalign=0)
            t.add_css_class("mono")
            t.set_hexpand(True)
            t.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            line.append(t)
            mark = self.status.get((key.name, target), "")
            word = {"ok": "current", "present": "there", "stale": "out of date",
                    "miss": "missing", "error": "can't read",
                    "checking": "…"}.get(mark, "")
            state = Gtk.Label(label=word)
            state.add_css_class("st")
            state.add_css_class(MARKS.get(mark, MARKS[""])[1])
            line.append(state)
            drop = Gtk.Button(icon_name="window-close-symbolic")
            drop.set_has_frame(False)
            drop.set_tooltip_text("Stop sending it here (the file is left "
                                  "as it is)")
            drop.connect("clicked", lambda _b, t=target: self.drop_target(
                key.name, t))
            line.append(drop)
            self.side.append(line)
        if not key.targets:
            none = Gtk.Label(label="Not sent anywhere yet.", xalign=0)
            none.add_css_class("page-note")
            self.side.append(none)

        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                          margin_top=10)
        todo = [t for t in key.targets
                if self.status.get((key.name, t)) in (keys.MISS, keys.STALE,
                                                      "present")]
        send = Gtk.Button(label=(f"Send to {len(todo)} place"
                                 f"{'s' if len(todo) != 1 else ''}"
                                 if todo else "Send everywhere again"))
        send.add_css_class("primary-btn")
        send.set_sensitive(bool(key.targets) and bool(key.ref))
        send.connect("clicked", lambda _b: self.send(key.name, todo
                                                     or key.targets))
        buttons.append(send)
        for label, handler in (("Add a place…", self.add_place),
                               ("New value…", self.new_value),
                               ("Forget this key…", self.forget)):
            button = Gtk.Button(label=label)
            button.add_css_class("page-btn")
            button.connect("clicked", lambda _b, h=handler: h(key.name))
            buttons.append(button)
        self.side.append(buttons)
        note = Gtk.Label(
            label="Send reads the value from 1Password (the 1Password app "
                  "asks you first), and writes that one line into each file "
                  "over ssh -- a backup kept, owner-only. Claude only ever "
                  "sees the name.", xalign=0, wrap=True, margin_top=8)
        note.add_css_class("page-note")
        self.side.append(note)

    # -- actions -----------------------------------------------------------

    def _save(self) -> bool:
        try:
            keys.save(self.cfg)
            return True
        except keys.KeysError as exc:
            self.win.notice(f"keys.toml not saved: {exc}")
            return False

    def check_all(self) -> None:
        """Read each value from 1Password and compare on the servers."""
        wanted = [k for k in self.cfg.keys.values() if k.ref and k.targets]
        if not wanted:
            self.win.notice("No keys with somewhere to go yet")
            return
        self.win.notice("Asking 1Password… (approve in the 1Password app)")
        cfg = self.cfg

        def work():
            out = {}
            for key in wanted:
                value = keys.read(key.ref, cfg.account_for(key))
                out[key.name] = keys.target_status(key, value)
                del value
            return out

        def done(got):
            if isinstance(got, Exception):
                self.win.notice(f"Couldn't check: {got}")
                return
            for name, per in got.items():
                self.checked.add(name)
                for target, state in per.items():
                    self.status[(name, target)] = (
                        state if isinstance(state, str) else "error")
            self.win.notice("Checked against 1Password")
            self.draw()
        run(work, done)

    def send(self, name: str, targets: list[str]) -> None:
        key = self.cfg.keys.get(name)
        if key is None or not targets:
            return
        self.win.notice(f"Sending {name}… (approve in the 1Password app)")
        cfg = self.cfg

        def work():
            value = keys.read(key.ref, cfg.account_for(key))
            results = {}
            for target in targets:
                host, path = keys.parse_target(target)
                try:
                    keys.send(host, path, name, value)
                    results[target] = keys.OK
                except keys.KeysError as exc:
                    results[target] = exc
            del value
            return results

        def done(got):
            if isinstance(got, Exception):
                self.win.notice(f"{name} not sent: {got}")
                return
            failed = [t for t, r in got.items() if not isinstance(r, str)]
            for target, result in got.items():
                self.status[(name, target)] = (keys.OK if isinstance(result,
                                                                     str)
                                               else "error")
            self.checked.add(name)
            connlog.event(f"keys: sent {name} to {len(got) - len(failed)} "
                          f"place(s)")
            self.win.notice(
                f"{name} sent to {len(got) - len(failed)} of {len(got)}"
                + (f" -- failed: {', '.join(failed)}" if failed else "")
                + ". Restart anything that reads .env only at start-up.")
            self.draw()
        run(work, done)

    def drop_target(self, name: str, target: str) -> None:
        if keys.remove_target(self.cfg, name, target) and self._save():
            self.status.pop((name, target), None)
            self.draw()

    def add_place(self, name: str) -> None:
        def done(values):
            target = values["Send to"].strip()
            if ":" not in target:
                self.win.notice("Write it as server:path, e.g. "
                                "atlas:~/atlas/.env")
                return
            if keys.add_target(self.cfg, name, target) and self._save():
                self.load_presence()
        self.win.ask("Add a place", [("Send to", "server:~/app/.env")], done,
                     heading=name, lead="Where",
                     hint="A server and the .env file in it, e.g. "
                          "atlas:~/atlas/.env")

    def new_value(self, name: str) -> None:
        key = self.cfg.keys.get(name)
        if key is None:
            return

        def done(values):
            value = values["Value"]
            try:
                keys.check_value(value)
            except ValueError as exc:
                self.win.notice(str(exc))
                return
            cfg = self.cfg

            def work():
                keys.update(key.ref, cfg.account_for(key), value)
                return True

            def landed(got):
                if isinstance(got, Exception):
                    self.win.notice(f"1Password not updated: {got}")
                    return
                self.win.notice(f"{name} updated in 1Password")
                for target in key.targets:
                    self.status[(name, target)] = keys.STALE
                self.checked.add(name)
                self.draw()
                if key.targets:
                    self.send(name, list(key.targets))
            run(work, landed)
        self.win.ask("New value", [("Value", "")], done, secret="Value",
                     heading=name, lead="New value for",
                     hint="Make the new key in the service that issues it "
                          "first, then paste it here. 1Password is updated, "
                          "then every place it goes.")

    def forget(self, name: str) -> None:
        def done(_values):
            if keys.remove_key(self.cfg, name) and self._save():
                for pair in [p for p in self.status if p[0] == name]:
                    self.status.pop(pair, None)
                self.selected = next(iter(self.cfg.keys), None)
                self.draw()
        self.win.ask("Forget key", [], done, heading=name, lead="Forget",
                     allow_empty=True,
                     hint="Conn stops tracking it. The 1Password item and the "
                          "servers' files are left as they are.")

    def _account_for_project(self, project: str) -> str:
        if project in self.cfg.accounts:
            return self.cfg.accounts[project]
        accounts = self.op_accounts or []
        return (accounts[0].get("url") or accounts[0].get("email") or
                accounts[0].get("account_uuid", "")) if len(accounts) == 1 \
            else ""

    def open_add(self) -> None:
        if self.op_problem:
            self.win.notice(self.op_problem)
        default_project = self.win.filters.project or "personal"

        def done(values):
            name = values["Name"].strip()
            project = values["Project"].strip()
            value = values["Value"]
            target = values["Send to"].strip()
            account = values["1Password account"].strip() or \
                self._account_for_project(project)
            vault = values["Vault"].strip() or "Private"
            try:
                keys.check_name(name)
                keys.check_value(value)
            except ValueError as exc:
                self.win.notice(str(exc))
                return
            if not account:
                self.win.notice("Which 1Password account? Fill in its sign-in "
                                "address, e.g. my.1password.com")
                return

            def work():
                return keys.create(account, vault, f"{name} ({project})",
                                   "credential", value)

            def landed(got):
                if isinstance(got, Exception):
                    self.win.notice(f"Not saved to 1Password: {got}")
                    return
                key = keys.Key(name=name, project=project, ref=got,
                               account=account, why=values["What for"].strip(),
                               targets=[target] if ":" in target else [])
                keys.set_key(self.cfg, key)
                if project not in self.cfg.accounts:
                    self.cfg.accounts[project] = account
                if not self._save():
                    return
                self.selected = name
                self.win.notice(f"{name} saved to 1Password ({vault})")
                self.draw()
                if key.targets:
                    self.send(name, list(key.targets))
            run(work, landed)
        self.win.ask(
            "Add a key",
            [("Name", "MISSIVE_API_KEY"), ("What for", ""),
             ("Project", default_project), ("Value", ""),
             ("1Password account", self._account_for_project(default_project)),
             ("Vault", "Private"), ("Send to", "")],
            done, secret="Value",
            hint="Saved to 1Password first, then sent. Send to is "
                 "server:path, e.g. mini:~/missive-tools/.env -- or "
                 "leave it empty for now.")

    def open_import(self) -> None:
        ImportDialog(self).present()


class ImportDialog(Gtk.Window):
    """Pick a server's .env, tick the names to keep, save them to 1Password.
    Values only ever go server -> this process -> 1Password."""

    def __init__(self, page: KeysPage):
        super().__init__(title="Import keys", transient_for=page.win,
                         modal=True)
        self.page = page
        self.set_default_size(520, 560)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                      margin_top=16, margin_bottom=16, margin_start=16,
                      margin_end=16)
        title = Gtk.Label(label="Import from a server", xalign=0)
        title.add_css_class("page-title")
        box.append(title)
        sub = Gtk.Label(label="Conn lists the names in a .env. Ticked ones "
                              "are saved to 1Password; the file isn't "
                              "changed.", xalign=0, wrap=True)
        sub.add_css_class("page-note")
        box.append(sub)
        line = Gtk.Box(spacing=8)
        hosts_list = [h for h in page.win.order]
        self.host = Gtk.DropDown.new_from_strings(hosts_list or ["local"])
        self.host.connect("notify::selected", lambda *_a: self.find())
        line.append(self.host)
        self.file = Gtk.DropDown.new_from_strings(["…"])
        self.file.set_hexpand(True)
        self.file.connect("notify::selected", lambda *_a: self.list_names())
        line.append(self.file)
        box.append(line)
        form = Gtk.Box(spacing=8)
        self.project = Gtk.Entry(text=page.win.filters.project or "")
        self.project.set_placeholder_text("project id")
        self.account = Gtk.Entry(text=page._account_for_project(
            page.win.filters.project or ""))
        self.account.set_placeholder_text("1Password account")
        self.vault = Gtk.Entry(text="Private")
        for entry in (self.project, self.account, self.vault):
            entry.set_hexpand(True)
            form.append(entry)
        box.append(form)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        self.names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        scroller.set_child(self.names)
        box.append(scroller)
        self.state = Gtk.Label(label="", xalign=0, wrap=True)
        self.state.add_css_class("page-note")
        box.append(self.state)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _b: self.close())
        actions.append(cancel)
        self.go = Gtk.Button(label="Save to 1Password")
        self.go.add_css_class("primary-btn")
        self.go.connect("clicked", lambda _b: self.save())
        actions.append(self.go)
        box.append(actions)
        self.set_child(box)
        self.files: list[str] = []
        self.checks: dict[str, Gtk.CheckButton] = {}
        self.find()

    def chosen_host(self) -> str:
        item = self.host.get_selected_item()
        return item.get_string() if item is not None else ""

    def find(self) -> None:
        host = self.chosen_host()
        self.state.set_text(f"Looking for .env files on {host}…")

        def done(got):
            if isinstance(got, Exception):
                self.state.set_text(str(got))
                return
            self.files = got
            self.file.set_model(Gtk.StringList.new(got or ["(none found)"]))
            self.state.set_text(f"{len(got)} found" if got else
                                "No .env files found")
            self.list_names()
        run(lambda: keys.find_env_files(host), done)

    def list_names(self) -> None:
        index = self.file.get_selected()
        if not self.files or index >= len(self.files):
            return
        host, path = self.chosen_host(), self.files[index]

        def done(got):
            child = self.names.get_first_child()
            while child is not None:
                after = child.get_next_sibling()
                self.names.remove(child)
                child = after
            self.checks = {}
            if isinstance(got, Exception):
                self.state.set_text(str(got))
                return
            kinds = keys.classify_all(got)
            have = set(self.page.cfg.keys)
            for name in got:
                kind = kinds.get(name, keys.UNSURE)
                check = Gtk.CheckButton(label=name)
                check.set_active(kind == keys.SECRET and name not in have)
                if name in have:
                    check.set_label(f"{name}  (already in Keys)")
                    check.set_sensitive(False)
                elif kind == keys.PLAIN:
                    check.set_label(f"{name}  (a setting, not a secret)")
                self.checks[name] = check
                self.names.append(check)
            self.state.set_text(f"{len(got)} lines in {path}")
        run(lambda: keys.env_names(host, path), done)

    def save(self) -> None:
        picked = [n for n, c in self.checks.items() if c.get_active()
                  and c.get_sensitive()]
        index = self.file.get_selected()
        if not picked or not self.files:
            self.close()
            return
        host, path = self.chosen_host(), self.files[index]
        project = self.project.get_text().strip()
        account = self.account.get_text().strip()
        vault = self.vault.get_text().strip() or "Private"
        if not account:
            self.state.set_text("Which 1Password account? e.g. my.1password.com")
            return
        self.go.set_sensitive(False)
        self.state.set_text(f"Saving {len(picked)} to 1Password… "
                            "(approve in the 1Password app)")

        def work():
            refs = {}
            for name in picked:
                refs[name] = keys.import_key(host, path, name, account, vault,
                                             title=f"{name} ({project or host})")
            return refs

        def done(got):
            if isinstance(got, Exception):
                self.go.set_sensitive(True)
                self.state.set_text(f"Stopped: {got}")
                return
            cfg = self.page.cfg
            for name, ref in got.items():
                keys.set_key(cfg, keys.Key(name=name, project=project, ref=ref,
                                           account=account,
                                           why=f"Imported from {host}",
                                           targets=[f"{host}:{path}"]))
                self.page.status[(name, f"{host}:{path}")] = keys.OK
                self.page.checked.add(name)
            if project and project not in cfg.accounts:
                cfg.accounts[project] = account
            if self.page._save():
                self.page.win.notice(f"{len(got)} keys from {host} saved to "
                                     "1Password")
            self.page.draw()
            self.close()
        run(work, done)
