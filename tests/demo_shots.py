"""Screenshots of the window filled with made-up servers and chats.

Not a test: a way to look at the layout without a real fleet. Nothing leaves
this machine -- the hosts are never connected to (the probe, sweep and stream
are stubbed), the state files point at a temp directory, and notifications
are swallowed.

    GDK_BACKEND=broadway BROADWAY_DISPLAY=:7 python3 tests/demo_shots.py OUTDIR [step...]

Each step is a function below; with none given, all of them run. A PNG per
step lands in OUTDIR.
"""

from __future__ import annotations

import os
import faulthandler
faulthandler.dump_traceback_later(35, exit=True)
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CONN_NO_WATCH", "1")
os.environ["CONN_NO_RETITLE"] = "1"
os.environ.pop("CONN_CHANNEL", None)

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/conn-shots")
STEPS = sys.argv[2:]

keep = tempfile.TemporaryDirectory(prefix="conn-demo-", ignore_cleanup_errors=True)
STATE = Path(keep.name)
HOSTS = ["mini", "acme-dev", "acme-app", "acme-data",
         "acme-reports", "atlas", "widgets-new", "widgets-scripts",
         "convert-www", "convert-status", "lab.example.com",
         "lab-ubuntu", "pi-2", "pi-1"]
(STATE / "config").write_text("".join(
    f"Host {h}\n  HostName 127.0.0.9\n  Port 9\n\n" for h in HOSTS))
os.environ["CONN_SSH_CONFIG"] = str(STATE / "config")
(STATE / "projects.toml").write_text('''
[acme]
name = "Acme"
servers = { "acme-app" = "~", "acme-dev" = "~", "acme-data" = "~", "acme-reports" = "~" }
[atlas]
name = "Atlas"
servers = { "atlas" = "~" }
[widgets]
name = "Widgets"
servers = { "widgets-new" = "~", "widgets-scripts" = "~" }
[orbit]
name = "Orbit"
servers = { "convert-www" = "~", "convert-status" = "~" }
[personal]
name = "Personal"
servers = { "local" = "~", "mini" = "~", "pi-1" = "~", "pi-2" = "~", "lab.example.com" = "~", "lab-ubuntu" = "~" }
''')

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Vte", "3.91")
from gi.repository import GLib, Gtk  # noqa: E402

import agent_state as A  # noqa: E402
import chats  # noqa: E402
import gui  # noqa: E402
import hosts  # noqa: E402

gui.STARS_STATE = STATE / "starred"
gui.ORDER_STATE = STATE / "order"
gui.ZOOM_STATE = STATE / "zoom"
gui.EXPANDED_STATE = STATE / "expanded"
hosts.MNT_ROOT = STATE / "mnt"
chats.FILTERS_STATE = STATE / "filters.json"
chats.PROJECTS_FILE = STATE / "projects.toml"
chats.SEEN_STATE = STATE / "seen.json"
chats.KNOWN_STATE = STATE / "known-chats.json"
import navrail  # noqa: E402
navrail.EXPANDED_STATE = STATE / "rail.json"
gui.CHAT_MODE_STATE = STATE / "chat-mode"
import filespage  # noqa: E402
filespage.HIDDEN_STATE = STATE / "files-show-hidden"
hosts.set_chat_option = lambda *a: None
# Never reach out: no probe, no sweep, no stream.
gui.Conn.connect_hosts = lambda self, force=False: None
gui.Conn.sweep = lambda self, force=False: None
gui.Conn.start_stream = lambda self, host: None
gui.Conn.check_agent = lambda self: None
# Views that never attach (no tmux or ssh behind them), and a made-up
# transcript for the conversation.
gui.Session._spawn = lambda self: None
import conversation  # noqa: E402
import transcript  # noqa: E402
conversation.git_context = lambda host, path, timeout=15: {
    "branch": "feature/field-labels", "added": 42, "removed": 7}
