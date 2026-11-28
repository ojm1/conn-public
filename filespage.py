"""Files: two machines side by side, FileZilla-style.

Each pane is any machine Conn reaches -- this laptop or a server -- at a
folder you can type, climb out of, or jump to from the chats on it. Copy
across with the arrows, by dragging from one pane to the other, or by
dropping files from the file manager. Copies run in the queue at the
bottom, with progress and a cancel. Double-click a server's file and it
opens in Sublime; every save goes back to the server (the original kept
beside it as .conn-bak).

Nothing on a machine changes without a click that says so: delete always
asks, and so does a copy that would replace something. The work is all
files.py; this is the page.
"""

from __future__ import annotations

import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

import connlog  # noqa: E402
import files  # noqa: E402
import hosts  # noqa: E402
import navrail  # noqa: E402
import paths  # noqa: E402

DRAG_MARK = "conn-files\n"
# Present when hidden files are shown: off unless you turn it on.
HIDDEN_STATE = paths.STATE / "files-show-hidden"


def run(work, done):
    def body():
        try:
            got = work()
        except Exception as exc:        # noqa: BLE001 -- handed to done
            got = exc
        GLib.idle_add(lambda: (done(got), False)[-1])
    threading.Thread(target=body, name="files", daemon=True).start()


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def when_text(ts: int) -> str:
    if not ts:
        return ""
    t = time.localtime(ts)
    if time.time() - ts < 180 * 86400:
        return time.strftime("%d %b %H:%M", t)
    return time.strftime("%d %b %Y", t)


def mode_text(mode: int, is_dir: bool) -> str:
    bits = "".join(ch if mode & (1 << (8 - i)) else "-"
                   for i, ch in enumerate("rwxrwxrwx"))
    return ("d" if is_dir else "-") + bits


