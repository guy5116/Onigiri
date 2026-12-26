"""Theme files: loading, checking, saving.

A theme is a folder ~/.config/onigiri/themes/<slug>/ with a theme.toml and, if it wants, its own wallpaper. The themes
that come with Onigiri are single files in onigiri/data/themes/. A user theme with the same slug wins, so editing a
bundled theme simply creates your own copy, and `onigiri reset` goes back.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from onigiri import fsio, schema, tomltext
from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError

SCHEMA_VERSION = 1
REQUIRED = ("colors.background", "colors.text", "colors.accent")
MAX_THEME = 256 * 1024
BUILTIN_DIR = Path(__file__).parent / "data" / "themes"
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_META = {"schema", "name", "author", "description", "skip"}


# Text, what it stands on, and the contrast from which it can be read
READ_ON = (
    *((f"colors.{role}", "colors.background", 4.5) for role in ("text", "subtext")),
    *((f"colors.{role}", "colors.background", 4) for role in ("secondary", "success", "warning", "error", "info")),
    ("colors.muted", "colors.background", 3), ("colors.text", "colors.surface", 4.5), ("colors.text", "colors.overlay", 4.5),
    ("colors.accent_text", "colors.accent", 4.5), ("terminal.foreground", "terminal.background", 4.5),
    ("terminal.cursor_text", "terminal.cursor", 3), ("terminal.selection_fg", "terminal.selection_bg", 4.5),
    *((f"terminal.color{i}", "terminal.background", 3 if i == 8 else 4) for i in range(1, 16)),
)


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:64].strip("-")
    if not _SLUG.match(slug):
        raise ThemeError(f"{name!r} does not make a usable file name", "Use at least one letter or digit.")
    return slug


def check_slug(slug: str) -> str:
    if not _SLUG.match(slug):
        raise ThemeError(f"{slug!r} is not a theme name", "Names use a-z, 0-9, - and _. See `onigiri list`.")
    return slug


@dataclass(frozen=True)
class Theme:
    slug: str
    name: str
    values: dict[str, Any]  # only what the theme says itself, keyed "section.name"
    author: str = ""
    description: str = ""
    skip: tuple[str, ...] = ()  # targets this theme leaves alone
    folder: Path | None = None  # where relative paths start
    builtin: bool = False
    warnings: tuple[str, ...] = ()
    _cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def get(self, key: str) -> Any:
        """The value the theme sets, else the one derived from its colours, else None for "leave this alone"."""
        if key in self.values:
            return self.values[key]
        if key not in self._cache:
            spec = schema.field(key)
            self._cache[key] = None  # a default that asks for itself gets None instead of recursing forever
            value = spec.default(self.get) if callable(spec.default) else spec.default
            self._cache[key] = value
        return self._cache[key]

    __getitem__ = get

    @property
    def mode(self) -> str:
        return "dark" if c.is_dark(self.get("colors.background")) else "light"

    @property
    def dark(self) -> bool:
        return self.mode == "dark"

    @property
    def ansi(self) -> list[str]:
        """The 16 terminal colours."""
        return [self.get(f"terminal.color{i}") for i in range(16)]

    @property
    def look(self) -> str:
        """A fingerprint of what `apply` brings to the desktop, to tell a theme that was edited since from the one in use."""
        said = {key: value for key, value in self.values.items() if not key.startswith("boot.")}
        return fsio.digest(json.dumps([said, sorted(self.skip)], sort_keys=True).encode())

    def path(self, key: str) -> Path | None:
        """A picture the theme names, as an absolute path. It may not exist; whoever uses it complains about that."""
        value = self.get(key)
        if not value:
            return None
        path = Path(value).expanduser()
        return path if path.is_absolute() else (self.folder or BUILTIN_DIR) / path

    def wallpaper(self) -> Path | None:
        return self.path("wallpaper.path")

    def readable(self, key: str, *grounds: str, ratio: float = 4.5) -> str:
        """A colour of the theme for text on these grounds, the most important first: made a little lighter or darker if it
        has to be. What somebody chose to be fainter than that on the background stays as faint as they made it."""
        if key in self.values and key not in REQUIRED:
            ratio = min(ratio, c.contrast(self[key], self["colors.background"]))
        return c.fit(self[key], *grounds, ratio=ratio)

    def ink(self, fill: str) -> str:
        """Text for a filled area, in the theme's own dark or light if one of them can be read there."""
        if fill == self["colors.accent"]:
            return self["colors.accent_text"]
        return c.text_on(fill, c.readable_on(fill, self["colors.background"], self["colors.text"]))

    def hard_to_read(self) -> list[tuple[str, str]]:
        """Pairs such as ("colors.accent_text", "colors.accent"): text, and what it stands on."""
        return [(text, ground) for text, ground, least in READ_ON if c.contrast(self[text], self[ground]) < least]

    def with_values(self, changes: dict[str, Any]) -> Theme:
        """A changed copy. A value of None removes the setting.

        Colours that were chosen for the old value and cannot be read any more go too, so that the derived ones take their
        place: white text on a dark accent is of no use once the accent is light.
        """
        values = dict(self.values)
        for key, value in changes.items():
            if value is None:
                if key in REQUIRED:
                    raise ThemeError(f"{key} cannot be removed; every theme needs it")
                values.pop(key, None)
            else:
                values[key] = schema.field(key).check(value)
        changed = replace(self, values=values, _cache={})
        if not any(schema.field(key).kind == "color" for key in changes):
            return changed
        stale, stays = set(), {*changes, *REQUIRED, "terminal.background", "terminal.cursor", "terminal.selection_bg"}
        for pair in set(changed.hard_to_read()) - set(self.hard_to_read()):  # the text goes, or else the panel below it
            stale |= {next((key for key in pair if key in values and key not in stays), None)}
        for key, neighbour in (("colors.overlay", "colors.border"), ("terminal.color7", "terminal.color0")):
            if key in stale and neighbour not in changes:  # not for text, but it was chosen to go with the others
                stale.add(neighbour)
        return replace(changed, values={key: value for key, value in values.items() if key not in stale}, _cache={})

    def repainted(self, colors: dict[str, Any]) -> Theme:
        """The same shapes, fonts and hotkeys in other colours. None that was picked to go with the old ones stays."""
        old = {key: None for key in self.values if schema.field(key).kind == "color" and key not in REQUIRED}
        return replace(self.with_values({**old, **colors}), description="")


