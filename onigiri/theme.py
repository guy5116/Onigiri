"""Theme files: loading, checking, saving.

A theme is a folder ~/.config/onigiri/themes/<slug>/ with a theme.toml and, if it wants, its own wallpaper. The themes
that come with Onigiri are single files in onigiri/data/themes/. A user theme with the same slug wins, so editing a
bundled theme simply creates your own copy, and `onigiri reset` goes back.
"""

from __future__ import annotations

import re
import shutil
import tomllib
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from onigiri import fsio, schema
from onigiri.color import is_dark
from onigiri.ctx import Ctx
from onigiri.errors import ThemeError

SCHEMA_VERSION = 1
REQUIRED = ("colors.background", "colors.text", "colors.accent")
MAX_THEME = 256 * 1024
BUILTIN_DIR = Path(__file__).parent / "data" / "themes"
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_META = {"schema", "name", "author", "description", "skip"}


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
        return "dark" if is_dark(self.get("colors.background")) else "light"

    @property
    def dark(self) -> bool:
        return self.mode == "dark"

    @property
    def ansi(self) -> list[str]:
        """The 16 terminal colours."""
        return [self.get(f"terminal.color{i}") for i in range(16)]

    def path(self, key: str) -> Path | None:
        """A picture the theme names, as an absolute path. It may not exist; whoever uses it complains about that."""
        value = self.get(key)
        if not value:
            return None
        path = Path(value).expanduser()
        return path if path.is_absolute() else (self.folder or BUILTIN_DIR) / path

    def wallpaper(self) -> Path | None:
        return self.path("wallpaper.path")

    def with_values(self, changes: dict[str, Any]) -> Theme:
        """A changed copy. A value of None removes the setting."""
        values = dict(self.values)
        for key, value in changes.items():
            if value is None:
                if key in REQUIRED:
                    raise ThemeError(f"{key} cannot be removed; every theme needs it")
                values.pop(key, None)
            else:
                values[key] = schema.field(key).check(value)
        return replace(self, values=values, _cache={})


def parse(text: str, slug: str, *, folder: Path | None = None, builtin: bool = False) -> Theme:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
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
            table = {"binds": table}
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


def _toml_string(text: str) -> str:
    out = []
    for ch in text:
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} to a theme")


def dump(theme: Theme) -> str:
    """The theme as TOML, always in the same order, so that git diffs stay small."""
    lines = [f"schema = {SCHEMA_VERSION}", f"name = {_toml_string(theme.name)}"]
    if theme.author:
        lines.append(f"author = {_toml_string(theme.author)}")
    if theme.description:
        lines.append(f"description = {_toml_string(theme.description)}")
    if theme.skip:
        lines.append(f"skip = {_toml_value(theme.skip)}")
    for section, specs in schema.by_section().items():
        present = [s for s in specs if s.key in theme.values]
        if not present:
            continue
        lines += ["", f"[{section}]"]
        for spec in present:
            value = theme.values[spec.key]
            if spec.kind == "map":  # only keys.binds
                lines += [f"{_toml_string(k)} = {_toml_string(v)}" for k, v in value.items()]
            else:
                lines.append(f"{spec.name} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"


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
        data = fsio.read_bytes(path, MAX_THEME)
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
        text = dump(theme)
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
            if not source or not source.is_file():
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
