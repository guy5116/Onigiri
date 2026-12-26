"""The staging area: every change is made here first and compared with the disk before anything is written.

Targets read and write through a Stage. Because reads see earlier writes, several targets can add to the same file (fish,
Tide and fzf all touch config.fish) and still end up as one clean change.
"""

from __future__ import annotations

import difflib
import os
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from onigiri import fsio
from onigiri.ctx import Ctx
from onigiri.errors import ConflictError, TargetError


_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".jxl", ".gif", ".bmp", ".ico", ".ttf", ".otf"}  # nobody runs these
_MAX_DIFF = 1024 * 1024


def visible(text: str) -> str:
    """Names and contents of files for a terminal, with control characters spelled out: they could rub out other lines.

    The icons of Nerd Fonts are in a private area of Unicode and stay as they are.
    """
    return "".join(ch if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp") else ascii(ch)[1:-1]
                   for ch in text)


def count(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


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
        """Unified diff for people. Pictures and very large files are summed up in one line.

        A shell also runs a script with a few odd bytes in it, so those are spelled out instead of calling it "not text".
        """
        before, after, name = self.before or b"", self.after or b"", visible(ctx.tilde(self.path))
        size = f"{name}: {len(before)} → {len(after)} bytes"
        if self.path.suffix.lower() in _PICTURES:
            return f"{size} (not text)\n"
        if len(before) + len(after) > _MAX_DIFF:
            return f"{size} (too large to show here; look at the file itself)\n"
        old, new = (data.decode("utf-8", "backslashreplace").splitlines() for data in (before, after))
        lines = list(difflib.unified_diff(old, new, "/dev/null" if self.before is None else name,
                                          "/dev/null" if self.after is None else name, lineterm=""))
        return "\n".join(map(visible, lines)) + "\n" if lines else f"{size} (only the line ends differ)\n"


@dataclass(frozen=True)
class SettingChange:
    provider: str
    key: str
    before: str | None
    after: str | None

    @property
    def name(self) -> str:
        return f"{self.provider} {self.key}"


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
        self._live: dict[tuple[str, str], str | None] = parent._live if parent else {}  # the same for settings
        self._same: dict[str, Path] = parent._same if parent else {}  # real file -> the name under which it was changed first
        self._made: set[Path] = parent._made if parent else set()  # files that held nothing but our lines
        self._settings: dict[tuple[str, str], str | None] = {}
        self.notes: list[str] = []  # things worth telling the person, e.g. "your fastfetch function overrides this"

    # ---- files
    def _key(self, path: Path) -> Path:
        path = Path(os.path.normpath(path))
        if not path.is_absolute():
            raise ValueError(f"stage paths are absolute, got {path}")
        return self._same.get(os.path.realpath(path), path)  # two configs that are one file through a link are one change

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
        self._remember(path)
        self._files[path] = content.encode("utf-8") if isinstance(content, str) else content
        if mode is not None:
            self._modes[path] = mode

    def delete(self, path: Path) -> None:
        if path.is_symlink() and self.exists(path):  # it was there before us, so it stays, and the file behind it becomes empty
            return self.write(path, b"{}\n" if path.suffix == ".json" else b"")
        path = self._key(path)
        self._remember(path)
        self._files[path] = None

    def _remember(self, path: Path) -> None:
        self.read_bytes(path)
        self._same.setdefault(os.path.realpath(path), path)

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
        block = (f"{before}{_BEGIN} {name} (managed by Onigiri, changes in here are lost; `onigiri eject` removes it){after}\n"
                 f"{body.rstrip(chr(10))}\n{before}{_END} {name}{after}\n")
        text = self.read(path) or ""
        span = self._find_block(path, text, name)
        # A blank line between, also if the file is empty. Without one, remove_block knows that the last line did not end, or
        # that there was no file at all. Some targets take their lines out first and add them again
        key = self._key(path)
        gap = "\n" if text or self._disk[key] is not None and key not in self._made else ""
        if span:
            new = text[:span[0]] + block + text[span[1]:]
        elif at == "start":
            new = block + gap + text
        else:
            new = text + gap + block
        self.write(path, new)

    def remove_block(self, path: Path, name: str) -> bool:
        if b"onigiri" not in (self.read_bytes(path) or b""):  # then it does not matter whether it is text at all
            return False
        text = self.read(path)
        span = self._find_block(path, text, name) if text else None
        if not span:
            return False
        head, tail = text[:span[0]], text[span[1]:]
        gap = "\r\n" if text[:span[1]].endswith("\r\n") else "\n"  # an editor may have changed all line ends
        if not head and not tail and not path.is_symlink():  # a link was there before us
            self._made.add(self._key(path))
            self.delete(path)  # there was no file before our block
            return True
        ours_follows = tail.startswith(gap) and _BEGIN in tail[len(gap):].split("\n", 1)[0]
        ours_before = tail.startswith(gap) and _END in head.removesuffix(gap).rstrip("\r\n").rpartition("\n")[2]
        if not tail or head and (ours_follows or ours_before):  # each block brought one blank line
            head = head.removesuffix(gap)
        elif not head:  # likewise, for blocks at the start
            tail = tail.removeprefix(gap)
        self.write(path, head + tail)
        return True

    # ---- settings that are not files (see desktop.py)
    def get_setting(self, provider: str, key: str) -> str | None:
        stage: Stage | None = self
        while stage:
            if (provider, key) in stage._settings:
                return stage._settings[provider, key]
            stage = stage.parent
        return self.live(provider, [key])[key]

    def live(self, provider: str, keys: Iterable[str]) -> dict[str, str | None]:
        """What these settings are right now, without what is staged. All in one question, and never twice."""
        keys = list(keys)
        unknown = [key for key in keys if (provider, key) not in self._live]
        self._live.update({(provider, key): value for key, value in self.ctx.providers[provider].get(unknown).items()})
        return {key: self._live[provider, key] for key in keys}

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
            now = self.live(provider, values)
            changes += [SettingChange(provider, k, now[k], v) for k, v in values.items() if now[k] != v]
        return changes


def touched(changes: Iterable[FileChange], *roots: Path) -> bool:
    return any(change.path == root or change.path.is_relative_to(root) for change in changes for root in roots)
