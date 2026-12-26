"""Backups of configs: any time by hand, and automatically before every change.

Layout of ~/.local/share/onigiri/backups (readable by you only):
  <id>/manifest.json   which files and settings, with their checksums
  objects/ab/cdef...   the contents, stored once however many backups share them

A full backup leaves out what looks like a secret, links to folders and what is far too large, and says so in `skipped`. The
backup of a change holds exactly the files of that change, whatever they are called, or the change does not happen.

Restoring checks the checksums. An imported backup stays marked as one for good, and may only write to places that some target
declares as its own, so it cannot plant ~/.ssh/authorized_keys. But those places include shell and editor configs, which can start
any program. That is why `Backups.can_run` exists, and why people are asked before it is restored.
"""

from __future__ import annotations

import fnmatch
import io
import json
import os
import re
import secrets
import shutil
import tarfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from onigiri import __version__, fsio
from onigiri.ctx import Ctx
from onigiri.errors import BackupError, OnigiriError
from onigiri.stage import visible

FORMAT = 1
MAX_FILE = fsio.MAX_CONFIG  # what can be changed has to fit into a backup
MAX_TOTAL = 512 * 1024 * 1024
MAX_FILES = 20000
MAX_MANIFEST = 8 * 1024 * 1024  # of an imported backup; enough for MAX_FILES, and JSON takes 25 times as much memory
KEEP_AUTO = 40
KINDS = ("manual", "auto", "imported")
ROOTS = ("config", "data", "state", "home")
# Not worth copying, and not worth a word
EXCLUDE = (".git", "__pycache__", "*.pyc", "node_modules", "*.log", "*.lock", "*.sock", "*".join(fsio.TEMPORARY))
# Names that usually mean a password, a key or a history. The word has to be the last one in front of an ending that can hold
# such a thing: "design-tokens.css", "password-prompt.lua" and "clipboard-history.kdl" are ordinary configs
_SECRET = re.compile(
    r"\.env(\..*)?|\.netrc|\.npmrc|\.pgpass|\.claude\.json|auth\.json|hosts\.yml|fish_variables.*|cookies(\.\w+)?|client_secret.*"
    r"|.*\.(key|pem|kdbx|gpg|p12|pfx|enc|token)|id_(rsa|dsa|ecdsa|ed25519).*|\.(ssh|gnupg|password-store)"
    r"|(.*[._-])?(credentials?|secrets?|passwords?|passwd|tokens?|api[_-]?keys?)"
    r"(\.(json|toml|ya?ml|txt|ini|conf|cfg|env|lua|vim|fish|sh|bash|zsh|py|kdl|bak|old))?")
_HISTORY = re.compile(r".*history(\.(txt|jsonl?|db|sqlite3?|bak|old))?")
# What only says how something looks. Everything else in a config folder can start programs: shells, niri, kitty, Lua...
_LOOKS = (".css", ".png", ".jpg", ".jpeg", ".webp", ".avif", ".jxl", ".gif", ".svg", ".ttf", ".otf",
          ".theme", ".tmtheme", ".txt", ".md")
# Not swaylock/ (swaylock-effects loads the program in effect-custom) and not cava/ (raw_target writes over any file)
_LOOK_FOLDERS = ("btop/", "noctalia/palettes/")
_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")

Setting = tuple[str, str]  # provider, key


@dataclass(frozen=True)
class Entry:
    root: str  # config, data, state or home
    path: str  # relative to it
    sha256: str | None  # None: the file did not exist
    size: int = 0
    mode: int = 0o644


