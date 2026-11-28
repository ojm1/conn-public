"""Files and images into a chat: pasted, or dropped on it.

Claude Code reads a file it is given the path of. A chat on this laptop
could be handed any local path, but most chats run on a server, where a path
on this laptop means nothing -- and Claude Code's own image paste reads the
clipboard of the machine it runs on, which for a remote chat is not yours.
So whatever you paste or drop goes up to the chat's server first, into
~/.conn/uploads (the same place the phone's uploads go, written the same way:
agent_api.Actions.upload_file, one ssh with the file inside the script), and
the path it landed at is what goes into the message.

    from_clipboard(clipboard, done)   done([(bytes, name)]) or done(None)
                                      when the clipboard holds no file/image
    from_files(gio_files)             [(bytes, name)] for dropped files
    upload(host, items)               [path on host], blocking
"""

from __future__ import annotations

import time
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib  # noqa: E402

# Bigger than the phone's 10 MB: this is a desktop on a decent link, and a
# log or a PDF is often past 10 MB. Base64 inside an ssh script, so not
# unbounded either.
MAX_BYTES = 40 * 1024 * 1024


class AttachError(RuntimeError):
    pass


def has_attachable(clipboard: Gdk.Clipboard) -> bool:
    """Whether the clipboard holds files or an image rather than text."""
    formats = clipboard.get_formats()
    if formats.contain_gtype(Gdk.FileList.__gtype__):
        return True
    if formats.contain_gtype(Gdk.Texture.__gtype__):
        return True
    return any(formats.contain_mime_type(m) for m in
               ("image/png", "image/jpeg", "image/webp", "image/gif"))


def from_files(files) -> list[tuple[bytes, str]]:
    """Local files as (bytes, name). Folders and the too-large are left
    out rather than failing the rest."""
    items = []
    for f in files:
        path = f.get_path() if hasattr(f, "get_path") else str(f)
        if not path:
            continue
        p = Path(path)
        try:
            if not p.is_file() or p.stat().st_size > MAX_BYTES:
                continue
            items.append((p.read_bytes(), p.name))
        except OSError:
            continue
    return items


def from_clipboard(clipboard: Gdk.Clipboard, done) -> bool:
    """Read files or an image off the clipboard, asynchronously, and hand
    them to done(). False (and done is never called) when there is nothing
    of the kind -- a plain text paste is then left to the widget."""
    formats = clipboard.get_formats()
    if formats.contain_gtype(Gdk.FileList.__gtype__):
        def got_files(cb, result):
            try:
                value = cb.read_value_finish(result)
                files = value.get_files() if value is not None else []
            except GLib.Error:
                files = []
            done(from_files(files))
        clipboard.read_value_async(Gdk.FileList.__gtype__,
                                   GLib.PRIORITY_DEFAULT, None, got_files)
        return True
    if has_attachable(clipboard):
        def got_texture(cb, result):
            try:
                texture = cb.read_texture_finish(result)
            except GLib.Error:
                texture = None
            if texture is None:
                done([])
                return
            data = texture.save_to_png_bytes().get_data()
            done([(bytes(data),
                   f"pasted-{time.strftime('%Y%m%d-%H%M%S')}.png")])
        clipboard.read_texture_async(None, got_texture)
        return True
    return False


def upload(host: str, items: list[tuple[bytes, str]]) -> list[str]:
    """Each item saved on `host` in ~/.conn/uploads; the paths, in order.
    Blocking (one ssh per file), so never on the main loop."""
    import agent_api
    paths = []
    for data, name in items:
        if len(data) > MAX_BYTES:
            raise AttachError(f"{name} is over {MAX_BYTES // 2**20} MB")
        try:
            paths.append(agent_api.Actions.upload_file(None, host, data, name))
        except agent_api.ApiError as exc:
            raise AttachError(str(exc)) from None
    return paths
