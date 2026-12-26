"""Background jobs, so that the window never waits. No GTK in here either: whoever makes a Jobs says how to get back to the
main loop.

look()    only reads. Any number at once. A newer job with the same name replaces an older one, whose result is dropped.
change()  changes something. One at a time, and the window stays open until it is done.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Done = Callable[[Any], None]
Failed = Callable[[BaseException], None]


@dataclass
class _Look:
    work: Callable[[], Any]
    done: Done
    failed: Failed


class Jobs:
    def __init__(self, post: Callable[[Callable[[], None]], Any], failed: Failed):
        self._post = post  # runs a function on the main loop, soon
        self._failed = failed  # for jobs that do not say what to do about errors
        self._running: dict[str, _Look] = {}
        self._waiting: dict[str, _Look] = {}
        self._dropped: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self.changing = ""  # what is being changed right now, in words

    # ---- reading
    def look(self, name: str, work: Callable[[], Any], done: Done, failed: Failed | None = None) -> None:
        """While one job of this name runs, only the newest further one is kept. So a slider cannot pile up work."""
        job = _Look(work, done, failed or self._failed)
        if name in self._running:
            self._waiting[name] = job
            return
        self._dropped.discard(name)
        self._running[name] = job
        threading.Thread(target=self._look, args=(name, job), daemon=True, name=name).start()

    def forget(self, name: str) -> None:
        """Nobody waits for this result any more."""
        self._waiting.pop(name, None)
        if name in self._running:
            self._dropped.add(name)

    def _look(self, name: str, job: _Look) -> None:
        result, error = _attempt(job.work)
        self._post(lambda: self._looked(name, job, result, error))

    def _looked(self, name: str, job: _Look, result: Any, error: BaseException | None) -> None:
        self._running.pop(name, None)
        later = self._waiting.pop(name, None)
        dropped = name in self._dropped
        self._dropped.discard(name)
        if later:
            self.look(name, later.work, later.done, later.failed)
        elif not dropped:
            job.failed(error) if error else job.done(result)

    # ---- changing
    def change(self, what: str, work: Callable[[], Any], done: Done, failed: Failed | None = None) -> bool:
        """False, and nothing happens, while another change is running."""
        if self.changing:
            return False
        self.changing = what
        self._tell()

        def run() -> None:
            result, error = _attempt(work)
            self._post(lambda: finish(result, error))

        def finish(result: Any, error: BaseException | None) -> None:
            self.changing = ""
            self._tell()
            (failed or self._failed)(error) if error else done(result)

        threading.Thread(target=run, daemon=False, name="change").start()
        return True

    def listen(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def _tell(self) -> None:
        for listener in list(self._listeners):
            listener()


def _attempt(work: Callable[[], Any]) -> tuple[Any, BaseException | None]:
    try:
        return work(), None
    except BaseException as error:  # also SystemExit: a thread that dies in silence would leave the window waiting forever
        return None, error