class Pane(Gtk.Box):
    """One machine at one folder."""

    def __init__(self, page, side: str, host: str, path: str = "~"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.page = page
        self.win = page.win
        self.side = side
        self.host = host
        self.path = path
        self.entries: list[files.Entry] = []
        self.loading = False
        self.add_css_class("files-pane")

        top = Gtk.Box(spacing=2)
        top.add_css_class("pane-bar")
        self.machines = list(page.machines())
        self.picker = Gtk.DropDown.new_from_strings(
            [navrail.machine_label(h) for h in self.machines])
        if host in self.machines:
            self.picker.set_selected(self.machines.index(host))
        self.picker.connect("notify::selected", lambda *_a: self._picked())
        self.picker.add_css_class("pane-machine")
        top.append(self.picker)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        top.append(spacer)
        for icon, tip, handler in (
                ("go-up-symbolic", "Up a folder (Backspace)", self.up),
                ("go-home-symbolic", "Home folder", self.go_home),
                ("view-refresh-symbolic", "Refresh (F5)", self.refresh)):
            button = Gtk.Button(icon_name=icon)
            button.set_tooltip_text(tip)
            button.set_has_frame(False)
            button.add_css_class("pane-tool")
            button.connect("clicked", lambda _b, h=handler: h())
            top.append(button)
        self.folders = Gtk.MenuButton(icon_name="user-bookmarks-symbolic")
        self.folders.set_has_frame(False)
        self.folders.add_css_class("pane-tool")
        self.folders.set_tooltip_text("The folders this machine's chats run in")
        pop = Gtk.Popover()
        pop.add_css_class("conn-menu")
        self.folders.set_popover(pop)
        self.folders.set_create_popup_func(lambda b: self._fill_folders(
            b.get_popover()))
        top.append(self.folders)
        new = Gtk.Button(icon_name="folder-new-symbolic")
        new.set_tooltip_text("New folder")
        new.set_has_frame(False)
        new.add_css_class("pane-tool")
        new.connect("clicked", lambda _b: self.new_folder())
        top.append(new)
        self.append(top)

        # Where you are, as clickable folders; the pencil (or ctrl-L) turns
        # it into a box to type a path into.
        self.where = Gtk.Stack()
        self.where.set_transition_type(Gtk.StackTransitionType.NONE)
        self.where.set_vhomogeneous(False)
        crumbs_row = Gtk.Box(spacing=0)
        crumbs_row.add_css_class("crumbs")
        crumbs_scroll = Gtk.ScrolledWindow()
        crumbs_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        crumbs_scroll.set_hexpand(True)
        self.crumbs = Gtk.Box(spacing=0)
        crumbs_scroll.set_child(self.crumbs)
        crumbs_row.append(crumbs_scroll)
        pencil = Gtk.Button(icon_name="document-edit-symbolic")
        pencil.set_has_frame(False)
        pencil.add_css_class("pane-tool")
        pencil.set_tooltip_text("Type a path (ctrl-L)")
        pencil.connect("clicked", lambda _b: self.edit_path())
        crumbs_row.append(pencil)
        self.where.add_named(crumbs_row, "crumbs")
        self.entry = Gtk.Entry()
        self.entry.add_css_class("mono")
        self.entry.add_css_class("path-entry")
        self.entry.set_text(path)
        self.entry.connect("activate", lambda e: self.go(e.get_text().strip()))
        leave = Gtk.EventControllerFocus()
        leave.connect("leave", lambda _c: self.where.set_visible_child_name(
            "crumbs"))
        self.entry.add_controller(leave)
        esc = Gtk.EventControllerKey()
        esc.connect("key-pressed", lambda _c, k, _code, _s: (
            self.where.set_visible_child_name("crumbs"), True)[-1]
            if k == Gdk.KEY_Escape else False)
        self.entry.add_controller(esc)
        self.where.add_named(self.entry, "entry")
        self.append(self.where)

        # Sortable columns: click Name, Size or Modified; folders stay first.
        self.sort_by, self.sort_desc = "name", False
        head = Gtk.Box(spacing=10)
        head.add_css_class("files-head")
        self.sort_buttons = {}
        for key, title, width in (("name", "Name", None), ("size", "Size", 70),
                                  ("mtime", "Modified", 104)):
            button = Gtk.Button()
            button.set_has_frame(False)
            button.add_css_class("sort-head")
            label = Gtk.Label(label=title, xalign=1 if key == "size" else 0)
            button.set_child(label)
            button.label = label
            button.title = title
            if width is None:
                button.set_hexpand(True)
            else:
                button.set_size_request(width, -1)
            button.connect("clicked", lambda _b, k=key: self.sort(k))
            self.sort_buttons[key] = button
            head.append(button)
        self.append(head)
        self._paint_sort()
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.list.set_activate_on_single_click(False)
        self.list.add_css_class("files-list")
        self.list.connect("row-activated", lambda _l, row: self.activate(row))
        self.list.connect("selected-rows-changed",
                          lambda _l: self.paint_status())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.list.add_controller(keys)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.list)
        self.append(scroller)
        self.status = Gtk.Label(label="", xalign=0)
        self.status.add_css_class("page-note")
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.append(self.status)

        # Drops: rows dragged from the other pane, files from the desktop.
        inner = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        inner.connect("drop", self._dropped_rows)
        self.add_controller(inner)
        outer = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        outer.connect("drop", self._dropped_files)
        self.add_controller(outer)

    # -- the rows ------------------------------------------------------------

    @staticmethod
    def _columns(values, header=False) -> Gtk.Widget:
        box = Gtk.Box(spacing=10)
        box.add_css_class("files-head" if header else "files-cells")
        widths = (None, 70, 104)
        for i, value in enumerate(values):
            label = Gtk.Label(label=value, xalign=1 if i == 1 else 0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            if i == 0:
                label.set_width_chars(10)
            if widths[i] is None:
                label.set_hexpand(True)
            else:
                label.set_size_request(widths[i], -1)
            if i == 2:
                label.add_css_class("page-note")
            box.append(label)
        return box

    def _row(self, entry: files.Entry) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.entry = entry
        box = Gtk.Box(spacing=8)
        icon = Gtk.Image.new_from_icon_name(
            "folder-symbolic" if entry.is_dir else
            "emblem-symbolic-link-symbolic" if entry.kind == "link" else
            "text-x-generic-symbolic")
        icon.set_pixel_size(14)
        box.append(icon)
        cells = self._columns((
            entry.name, "" if entry.is_dir else human_size(entry.size),
            when_text(entry.mtime)))
        cells.set_hexpand(True)
        box.append(cells)
        row.set_child(box)
        row.set_tooltip_text(f"{entry.name}\n{mode_text(entry.mode, entry.is_dir)}"
                             + ("" if entry.is_dir else
                                f"  \u00b7  {entry.size:,} bytes"))
        menu = Gtk.GestureClick()
        menu.set_button(3)
        menu.connect("pressed", lambda g, _n, x, y, r=row: self._menu(r, x, y))
        row.add_controller(menu)
        drag = Gtk.DragSource()
        drag.set_actions(Gdk.DragAction.COPY)
        drag.connect("prepare", lambda _s, _x, _y, r=row: self._drag(r))
        row.add_controller(drag)
        return row

    def sort(self, key: str) -> None:
        if self.sort_by == key:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_by, self.sort_desc = key, key != "name"
        self._paint_sort()
        self.paint()

    def _paint_sort(self) -> None:
        for key, button in self.sort_buttons.items():
            arrow = (" \u2193" if self.sort_desc else " \u2191") \
                if key == self.sort_by else ""
            button.label.set_text(button.title.upper() + arrow)

    def sorted_entries(self) -> list[files.Entry]:
        key = {"name": lambda e: e.name.casefold(),
               "size": lambda e: e.size,
               "mtime": lambda e: e.mtime}[self.sort_by]
        dirs = sorted((e for e in self.entries if e.is_dir), key=key,
                      reverse=self.sort_desc and self.sort_by != "size")
        rest = sorted((e for e in self.entries if not e.is_dir), key=key,
                      reverse=self.sort_desc)
        return dirs + rest

    def paint_crumbs(self) -> None:
        child = self.crumbs.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.crumbs.remove(child)
            child = after
        parts = [p for p in self.path.split("/") if p]
        trail = [("/", "/")]
        so_far = ""
        for part in parts:
            so_far += "/" + part
            trail.append((part, so_far))
        for i, (label, target) in enumerate(trail):
            if i > 1:
                sep = Gtk.Label(label="/")
                sep.add_css_class("crumb-sep")
                self.crumbs.append(sep)
            button = Gtk.Button(label=label)
            button.set_has_frame(False)
            button.add_css_class("crumb")
            if i == len(trail) - 1:
                button.add_css_class("here")
            button.connect("clicked", lambda _b, t=target: self.go(t))
            self.crumbs.append(button)

    def edit_path(self) -> None:
        self.entry.set_text(self.path)
        self.where.set_visible_child_name("entry")
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def selected(self) -> list[files.Entry]:
        return [r.entry for r in self.list.get_selected_rows()
                if hasattr(r, "entry")]

    def paint(self) -> None:
        child = self.list.get_first_child()
        while child is not None:
            after = child.get_next_sibling()
            self.list.remove(child)
            child = after
        hidden = self.page.show_hidden
        for entry in self.sorted_entries():
            if not hidden and entry.name.startswith(".") \
                    and entry.name not in (".env", ".htaccess"):
                continue
            self.list.append(self._row(entry))
        self.paint_status()

    def paint_status(self, note: str = "") -> None:
        picked = self.selected()
        shown = sum(1 for _ in self._rows())
        words = note or (f"{len(picked)} of {shown} selected · "
                         f"{human_size(sum(e.size for e in picked if not e.is_dir))}"
                         if picked else f"{shown} items")
        self.status.set_text(words)

    def _rows(self):
        child = self.list.get_first_child()
        while child is not None:
            if hasattr(child, "entry"):
                yield child
            child = child.get_next_sibling()

    # -- moving about ----------------------------------------------------

    def _picked(self) -> None:
        index = self.picker.get_selected()
        if 0 <= index < len(self.machines):
            host = self.machines[index]
            if host != self.host:
                self.host = host
                self.go("~")

    def go(self, path: str) -> None:
        self.path = path or "~"
        self.refresh()

    def up(self) -> None:
        if self.path not in ("/", "~"):
            self.go(files.parent(self.path))
        elif self.path == "~":
            run(lambda: files.home(self.host),
                lambda got: self.go(files.parent(got)) if isinstance(got, str)
                else None)

    def go_home(self) -> None:
        self.go("~")

    def refresh(self) -> None:
        """Read the folder again. Asked again while a read is out, the newest
        ask wins: the old answer is dropped and the new one goes out."""
        self.generation = getattr(self, "generation", 0) + 1
        mine = self.generation
        self.loading = True
        self.paint_status("Reading…")
        host, path = self.host, self.path

        def done(got):
            if mine != self.generation:
                return              # overtaken by a newer read
            self.loading = False
            if isinstance(got, Exception):
                self.paint_status(str(got))
                return
            cwd, entries, more = got
            self.path = cwd
            self.entry.set_text(cwd)
            self.where.set_visible_child_name("crumbs")
            self.paint_crumbs()
            self.entries = entries
            self.paint()
            if more:
                self.paint_status(f"Showing the first {files.MAX_ENTRIES}")
        run(lambda: files.listdir(host, path), done)

    def activate(self, row) -> None:
        entry = getattr(row, "entry", None)
        if entry is None:
            return
        if entry.is_dir:
            self.go(files.join(self.path, entry.name))
        else:
            self.page.open_file(self, entry)

    def _key(self, _ctl, keyval, _code, state) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if keyval == Gdk.KEY_BackSpace:
            self.up()
            return True
        if keyval == Gdk.KEY_Delete:
            self.page.delete(self)
            return True
        if keyval == Gdk.KEY_F2:
            self.page.rename(self)
            return True
        if keyval == Gdk.KEY_F5:
            self.refresh()
            return True
        if ctrl and keyval in (Gdk.KEY_l, Gdk.KEY_L):
            self.edit_path()
            return True
        if ctrl and keyval in (Gdk.KEY_a, Gdk.KEY_A):
            self.list.select_all()
            return True
        return False

    def _fill_folders(self, pop: Gtk.Popover) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1,
                      margin_top=6, margin_bottom=6, margin_start=6,
                      margin_end=6)
        seen = []
        for chat in self.win.chats:
            if chat.host == self.host and chat.path and chat.path not in seen:
                seen.append(chat.path)
        for path in ["~"] + seen[:20]:
            button = Gtk.Button(label=path)
            button.set_has_frame(False)
            button.add_css_class("menu-item")
            button.get_child().set_xalign(0)
            button.connect("clicked", lambda _b, p=path: (pop.popdown(),
                                                          self.go(p)))
            box.append(button)
        pop.set_child(box)

    # -- menus and drags ---------------------------------------------------

    def _menu(self, row, x, y) -> None:
        if not row.is_selected():
            self.list.unselect_all()
            self.list.select_row(row)
        entry = row.entry
        other = self.page.other(self)
        arrow = "→" if self.side == "left" else "←"
        items = [
            ("Open" if entry.is_dir else
             "Edit" if not hosts.is_local(self.host) else "Open",
             lambda: self.activate(row)),
            (f"Copy to {navrail.machine_label(other.host)} {arrow}",
             lambda: self.page.copy_across(self)),
            ("Rename…", lambda: self.page.rename(self)),
            ("Permissions…", lambda: self.page.permissions(self)),
            ("Copy path", lambda: self.page.copy_path(self)),
            ("Send path to a chat", lambda: self.page.send_to_chat(self)),
            ("New folder…", self.new_folder),
            ("Delete…", lambda: self.page.delete(self)),
        ]
        pop = Gtk.Popover()
        pop.add_css_class("conn-menu")
        pop.set_has_arrow(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1,
                      margin_top=4, margin_bottom=4)
        for label, action in items:
            button = Gtk.Button(label=label)
            button.set_has_frame(False)
            button.add_css_class("menu-item")
            button.get_child().set_xalign(0)
            button.connect("clicked", lambda _b, a=action: (pop.popdown(),
                                                             a()))
            box.append(button)
        pop.set_child(box)
        pop.set_parent(row)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(
            lambda: (p.unparent(), False)[-1]))
        pop.popup()

    def _drag(self, row):
        if not row.is_selected():
            self.list.unselect_all()
            self.list.select_row(row)
        names = [e.name for e in self.selected()]
        payload = DRAG_MARK + self.side + "\n" + "\n".join(names)
        return Gdk.ContentProvider.new_for_value(payload)

    def _dropped_rows(self, _target, value, _x, _y) -> bool:
        if not isinstance(value, str) or not value.startswith(DRAG_MARK):
            return False
        lines = value[len(DRAG_MARK):].split("\n")
        side, names = lines[0], [n for n in lines[1:] if n]
        src = self.page.panes.get(side)
        if src is None or src is self or not names:
            return False
        self.page.copy(src, names, self)
        return True

    def _dropped_files(self, _target, value, _x, _y) -> bool:
        paths = [f.get_path() for f in value.get_files() if f.get_path()]
        if not paths:
            return False
        groups: dict[str, list[str]] = {}
        for p in paths:
            folder, _, name = p.rstrip("/").rpartition("/")
            groups.setdefault(folder or "/", []).append(name)
        for folder, names in groups.items():
            self.page.start_copy("local", folder, names, self.host, self.path,
                                 then=self)
        return True

    def new_folder(self) -> None:
        def done(values):
            name = values["Name"].strip()
            run(lambda: files.mkdir(self.host, self.path, name),
                lambda got: self.win.notice(str(got)) if isinstance(
                    got, Exception) else self.refresh())
        self.win.ask("New folder", [("Name", "")], done,
                     heading=f"{navrail.machine_label(self.host)}:{self.path}",
                     lead="In")