@dataclass
class Backup:
    id: str
    created: float
    kind: str
    note: str = ""
    theme: str = ""
    entries: list[Entry] = field(default_factory=list)
    settings: list[tuple[str, str, str | None]] = field(default_factory=list)  # provider, key, value
    skipped: list[str] = field(default_factory=list)  # what was left out and why, for people
    only: list[str] | None = None  # the targets it covers. None: all of them. Empty: the files of one change
    originals: dict[str, dict[str, Any]] | None = None  # what the engine knew about these settings. None: an older version

    @property
    def size(self) -> int:
        return sum(e.size for e in self.entries)

    @property
    def held(self) -> list[Entry]:
        """The files that are in it. The other entries only say that a file did not exist."""
        return [e for e in self.entries if e.sha256]


def excluded(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name.lower(), pattern) for pattern in EXCLUDE)


def secret(name: str, *, folder: bool = False) -> bool:
    """Does this name look like one for passwords, keys or a history?"""
    return bool(_SECRET.fullmatch(name.lower()) or not folder and _HISTORY.fullmatch(name.lower()))


class _Plain(tarfile.TarInfo):
    """Only plain files. Long-name and pax headers would be read into memory whole, whatever size they claim."""

    def _proc_member(self, tar):
        if self.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
            raise tarfile.ReadError("it holds something other than plain files")
        return super()._proc_member(tar)


class _LeftOut:
    """What did not get into a backup. A folder with hundreds of such files makes one line."""

    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self._found: dict[tuple[str, Path], list[Path]] = {}

    def add(self, path: Path, why: str) -> None:
        self._found.setdefault((why.replace(str(path), "it"), path.parent), []).append(path)

    def words(self) -> list[str]:
        lines = []
        for (why, folder), paths in self._found.items():
            if len(paths) > 3:
                lines.append(f"{self.ctx.tilde(folder)}, {len(paths)} files: {why}")
            else:
                lines += [f"{self.ctx.tilde(path)}: {why}" for path in paths]
        return sorted(lines)


