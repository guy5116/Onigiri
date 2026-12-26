"""The staging area: every change is made here first and compared with the disk before anything is written.

Targets read and write through a Stage. Because reads see earlier writes, several targets can add to the same file (fish,
Tide and fzf all touch config.fish) and still end up as one clean change.
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.errors import ConflictError, TargetError


@dataclass(frozen=True)
class FileChange:
    path: Path
    before: bytes | None  # None: does not exist yet
    after: bytes | None  # None: will be deleted
    mode: int | None = None  # for new files

    @property
    def kind(self) -> str:
        return "create" if self.before is None else "delete" if self.after is None else "change"

    def diff(self, ctx: Ctx) -> str:
        """Unified diff for people. Binary files are summed up in one line."""
        name = ctx.tilde(self.path)
        try:
            old = (self.before or b"").decode("utf-8")
            new = (self.after or b"").decode("utf-8")
        except UnicodeDecodeError:
            return f"{name}: {len(self.before or b'')} → {len(self.after or b'')} bytes (not text)\n"
        lines = difflib.unified_diff(old.splitlines(), new.splitlines(), "/dev/null" if self.before is None else name,
                                     "/dev/null" if self.after is None else name, lineterm="")
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class SettingChange:
    provider: str
    key: str
    before: str | None
    after: str | None


# How a managed block is commented, per kind of file: (before the text, after the text)
COMMENTS = {"#": ("# ", ""), "//": ("// ", ""), "--": ("-- ", ""), ";": ("; ", ""), '"': ('" ', ""),
            "/*": ("/* ", " */"), "<!--": ("<!-- ", " -->")}
_BEGIN = ">>> onigiri"
_END = "<<< onigiri"


class Stage:
    def __init__(self, ctx: Ctx, parent: Stage | None = None):
        self.ctx = ctx
        self.parent = parent
        self._files: dict[Path, bytes | None] = {}
        self._modes: dict[Path, int] = {}
        self._disk: dict[Path, bytes | None] = parent._disk if parent else {}  # what we saw, to notice other writers
        self._settings: dict[tuple[str, str], str | None] = {}
        self.notes: list[str] = []  # things worth telling the person, e.g. "your fastfetch function overrides this"

    # ---- files
    def _key(self, path: Path) -> Path:
        path = Path(os.path.normpath(path))
        if not path.is_absolute():
            raise ValueError(f"stage paths are absolute, got {path}")
        return path

    def read_bytes(self, path: Path) -> bytes | None:
        path = self._key(path)
        stage: Stage | None = self
        while stage:
            if path in stage._files:
                return stage._files[path]
            stage = stage.parent
        if path not in self._disk:
            self._disk[path] = fsio.read_bytes(path)
        return self._disk[path]

    def read(self, path: Path) -> str | None:
        """Text, or None if there is no such file."""
        data = self.read_bytes(path)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise TargetError(f"{self.ctx.tilde(path)} is not UTF-8 text, so it is left alone") from None

    def exists(self, path: Path) -> bool:
        return self.read_bytes(path) is not None

    def write(self, path: Path, content: str | bytes, mode: int | None = None) -> None:
        path = self._key(path)
        self.read_bytes(path)  # remember what is there now
        self._files[path] = content.encode("utf-8") if isinstance(content, str) else content
        if mode is not None:
            self._modes[path] = mode

    def delete(self, path: Path) -> None:
        path = self._key(path)
        self.read_bytes(path)
        self._files[path] = None

    # ---- a few marked lines inside somebody else's file
    def _find_block(self, path: Path, text: str, name: str) -> tuple[int, int] | None:
        begins = [m.start() for m in re.finditer(rf"^[^\n]*{re.escape(_BEGIN)} {re.escape(name)}(?![\w-])[^\n]*$", text, re.M)]
        ends = [m.end() for m in re.finditer(rf"^[^\n]*{re.escape(_END)} {re.escape(name)}(?![\w-])[^\n]*$", text, re.M)]
        if not begins and not ends:
            return None
        if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
            raise ConflictError(f"the Onigiri lines in {self.ctx.tilde(path)} are damaged",
                                f"Delete every line there that mentions 'onigiri {name}' and try again.")
        end = ends[0]
        return begins[0], end + 1 if text[end:end + 1] == "\n" else end

    def get_block(self, path: Path, name: str) -> str | None:
        """The lines between the marks, or None."""
        text = self.read(path)
        span = self._find_block(path, text, name) if text else None
        if not span:
            return None
        return "\n".join(text[span[0]:span[1]].rstrip("\n").split("\n")[1:-1])

    def set_block(self, path: Path, name: str, body: str, *, comment: str, at: str = "end") -> None:
        """Add or refresh a marked block. Everything outside the marks stays byte for byte as it was."""
        before, after = COMMENTS[comment]
        block = (f"{before}{_BEGIN} {name} (managed by Onigiri; `onigiri eject` removes it){after}\n"
                 f"{body.rstrip(chr(10))}\n{before}{_END} {name}{after}\n")
        text = self.read(path) or ""
        span = self._find_block(path, text, name)
        if span:
            new = text[:span[0]] + block + text[span[1]:]
        elif at == "start":
            new = block + ("\n" + text if text else "")
        else:
            new = text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text else "") + block
        self.write(path, new)

    def remove_block(self, path: Path, name: str) -> bool:
        text = self.read(path)
        span = self._find_block(path, text, name) if text else None
        if not span:
            return False
        head, tail = text[:span[0]], text[span[1]:]
        if head.endswith("\n\n") and not tail:  # the blank line set_block put in front
            head = head[:-1]
        if not head and tail.startswith("\n"):  # likewise, for blocks at the start
            tail = tail[1:]
        if not (head + tail).strip():
            self.delete(path)  # the file held nothing but our block
        else:
            self.write(path, head + tail)
        return True

    # ---- settings that are not files (see desktop.py)
    def get_setting(self, provider: str, key: str) -> str | None:
        stage: Stage | None = self
        while stage:
            if (provider, key) in stage._settings:
                return stage._settings[provider, key]
            stage = stage.parent
        return self.ctx.providers[provider].get([key])[key]

    def set_setting(self, provider: str, key: str, value: str | None) -> None:
        if not self.ctx.providers[provider].valid_key(key):
            raise ValueError(f"{provider} does not allow {key!r}; extend desktop.py first")
        self._settings[provider, key] = value

    # ---- results
    def merge(self, child: Stage) -> None:
        self._files.update(child._files)
        self._modes.update(child._modes)
        self._settings.update(child._settings)
        self.notes += child.notes

    def file_changes(self) -> list[FileChange]:
        """Only real differences. Files that already look right are not touched at all."""
        return [FileChange(p, self._disk[p], new, self._modes.get(p))
                for p, new in sorted(self._files.items()) if new != self._disk[p]]

    def setting_changes(self) -> list[SettingChange]:
        wanted: dict[str, dict[str, str | None]] = {}
        for (provider, key), value in self._settings.items():
            wanted.setdefault(provider, {})[key] = value
        changes = []
        for provider, values in wanted.items():
            now = self.ctx.providers[provider].get(values)
            changes += [SettingChange(provider, k, now[k], v) for k, v in values.items() if now[k] != v]
        return changes

    def materialize(self, source: Path, destination: Path, *, max_bytes: int = 20 * 1024 * 1024) -> Path:
        """Copy a config folder with the staged changes on top, so that the app's own checker can look at the result.

        Links are followed; anything that is not a regular file is left out.
        """
        source = self._key(source)
        total = 0
        destination.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            for folder, folders, names in os.walk(source, followlinks=False):
                folders[:] = [d for d in folders if d != ".git"]
                for name in names:
                    path = Path(folder) / name
                    try:
                        info = path.stat()
                    except OSError:
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    total += info.st_size
                    if total > max_bytes:
                        raise TargetError(f"{self.ctx.tilde(source)} is too large to be checked safely")
                    target = destination / path.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
        layers: list[Stage] = []
        stage: Stage | None = self
        while stage:
            layers.append(stage)
            stage = stage.parent
        for layer in reversed(layers):
            for path, data in layer._files.items():
                if path.is_relative_to(source):
                    target = destination / path.relative_to(source)
                    if data is None:
                        target.unlink(missing_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(data)
        return destination


def touched(changes: Iterable[FileChange], *roots: Path) -> bool:
    return any(change.path == root or change.path.is_relative_to(root) for change in changes for root in roots)