HISTORY = [
    {"role": "you", "text": "Can you check the field labels change didn't break the calendar tests before I push?", "at": time.time() - 900},
    {"role": "claude", "text": "The label change touches three Blade views and the CalendarField model. I'll do a dry-run migration and run just the calendar tests.\n\n```\nphp artisan migrate --pretend\nphp artisan test --filter=Calendar\n```", "at": time.time() - 720},
    {"role": "claude", "text": "## Rachel's licence\nHer licence is **still valid** -- the problem is `activations`:\n\n- **RJ-PC** activated 2016, gone\n- **TABLET** activated 2016, gone\n- [x] cleared both\n\n| Machine | Since | Status |\n|---|---|---|\n| RJ-PC | 2016 | cleared |\n| TABLET | 2016 | cleared |\n\n> She can activate on the new PC now.\n\nDraft reply is in [the ticket](https://example.com/t/123).", "at": time.time() - 60},
    {"role": "claude", "text": "Three destinations, in `src/analytics/README.md`:\n\n| | Needs | Trade |\n|---|---|---|\n| **Acme adds an endpoint** | their build time | no CSP change, data stays with them, but you wait on their sprint |\n| **Our own collector** | a box, a CSP line, backups | fast, full control, one more thing to run and patch |\n| **A vendor** | account, region choice, retention setting, CSP line | dashboards free; new data processor in the privacy policy |\n\nTurning any of them on is **one line in `main.tsx` plus one CSP host**.", "at": time.time() - 30},
]
import health  # noqa: E402
import usage  # noqa: E402
health.check = lambda host, timeout=20: {
    "os": "Ubuntu 24.04.5 LTS", "disk_pct": 87 if host == "mini" else 41,
    "disk_free_kb": 29_000_000, "load1": 0.4, "cpus": 4, "uptime_s": 400000,
    "claude": "2.1.318" if host.startswith("acme") else "2.1.332",
    "claude_account": "Acme Corp" if host.startswith("acme") else "ojm1",
    "tmux": "3.4", "tmux_mouse": "off" if host == "mini" else "on",
    "tmux_history": 2000, "host": host, "rtt_ms": 120}
health.route = lambda host, gateway=None, timeout=15: [("mini", 38.0, None), (host, 82.0, None)]
usage.read = lambda host, timeout=15: (usage.Usage(
    account="Acme Corp" if host.startswith("acme") else "ojm1",
    five_pct=87.0 if host.startswith("acme") else 42.0, five_resets=int(time.time()) + 2040,
    week_pct=71.0 if host.startswith("acme") else 59.0, week_resets=int(time.time()) + 300000,
    at=int(time.time()) - 120, host=host) if host in ("acme-dev", "local") else None)
transcript.fetch = lambda host, session, timeout=0: transcript.Reply(
    text="x", history=list(HISTORY))

NOW = int(time.time())


def sess(name, state, title, ago, preview="", starred=False, path="~"):
    return {"name": name, "created": NOW - ago - 3600, "activity": NOW - ago,
            "pane_title": f"✳ {title}", "path": path,
            "options": {"last_event": str(NOW - ago),
                        **({"starred": "1"} if starred else {})},
            "agent": {"state": state, "preview": preview}}


PROMPT = ("● I'll run the calendar tests now.\n\n"
          "╭──────────────────────────────────────────────╮\n│ Bash command\n│\n"
          "│ php artisan migrate --pretend && php artisan test --filter=Calendar\n│\n"
          "│ Do you want to proceed?\n│ ❯ 1. Yes\n"
          "│   2. Yes, and don't ask again for php artisan test commands\n"
          "│   3. No, and tell Claude what to do differently (esc)\n"
          "╰──────────────────────────────────────────────╯")


def shell(name="shell"):
    return {"name": name, "created": NOW - 9000, "activity": NOW - 9000,
            "pane_title": "", "path": "~", "options": {},
            "agent": {"state": A.SHELL, "preview": ""}}


FLEET = {
    "local": [sess("conn", A.WORKING, "Conn", 40, "Building the machines column"),
              sess("postbox", A.READY, "Site SEO", 14 * 60, "Pushed the brand fixes; 3 pages left"),
              sess("site", A.READY, "Widgets site", 2 * 3600, "All 38 redirects return 301"),
              sess("my-server", A.READY, "Cafe site", 5 * 3600, "Menu page updated"),
              shell()],
    "mini": [sess("ios", A.READY, "iOS build", 2 * 86400, "Build succeeded"), shell()],
    "acme-dev": [dict(sess("cal-dev", A.NEEDS_YOU, "Cal Dev", 6 * 60, "Wants to run php artisan test --filter=Calendar"), screen=PROMPT), shell()],
    "acme-app": [sess("tsw", A.NEEDS_YOU, "Acme Support Widget", 22 * 60, "Rotate the Copilot secret or keep the old one?")],
    "acme-data": [sess("central-shades", A.READY, "Northside import", 9 * 3600, "Import finished: 4,212 rows")],
    "acme-reports": [],
    "atlas": [sess("go-live", A.NEEDS_YOU, "Atlas Print", 58 * 60, "Wants to edit checkout.blade.php")],
    "widgets-new": [sess("licensing", A.WORKING, "Widgets Licensing", 20, "Reading the licence table for RJ-PC"),
                      sess("health", A.READY, "Site health checks", 26 * 3600, "All 38 redirects return 301", starred=True)],
    "widgets-scripts": [],
    "convert-www": [sess("health", A.WORKING, "Orbit health", 3 * 60, "Running disk usage")],
    "convert-status": [sess("pdf", A.READY, "Convert webpage to PDF", 10 * 86400, "Inkwell PHP 8.3 notes")],
    "lab.example.com": [sess("building-replacement-ahrefs", A.READY, "Rank tracker", 4 * 86400, "Crawl queue working", starred=True)],
    "lab-ubuntu": [],
    "pi-2": [],
    "pi-1": [],
}