def given_up(before: Theme, after: Theme, asked: Iterable[str]) -> list[str]:
    """The colours that `with_values` took out by itself, in words: whoever picked them wants to know."""
    return [schema.field(key).label for key in before.values if key not in after.values and key not in asked]


def parse(text: str, slug: str, *, folder: Path | None = None, builtin: bool = False) -> Theme:
    if len(text) > MAX_THEME:
        raise ThemeError(f"theme {slug} is larger than {MAX_THEME >> 10} kB, which is far more than a theme needs")
    try:
        raw = tomllib.loads(text)
    except ValueError as error:  # also for a number of 5000 digits, which is valid TOML
        raise ThemeError(f"theme {slug}: {error}", "Fix it with `onigiri edit`.") from None
    except RecursionError:
        raise ThemeError(f"theme {slug}: nested far too deeply") from None
    version = raw.get("schema", SCHEMA_VERSION)
    if not isinstance(version, int) or version < 1:
        raise ThemeError(f"theme {slug}: schema must be a number")
    if version > SCHEMA_VERSION:
        raise ThemeError(f"theme {slug} was made for a newer Onigiri", "Update Onigiri to use it.")
    meta: dict[str, str] = {}
    for key in ("name", "author", "description"):
        value = raw.get(key, "")
        if not isinstance(value, str) or len(value) > 300 or any(unicodedata.category(ch)[0] == "C" for ch in value):
            raise ThemeError(f"theme {slug}: {key} must be one short line of text")
        meta[key] = value.strip()
    skip = raw.get("skip", [])
    if not isinstance(skip, list) or not all(isinstance(s, str) and _SLUG.match(s) for s in skip):
        raise ThemeError(f"theme {slug}: skip must be a list of target names")

    values: dict[str, Any] = {}
    warnings: list[str] = []
    known = schema.fields()
    for section, table in raw.items():
        if section in _META:
            continue
        if not isinstance(table, dict):
            warnings.append(f"ignored unknown setting {section!r}")
            continue
        if section == "keys":  # a plain table of binds reads better than keys.binds = {...}
            table = {"binds": table} if table else {}
        for name, value in table.items():
            key = f"{section}.{name}"
            if key not in known:
                warnings.append(f"ignored unknown setting {key!r}")
                continue
            try:
                values[key] = known[key].check(value)
            except ThemeError as error:
                raise ThemeError(f"theme {slug}: {error.message}") from None
    missing = [key for key in REQUIRED if key not in values]
    if missing:
        raise ThemeError(f"theme {slug} lacks {', '.join(missing)}", "Every theme needs background, text and accent.")
    return Theme(slug, meta["name"] or slug, values, meta["author"], meta["description"], tuple(skip), folder, builtin,
                 tuple(warnings))


