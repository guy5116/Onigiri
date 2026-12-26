"""Backups of configs: any time by hand, and automatically before every change.

Layout of ~/.local/share/onigiri/backups (readable by you only):
  <id>/manifest.json   which files and settings, with their checksums
  objects/ab/cdef...   the contents, stored once however many backups share them

Restoring trusts nothing: checksums are verified, and only places that some target declares as its own can be written.
That matters for backups imported from elsewhere, which could otherwise plant files such as ~/.ssh/authorized_keys.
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
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from onigiri import __version__, fsio
from onigiri.ctx import Ctx
from onigiri.errors import BackupError, OnigiriError
from onigiri.stage import FileChange, SettingChange

FORMAT = 1
MAX_FILE = 25 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
MAX_FILES = 20000
KEEP_AUTO = 40
KINDS = ("manual", "auto", "imported")
# Never copied, whatever a target declares: secrets, histories, caches, version control
EXCLUDE = (".git", "__pycache__", "*.pyc", "node_modules", ".credentials.json", ".claude.json", "*credential*", "*secret*",
           "*.key", "*.pem", "*.kdbx", "*.enc", "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.token", "token", "tokens.json", "*history*", "fish_variables*",
           "clipboard", "*.log", "*.lock", "*.sock", ".onigiri-*.tmp", "buffers", "backups", "lazy-lock.json")
_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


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
    skipped: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(e.size for e in self.entries)


def excluded(name: str) -> bool:
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in EXCLUDE)


class Backups:
    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.dir = ctx.own_data / "backups"
        self.objects = self.dir / "objects"

    # ---- names of places
    def _roots(self) -> dict[str, Path]:
        return {"config": self.ctx.config, "data": self.ctx.data, "state": self.ctx.state, "home": self.ctx.home}

    def _split(self, path: Path) -> tuple[str, str]:
        for name, root in self._roots().items():
            if path.is_relative_to(root):
                return name, path.relative_to(root).as_posix()
        raise BackupError(f"{path} is outside your home folder and is not backed up")

    def path_of(self, entry: Entry) -> Path:
        pure = PurePosixPath(entry.path)
        if entry.root not in self._roots() or not entry.path or pure.is_absolute() or ".." in pure.parts or "\0" in entry.path:
            raise BackupError(f"the backup names a place it must not: {entry.root}/{entry.path!r}")
        return self._roots()[entry.root] / pure

    def _allowed(self) -> list[Path]:
        from onigiri.targets import all_targets

        places = [self.ctx.own_config]
        for target in all_targets():
            places += target.sources(self.ctx).paths
        return places

    def may_write(self, path: Path, allowed: Sequence[Path] | None = None) -> bool:
        path = Path(os.path.normpath(path))
        try:
            _, relative = self._split(path)
        except BackupError:
            return False
        if any(excluded(part) for part in PurePosixPath(relative).parts):
            return False
        return any(path == place or path.is_relative_to(place) for place in (allowed or self._allowed()))

    # ---- contents
    def _object(self, sha: str) -> Path:
        if not _SHA.match(sha):
            raise BackupError("the backup is damaged (bad checksum)")
        return self.objects / sha[:2] / sha[2:]

    def _store(self, data: bytes) -> str:
        sha = fsio.digest(data)
        path = self._object(sha)
        if not path.exists():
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
    def _collect(self, paths: Iterable[Path], skipped: list[str]) -> list[Path]:
        found: dict[Path, None] = {}
        for start in paths:
            start = Path(os.path.normpath(start))
            if start.is_dir():
                for folder, folders, names in os.walk(start):
                    folders[:] = sorted(d for d in folders if not excluded(d))
                    for name in sorted(names):
                        if not excluded(name):
                            found[Path(folder) / name] = None
            else:
                found[start] = None  # also if missing: "was not there" is worth remembering
            if len(found) > MAX_FILES:
                raise BackupError(f"{self.ctx.tilde(start)} holds more than {MAX_FILES} files; that cannot be right")
        return list(found)

    def create(self, paths: Iterable[Path], settings: Iterable[tuple[str, str]] = (), *, kind: str = "manual", note: str = "",
               theme: str = "", contents: dict[Path, bytes | None] | None = None) -> Backup:
        """Copy files and settings. `contents` avoids reading files a second time (and seeing a different version)."""
        fsio.private_dir(self.dir)
        fsio.private_dir(self.objects)
        backup = Backup(self._new_id(), time.time(), kind, note.strip()[:200], theme)
        total = 0
        for path in self._collect(paths, backup.skipped):
            try:
                data = contents[path] if contents is not None and path in contents else fsio.read_bytes(path, MAX_FILE)
                root, relative = self._split(path)
            except OnigiriError as error:
                if kind == "auto":
                    raise  # an incomplete safety net is none
                backup.skipped.append(f"{self.ctx.tilde(path)}: {error.message}")
                continue
            if data is None:
                backup.entries.append(Entry(root, relative, None))
                continue
            total += len(data)
            if total > MAX_TOTAL:
                raise BackupError(f"this would be more than {MAX_TOTAL // 1024 // 1024} MB of configs; that cannot be right")
            backup.entries.append(Entry(root, relative, self._store(data), len(data), path.stat().st_mode & 0o777))
        wanted: dict[str, list[str]] = {}
        for provider, key in settings:
            wanted.setdefault(provider, []).append(key)
        for provider, keys in wanted.items():
            try:
                values = self.ctx.providers[provider].get(keys)
            except OnigiriError as error:
                if kind == "auto":
                    raise
                backup.skipped.append(f"{provider}: {error.message}")
                continue
            backup.settings += [(provider, key, values[key]) for key in keys]
        self._save(backup)
        return backup

    def _new_id(self) -> str:
        while True:
            new = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
            if not (self.dir / new).exists():
                return new

    def _save(self, backup: Backup) -> None:
        manifest = {"format": FORMAT, "onigiri": __version__, "id": backup.id, "created": backup.created, "kind": backup.kind,
                    "note": backup.note, "theme": backup.theme, "skipped": backup.skipped,
                    "files": [[e.root, e.path, e.sha256, e.size, e.mode] for e in backup.entries],
                    "settings": [list(s) for s in backup.settings]}
        folder = fsio.private_dir(self.dir / backup.id)
        fsio.atomic_write(folder / "manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False).encode(), 0o600)

    # ---- looking at them
    def _parse(self, data: bytes) -> Backup:
        try:
            raw = json.loads(data)
            if raw["format"] != FORMAT:
                raise BackupError("the backup was made by a newer Onigiri")
            entries = [Entry(str(r), str(p), None if s is None else str(s), int(size), int(mode) & 0o777)
                       for r, p, s, size, mode in raw["files"]]
            settings = [(str(p), str(k), None if v is None else str(v)) for p, k, v in raw["settings"]]
            backup = Backup(str(raw["id"]), float(raw["created"]), str(raw["kind"]), str(raw["note"])[:200], str(raw["theme"])[:64],
                            entries, settings, [str(s) for s in raw.get("skipped", [])])
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise BackupError("the backup's list of contents is damaged") from error
        if not _ID.match(backup.id) or len(entries) > MAX_FILES:
            raise BackupError("the backup's list of contents is damaged")
        for entry in entries:
            self.path_of(entry)
            if entry.sha256 is not None:
                self._object(entry.sha256)
        return backup

    def load(self, backup_id: str) -> Backup:
        if backup_id in ("latest", "last"):
            everything = self.list()
            if not everything:
                raise BackupError("there are no backups yet", "Make one with `onigiri backup create`.")
            return everything[0]
        if not _ID.match(backup_id):
            matches = [b for b in self.list() if b.id.startswith(backup_id)] if backup_id else []
            if len(matches) == 1:
                return matches[0]
            raise BackupError(f"there is no backup {backup_id!r}", "See `onigiri backup list`.")
        data = fsio.read_bytes(self.dir / backup_id / "manifest.json")
        if data is None:
            raise BackupError(f"there is no backup {backup_id!r}", "See `onigiri backup list`.")
        return self._parse(data)

    def list(self) -> list[Backup]:
        """Newest first. Damaged ones are left out; `onigiri doctor` reports them."""
        found = []
        if self.dir.is_dir():
            for folder in self.dir.iterdir():
                if _ID.match(folder.name):
                    try:
                        found.append(self.load(folder.name))
                    except OnigiriError:
                        continue
        return sorted(found, key=lambda b: b.created, reverse=True)

    def damaged(self) -> list[str]:
        """Full check of every backup, for doctor."""
        bad = []
        if self.dir.is_dir():
            for folder in sorted(self.dir.iterdir()):
                if _ID.match(folder.name):
                    try:
                        for entry in self.load(folder.name).entries:
                            self.content(entry)
                    except OnigiriError as error:
                        bad.append(f"{folder.name}: {error.message}")
        return bad

    # ---- going back
    def changes(self, backup: Backup, only: Sequence[Path] | None = None) -> tuple[list[FileChange], list[SettingChange]]:
        """What restoring would change right now. Nothing is written; the engine does that, with its own safety net."""
        allowed = self._allowed()
        files = []
        for entry in backup.entries:
            path = self.path_of(entry)
            if only is not None and not any(path == o or path.is_relative_to(o) for o in only):
                continue
            if not self.may_write(path, allowed):
                raise BackupError(f"the backup wants to write {self.ctx.tilde(path)}, which Onigiri does not manage",
                                  "If this backup is not from you, do not use it.")
            after = self.content(entry)
            before = fsio.read_bytes(path)
            if before != after:
                files.append(FileChange(path, before, after, entry.mode))
        settings = []
        wanted: dict[str, dict[str, str | None]] = {}
        for provider, key, value in backup.settings:
            if provider not in self.ctx.providers or not self.ctx.providers[provider].valid_key(key):
                raise BackupError(f"the backup holds an unknown setting: {provider} {key!r}")
            wanted.setdefault(provider, {})[key] = value
        for provider, values in wanted.items():
            if not self.ctx.providers[provider].available():
                continue
            now = self.ctx.providers[provider].get(values)
            settings += [SettingChange(provider, k, now[k], v) for k, v in values.items() if now[k] != v]
        return files, settings

    # ---- tidying up
    def delete(self, backup_id: str) -> None:
        backup = self.load(backup_id)
        shutil.rmtree(self.dir / backup.id)
        self._collect_garbage()

    def prune(self, keep_auto: int = KEEP_AUTO, protect: Iterable[str] = ()) -> int:
        """Delete the oldest automatic backups. Ones you made yourself are never pruned."""
        protected = set(protect)
        old = [b for b in self.list() if b.kind == "auto"][max(0, keep_auto):]
        gone = [b for b in old if b.id not in protected]
        for backup in gone:
            shutil.rmtree(self.dir / backup.id)
        if gone:
            self._collect_garbage()
        return len(gone)

    def _collect_garbage(self) -> None:
        """Drop contents that no backup uses. If any list is unreadable, keep everything: better safe than tidy."""
        used: set[str] = set()
        for folder in self.dir.iterdir():
            if _ID.match(folder.name):
                try:
                    used |= {e.sha256 for e in self.load(folder.name).entries if e.sha256}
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

    def import_(self, source: Path) -> Backup:
        """Take in an exported backup. Only plain, named, size-checked members are read; nothing is ever 'extracted'."""
        manifest: Backup | None = None
        objects: dict[str, bytes] = {}
        total = 0
        try:
            with tarfile.open(source, "r|gz") as tar:
                for member in tar:
                    sha = member.name.removeprefix("objects/")
                    if not member.isreg() or not (member.name == "manifest.json" or (member.name != sha and _SHA.match(sha))):
                        raise BackupError(f"{source.name} is not an Onigiri backup (unexpected {member.name!r})")
                    total += member.size
                    if member.size > MAX_FILE or total > MAX_TOTAL or len(objects) > MAX_FILES:
                        raise BackupError(f"{source.name} is too large to be a backup of configs")
                    handle = tar.extractfile(member)
                    data = handle.read(MAX_FILE + 1) if handle else b""
                    if member.name == "manifest.json":
                        manifest = self._parse(data)
                    elif fsio.digest(data) != sha:
                        raise BackupError(f"{source.name} is damaged (checksum mismatch)")
                    else:
                        objects[sha] = data
        except (tarfile.TarError, OSError, EOFError) as error:
            raise BackupError(f"cannot read {source}: {error}") from error
        if manifest is None:
            raise BackupError(f"{source.name} is not an Onigiri backup")
        missing = {e.sha256 for e in manifest.entries if e.sha256} - set(objects)
        if missing:
            raise BackupError(f"{source.name} is incomplete ({len(missing)} files are missing)")
        fsio.private_dir(self.dir)
        fsio.private_dir(self.objects)
        for entry in manifest.entries:
            if entry.sha256:
                self._store(objects[entry.sha256])
        manifest.id, manifest.kind = self._new_id(), "imported"
        self._save(manifest)
        return manifest