def fill(window, gate_down=False):
    window.order = ["local"] + HOSTS
    for host in window.order:
        down = host == "pi-1" or (gate_down and host not in ("local",))
        window.rows[host] = {
            "state": "down" if down else "up",
            "sessions": [] if down else FLEET.get(host, []),
            "home": "/home/you", "uptime": "41 days" if host == "mini" else "12 days",
            "disk": "81%" if host == "convert-www" else "40%",
            "error": "connect timed out" if down else "",
            "target": f"you@{host}"}
    window.projects = chats.load_projects(chats.PROJECTS_FILE)
    window._tile_style()
    window.shape = []
    window.render()


def shot(window, path: Path) -> None:
    """The window as it is drawn now, to a PNG."""
    for _ in range(30):
        GLib.MainContext.default().iteration(False)
    paintable = Gtk.WidgetPaintable.new(window)
    w, h = window.get_width(), window.get_height()
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, w, h)
    node = snap.to_node()
    tries = 0
    while node is None and tries < 10:
        window.queue_draw()
        pump(0.2)
        snap = Gtk.Snapshot()
        paintable.snapshot(snap, w, h)
        node = snap.to_node()
        tries += 1
    texture = window.get_renderer().render_texture(node, None)
    texture.save_to_png(str(path))
    print("wrote", path)


def pump(seconds=0.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)


def step_inbox(window):
    fill(window)
    window.nav_go("inbox")


def step_machine(window):
    fill(window)
    window.nav_go("machine", "widgets-new")


def step_project(window):
    fill(window)
    window.nav_go("project", "acme")


def step_minidown(window):
    fill(window, gate_down=True)
    window.nav_go("inbox")


def step_servers(window):
    fill(window)
    window.read_usage()
    pump(0.5)
    window.nav_go("servers")


def step_files(window):
    import files as F
    import tempfile, os
    fill(window)
    d = tempfile.mkdtemp(prefix="conn-files-demo-")
    for n in ("site", "logs", "backups"):
        os.makedirs(os.path.join(d, n))
    for n, size in (("composer.json", 2100), (".env", 812), ("README.md", 5400), ("deploy.sh", 900)):
        open(os.path.join(d, n), "w").write("x" * size)
    real = F._argv
    F._argv = lambda host, cmd: ["env", f"HOME={d}", "sh", "-c", cmd] if host != "local" else real(host, cmd)
    window.open_files("widgets-new", "~")
    pump(1.5)
    page = window.pages["files"]
    page.right.list.select_row(page.right.list.get_row_at_index(4))
    t = page.start_copy("widgets-new", d, ["site"], "local", "/tmp/claude-1000/conn-files-demo-copy")
    pump(1.0)


def step_keys(window):
    fill(window)
    window.nav_go("keys")


def step_chat(window):
    fill(window)
    window.nav_go("inbox")
    window.open_session("widgets-new", "licensing")
    pump(1.0)
    view = window.open[("widgets-new", "licensing")]
    item = view.conv.add_pending("also check her TABLET activation")
    item["state"] = "queued"
    view.conv.draw()
    pump(0.5)


def step_clicks(window):
    """Time clicks on chats in the column."""
    fill(window)
    window.nav_go("inbox")
    import cProfile, pstats, io
    for host, name in [("local", "conn"), ("local", "my-server"), ("local", "conn"), ("widgets-new", "licensing")]:
        t = time.perf_counter()
        pr = cProfile.Profile(); pr.enable()
        window.open_session(host, name)
        pr.disable()
        t1 = time.perf_counter()
        pump(0.05)
        print(f"open {host}/{name}: {1000*(t1-t):.0f} ms (+pump)")
        if name == "my-server":
            s = io.StringIO(); pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(14); print(s.getvalue()[:2500])
    t = time.perf_counter(); window.render(); print(f"render: {1000*(time.perf_counter()-t):.0f} ms")
    t = time.perf_counter(); window.rail.shape = None; window.rail.paint(); print(f"rail paint (rebuild): {1000*(time.perf_counter()-t):.0f} ms")


ALL = [n[5:] for n in dict(globals()) if n.startswith("step_")]


class App(Gtk.Application):
    def do_activate(self):
        window = gui.Conn(self)
        window.notify = lambda *a, **k: None
        window.get_application().send_notification = lambda *a, **k: None
        window.set_default_size(1500, 900)
        window.present()
        OUT.mkdir(parents=True, exist_ok=True)

        def go():
            try:
                for name in STEPS or ALL:
                    globals()["step_" + name](window)
                    pump(0.6)
                    shot(window, OUT / f"{name}.png")
            except Exception:
                traceback.print_exc()
            finally:
                for s in list(window.open.values()):
                    window.close_session(s)
                self.quit()
            return False
        GLib.timeout_add(800, go)


if __name__ == "__main__":
    App(application_id="org.omarchy.conn.demo").run(None)
    keep.cleanup()

