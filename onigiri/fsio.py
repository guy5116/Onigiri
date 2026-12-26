"""Reading and writing files so that a crash, a full disk or a second program never leaves half a config."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from onigiri.errors import ConflictError, OnigiriError

MAX_CONFIG = 32 * 1024 * 1024  # nothing we edit is anywhere near this
TEMPORARY = (".onigiri-", ".tmp")  # how the names of half-written files start and end


class Changed(ConflictError):
    """Somebody else wrote this file while we were about to."""


class Away(ConflictError):
    """The way there leads through a link to nowhere."""

    def __init__(self, why: str):
        super().__init__(why, "Fix or delete the link first.")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def away(path: Path) -> str:
    """Why this file cannot be looked for: its folder, or the file itself, is a link to somewhere that is not there now, such
    as a drive that is not mounted. Then nobody knows whether the file exists. Else ""."""
    for place in (path, *path.parents):
        if os.path.lexists(place):
            return "" if os.path.exists(place) else f"{place} is a link to {os.path.realpath(place)}, which does not exist"
    return ""


def read_bytes(path: Path, limit: int = MAX_CONFIG) -> bytes | None:
    """The content, or None if there is no such file. Refuses devices, pipes and absurdly large files.

    A file link to nowhere counts as no file. But in a folder that is a link to nowhere, nobody knows what there is.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except (FileNotFoundError, NotADirectoryError):
        why = "" if os.path.lexists(path) else away(path)
        if why:
            raise Away(why) from None
        return None
    except OSError as error:
        raise OnigiriError(f"cannot read {path}: {error.strerror}") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OnigiriError(f"{path} is not a regular file")
        if info.st_size > limit:
            raise OnigiriError(f"{path} is larger than {limit // 1024 // 1024} MB, which is not a config file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)


def real_target(path: Path) -> Path:
    """Follow symlinks, so that dotfiles kept in a git repo (stow, chezmoi...) stay links and the real file is edited."""
    why = away(path)
    if why:  # writing there would fill the folder in which a drive is to be mounted
        raise Away(why)
    return Path(os.path.realpath(path))


def mounted(path: Path) -> bool:
    """Is something mounted on this very file? Then it can be written to, but not replaced."""
    try:
        lines = Path("/proc/self/mountinfo").read_bytes().splitlines()
    except OSError:
        return False
    spelled = re.sub(rb"[ \t\n\\]", lambda odd: b"\\%03o" % odd[0][0], os.fsencode(path))
    return any(line.split(b" ", 5)[4] == spelled for line in lines)


def locked(path: Path, *, remove: bool = False) -> str:
    """Why this file cannot be written (or removed), or "". Better known before anything was changed."""
    try:
        real = path if remove else real_target(path)
        if real.exists() and not real.is_symlink():  # to remove a link, it does not matter where it leads
            info = real.stat()
            if info.st_uid != os.geteuid():
                return "it belongs to another user"
            if info.st_mode & stat.S_IWUSR and not os.access(real, os.W_OK):  # chattr +i, or mounted read-only
                return "it is protected against changes"
            if mounted(real):
                return "something is mounted on it, so it cannot be replaced"
        folder = next(p for p in real.parents if p.exists())
        return "" if os.access(folder, os.W_OK | os.X_OK) else "its folder is write-protected"
    except (OSError, OnigiriError) as error:
        return str(error)


def _take_over(old: Path, info: os.stat_result, fd: int) -> None:
    """Group, access lists and other attributes of the file that is about to be replaced, as far as we may."""
    with contextlib.suppress(OSError):
        if info.st_gid != os.fstat(fd).st_gid:
            os.fchown(fd, -1, info.st_gid)
    with contextlib.suppress(OSError):
        for name in os.listxattr(old):
            with contextlib.suppress(OSError):
                os.setxattr(fd, name, os.getxattr(old, name))


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


_ANYTHING = object()


def atomic_write(path: Path, data: bytes, mode: int | None = None, *, expected: Any = _ANYTHING) -> None:
    """Old content or new content, never something in between, also if the power goes out.

    `expected`: what the file has to hold (None: not exist) at the last moment, or it stays as it is. Bringing the new content
    to a slow disk takes long enough for an editor to save.
    """
    real = real_target(path)
    parent = real.parent
    parent.mkdir(parents=True, exist_ok=True)
    info = None
    try:
        info = real.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ConflictError(f"{path} exists but is not a regular file")
        if info.st_uid != os.geteuid():
            raise ConflictError(f"{real} belongs to another user", "Onigiri only changes your own files.")
        if mode is None:
            mode = stat.S_IMODE(info.st_mode)
    except FileNotFoundError:
        pass
    fd, name = tempfile.mkstemp(prefix=TEMPORARY[0], suffix=TEMPORARY[1], dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            if info:
                _take_over(real, info, handle.fileno())
            os.fchmod(handle.fileno(), mode if mode is not None else 0o644)
            os.fsync(handle.fileno())
        if expected is not _ANYTHING and read_bytes(path) != expected:
            raise Changed(f"{path} was changed by another program just now", "Try again.")
        os.replace(name, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
    _fsync_dir(parent)


def sweep(folder: Path, older: float = 0) -> None:
    """Remove what a killed Onigiri left half written. The caller holds the lock, so nobody is writing here. But themes and
    hotkeys are saved without it: `older` leaves alone what is younger than so many seconds."""
    for path in folder.glob("*".join(TEMPORARY)):
        with contextlib.suppress(OSError):
            if not older or abs(time.time() - path.stat().st_mtime) > older:
                path.unlink()


def remove(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
        _fsync_dir(path.parent)


def private_dir(path: Path) -> Path:
    """A folder only its owner can look into."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        path.chmod(0o700)
    return path


@contextlib.contextmanager
def lock(path: Path, wait: float = 10) -> Iterator[None]:
    """One Onigiri at a time (the GUI and a terminal, say). The lock vanishes with the process, so it cannot go stale."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError as error:
        raise OnigiriError(f"cannot write {path}: {error.strerror}") from error
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ConflictError("another Onigiri is changing things right now", "Try again when it is done.") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)