class Transfer(Gtk.Box):
    """One copy in the queue: what, where, how far, and a cancel."""

    def __init__(self, label: str):
        super().__init__(spacing=10)
        self.add_css_class("transfer")
        self.cancel = threading.Event()
        self.text = Gtk.Label(label=label, xalign=0, hexpand=True)
        self.text.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.append(self.text)
        self.bar = Gtk.ProgressBar()
        self.bar.set_size_request(160, -1)
        self.bar.set_valign(Gtk.Align.CENTER)
        self.append(self.bar)
        self.meta = Gtk.Label(label="starting…")
        self.meta.add_css_class("page-note")
        self.meta.set_size_request(150, -1)
        self.meta.set_xalign(1)
        self.append(self.meta)
        self.stop = Gtk.Button(icon_name="window-close-symbolic")
        self.stop.set_has_frame(False)
        self.stop.set_tooltip_text("Cancel")
        self.stop.connect("clicked", lambda _b: self.cancel.set())
        self.append(self.stop)
        self.total = 0
        self.started = time.monotonic()

    def progress(self, moved: int) -> None:
        took = max(time.monotonic() - self.started, 0.1)
        rate = moved / took
        if self.total:
            self.bar.set_fraction(min(1.0, moved / self.total))
        else:
            self.bar.pulse()
        self.meta.set_text(f"{human_size(moved)}"
                           + (f" of {human_size(self.total)}" if self.total
                              else "") + f" · {human_size(int(rate))}/s")

    def finish(self, error: str = "") -> None:
        self.stop.set_visible(False)
        if error:
            self.meta.set_text(error)
            self.add_css_class("failed")
        else:
            self.bar.set_fraction(1.0)
            self.meta.set_text(self.meta.get_text().split(" · ")[0]
                               + " · done")


class FilesPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win = win
        self.add_css_class("page")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.show_hidden = HIDDEN_STATE.exists()
        self.editors: dict[tuple, tuple] = {}

        head = Gtk.Box(spacing=10, margin_top=14, margin_start=18,
                       margin_end=18)
        title = Gtk.Label(label="Files", xalign=0, hexpand=True)
        title.add_css_class("page-title")
        head.append(title)
        hidden = Gtk.CheckButton(label="Hidden files")
        hidden.set_active(self.show_hidden)
        hidden.connect("toggled", lambda b: self._hidden(b.get_active()))
        head.append(hidden)
        self.append(head)

        body = Gtk.Box(spacing=6, margin_start=18, margin_end=18,
                       margin_top=10)
        body.set_vexpand(True)
        server = self.default_server()
        self.left = Pane(self, "left", hosts.LOCAL, "~")
        self.right = Pane(self, "right", server, "~")
        self.panes = {"left": self.left, "right": self.right}
        self.left.set_hexpand(True)
        self.right.set_hexpand(True)
        body.append(self.left)
        middle = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        middle.set_valign(Gtk.Align.CENTER)
        for icon, tip, src in (("go-next-symbolic", "Copy the selected "
                                "files to the right", self.left),
                               ("go-previous-symbolic", "Copy the selected "
                                "files to the left", self.right)):
            button = Gtk.Button(icon_name=icon)
            button.add_css_class("copy-arrow")
            button.set_tooltip_text(tip)
            button.connect("clicked", lambda _b, s=src: self.copy_across(s))
            middle.append(button)
        body.append(middle)
        body.append(self.right)
        self.append(body)

        self.queue_head = Gtk.Label(label="TRANSFERS", xalign=0,
                                    margin_start=18, margin_top=8)
        self.queue_head.add_css_class("rail-head")
        self.queue_head.set_visible(False)
        self.append(self.queue_head)
        self.queue = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                             margin_start=18, margin_end=18, margin_bottom=12)
        self.append(self.queue)
        self.started = False

    def machines(self):
        order = list(self.win.order)
        local = [h for h in order if hosts.is_local(h)] or [hosts.LOCAL]
        rest = [h for h in order if not hosts.is_local(h)
                and not self.win.host_dark(h)]
        return local + rest

    def default_server(self) -> str:
        chat = self.win.chat_index.get(self.win.visible_chat() or "")
        if chat is not None and not hosts.is_local(chat.host):
            return chat.host
        servers = [h for h in self.machines() if not hosts.is_local(h)]
        return navrail.GATEWAY if navrail.GATEWAY in servers else \
            (servers[0] if servers else hosts.LOCAL)

    def refresh(self) -> None:
        if not self.started:
            self.started = True
            self.left.refresh()
            self.right.refresh()

    def show_at(self, host: str, path: str = "~") -> None:
        pane = self.right
        if host in pane.machines:
            pane.picker.set_selected(pane.machines.index(host))
        pane.host = host
        self.started = True
        pane.go(path or "~")
        if self.left.entries == [] and not self.left.loading:
            self.left.refresh()

    def other(self, pane: Pane) -> Pane:
        return self.right if pane is self.left else self.left

    def _hidden(self, on: bool) -> None:
        self.show_hidden = on
        try:
            if on:
                HIDDEN_STATE.parent.mkdir(parents=True, exist_ok=True)
                HIDDEN_STATE.touch()
            else:
                HIDDEN_STATE.unlink(missing_ok=True)
        except OSError:
            pass
        self.left.paint()
        self.right.paint()

    # -- copying ---------------------------------------------------------

    def copy_across(self, src: Pane) -> None:
        names = [e.name for e in src.selected()]
        if not names:
            self.win.notice("Select something to copy first")
            return
        self.copy(src, names, self.other(src))

    def copy(self, src: Pane, names: list[str], dst: Pane) -> None:
        if src.host == dst.host and src.path == dst.path:
            self.win.notice("That's the same folder")
            return
        host, folder = dst.host, dst.path

        def checked(got):
            if isinstance(got, Exception):
                self.win.notice(str(got))
                return
            go = lambda *_a: self.start_copy(src.host, src.path, names,
                                             host, folder, then=dst)
            if not got:
                go()
                return
            listed = ", ".join(got[:4]) + (f" and {len(got) - 4} more"
                                           if len(got) > 4 else "")
            self.win.ask("Replace?", [], go, allow_empty=True,
                         heading=f"{navrail.machine_label(host)}:{folder}",
                         lead="Already in",
                         hint=f"{listed} -- copying replaces "
                              f"{'it' if len(got) == 1 else 'them'}.")
        run(lambda: files.exists(host, folder, names), checked)

    def start_copy(self, src_host: str, src_folder: str, names: list[str],
                   dst_host: str, dst_folder: str, then: Pane | None = None
                   ) -> Transfer:
        what = names[0] if len(names) == 1 else f"{len(names)} items"
        label = (f"{what}  {navrail.machine_label(src_host)} → "
                 f"{navrail.machine_label(dst_host)}:{dst_folder}")
        transfer = Transfer(label)
        self.queue.prepend(transfer)
        self.queue_head.set_visible(True)
        connlog.event(f"files: copy {len(names)} item(s) {src_host} -> "
                      f"{dst_host}")

        def work():
            transfer.total = files.size_of(
                src_host, [files.join(src_folder, n) for n in names])
            return files.copy(
                src_host, src_folder, names, dst_host, dst_folder,
                progress=lambda m: GLib.idle_add(
                    lambda: (transfer.progress(m), False)[-1]),
                cancel=transfer.cancel)

        def done(got):
            if isinstance(got, Exception):
                transfer.finish("cancelled" if isinstance(got, files.Cancelled)
                                else str(got))
            else:
                transfer.finish()
            if then is not None and then.host == dst_host:
                then.refresh()
        run(work, done)
        return transfer

    # -- the rest ----------------------------------------------------------

    def rename(self, pane: Pane) -> None:
        picked = pane.selected()
        if len(picked) != 1:
            self.win.notice("Pick one thing to rename")
            return
        old = picked[0].name

        def done(values):
            new = values["Name"].strip()
            if new and new != old:
                run(lambda: files.rename(pane.host, pane.path, old, new),
                    lambda got: self.win.notice(str(got)) if isinstance(
                        got, Exception) else pane.refresh())
        self.win.ask("Rename", [("Name", old)], done,
                     heading=f"{navrail.machine_label(pane.host)}:{pane.path}",
                     lead="In")

    def delete(self, pane: Pane) -> None:
        picked = pane.selected()
        if not picked:
            return
        names = [e.name for e in picked]
        folders = sum(1 for e in picked if e.is_dir)
        listed = ", ".join(names[:5]) + (f" and {len(names) - 5} more"
                                         if len(names) > 5 else "")

        def done(_values):
            connlog.event(f"files: delete {len(names)} item(s) on {pane.host}")
            run(lambda: files.delete(pane.host, pane.path, names),
                lambda got: self.win.notice(str(got)) if isinstance(
                    got, Exception) else pane.refresh())
        self.win.ask("Delete", [], done, allow_empty=True,
                     heading=f"{navrail.machine_label(pane.host)}:{pane.path}",
                     lead="Delete from",
                     hint=f"{listed}"
                          + (f" -- {folders} folder{'s' if folders != 1 else ''}"
                             " and everything in them" if folders else "")
                          + ". This can't be undone.")

    def permissions(self, pane: Pane) -> None:
        picked = pane.selected()
        if not picked:
            return
        names = [e.name for e in picked]

        def done(values):
            text = values["Mode"].strip()
            try:
                mode = int(text, 8)
                if not 0 <= mode <= 0o7777:
                    raise ValueError
            except ValueError:
                self.win.notice("Permissions as octal, e.g. 644 or 755")
                return
            run(lambda: files.chmod(pane.host, pane.path, names, mode),
                lambda got: self.win.notice(str(got)) if isinstance(
                    got, Exception) else pane.refresh())
        self.win.ask("Permissions", [("Mode", f"{picked[0].mode:o}")], done,
                     heading=", ".join(names[:3]), lead="Set",
                     hint="Octal: 644 for files, 755 for folders and scripts, "
                          "600 for secrets.")

    def copy_path(self, pane: Pane) -> None:
        paths = [files.join(pane.path, e.name) for e in pane.selected()]
        if paths:
            self.win.get_clipboard().set(" ".join(paths))
            self.win.notice(f"Copied {len(paths)} path"
                            f"{'s' if len(paths) != 1 else ''}")

    def send_to_chat(self, pane: Pane) -> None:
        """Into the reply box of a chat on the same machine: the one showing
        if it is, else the one opened most recently."""
        paths = [files.join(pane.path, e.name) for e in pane.selected()]
        if not paths:
            return
        views = [v for (h, _n), v in self.win.open.items()
                 if h == pane.host and getattr(v, "chrome", None) is not None]
        if not views:
            self.win.notice(f"Open a chat on {navrail.machine_label(pane.host)}"
                            " first")
            return
        view = views[-1]
        buf = view.chrome.reply_view.get_buffer()
        buf.insert(buf.get_end_iter(), " ".join(paths) + " ")
        self.win.show(view)

    def open_file(self, pane: Pane, entry: files.Entry) -> None:
        if hosts.is_local(pane.host):
            path = files.join(pane.path, entry.name)
            try:
                subprocess.Popen(files.editor_argv(path),
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            except OSError as exc:
                self.win.notice(str(exc))
            return
        key = (pane.host, pane.path, entry.name)
        if key in self.editors:
            editor = self.editors[key][0]
            self._launch(editor.local)
            return
        editor = files.Editor(pane.host, pane.path, entry.name)
        self.win.notice(f"Opening {entry.name} from "
                        f"{navrail.machine_label(pane.host)}…")

        def fetched(got):
            if isinstance(got, Exception):
                self.win.notice(f"Couldn't open {entry.name}: {got}")
                return
            monitor = Gio.File.new_for_path(str(got)).monitor_file(
                Gio.FileMonitorFlags.WATCH_MOVES, None)
            monitor.connect("changed", lambda *_a, e=editor: self._saved(e))
            self.editors[key] = (editor, monitor)
            self._launch(got)
            self.win.notice(f"Editing {entry.name} -- every save goes back "
                            f"to {navrail.machine_label(pane.host)}")
        run(editor.fetch, fetched)

    def _launch(self, path) -> None:
        try:
            subprocess.Popen(files.editor_argv(str(path)),
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            self.win.notice(str(exc))

    def _saved(self, editor: files.Editor) -> None:
        # Editors save in bursts (write, rename, chmod): settle, then push.
        if getattr(editor, "pending", False):
            return
        editor.pending = True

        def push():
            editor.pending = False
            if not editor.changed():
                return False
            run(editor.push, lambda got: self.win.notice(
                f"Not saved to {editor.host}: {got}" if isinstance(
                    got, Exception) else
                f"Saved {editor.name} to {navrail.machine_label(editor.host)}"))
            return False
        GLib.timeout_add(400, push)
