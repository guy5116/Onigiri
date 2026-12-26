"""What is being edited: a working copy of one theme, with undo, and nothing of GTK.

A Theme never changes, so every step back is simply the theme from before. The file on disk is only touched by save(), and
only if it still is the one that was opened.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from onigiri import fsio, schema
from onigiri.ctx import Ctx
from onigiri.errors import ConflictError, OnigiriError
from onigiri.theme import BUILTIN_DIR, Library, Theme, given_up

MAX_STEPS = 200
MERGE_SECONDS = 0.8  # a slider that is being dragged makes one step, not two hundred
Listener = Callable[[], None]


@dataclass
class Step:
    before: Theme
    after: Theme
    what: tuple[str, ...]  # the settings it changed
    at: float


def same(a: Theme, b: Theme) -> bool:
    """Would they be the same file?"""
    return (a.slug, a.name, a.author, a.description, a.values, set(a.skip)) == (
        b.slug, b.name, b.author, b.description, b.values, set(b.skip))


class Editor:
    def __init__(self, ctx: Ctx, slug: str, clock: Callable[[], float] = time.monotonic):
        self.ctx = ctx
        self.library = Library(ctx)
        self._clock = clock
        self._listeners: list[Listener] = []
        self.open(slug)

    # ---- opening and saving
    def open(self, slug: str) -> None:
        """Start afresh with this theme. Unsaved edits are gone; asking first is the window's job."""
        seen = self._on_disk(slug)
        theme = self.library.load(slug)
        self.theme = self.saved = theme
        self._seen = seen
        self._past: list[Step] = []
        self._future: list[Step] = []
        self._tell()

    def _on_disk(self, slug: str) -> bytes | None:
        """Of the file the library would load, so that somebody else's edits to it are noticed."""
        own = self.ctx.user_themes / slug / "theme.toml"
        return fsio.read_bytes(own if own.is_file() else BUILTIN_DIR / f"{slug}.toml")

    @property
    def changed_elsewhere(self) -> bool:
        try:
            return self._on_disk(self.theme.slug) != self._seen
        except OnigiriError:  # somebody took the right to read it away
            return True

    @property
    def dirty(self) -> bool:
        return not same(self.theme, self.saved)

    def save(self, *, overwrite: bool = False) -> Theme:
        """Write the theme. Refuses if the file is no longer the one that was opened, unless told to overwrite it."""
        if self.changed_elsewhere and not overwrite:
            raise ConflictError(f"{self.theme.name} was changed by another program while you had it open",
                                "Load it again to see those changes, or overwrite them with yours.")
        self.saved = self.theme = self.library.save(self.theme)
        self._seen = self._on_disk(self.theme.slug)
        self._tell()
        return self.saved

    def drop(self) -> None:
        """Give up the unsaved edits. Works without the disk, because the file may be gone by now."""
        self.theme, self._past, self._future = self.saved, [], []
        self._tell()

    def snapshot(self) -> Theme:
        """A copy for another thread. A Theme keeps what it has worked out, and that memory must not be shared."""
        return replace(self.theme, _cache={})

    # ---- looking
    def get(self, key: str) -> Any:
        return self.theme.get(key)

    def is_set(self, key: str) -> bool:
        return key in self.theme.values

    # ---- changing
    def set(self, key: str, value: Any) -> None:
        """Raises ThemeError, and changes nothing, if the value is not allowed."""
        self.set_many({key: value})

    def unset(self, key: str) -> None:
        self.set_many({key: None})

    def set_many(self, changes: Mapping[str, Any]) -> None:
        """Several settings as one step. None takes a setting out of the theme.

        A drag starts from the theme before it: a colour that only cannot be read on the way must not be given up.
        """
        what = tuple(sorted(changes))
        last = self._going_on(what)
        self._step((last.before if last else self.theme).with_values(dict(changes)), what)

    def set_skip(self, target: str, skip: bool) -> None:
        """Whether this theme leaves an app alone."""
        others = [t for t in self.theme.skip if t != target]
        self._step(replace(self.theme, skip=tuple(sorted([*others, target] if skip else others)), _cache={}), (f"skip {target}",))

    def _going_on(self, what: tuple[str, ...]) -> Step | None:
        """The last step, if the same settings are still being changed."""
        last = self._past[-1] if self._past and not self._future else None
        return last if last and last.what == what and self._clock() - last.at < MERGE_SECONDS else None

    def _step(self, after: Theme, what: tuple[str, ...]) -> None:
        if same(after, self.theme):
            return
        now, last = self._clock(), self._going_on(what)
        if last:
            last.after, last.at = after, now
            if same(last.before, after):
                self._past.pop()
        else:
            self._past = [*self._past[-MAX_STEPS + 1:], Step(self.theme, after, what, now)]
        self._future = []
        self.theme = after
        self._tell()

    @property
    def can_undo(self) -> bool:
        return bool(self._past)

    @property
    def can_redo(self) -> bool:
        return bool(self._future)

    def undo(self) -> None:
        if self._past:
            step = self._past.pop()
            self._future.append(step)
            self.theme = step.before
            self._tell()

    def redo(self) -> None:
        if self._future:
            step = self._future.pop()
            step.at = float("-inf")  # the next edit is a step of its own
            self._past.append(step)
            self.theme = step.after
            self._tell()

    def _named(self, step: Step | None) -> str:
        if not step:
            return ""
        first = step.what[0]
        if first.startswith("skip "):
            return first.removeprefix("skip ")
        return schema.field(first).label if len(step.what) == 1 else f"{len(step.what)} settings"

    @property
    def undo_label(self) -> str:
        """What undo would take back, in words, for the button's tooltip."""
        return self._named(self._past[-1] if self._past else None)

    @property
    def redo_label(self) -> str:
        return self._named(self._future[-1] if self._future else None)

    @property
    def gave_up(self) -> list[str]:
        """Colours that the last edit made automatic, because they could not be read any more."""
        last = self._past[-1] if self._past else None
        return given_up(last.before, last.after, last.what) if last else []

    def difference(self) -> tuple[str, Any, Any] | None:
        """The setting changed last that still differs from the saved theme: (key, saved value, value now)."""
        for step in reversed(self._past):
            for key in step.what:
                if not key.startswith("skip ") and self.theme.values.get(key) != self.saved.values.get(key):
                    return key, self.saved.get(key), self.theme.get(key)
        return None

    # ---- telling others
    def listen(self, listener: Listener) -> Callable[[], None]:
        """Called after every change. Returns a function that ends it."""
        self._listeners.append(listener)

        def stop() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return stop

    def _tell(self) -> None:
        for listener in list(self._listeners):
            listener()