def dump(theme: Theme) -> str:
    """The theme as TOML, always in the same order, so that git diffs stay small."""
    lines = [f"schema = {SCHEMA_VERSION}", f"name = {tomltext.value(theme.name)}"]
    if theme.author:
        lines.append(f"author = {tomltext.value(theme.author)}")
    if theme.description:
        lines.append(f"description = {tomltext.value(theme.description)}")
    if theme.skip:
        lines.append(f"skip = {tomltext.value(theme.skip)}")
    for section, specs in schema.by_section().items():
        present = [s for s in specs if s.key in theme.values]
        if not present:
            continue
        lines += ["", f"[{section}]"]
        for spec in present:
            value = theme.values[spec.key]
            if spec.kind == "map":  # only keys.binds
                lines += [f"{tomltext.value(k)} = {tomltext.value(v)}" for k, v in value.items()]
            else:
                lines.append(f"{spec.name} = {tomltext.value(value)}")
    return "\n".join(lines) + "\n"


def _said(theme: Theme) -> dict[tuple[str, ...], Any]:
    """Everything the theme's file says, under the names it has there."""
    said = {(key,): getattr(theme, key) for key in ("name", "author", "description", "skip") if getattr(theme, key)}
    said |= {tuple(key.split(".")): value for key, value in theme.values.items() if key != "keys.binds"}
    return said | {("keys", combo): action for combo, action in theme.values.get("keys.binds", {}).items()}


def dump_into(text: str, theme: Theme) -> str:
    """The theme, written into the text of its file. Only what is different changes there, so that comments, the order of
    lines and settings of a newer Onigiri stay. ValueError or ThemeError if that is not possible."""
    old = parse(text, theme.slug)
    if text == dump(old):
        return dump(theme)
    before, after = _said(old), _said(theme)
    return tomltext.edit(text, {key: after.get(key) for key in before | after if after.get(key) != before.get(key)})


def _may_come_along(source: Path, folder: Path) -> bool:
    """Whatever lies in the theme's folder, but from elsewhere (../, links) only pictures: a theme that somebody gave you
    must not collect private files into a folder that you may give away again."""
    from onigiri.targets.wallpaper import HEAD, picture_kind

    if source.resolve().is_relative_to(folder.resolve()):
        return True
    with source.open("rb") as handle:
        return picture_kind(handle.read(HEAD)) is not None