class Backups:
    def __init__(self, ctx: Ctx, needed: Callable[[], set[str]] = set):
        self.ctx = ctx
        self.dir = ctx.own_data / "backups"
        self.objects = self.dir / "objects"
        self._needed = needed  # the ones that undo needs; raises if that is not clear right now

    # ---- names of places
    def _roots(self) -> dict[str, Path]:
        return dict(zip(ROOTS, (self.ctx.config, self.ctx.data, self.ctx.state, self.ctx.home)))

    def _split(self, path: Path) -> tuple[str, str]:
        for name, root in self._roots().items():
            if path.is_relative_to(root):
                return name, path.relative_to(root).as_posix()
        raise BackupError(f"{path} is outside your home folder and is not backed up")

    @staticmethod
    def _check(entry: Entry) -> None:
        """Without making a Path: a list of backups has tens of thousands of these."""
        path = entry.path
        if entry.root not in ROOTS or not path or path[0] == "/" or ".." in path and ".." in path.split("/") or "\0" in path:
            raise BackupError(f"the backup names a place it must not: {entry.root}/{path!r}")
        if not path.isascii():
            try:
                os.fsencode(path)
            except UnicodeEncodeError:
                raise BackupError(f"the backup holds a name that no file can have: {path!r}") from None
        if entry.sha256 is not None and not _SHA.match(entry.sha256):
            raise BackupError("the backup is damaged (bad checksum)")

    def path_of(self, entry: Entry) -> Path:
        self._check(entry)
        return self._roots()[entry.root] / PurePosixPath(entry.path)

    @staticmethod
    def can_run(entry: Entry) -> bool:
        """Is this file a program, or a config that can start some or write over your files? If in doubt, yes."""
        looks = entry.path.lower().endswith(_LOOKS) or entry.root == "config" and entry.path.startswith(_LOOK_FOLDERS)
        return bool(entry.mode & 0o111) or not looks

    def _allowed(self) -> list[Path]:
        from onigiri.targets import all_targets

        places = [self.ctx.own_config]
        for target in all_targets():
            places += target.sources(self.ctx).paths
        return places

    def may_write(self, path: Path, allowed: Sequence[Path] | None = None) -> bool:
        path = Path(os.path.normpath(path))
        try:
            self._split(path)
        except BackupError:
            return False
        return any(path == place or path.is_relative_to(place) for place in (allowed or self._allowed()))

    def _odd_name(self, path: Path) -> bool:
        """Would a full backup have left this out because of a name in it? Themes may be called whatever you like."""
        themes = self.ctx.user_themes
        parts = path.relative_to(themes).parts[1:] if path.is_relative_to(themes) else path.relative_to(self.ctx.home).parts \
            if path.is_relative_to(self.ctx.home) else path.parts
        return any(excluded(part) or secret(part, folder=i < len(parts) - 1) for i, part in enumerate(parts))

    def would_hold(self, path: Path, places: Iterable[Path]) -> bool:
        """Would a full backup of these places have this file, if it had been there? Else it proves nothing that it is missing."""
        for place in places:
            if path == place or path.is_relative_to(place):
                between = [p for p in path.parents if p != place and p.is_relative_to(place)]
                return path == place or not self._odd_name(path) and not any(map(Path.is_symlink, between))
        return False

    # ---- contents
    def _object(self, sha: str) -> Path:
        if not _SHA.match(sha):
            raise BackupError("the backup is damaged (bad checksum)")
        return self.objects / sha[:2] / sha[2:]

    def _store(self, data: bytes) -> str:
        sha = fsio.digest(data)
        path = self._object(sha)
        if not path.exists() or fsio.read_bytes(path) != data:  # missing, or damaged since
            fsio.atomic_write(path, data, 0o600)
        return sha

    def content(self, entry: Entry) -> bytes | None:
        if entry.sha256 is None:
            return None
        data = fsio.read_bytes(self._object(entry.sha256), MAX_FILE)
        if data is None:
            raise BackupError(f"the backup is incomplete: the content of {entry.path} is gone")
        if fsio.digest(data) != entry.sha256:
            raise BackupError(f"the backup is damaged: {entry.path} does not match its checksum")
        return data

    # ---- making backups
    def _collect(self, places: Iterable[Path], left_out: _LeftOut) -> list[Path]:
        """All files in these places, small ones first, so that a folder of pictures does not crowd out the configs."""
        found: dict[Path, int] = {}
        for place in places:
            place = Path(os.path.normpath(place))
            for path in self._walk(place, left_out) if place.is_dir() else (place,):
                try:
                    found[path] = path.stat().st_size
                except OSError:
                    found[path] = 0  # "was not there" is worth remembering
        ordered = sorted(found, key=found.__getitem__)
        for path in ordered[MAX_FILES:]:
            left_out.add(path, f"the backup already holds {MAX_FILES} files")
        return ordered[:MAX_FILES]

    def _walk(self, start: Path, left_out: _LeftOut) -> Iterator[Path]:
        count = 0
        def unreadable(error: OSError) -> None:
            left_out.add(Path(error.filename), f"cannot read it: {error.strerror}")

        for folder, folders, names in os.walk(start, onerror=unreadable):
            here = Path(folder)
            for name in folders[:]:
                if excluded(name):
                    folders.remove(name)
                elif (here / name).is_symlink():
                    real = self.ctx.tilde(os.path.realpath(here / name))
                    left_out.add(here / name, f"a link to the folder {real}, which is not followed")
                elif here != self.ctx.user_themes and secret(name, folder=True):
                    folders.remove(name)
                    left_out.add(here / name, "its name looks like a secret")
            for name in names:
                path = here / name
                if excluded(name):
                    continue
                if secret(name) or path.is_symlink() and secret(Path(os.path.realpath(path)).name):
                    left_out.add(path, "its name looks like a secret or a history")
                    continue
                count += 1
                if count > MAX_FILES:
                    left_out.add(start, f"it has more than {MAX_FILES} files; the rest is not in the backup")
                    return
                yield path

    def create(self, places: Iterable[Path] = (), settings: Iterable[Setting] = (), *, kind: str = "manual", note: str = "",
               theme: str = "", only: list[str] | None = None, originals: Mapping[str, dict[str, Any]] | None = None,
               contents: Mapping[Path, bytes | None] | None = None, values: Mapping[Setting, str | None] | None = None) -> Backup:
        """Copy files and settings. The caller holds the lock.

        `contents` and `values` are what a change is about to replace, already read. Such a backup is complete or fails.
        """
        try:
            return self._create(places, settings, Backup("", time.time(), kind, note.strip()[:200], theme, only=only),
                                originals or {}, contents, values)
        except OSError as error:
            raise BackupError(f"the backup could not be written: {error.strerror or error}", "Nothing was changed.") from error

    def _create(self, places: Iterable[Path], settings: Iterable[Setting], backup: Backup,
                originals: Mapping[str, dict[str, Any]], contents: Mapping[Path, bytes | None] | None,
                values: Mapping[Setting, str | None] | None) -> Backup:
        fsio.private_dir(self.dir)
        fsio.private_dir(self.objects)
        self._drop_half_made()
        backup.id = self._new_id()
        left_out, total = _LeftOut(self.ctx), 0
        for path in self._collect(places, left_out) if contents is None else contents:
            try:
                data = fsio.read_bytes(path, MAX_FILE) if contents is None else contents[path]
                root, relative = self._split(path)
            except OnigiriError as error:
                if contents is not None:
                    raise
                left_out.add(path, error.message)
                continue
            if data is None and contents is None and path.is_symlink():  # to a drive that is not here right now, say
                left_out.add(path, "a link to a file that does not exist")
                continue
            if data is None:
                backup.entries.append(Entry(root, relative, None))
                continue
            if contents is None and total + len(data) > MAX_TOTAL:
                left_out.add(path, f"the backup already holds {total // 1024 // 1024} MB")
                continue
            total += len(data)
            try:
                mode = path.stat().st_mode & 0o777
            except FileNotFoundError:  # gone since it was read
                mode = 0o644
            backup.entries.append(Entry(root, relative, self._store(data), len(data), mode))
        backup.entries.sort(key=lambda e: (e.root, e.path))
        silent = self._add_settings(backup, settings) if values is None else []
        if values is not None:
            backup.settings = [(provider, key, value) for (provider, key), value in values.items()]
        backup.skipped = left_out.words() + silent
        names = {f"{provider} {key}" for provider, key, _ in backup.settings}
        backup.originals = {name: entry for name, entry in originals.items() if name in names}
        self._save(backup)
        return backup

    def _add_settings(self, backup: Backup, settings: Iterable[Setting]) -> list[str]:
        """Returns whose settings are missing, because they do not answer. That is not the same as "not set"."""
        wanted: dict[str, list[str]] = {}
        silent = []
        for provider, key in settings:
            wanted.setdefault(provider, []).append(key)
        for provider, keys in wanted.items():
            try:
                values = self.ctx.providers[provider].get(keys)
            except OnigiriError as error:
                silent.append(f"the settings of {self.ctx.providers[provider].name}: {error.message}")
                continue
            backup.settings += [(provider, key, values[key]) for key in keys]
        return silent

    def _new_id(self) -> str:
        while True:
            new = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
            if not (self.dir / new).exists():
                return new

    def _save(self, backup: Backup) -> None:
        manifest = {"format": FORMAT, "onigiri": __version__, "id": backup.id, "created": backup.created, "kind": backup.kind,
                    "note": backup.note, "theme": backup.theme, "only": backup.only, "skipped": backup.skipped,
                    "files": [[e.root, e.path, e.sha256, e.size, e.mode] for e in backup.entries],
                    "settings": [list(s) for s in backup.settings], "originals": backup.originals}
        folder = fsio.private_dir(self.dir / backup.id)
        # plain ASCII, because file names need not be valid UTF-8
        fsio.atomic_write(folder / "manifest.json", json.dumps(manifest, indent=1).encode(), 0o600)

    # ---- looking at them
    def _parse(self, data: bytes) -> Backup:
        try:
            raw = json.loads(data)
            if raw["format"] != FORMAT:
                raise BackupError("the backup was made by a newer Onigiri")
            entries = [Entry(str(r), str(p), None if s is None else str(s), int(size), int(mode) & 0o777)
                       for r, p, s, size, mode in raw["files"]]
            settings = [(str(p), str(k), None if v is None else str(v)) for p, k, v in raw["settings"]]
            kind = raw["kind"] if raw["kind"] in KINDS else "imported"
            whole = kind != "auto" and any(e.root == "config" and e.path.startswith("onigiri/") for e in entries)
            only = raw.get("only", None if whole else [])  # older versions did not write it down
            backup = Backup(str(raw["id"]), float(raw["created"]), kind, str(raw["note"])[:200], str(raw["theme"])[:64],
                            entries, settings, [str(s) for s in raw.get("skipped", [])],
                            None if only is None else [str(t) for t in only], sound_originals(raw.get("originals")))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError) as error:
            raise BackupError("the backup's list of contents is damaged") from error
        if not _ID.match(backup.id) or len(entries) > MAX_FILES or not 0 <= backup.created < 1e11:
            raise BackupError("the backup's list of contents is damaged")
        for entry in entries:
            self._check(entry)
        return backup

    def load(self, backup_id: str) -> Backup:
        """By its id, or the start of it. `latest` is the newest one that you made yourself."""
        if backup_id in ("latest", "last"):
            mine = [b for b in self.list() if b.kind == "manual"]
            if not mine:
                raise BackupError("there are no backups made by you yet", "Make one with `onigiri backup create`. Automatic and "
                                  "imported ones go by their id, see `onigiri backup list`.")
            return mine[0]
        if not _ID.match(backup_id):
            matches = [b for b in self.list() if b.id.startswith(backup_id)] if backup_id else []
            if len(matches) == 1:
                return matches[0]
            raise BackupError(f"there is no backup {backup_id!r}", "See `onigiri backup list`.")
        data = fsio.read_bytes(self.dir / backup_id / "manifest.json")
        if data is None:
            why = "the backup has no list of contents" if self.holds(backup_id) else f"there is no backup {backup_id!r}"
            raise BackupError(why, "See `onigiri backup list`.")
        return self._parse(data)

    def holds(self, backup_id: str) -> bool:
        """Also if it is damaged."""
        return bool(_ID.match(backup_id)) and (self.dir / backup_id).is_dir()

    def _ids(self) -> list[str]:
        return sorted(folder.name for folder in self.dir.iterdir() if self.holds(folder.name)) if self.dir.is_dir() else []

    def list(self) -> list[Backup]:
        """Newest first. Damaged ones are left out; `onigiri doctor` reports them."""
        found = []
        for backup_id in self._ids():
            try:
                found.append(self.load(backup_id))
            except OnigiriError:
                continue
        return sorted(found, key=lambda b: b.created, reverse=True)

    def damaged(self) -> list[str]:
        """Full check of every backup, for doctor."""
        bad = []
        for backup_id in sorted({*self._ids()} - {*self._half_made()}):
            try:
                for entry in self.load(backup_id).entries:
                    self.content(entry)
            except OnigiriError as error:
                bad.append(f"{backup_id}: {error.message}")
        return bad

    # ---- going back
    def files(self, backup: Backup, within: Sequence[Path] | None = None) -> Iterator[tuple[Path, Entry]]:
        """The files that may be put back. Raises BackupError if an imported backup names one that is none of our business."""
        # Your own may name places that another environment (KITTY_CONFIG_DIRECTORY...) pointed to
        allowed = self._allowed() if backup.kind == "imported" else None
        for entry in backup.entries:
            path = self.path_of(entry)
            if within is not None and not any(path == place or path.is_relative_to(place) for place in within):
                continue
            if allowed is not None and not self.may_write(path, allowed):
                raise BackupError(f"the backup wants to write {self.ctx.tilde(path)}, which Onigiri does not manage",
                                  "If this backup is not from you, do not use it.")
            yield path, entry

    def refused(self, backup: Backup, path: Path) -> str:
        """Why this file of an imported backup is not taken, or ""."""
        if backup.kind != "imported" or not self._odd_name(path):
            return ""
        return "not taken from an imported backup, because its name looks like a secret"

    def check_settings(self, backup: Backup, settings: Iterable[tuple[str, str, str | None]]) -> None:
        """No code from somebody else. Settings that we do not know are never set, whoever they are from."""
        for provider, key, value in settings:
            source = self.ctx.providers.get(provider)
            if backup.kind == "imported" and source and source.valid_key(key) and not source.fit_for_import(key, value):
                raise BackupError(f"the backup puts code or nonsense into the setting {key}", "Do not use it.")

    # ---- tidying up. Never beside a running change, whose backup has contents but no list yet
    def _lock(self):
        return fsio.lock(self.ctx.own_state / "lock")

    def delete(self, backup_id: str) -> None:
        """Also a damaged one, by its full id."""
        if not self.holds(backup_id):
            backup_id = self.load(backup_id).id
        with self._lock():
            if backup_id in self._needed():
                raise BackupError(f"{backup_id} is needed for `onigiri undo`")
            shutil.rmtree(self.dir / backup_id)
            self._collect_garbage()

    def prune(self, keep_auto: int = KEEP_AUTO) -> int:
        """Delete the oldest automatic backups. Ones you made yourself are never pruned."""
        with self._lock():
            return self.thin_out(keep_auto)

    def thin_out(self, keep_auto: int, protect: Iterable[str] = ()) -> int:
        """prune, for a caller who holds the lock."""
        protected = {*self._needed(), *protect}
        made = self.list()
        gone = [b.id for b in [b for b in made if b.kind == "auto"][max(0, keep_auto):] if b.id not in protected]
        for backup_id in gone:
            shutil.rmtree(self.dir / backup_id)
        if gone:
            self._collect_garbage(made)
        return len(gone)

    def _half_made(self) -> list[str]:
        """The process ended while it made or deleted these, or is still at it."""
        return [backup_id for backup_id in self._ids() if not (self.dir / backup_id / "manifest.json").exists()]

    def _drop_half_made(self) -> None:
        for backup_id in self._half_made():
            shutil.rmtree(self.dir / backup_id)

    def _collect_garbage(self, known: Iterable[Backup] = ()) -> None:
        """Drop contents that no backup uses. If any list is unreadable, keep everything: better safe than tidy.

        known: what was read just now, so that it is not read again.
        """
        self._drop_half_made()
        used, loaded = set(), {backup.id: backup for backup in known}
        for backup_id in self._ids():
            try:
                used |= {e.sha256 for e in (loaded.get(backup_id) or self.load(backup_id)).entries if e.sha256}
            except OnigiriError:
                return
        for path in self.objects.glob("??/*"):
            if path.parent.name + path.name not in used:
                path.unlink(missing_ok=True)

    # ---- taking them elsewhere
    def export(self, backup_id: str, destination: Path) -> Path:
        backup = self.load(backup_id)
        if destination.is_dir():
            destination = destination / f"onigiri-backup-{backup.id}.tar.gz"
        if os.path.lexists(destination) and not self._is_export(destination):
            raise BackupError(f"{self.ctx.tilde(destination)} exists and is not a backup", "Choose another name with --to.")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            def add(name: str, data: bytes) -> None:
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(data), 0o600, int(backup.created)
                tar.addfile(info, io.BytesIO(data))

            add("manifest.json", (self.dir / backup.id / "manifest.json").read_bytes())
            for sha in sorted({e.sha256 for e in backup.entries if e.sha256}):
                add(f"objects/{sha}", self.content(Entry("home", sha, sha)) or b"")
        fsio.atomic_write(destination, buffer.getvalue(), 0o600)
        return destination

    @staticmethod
    def _is_export(path: Path) -> bool:
        """Not just any archive: people have others of the same kind."""
        try:
            with tarfile.open(path, "r|gz", tarinfo=_Plain) as tar:
                first = tar.next()
                handle = tar.extractfile(first) if first and first.name == "manifest.json" else None
                return bool(handle) and b'"onigiri"' in handle.read(200)
        except (tarfile.TarError, OSError, EOFError, ValueError):
            return False

    def import_(self, source: Path) -> Backup:
        """Take in an exported backup. Only plain, named, size-checked members are read; nothing is ever 'extracted'."""
        with self._lock():
            fsio.private_dir(self.dir)
            fsio.private_dir(self.objects)
            try:
                backup = self._read_archive(source)
                self._save(backup)
                return backup
            except BaseException:
                self._collect_garbage()  # contents that arrived before it went wrong
                raise

    def _read_archive(self, source: Path) -> Backup:
        manifest: Backup | None = None
        objects: dict[str, int] = {}
        total = count = 0
        try:
            with tarfile.open(source, "r|gz", tarinfo=_Plain) as tar:
                for member in tar:
                    sha = member.name.removeprefix("objects/")
                    if member.name != "manifest.json" and (member.name == sha or not _SHA.match(sha)):
                        raise BackupError(f"{source.name} is not an Onigiri backup (unexpected {member.name!r})")
                    count, total = count + 1, total + member.size
                    limit = MAX_MANIFEST if member.name == "manifest.json" else MAX_FILE
                    if member.size > limit or total > MAX_TOTAL or count > MAX_FILES + 1:
                        raise BackupError(f"{source.name} is too large to be a backup of configs")
                    handle = tar.extractfile(member)
                    data = handle.read(limit + 1) if handle else b""
                    if member.name == "manifest.json":
                        manifest = self._parse(data)
                    elif self._store(data) != sha:
                        raise BackupError(f"{source.name} is damaged (checksum mismatch)")
                    else:
                        objects[sha] = len(data)
        except (tarfile.TarError, OSError, EOFError, TypeError, ValueError) as error:  # tarfile trips over some cut off files
            raise BackupError(f"cannot read {source}: {error}") from error
        if manifest is None:
            raise BackupError(f"{source.name} is not an Onigiri backup")
        missing = {e.sha256 for e in manifest.entries if e.sha256} - objects.keys()
        if missing:
            raise BackupError(f"{source.name} is incomplete ({len(missing)} files are missing)")
        return self._distrust(manifest, objects)

    def _distrust(self, backup: Backup, sizes: Mapping[str, int]) -> Backup:
        """Nothing in the list of an imported backup may do more than say which files and settings it has."""
        def line(text: str) -> str:
            return visible(" ".join(text.split()))[:300]

        return replace(backup, id=self._new_id(), kind="imported", created=min(backup.created, time.time()), originals={},
                       note=line(backup.note)[:200], theme=backup.theme if _SLUG.match(backup.theme) else "",
                       skipped=[line(text) for text in backup.skipped[:200]],
                       only=None if backup.only is None else [line(name) for name in backup.only[:200]],
                       entries=[replace(e, size=sizes[e.sha256] if e.sha256 else 0, mode=e.mode & 0o755 | 0o600)
                                for e in backup.entries])


def sound_originals(raw: Any) -> dict[str, dict[str, Any]] | None:
    """Setting -> its value before Onigiri and what Onigiri made of it. Entries of any other shape are dropped."""
    if not isinstance(raw, dict):
        return None
    return {name: {"before": entry["before"], "ours": entry["ours"]} for name, entry in raw.items()
            if isinstance(entry, dict) and isinstance(entry.get("ours"), list) and "before" in entry
            and (entry["before"] is None or isinstance(entry["before"], str))}
