"""Themes as one file, to give away and to receive.

A .onigiri file is a zip with theme.toml and, if the theme has one, wallpaper.jpg or wallpaper.png. Nothing else is ever
in there. A file from the internet is treated as hostile until shown otherwise:

  * Nothing is unpacked to disk. The two members are read into memory by name, and reading stops at a limit, whatever
    size the zip claims.
  * theme.toml goes through theme.parse like every theme. Unknown settings are dropped, and so are all file paths: they
    would point into your home folder.
  * The wallpaper is decoded and encoded again. Checking alone would do for Pillow, but the picture is later opened by the
    wallpaper program, the bar and the lock screen, each with a decoder of its own. They get to see our file, not theirs.
  * Hotkeys that start programs are taken out unless you ask for them, because a hotkey is the one setting that runs code.

Exporting is careful the other way round: no paths, no photo metadata, nothing that mentions your home folder or your user name,
except for the names that you gave the theme and yourself as its author.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import struct
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from onigiri import color, fsio, images, schema
from onigiri.ctx import Ctx
from onigiri.errors import ThemeError
from onigiri.theme import MAX_THEME, Library, Theme, dump, parse, slugify

SUFFIX = ".onigiri"
MAX_SHARED = images.MAX_FILE + 1024 * 1024
THEME = "theme.toml"
WALLPAPERS = frozenset(f"wallpaper.{ending}" for ending in ("jpg", "jpeg", "png", "webp", "avif", "bmp", "gif"))


@dataclass(frozen=True)
class Incoming:
    """What is in a shared file. Looking at it is safe: .theme has no paths and no hotkeys that start programs."""

    theme: Theme  # .warnings says what was dropped
    commands: dict[str, str]  # the hotkeys that were taken out, combo -> action
    wallpaper: bytes | None = None  # a clean copy, not the bytes from the file
    wallpaper_name: str = ""  # "wallpaper.jpg"
    care: tuple[str, ...] = ()  # what one would want to know before using it: text that cannot be read, hotkeys that are gone


# ---- giving
def _personal(text: str, home: str) -> bool:
    """Does it mention your home folder or your user name? /run/media/alice, ssh alice@work, -l alice"""
    return home in text or bool(re.search(rf"(?<![\w-]){re.escape(Path(home).name)}(?![\w-])", text, re.I))


def _without_personal(values: dict[str, Any], home: str) -> dict[str, Any]:
    """Paths mean nothing on another machine, and those in a home folder give away your user name."""
    kept = {}
    for key, value in values.items():
        kind = schema.field(key).kind
        if kind == "map":
            value = {combo: action for combo, action in value.items() if not _personal(action, home)}
        elif kind == "list":
            value = [text for text in value if not _personal(text, home)]
        if kind != "path" and value not in ({}, []) and not (kind in ("line", "name") and _personal(value, home)):
            kept[key] = value
    return kept


def _pack(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))  # the same theme always makes the same file
            info.external_attr = 0o644 << 16
            archive.writestr(info, data, zipfile.ZIP_DEFLATED if name == THEME else zipfile.ZIP_STORED)
    return out.getvalue()


def export_theme(ctx: Ctx, slug: str, destination: Path) -> Path:
    """Write <slug>.onigiri into a folder, or to the file you name. Returns where it went."""
    theme = Library(ctx).load(slug)
    values = _without_personal(theme.values, str(ctx.home))
    members: dict[str, bytes] = {}
    picture = theme.wallpaper()
    if picture:
        if not picture.is_file():
            raise ThemeError(f"the wallpaper {ctx.tilde(picture)} is gone", "Choose another one before you share the theme.")
        data, ending = images.clean_copy(picture)
        name = f"wallpaper.{ending}"
        values["wallpaper.path"] = name
        members[name] = data
    about = "" if _personal(theme.description, str(ctx.home)) else theme.description
    text = dump(replace(theme, values=values, description=about, _cache={}))
    packed = _pack({THEME: text.encode(), **members})
    if len(packed) > MAX_SHARED:
        raise ThemeError(f"{slug} would be larger than {MAX_SHARED >> 20} MB", "Use a smaller wallpaper.")

    if destination.is_dir():
        destination /= slug + SUFFIX
    elif destination.suffix != SUFFIX:
        destination = destination.with_name(destination.name + SUFFIX)
    if destination.exists() and not zipfile.is_zipfile(destination):
        raise ThemeError(f"{ctx.tilde(destination)} exists and is not a shared theme", "Choose another name with --to.")
    fsio.atomic_write(destination, packed)
    return destination


# ---- receiving
def _read_members(data: bytes) -> dict[str, bytes]:
    # zipfile loads the whole list of members before we can count it, and a crafted one has millions.
    if data.count(b"PK\x01\x02") > 16:
        raise ThemeError("this file holds far more than a theme")
    found: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                name = info.orig_filename
                if name != THEME and name not in WALLPAPERS:
                    raise ThemeError(f"{name[:60]!r} does not belong in a theme", "It should hold theme.toml and a wallpaper.")
                kind = "theme" if name == THEME else "wallpaper"
                if kind in {n.split(".")[0] for n in found}:
                    raise ThemeError(f"this file holds more than one {kind}")
                if info.external_attr >> 28 not in (0, 0o10):  # the file type of Unix zips: only plain files
                    raise ThemeError(f"{name} is not a plain file")
                if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ThemeError("this file is encrypted or packed in an unusual way")
                limit = MAX_THEME if kind == "theme" else images.MAX_FILE
                with archive.open(info) as handle:
                    content = handle.read(limit + 1)
                if len(content) > limit:
                    raise ThemeError(f"{name} is larger than a {kind} can be")
                found[name] = content
    except (zipfile.BadZipFile, zlib.error, struct.error, EOFError, OSError, RuntimeError, ValueError) as error:
        raise ThemeError("this file is damaged", "Download it again, or ask for a new copy.") from error
    if THEME not in found:
        raise ThemeError("there is no theme in this file")
    return found


def _tidy(text: str, limit: int) -> str:
    """One short line, whatever separators Unicode has to offer. Control characters were refused by theme.parse already."""
    return " ".join(text.split())[:limit].strip()


def _suggest_slug(*names: str) -> str:
    for name in names:  # a name such as 梅 has no a-z in it
        with contextlib.suppress(ThemeError):
            return slugify(name)
    return "shared"


def _sort_binds(binds: dict[str, str]) -> tuple[dict[str, str], dict[str, str], int]:
    """(harmless ones, those that start programs, how many niri would not understand)"""
    harmless: dict[str, str] = {}
    commands: dict[str, str] = {}
    broken = 0
    if not binds:
        return harmless, commands, broken
    from onigiri import keys

    if len(binds) > keys.MAX_BINDS:  # it could never be applied, and nobody could look through them
        raise ThemeError(f"this theme has {len(binds)} hotkeys, and {keys.MAX_BINDS} are the most there can be")
    for combo, action in binds.items():
        try:  # first make sure that it is one single action; only then does its name say what it does
            combo, action = keys.check_combo(combo), keys.check_action(action)
        except ThemeError:
            broken += 1
            continue
        if action.startswith("quit"):
            action = "quit"  # niri asks before it ends the session, unless the theme says skip-confirmation=true
        (commands if keys.runs_command(action) else harmless)[combo] = action
    return harmless, commands, broken


def _care(theme: Theme) -> tuple[str, ...]:
    """What would make it hard to go back once the theme is in use, and does not show in a list of settings."""
    from onigiri import keys

    pale = [where for where, text, ground in (("in windows", "colors.text", "colors.background"),
                                              ("in the terminal", "terminal.foreground", "terminal.background"))
            if color.contrast(theme[text], theme[ground]) < 2.5]
    found = [f"text {' and '.join(pale)} can hardly be read in these colours"] if pale else []
    return (*found, *keys.upsetting(theme.get("keys.binds") or {}))


def inspect_theme(ctx: Ctx, source: Path) -> Incoming:
    """Read a shared file without storing anything. A bare theme.toml works too."""
    if source.is_dir():
        raise ThemeError(f"{ctx.tilde(source)} is a folder", "Name the .onigiri file.")
    data = fsio.read_bytes(source, MAX_SHARED)
    if data is None:
        raise ThemeError(f"there is no file {ctx.tilde(source)}")
    members = _read_members(data) if data.startswith(b"PK") else {THEME: data}
    if len(members[THEME]) > MAX_THEME:
        raise ThemeError(f"{source.name!r} is too large to be a theme")
    try:
        theme = parse(members.pop(THEME).decode("utf-8-sig"), _suggest_slug(source.stem))
    except UnicodeDecodeError:
        raise ThemeError(f"{source.name!r} is not a theme") from None
    except ThemeError as error:
        raise ThemeError(f"{source.name!r} does not work: {error.message[:300]}", "Ask whoever made it for a new copy.") from None

    values = {key: value for key, value in theme.values.items() if schema.field(key).kind != "path"}
    warnings = list(theme.warnings)
    warnings += [f"ignored the file path in {key}" for key in theme.values if key not in values and key != "wallpaper.path"]
    harmless, commands, broken = _sort_binds(values.pop("keys.binds", {}))
    if harmless:
        values["keys.binds"] = harmless
    if broken:
        warnings.append(f"ignored {broken} hotkeys that do not work" if broken > 1 else "ignored a hotkey that does not work")
    wallpaper, name = None, ""
    if members:
        wallpaper, ending = images.clean_copy(members.popitem()[1])
        name = f"wallpaper.{ending}"
    elif "wallpaper.path" in theme.values:
        warnings.append("the wallpaper did not come with it")
    if len(warnings) > 10:
        warnings = [*warnings[:10], f"and {len(warnings) - 10} more like these"]
    warnings = [text[:160] for text in warnings]
    title = _tidy(theme.name, 60) or theme.slug
    theme = replace(theme, slug=_suggest_slug(title, source.stem), name=title, author=_tidy(theme.author, 60), values=values,
                    description=_tidy(theme.description, 200), warnings=tuple(warnings), _cache={})
    return Incoming(theme, commands, wallpaper, name, _care(theme))


def import_theme(ctx: Ctx, source: Path | Incoming, *, allow_commands: bool = False, name: str | None = None) -> Theme:
    """Add a shared theme to your own. Never replaces one, and never leaves half of one behind.

    Pass the Incoming from inspect_theme to get exactly what was looked at, even if the file has changed since.
    """
    incoming = source if isinstance(source, Incoming) else inspect_theme(ctx, source)
    theme = incoming.theme
    slug = slugify(name) if name else theme.slug
    if slug in Library(ctx).slugs() or os.path.lexists(ctx.user_themes / slug):
        raise ThemeError(f"there already is a theme called {slug!r}", "Give this one another name with --name.")
    values = dict(theme.values)
    if allow_commands and incoming.commands:
        values["keys.binds"] = {**values.get("keys.binds", {}), **incoming.commands}
    if incoming.wallpaper:
        values["wallpaper.path"] = incoming.wallpaper_name
    theme = replace(theme, slug=slug, name=_tidy(name, 60) if name else theme.name, values=values, _cache={})
    text = dump(theme)
    parse(text, slug)  # never store something we could not load again

    ctx.user_themes.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".import-", dir=ctx.user_themes) as temp:
        folder = Path(temp) / slug
        folder.mkdir()
        if incoming.wallpaper:
            fsio.atomic_write(folder / incoming.wallpaper_name, incoming.wallpaper)
        fsio.atomic_write(folder / THEME, text.encode())
        folder.rename(ctx.user_themes / slug)
    return replace(Library(ctx).load(slug), warnings=theme.warnings)