class Library:
    """All themes, bundled and your own."""

    def __init__(self, ctx: Ctx):
        self.ctx = ctx

    def _user_file(self, slug: str) -> Path:
        return self.ctx.user_themes / check_slug(slug) / "theme.toml"

    def slugs(self) -> list[str]:
        found = {p.stem for p in BUILTIN_DIR.glob("*.toml")}
        if self.ctx.user_themes.is_dir():
            found |= {p.parent.name for p in self.ctx.user_themes.glob("*/theme.toml") if _SLUG.match(p.parent.name)}
        return sorted(found)

    def is_user(self, slug: str) -> bool:
        return self._user_file(slug).is_file()

    def is_builtin(self, slug: str) -> bool:
        return (BUILTIN_DIR / f"{check_slug(slug)}.toml").is_file()

    def load(self, slug: str) -> Theme:
        path = self._user_file(slug)
        builtin = False
        if not path.is_file():
            path = BUILTIN_DIR / f"{slug}.toml"
            builtin = True
        try:
            data = fsio.read_bytes(path)
        except OnigiriError as error:
            raise ThemeError(f"theme {slug}: {error.message}", error.hint) from None
        if data is None:
            import difflib

            close = difflib.get_close_matches(slug, self.slugs(), 3, 0.4)
            raise ThemeError(f"there is no theme called {slug!r}",
                             f"Did you mean {', '.join(close)}?" if close else "See `onigiri list`.")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ThemeError(f"theme {slug} is not a text file") from None
        return parse(text, slug, folder=path.parent, builtin=builtin)

    def all(self) -> Iterator[Theme | ThemeError]:
        """Broken themes are yielded as their error, so that one bad file does not hide the rest."""
        for slug in self.slugs():
            try:
                yield self.load(slug)
            except ThemeError as error:
                yield error

    def save(self, theme: Theme) -> Theme:
        path = self._user_file(theme.slug)
        if theme.folder != path.parent:
            theme = replace(theme, values={**theme.values, **self._bring_pictures(theme, path.parent)}, _cache={})
        text, old = dump(theme), fsio.read_bytes(path)
        if old is not None:
            try:
                text = dump_into(old.decode(), theme)
            except (ValueError, ThemeError):  # damaged, or written in an unusual way
                fsio.atomic_write(path.with_name("theme.toml.bak"), old)
        saved = parse(text, theme.slug, folder=path.parent)  # never store something we could not load again
        fsio.atomic_write(path, text.encode())
        return saved

    @staticmethod
    def _bring_pictures(theme: Theme, folder: Path) -> dict[str, str]:
        """Relative paths belong to a theme's folder. When it moves to a new one, the pictures come along."""
        moved: dict[str, str] = {}
        for key, value in theme.values.items():
            if schema.field(key).kind != "path" or Path(value).expanduser().is_absolute():
                continue
            source = theme.path(key)
            if not source or not source.is_file() or not _may_come_along(source, theme.folder or BUILTIN_DIR):
                continue
            name = source.name
            if name in moved.values() and theme.path(next(k for k, v in moved.items() if v == name)) != source:
                name = f"{key.replace('.', '-')}-{name}"  # two pictures of the same name from different places
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / name).exists() or not (folder / name).samefile(source):
                shutil.copyfile(source, folder / name)
            moved[key] = name
        return moved

    def create(self, name: str, source: Theme) -> Theme:
        slug = slugify(name)
        if slug in self.slugs():
            raise ThemeError(f"there already is a theme called {slug!r}", "Pick another name.")
        return self.save(replace(source, slug=slug, name=name, author="", builtin=False, _cache={}))

    def delete(self, slug: str) -> None:
        path = self._user_file(slug)
        if not path.is_file():
            raise ThemeError(f"{slug!r} comes with Onigiri and cannot be deleted" if self.is_builtin(slug)
                             else f"there is no theme called {slug!r}")
        folder = path.parent
        if folder.is_symlink():
            folder.unlink()
            return
        shutil.rmtree(folder)
