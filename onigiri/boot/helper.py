#!/usr/bin/python3 -I
"""The only part of Onigiri that ever runs as root: it changes the look of the boot menu (Limine) and the boot splash (Plymouth).

    boot-helper status | list | check | install | undo | backup | restore <id>

It is installed as /usr/lib/onigiri/boot-helper, owned by root, and started with pkexec. A request is JSON on standard
input: colours, numbers and pictures, never a path and never a script. Answers are lines of JSON (plain text on a terminal).
docs/BOOT.md explains the design, docs/RECOVERY.md what to do if a start ever goes wrong.

The rules it lives by
  * Look first. Every reason to refuse is checked before the first byte is written.
  * Know the way back. Whatever may change is copied first. After an error the old content returns, byte for byte.
  * Boot entries are sacred. In limine.conf only look settings above the first entry change, never anything else.
  * Nothing foreign gets into the boot files. Pictures are taken apart and written anew, the splash script comes from the
    template in this file, and every value has a narrow pattern.
  * One kernel at a time. The other one keeps its old splash, as a way to start if the new one misbehaves.

One file and only the standard library on purpose, so that it can be read from top to bottom before it is trusted.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import re
import resource
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

PROTOCOL = 1
HEADER = "Written by Onigiri. Changes here are lost; edit the theme instead (onigiri gui, or onigiri edit)."
MB = 1024 * 1024

MAX_REQUEST = 64 * MB
MAX_CONF = 4 * MB

STATE = "/var/lib/onigiri/boot"  # only root may look inside
LOCK = "/run/onigiri-boot.lock"
BOOT_LOCK = "/run/lock/boot-partition.lock"  # shared with limine-entry-tool, limine-mkinitcpio and limine-snapper-sync
WORK = "/var/tmp"
PATIENCE = 600  # seconds to wait for another boot tool before putting things back is given up
KEEP_AUTOMATIC = 10  # backups made before a change; the ones you make yourself are kept until you delete them

THEMES = "/usr/share/plymouth/themes"
THEME = f"{THEMES}/onigiri"
PLYMOUTH_CONF = "/etc/plymouth/plymouthd.conf"
LIMIT_UNITS = ("start", "switch-root", "read-write", "quit-wait", "switch-root-initramfs", "reboot", "poweroff", "halt", "kexec")
LIMITS = {unit: f"/etc/systemd/system/plymouth-{unit}.service.d/onigiri.conf" for unit in LIMIT_UNITS}


class Refused(Exception):
    """Something is not as it has to be. Raised before anything was changed, or after everything was put back."""

    def __init__(self, message: str, hint: str = "", safe: bool = True):
        super().__init__(message)
        self.message, self.hint, self.safe = message, hint, safe


# ---------------------------------------------------------------------------------------------------- talking
class Talk:
    """Lines of JSON for Onigiri, or plain text if a person runs the helper in a terminal."""

    def __init__(self, stream: Any = None, plain: bool = False):
        self.stream, self.plain = stream, plain

    def _line(self, text: str) -> None:
        # Nobody may be listening any more (a closed window). Whatever happens here must not stop a change half way.
        with contextlib.suppress(Exception):
            (self.stream or sys.stdout).write(text + "\n")
            (self.stream or sys.stdout).flush()

    def progress(self, text: str) -> None:
        self._line(f"... {text}" if self.plain else json.dumps({"progress": text}))

    def answer(self, reply: dict[str, Any]) -> None:
        if not self.plain:
            self._line(json.dumps(reply))
        elif reply["ok"] and "message" in reply:
            self._line(f"DONE: {reply['message']}" + "".join(f"\nNote: {note}" for note in reply.get("warnings", ())))
        elif reply["ok"]:
            self._line(json.dumps(reply, indent=2))
        else:
            self._line(f"STOPPED: {reply['error']}\n{reply['hint']}".rstrip())
            self._line("It is safe to restart." if reply["safe_to_restart"] else "DO NOT RESTART YET.")


# ---------------------------------------------------------------------------------------------------- the machine
class Done(NamedTuple):
    code: int
    out: str  # what the program printed, errors included

    @property
    def ok(self) -> bool:
        return self.code == 0

    def tail(self, lines: int = 6) -> str:
        """The end of it, without colours and other control characters."""
        text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]|[^\n\x20-\x7e\xa0-\uffff]", "", self.out)
        return "\n".join(text.strip().split("\n")[-lines:])[-800:]


class Mount(NamedTuple):
    point: str
    inside: str  # which part of the file system is mounted here, for btrfs the subvolume
    kind: str
    options: frozenset[str]
    device: str


class System:
    """Every file that is read or written and every program that is started goes through here.

    Tests pass a folder that plays the whole machine. There is no way to do that from outside: not by argument, not by
    environment, not by request.
    """

    def __init__(self, root: str | os.PathLike = "/"):
        self.root = Path(root)
        self.stopped = ""  # the name of a signal that asked us to stop

    def at(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    # ---- looking
    def read(self, path: str, limit: int = MAX_CONF) -> bytes | None:
        """The content, or None if there is no such file. Never follows a link and never opens anything but a file."""
        try:
            fd = os.open(self.at(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise OSError(f"{path} is a link, and only plain files are changed") from None
            raise
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"{path} is not a regular file")
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise OSError(f"{path} is larger than it should be")
        return data

    def text(self, path: str) -> str:
        """For /proc, /sys and small configs. Empty if the file cannot be read."""
        try:
            return (self.at(path).read_bytes()[:MAX_CONF]).decode("utf-8", "replace")
        except OSError:
            return ""

    def names(self, path: str) -> list[str]:
        try:
            return sorted(os.listdir(self.at(path)))
        except OSError:
            return []

    def is_file(self, path: str) -> bool:
        return self.at(path).is_file()

    def is_dir(self, path: str) -> bool:
        return self.at(path).is_dir()

    def free(self, path: str) -> int:
        info = os.statvfs(self.at(path))
        return info.f_bavail * info.f_frsize

    def mounts(self) -> list[Mount]:
        found = []
        for line in self.text("/proc/self/mountinfo").splitlines():
            left, _, right = line.partition(" - ")
            a, b = left.split(" "), right.split(" ")
            if len(a) < 6 or len(b) < 3:
                continue
            plain = [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), a[i]) for i in (3, 4)]
            # "rw" of the mount and of the file system: the kernel makes the latter "ro" after an error on the disk
            options = set(a[5].split(",")) | {o for o in b[2].split(",") if o != "rw"}
            if "ro" in options or "rw" not in b[2].split(","):
                options.discard("rw")
            found.append(Mount(plain[1], plain[0], b[0], frozenset(options), a[2]))
        return found

    def mount(self, point: str) -> Mount | None:
        """What is mounted there. The last one counts: an automatic mount shows up below the real one."""
        return next((m for m in reversed(self.mounts()) if m.point == point), None)

    # ---- changing. Each change announces itself first, so that tests can make every single one fail
    def effect(self, what: str) -> None:
        """Called before every change to the disk."""

    def put(self, path: str, data: bytes, mode: int | None = 0o644) -> None:
        """Old content or new content, never something in between, also if the power goes out.

        FAT has no journal. As long as the old file is open its place on the disk is not released, so it stays open until the
        new one has safely arrived. And there the new name only reaches the disk together with the file, not with the folder,
        so both are written out after the swap. mode is None on the boot partition, which knows no permissions.
        """
        self.effect(f"write {path}")
        target = self.at(path)
        fresh = target.with_name(target.name + ".onigiri-new")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(fresh)
        old = self._hold(target)
        try:
            fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                if mode is not None:
                    os.fchmod(handle.fileno(), mode)
                os.fsync(handle.fileno())
                if fresh.read_bytes() != data:
                    raise OSError(f"{path} was not written correctly")
                self.effect(f"swap {path}")
                os.replace(fresh, target)
                os.fsync(handle.fileno())
            self._sync_folder(target.parent)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(fresh)
            raise
        finally:
            if old is not None:
                os.close(old)

    @staticmethod
    def _hold(target: Path) -> int | None:
        try:
            return os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None

    @staticmethod
    def _sync_folder(folder: Path) -> None:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def remove(self, path: str) -> None:
        if os.path.lexists(self.at(path)):
            self.effect(f"delete {path}")
            os.unlink(self.at(path))
            self._sync_folder(self.at(path).parent)

    def make_folder(self, path: str, mode: int = 0o755) -> None:
        if not self.is_dir(path):
            parent = os.path.dirname(path)
            if not self.is_dir(parent):
                self.make_folder(parent)
            self.effect(f"create folder {path}")
            os.mkdir(self.at(path), mode)
            os.chmod(self.at(path), mode)

    def remove_folder(self, path: str) -> None:
        """With everything in it. Only for folders that are ours by name, whatever a bug may ask for."""
        if not re.fullmatch(rf"{THEMES}/onigiri(\.new|\.old)?|{WORK}/onigiri-boot-\w+|{STATE}/backups/[\w.-]+", path):
            raise ValueError(f"not ours to delete: {path}")
        if os.path.lexists(self.at(path)):
            self.effect(f"delete folder {path}")
            shutil.rmtree(self.at(path))

    def remove_if_empty(self, path: str) -> None:
        with contextlib.suppress(OSError):
            os.rmdir(self.at(path))

    def rename_folder(self, old: str, new: str) -> None:
        self.effect(f"rename {old} to {new}")
        os.rename(self.at(old), self.at(new))
        self._sync_folder(self.at(new).parent)

    def sync(self, path: str) -> None:
        """Everything on the partition of this folder: programs we start do not wait for the disk."""
        if not self.run("sync", "-f", str(self.at(path)), timeout=300).ok:
            raise OSError(f"the disk with {path} did not confirm the write")
        self._sync_folder(self.at(path))  # on FAT only this makes the drive empty its own cache

    # ---- programs
    def run(self, *argv: str, timeout: float = 60, patient: bool = True) -> Done:
        """Never a shell, always a time limit. patient=False: may be cut off when somebody presses Ctrl+C."""
        try:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/",
                                     start_new_session=True)  # so that Ctrl+C reaches us and not a tool in the middle of its work
        except OSError as error:
            return Done(127, f"{argv[0]}: {error.strerror}")
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, _ = child.communicate(timeout=0.2)
                return Done(child.returncode, out.decode("utf-8", "replace"))
            except subprocess.TimeoutExpired:
                stopped = self.stopped and not patient
                if time.monotonic() > deadline or stopped:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
                    child.communicate()
                    return Done(124, f"{argv[0]} was stopped" if stopped else f"{argv[0]} took longer than {timeout:g} seconds")

    def available(self, *programs: str) -> bool:
        return all(any(os.access(self.at(f"{folder}/{p}"), os.X_OK) for folder in ("/usr/bin", "/usr/sbin")) for p in programs)

    @contextlib.contextmanager
    def awake(self) -> Iterator[None]:
        """No restart, no switching off and no sleep while the boot files are half changed."""
        child = None
        with contextlib.suppress(OSError):
            child = subprocess.Popen(["systemd-inhibit", "--what=shutdown:sleep:handle-lid-switch", "--who=Onigiri",
                                      "--why=The boot files are being changed", "cat"], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            yield
        finally:
            if child:
                with contextlib.suppress(OSError):
                    child.stdin.close()  # cat ends, and the lock with it
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(5)

    @contextlib.contextmanager
    def lock(self, path: str, wait: float, busy: str) -> Iterator[None]:
        """Vanishes with the process, so it cannot be left behind."""
        self.at(path).parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.at(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Refused(busy, "Do not restart yet. Wait a minute and try again.", safe=False) from None
                    time.sleep(0.1)
            yield
        finally:
            os.close(fd)

    def locked(self, path: str) -> bool:
        """Is somebody holding this lock right now?"""
        with contextlib.suppress(FileNotFoundError):
            with open(self.at(path), "rb") as handle:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        return False

    def checkpoint(self) -> None:
        """Somebody pressed Ctrl+C, closed the terminal or ended the session: stop here, between two steps."""
        if self.stopped:
            raise Refused({"SIGINT": "stopped with Ctrl+C", "SIGHUP": "the terminal was closed"}.get(
                self.stopped, f"stopped by the system ({self.stopped})"))


# ---------------------------------------------------------------------------------------------------- pictures and fonts
@dataclass(frozen=True)
class Picture:
    width: int
    height: int
    data: bytes  # a PNG that was written by this file


PNG = b"\x89PNG\r\n\x1a\n"
CHANNELS = {2: 3, 3: 1, 6: 4}  # PNG colour type -> bytes per pixel


def write_png(width: int, height: int, kind: int, rows: bytes, extra: Iterable[tuple[bytes, bytes]] = ()) -> bytes:
    """rows: for each line one filter byte and the pixels."""
    head = struct.pack(">IIBBBBB", width, height, 8, kind, 0, 0, 0)
    chunks = [(b"IHDR", head), *extra, (b"IDAT", zlib.compress(rows, 6)), (b"IEND", b"")]
    return PNG + b"".join(struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
                          for name, body in chunks)


def clean_png(data: bytes, name: str, largest: tuple[int, int]) -> Picture:
    """Check a PNG down to the last byte and write it anew, with nothing in it but the pixels.

    These pictures are decoded by the boot loader and by a program that runs as root before anything else does. So a
    picture never gets there as it came: what they see was packed here.
    """

    def bad(why: str) -> Refused:
        return Refused(f"the picture {name} cannot be used: {why}")

    if not data.startswith(PNG):
        raise bad("it is not a PNG file")
    position, chunks, packed, ended = len(PNG), {}, [], False
    while position < len(data):
        if ended or len(data) - position < 12:
            raise bad("there is something behind its end" if ended else "it is cut off")
        length, kind = struct.unpack_from(">I4s", data, position)
        if length > len(data) - position - 12:
            raise bad("it is cut off")
        body = data[position + 8:position + 8 + length]
        if zlib.crc32(kind + body) != struct.unpack_from(">I", data, position + 8 + length)[0]:
            raise bad("it is damaged")
        if (position == len(PNG)) != (kind == b"IHDR"):
            raise bad("its parts are in the wrong order")
        if kind == b"IDAT":
            if packed and chunks["last"] != b"IDAT":
                raise bad("its parts are in the wrong order")
            packed.append(body)
        elif kind in (b"IHDR", b"PLTE", b"tRNS"):
            if kind in chunks or packed:
                raise bad("its parts are in the wrong order")
            chunks[kind] = body
        elif kind == b"IEND":
            ended = True
        elif not kind[0] & 0x20:  # a capital letter: the picture cannot be understood without this part
            raise bad("it uses an unknown extension")
        chunks["last"] = kind
        position += 12 + length
    if not ended or not packed or len(chunks[b"IHDR"]) != 13:
        raise bad("it is cut off")

    width, height, depth, color, packing, filtering, interlace = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    if not (0 < width <= largest[0] and 0 < height <= largest[1]):
        raise bad(f"it is {width} x {height} pixels, and at most {largest[0]} x {largest[1]} are allowed")
    if depth != 8 or color not in CHANNELS or packing or filtering or interlace:
        raise bad("only plain PNGs are allowed (8 bits per channel, RGB, RGBA or palette, not interlaced)")
    extra = []
    palette = chunks.get(b"PLTE")
    if color == 3:
        if not palette or len(palette) % 3 or len(palette) > 768:
            raise bad("its palette is damaged")
        extra.append((b"PLTE", palette.ljust(768, b"\0")))  # all 256 colours, so no pixel can point behind its end
    if b"tRNS" in chunks and color != 6:
        if len(chunks[b"tRNS"]) != 6 if color == 2 else not 0 < len(chunks[b"tRNS"]) <= len(palette) // 3:
            raise bad("its transparency is damaged")
        extra.append((b"tRNS", chunks[b"tRNS"]))

    line = 1 + width * CHANNELS[color]
    unpacker = zlib.decompressobj()
    try:
        rows = unpacker.decompress(b"".join(packed), line * height + 1)  # never more than the size it claims to have
    except zlib.error:
        raise bad("it is damaged") from None
    if len(rows) != line * height or not unpacker.eof or unpacker.unused_data or max(rows[::line]) > 4:
        raise bad("its content does not fit its size")
    return Picture(width, height, write_png(width, height, color, rows, extra))


def solid_png(color: str, alpha: int = 255, size: int = 8) -> bytes:
    pixel = bytes.fromhex(color[1:]) + bytes([alpha])
    return write_png(size, size, 6, (b"\0" + pixel * size) * size)


def dot_png(color: str, size: int = 14) -> bytes:
    """A round dot with soft edges, shown for each typed character of a password."""
    rows, middle, radius = bytearray(), size / 2, size / 2 - 1
    for y in range(size):
        rows.append(0)
        for x in range(size):
            distance = ((x + 0.5 - middle) ** 2 + (y + 0.5 - middle) ** 2) ** 0.5
            rows += bytes.fromhex(color[1:]) + bytes([round(255 * min(1.0, max(0.0, radius + 0.5 - distance)))])
    return write_png(size, size, 6, bytes(rows))


def clean_font(data: bytes) -> bytes:
    """256 letters of 8 x 16 dots. One without visible letters would leave you with an unreadable menu."""
    glyphs = [data[i:i + 16] for i in range(0, len(data), 16)]
    if len(data) != 4096:
        raise Refused("the font has the wrong size", "It has to be 256 letters of 8 x 16 dots, 4096 bytes.")
    letters = [glyphs[ord(ch)] for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"]
    if not all(4 <= sum(byte.bit_count() for byte in g) <= 90 for g in letters) or len(set(letters)) < 55 or any(glyphs[32]):
        raise Refused("the letters of the font cannot be read")
    return data


def contrast(a: str, b: str) -> float:
    """1 (the same colour) to 21 (black on white), as in the web's accessibility rules. Colours are RRGGBB."""

    def light(color: str) -> float:
        channels = [v / 255 for v in bytes.fromhex(color[-6:])]
        red, green, blue = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    x, y = light(a), light(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


# ---------------------------------------------------------------------------------------------------- requests
_RGB = "[0-9A-Fa-f]{6}"
# What a theme may say about the menu. Everything else in limine.conf decides how the computer starts and is out of reach:
# timeout, default_entry, editor_enabled, hashes, entries. Wallpaper and font come as files; their lines are written here.
MENU_OPTIONS = {
    "interface_branding": r"(?:[!#%&(-;=?-\[\]^_a-z|~](?:[ !#%&(-;=?-\[\]^_a-z|~]{0,198}[!#%&(-;=?-\[\]^_a-z|~])?)?",
    "interface_branding_colour": _RGB,
    "interface_help_hidden": "yes|no",
    "interface_help_colour": _RGB,
    "interface_help_colour_bright": _RGB,
    "term_font_size": "8x16",
    "term_font_scale": "[1-4]x[1-4]",
    "term_font_spacing": "[0-8]",
    "term_palette": f"{_RGB}(?:;{_RGB}){{7}}",
    "term_palette_bright": f"{_RGB}(?:;{_RGB}){{7}}",
    "term_background": f"(?:[0-9A-Fa-f]{{2}})?{_RGB}",
    "term_foreground": _RGB,
    "term_background_bright": f"(?:[0-9A-Fa-f]{{2}})?{_RGB}",
    "term_foreground_bright": _RGB,
    "term_margin": "[0-9]|[1-9][0-9]|1[0-9][0-9]|200",
    "term_margin_gradient": "[0-9]|[1-9][0-9]|1[0-9][0-9]|200",
    "wallpaper_style": "tiled|centered|stretched",
    "backdrop": _RGB,
}
MENU_FILES = {"wallpaper.png": ("wallpaper", "onigiri-menu.png"), "font.f16": ("term_font", "onigiri-menu.f16")}
SPLASH_FILE = re.compile(r"(?:frame-[0-9]{3}|background|logo|bullet)\.png")
SPLASH_NUMBERS: dict[str, tuple[type, float, float, float]] = {  # name: kind, smallest, largest, if it is missing
    "fps": (int, 1, 50, 25), "frames": (int, 1, 120, 1), "loop_from": (int, 0, 120, 0), "design_height": (int, 480, 2160, 1080),
    "frame_x": (float, 0, 1, 0.5), "frame_y": (float, 0, 1, 0.45)}
SPLASH_COLORS = {"background": "#000000", "background_bottom": None, "text": "#ffffff", "accent": "#ffffff"}
FRAME_PIXELS = 24_000_000  # all frames together. Each pixel takes 4 bytes of memory while the computer starts
FRAME_SIZE = (1920, 1080)


@dataclass(frozen=True)
class MenuLook:
    options: dict[str, str]
    files: dict[str, bytes]  # name on the boot partition -> content


def _table(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Refused(f"the request is damaged: {what} is not a table")
    return value


def _known(table: dict[str, Any], allowed: Iterable[str], what: str) -> None:
    strange = sorted(set(table) - set(allowed))
    if strange:
        raise Refused(f"{what} may not contain {strange[0][:60]!r}", "Update Onigiri and its boot helper together.")


def parse_request(raw: bytes) -> dict[str, Any]:
    """JSON with known keys only. Nothing in it is trusted before it went through one of the checks below."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("a key appears twice")
        return dict(pairs)

    def number(text: str) -> Any:
        raise ValueError(f"{text} is not a number")

    if len(raw) > MAX_REQUEST:
        raise Refused("the request is too large", "Use a smaller picture.")
    if raw.count(b"[") + raw.count(b"{") > 100 or raw.count(b",") > 1000:  # a real one has about ten; pictures have none
        raise Refused("the request is damaged")
    try:
        request = json.loads(raw.decode("utf-8").strip() or "{}", object_pairs_hook=once, parse_constant=number)
    except (ValueError, RecursionError):
        raise Refused("the request is damaged") from None
    request = _table(request, "it")
    _known(request, ("version", "menu", "splash", "all_kernels", "parts", "note"), "the request")
    if request.get("version", PROTOCOL) != PROTOCOL:
        raise Refused("Onigiri and its boot helper do not fit together",
                      "Install the boot helper again: sudo packaging/install-boot-helper")
    if not isinstance(request.get("all_kernels", False), bool):
        raise Refused("the request is damaged: all_kernels is not true or false")
    return request


def _files(table: dict[str, Any], what: str) -> dict[str, bytes]:
    found = {}
    for name, value in _table(table.get("files") or {}, f"{what}.files").items():
        try:
            found[name] = base64.b64decode(value, validate=True)
        except (TypeError, ValueError, binascii.Error):
            raise Refused(f"the request is damaged: {name[:60]!r} did not arrive in one piece") from None
    return found


def menu_look(value: Any) -> MenuLook:
    table = _table(value, "menu")
    _known(table, ("settings", "files"), "the menu")
    settings = _table(table.get("settings") or {}, "menu.settings")
    _known(settings, MENU_OPTIONS, "the menu settings")
    for name, text in settings.items():
        if not isinstance(text, str) or not re.fullmatch(MENU_OPTIONS[name], text, re.ASCII):
            raise Refused(f"{name} cannot be {str(text)[:60]!r}")
    files = _files(table, "menu")
    _known(files, MENU_FILES, "the menu files")
    # Text in the colour of its background would be an invisible menu. If the background is see-through, the wallpaper counts
    for front, back in (("term_foreground", "term_background"), ("term_foreground_bright", "term_background_bright")):
        if front in settings and back in settings and int(settings[back][:-6] or "0", 16) < 0x80:
            if contrast(settings[front], settings[back]) < 2:
                raise Refused("the text of the menu could not be read: it has almost the colour of its background",
                              "Pick a text colour that stands out more.")
    clean = {}
    if "wallpaper.png" in files:
        clean["onigiri-menu.png"] = clean_png(files["wallpaper.png"], "wallpaper.png", (3840, 2160)).data
    if "font.f16" in files:
        clean["onigiri-menu.f16"] = clean_font(files["font.f16"])
    if not settings and not clean:
        raise Refused("the request says nothing about the menu")
    return MenuLook({name: settings[name] for name in MENU_OPTIONS if name in settings}, clean)


def splash_theme(value: Any) -> dict[str, bytes]:
    """The whole theme folder: checked pictures, and a script that was written here."""
    table = _table(value, "splash")
    _known(table, ("params", "files"), "the splash")
    params = _table(table.get("params") or {}, "splash.params")
    _known(params, (*SPLASH_NUMBERS, *SPLASH_COLORS, "title", "progress"), "the splash settings")
    values: dict[str, Any] = {}
    for name, (kind, low, high, default) in SPLASH_NUMBERS.items():
        number = params.get(name, default)
        kinds = (int, float) if kind is float else int
        if isinstance(number, bool) or not isinstance(number, kinds) or not low <= number <= high:
            raise Refused(f"{name} has to be a number from {low:g} to {high:g}")
        values[name] = number
    for name, default in SPLASH_COLORS.items():
        color = params.get(name, default or values.get("background"))
        if not isinstance(color, str) or not re.fullmatch(f"#{_RGB}", color):
            raise Refused(f"{name} has to be a colour like #e46767")
        values[name] = color.lower()
    values["title"], values["progress"] = params.get("title", ""), params.get("progress", False)
    if not isinstance(values["title"], str) or not re.fullmatch(r"[A-Za-z0-9 ._-]{0,40}", values["title"]):
        raise Refused("the title of the splash has to be at most 40 plain letters, digits, spaces, dots and dashes")
    if not isinstance(values["progress"], bool):
        raise Refused("progress has to be true or false")

    files = _files(table, "splash")
    strange = [name for name in files if not SPLASH_FILE.fullmatch(name)]
    if strange:
        raise Refused(f"the splash files may not contain {strange[0][:60]!r}")
    frames = [f"frame-{i:03}.png" for i in range(values["frames"])]
    if sorted(name for name in files if name.startswith("frame-")) != frames:
        raise Refused(f"the animation has to be {values['frames']} pictures, frame-000.png and so on, without gaps")
    pictures: dict[str, Picture] = {}
    for name, data in sorted(files.items()):
        largest = {"background.png": (3840, 2160), "bullet.png": (64, 64)}.get(name, FRAME_SIZE)
        pictures[name] = clean_png(data, name, largest)
        if name == "background.png" and not 1 / 4 <= pictures[name].width / pictures[name].height <= 4:
            raise Refused("the background picture is too narrow")  # enlarged to cover the screen it would need gigabytes
        if name in frames:
            first = pictures[frames[0]]
            if (pictures[name].width, pictures[name].height) != (first.width, first.height):
                raise Refused(f"the pictures of the animation have to be equally large, but {name} is not")
            if first.width * first.height * len(frames) > FRAME_PIXELS:
                raise Refused("the animation is too large to be loaded quickly", "Use fewer or smaller pictures.")
    return write_theme(values, pictures)


# ---------------------------------------------------------------------------------------------------- the splash theme
PLYMOUTH_FILE = """\
# @HEADER@
[Plymouth Theme]
Name=onigiri
Description=Made by Onigiri from your theme
ModuleName=script

[script]
ImageDir=@FOLDER@
ScriptFile=@FOLDER@/onigiri.script
ConsoleLogBackgroundColor=0x@CONSOLE_BACKGROUND@
ConsoleLogTextColor=0x@CONSOLE_TEXT@
"""

SCRIPT = """\
# @HEADER@
# The boot helper made this file from its own template. Only the numbers and the title in the first part come from the theme.

FPS = @FPS@;
FRAMES = @FRAMES@;
LOOP = @LOOP@;                 # the frames before this one play once, the rest repeats
CENTRE_X = @FRAME_X@;          # where the animation sits, 0 to 1 of the screen
CENTRE_Y = @FRAME_Y@;
FRAME_W = @FRAME_W@;           # size of its pictures, made for a screen that is DESIGN pixels high
FRAME_H = @FRAME_H@;
DESIGN = @DESIGN@;
BACKGROUND = @BACKGROUND@;     # 1 if there is such a picture
LOGO = @LOGO@;
PROGRESS = @PROGRESS@;
TITLE = "@TITLE@";

Window.SetBackgroundTopColor(@TOP@);
Window.SetBackgroundBottomColor(@BOTTOM@);

fun quiet_text(string, size)  { return Image.Text(string, @TEXT@, 1, "Sans " + size + "px"); }
fun prompt_text(string, size) { return Image.Text(string, @PROMPT@, 1, "Sans " + size + "px"); }

# ---- the screen. Plymouth centres all screens on each other, so what fits the smallest one is visible on every one
S = 0; W = 0; H = 0; OX = 0; OY = 0;
fun measure()
  {
    local.w = 0;
    local.h = 0;
    for (local.n = 0; Window.GetWidth(n) > 0; n++)
      {
        if (w == 0 || Window.GetWidth(n) < w) w = Window.GetWidth(n);
        if (h == 0 || Window.GetHeight(n) < h) h = Window.GetHeight(n);
      }
    if (w <= 0 || h <= 0) { w = 1920; h = 1080; }      # no usable size reported
    global.W = w;
    global.H = h;
    global.OX = Window.GetX() + (Window.GetWidth() - w) / 2;
    global.OY = Window.GetY() + (Window.GetHeight() - h) / 2;
    if (w < h) global.S = w / DESIGN; else global.S = h / DESIGN;
    if (S > 4) global.S = 4;
  }

fun scaled(size)
  {
    local.i = Math.Int(size * S + 0.5);
    if (i < 1) return 1;
    return i;
  }

fun load(name)
  {
    local.i = Image(name);
    if (S == 1) return i;
    return i.Scale(scaled(i.GetWidth()), scaled(i.GetHeight()));
  }

fun centre(sprite, image, x, y, z)
  {
    sprite.SetPosition(Math.Int(x - image.GetWidth() / 2), Math.Int(y - image.GetHeight() / 2), z);
  }

# ---- the animation. A picture is loaded when it is needed for the first time, so nothing delays the start
frame = Sprite();
shown = 0 - 1;
loaded[0] = 0;
picture[0] = 0;
fun frame_name(i)
  {
    if (i < 10) return "frame-00" + i + ".png";
    if (i < 100) return "frame-0" + i + ".png";
    return "frame-" + i + ".png";
  }

fun show_frame(i)
  {
    if (i == shown) return;
    if (loaded[i] != 1)
      {
        picture[i] = load(frame_name(i));
        loaded[i] = 1;
      }
    frame.SetImage(picture[i]);
    global.shown = i;
  }

mode = Plymouth.GetMode();
backwards = 0;
if (mode == "shutdown" || mode == "reboot") { backwards = 1; PROGRESS = 0; }
asking = 0;                    # while you are asked something, the animation rests
secret = 0;                    # 1 if it is a password
tick = 0;                      # the refresh function runs 50 times a second
rested = 0; asked_at = 0;      # ticks that passed during questions, so that the animation goes on where it stopped

fun refresh()
  {
    global.tick++;
    if (asking)
      {
        if (secret && tick % 10 == 0) show_caps();     # Plymouth does not tell when only Caps Lock was pressed
        return;
      }
    local.step = Math.Int((tick - rested) * FPS / 50);
    if (backwards)
      {
        # once from the end to the beginning; an animation that is one single loop just turns the other way
        if (step < FRAMES) show_frame(FRAMES - 1 - step);
        else if (LOOP == 0) show_frame(FRAMES - 1 - step % FRAMES);
        return;
      }
    if (step < FRAMES) show_frame(step);
    else if (LOOP < FRAMES - 1) show_frame(LOOP + (step - LOOP) % (FRAMES - LOOP));
  }

# ---- questions. A disk password is asked here, so this part has to be readable on any picture: it brings its own background
panel = Sprite(); line = Sprite(); prompt = Sprite(); entry = Sprite(); caps = Sprite();
notice_panel = Sprite(); notice = Sprite();
panel_image = Image("panel.png");
line_image = Image("line.png");
BULLETS = 24;
for (i = 0; i < BULLETS; i++) bullet[i] = Sprite();
asked = "";
typed = 0;
answer = "";
message = "";

fun fitting(string, size)      # smaller letters for a long text
  {
    local.i = prompt_text(string, scaled(size));
    while (i.GetWidth() > W * 0.9 && size > 12)
      {
        size -= 2;
        i = prompt_text(string, scaled(size));
      }
    return i;
  }

fun fade(opacity) { frame.SetOpacity(opacity); logo.SetOpacity(opacity); }

fun ask(string)
  {
    if (asking && asked == string) return;
    if (!asking) global.asked_at = tick;
    global.asking = 1;
    global.asked = string;
    fade(0.25);
    title.SetOpacity(0);
    track.SetOpacity(0);
    bar.SetOpacity(0);
    local.x = OX + W / 2;
    local.i = fitting(string, 24);
    local.wide = i.GetWidth() + scaled(80);
    if (wide < scaled(640)) wide = scaled(640);
    if (wide > W) wide = W;
    local.box = panel_image.Tile(wide, scaled(170));
    panel.SetImage(box);
    centre(panel, box, x, PROMPT_Y, 50);
    prompt.SetImage(i);
    centre(prompt, i, x, PROMPT_Y - scaled(38), 52);
    i = line_image.Tile(scaled(420), scaled(2));
    line.SetImage(i);
    centre(line, i, x, PROMPT_Y + scaled(42), 51);
    panel.SetOpacity(1);
    prompt.SetOpacity(1);
    line.SetOpacity(1);
  }

fun show_bullets(count)
  {
    global.typed = count;
    if (count > BULLETS) count = BULLETS;
    local.gap = scaled(16);
    for (local.i = 0; i < BULLETS; i++)
      {
        if (i < count)
          {
            centre(bullet[i], bullet_image, OX + W / 2 + (i - (count - 1) / 2) * gap, PROMPT_Y + scaled(18), 52);
            bullet[i].SetOpacity(1);
          }
        else bullet[i].SetOpacity(0);
      }
  }

fun show_caps()
  {
    if (Plymouth.GetCapslockState && Plymouth.GetCapslockState()) caps.SetOpacity(1);
    else caps.SetOpacity(0);
  }

fun on_password(string, count)
  {
    ask(string);
    global.secret = 1;
    entry.SetOpacity(0);
    show_bullets(count);
    show_caps();
  }

fun on_question(string, text)
  {
    ask(string);
    global.secret = 0;
    show_bullets(0);
    caps.SetOpacity(0);
    global.answer = text;
    local.i = fitting(text + "_", 24);
    entry.SetImage(i);
    centre(entry, i, OX + W / 2, PROMPT_Y + scaled(18), 52);
    entry.SetOpacity(1);
  }

fun on_normal()
  {
    if (asking) global.rested += tick - asked_at;
    global.asking = 0;
    fade(1);
    title.SetOpacity(1);
    if (PROGRESS) { track.SetOpacity(0.25); bar.SetOpacity(1); }
    panel.SetOpacity(0);
    line.SetOpacity(0);
    prompt.SetOpacity(0);
    entry.SetOpacity(0);
    caps.SetOpacity(0);
    show_bullets(0);
  }

fun on_message(string)
  {
    global.message = string;
    if (string == "") { notice.SetOpacity(0); notice_panel.SetOpacity(0); return; }
    local.i = fitting(string, 20);
    local.box = panel_image.Tile(i.GetWidth() + scaled(40), i.GetHeight() + scaled(16));
    notice_panel.SetImage(box);
    centre(notice_panel, box, OX + W / 2, OY + H * 0.94, 60);
    notice.SetImage(i);
    centre(notice, i, OX + W / 2, OY + H * 0.94, 61);
    notice_panel.SetOpacity(1);
    notice.SetOpacity(1);
  }

fun on_hide_message(string) { on_message(""); }
fun on_update(percent) { on_message("Installing updates: " + percent + "%"); }

# ---- everything that stands still
background = Sprite(); logo = Sprite(); title = Sprite(); track = Sprite(); bar = Sprite();
seen_w = 0; seen_h = 0; bar_width = 0; PROMPT_Y = 0; bullet_image = 0;

fun on_progress(duration, progress)
  {
    if (!PROGRESS || asking) return;
    local.w = Math.Int(scaled(320) * progress / 4) * 4;      # in steps, so that it is rarely drawn
    if (w == bar_width || w < 4) return;
    if (w > scaled(320)) w = scaled(320);
    global.bar_width = w;
    bar.SetImage(line_image.Tile(w, scaled(3)));
    bar.SetPosition(Math.Int(OX + W / 2 - scaled(320) / 2), Math.Int(PROMPT_Y), 21);
  }

fun layout()                   # also runs when a screen is plugged in or removed
  {
    local.before = S;
    measure();
    if (BACKGROUND && Window.GetWidth() > 0 && (Window.GetWidth() != seen_w || Window.GetHeight() != seen_h))
      {
        global.seen_w = Window.GetWidth();
        global.seen_h = Window.GetHeight();
        local.i = Image("background.png");
        local.k = seen_w / i.GetWidth();                      # large enough for the largest screen
        if (seen_h / i.GetHeight() > k) k = seen_h / i.GetHeight();
        if (k != 1) i = i.Scale(Math.Int(i.GetWidth() * k + 0.99), Math.Int(i.GetHeight() * k + 0.99));
        background.SetImage(i);
        centre(background, i, Window.GetX() + seen_w / 2, Window.GetY() + seen_h / 2, 0);
      }
    if (before != S)
      {
        for (local.n = 0; n < FRAMES; n++) loaded[n] = 0;
        global.shown = 0 - 1;
        global.bullet_image = load("bullet.png");
        for (n = 0; n < BULLETS; n++) bullet[n].SetImage(bullet_image);
        local.c = prompt_text("Caps Lock is on", scaled(18));
        caps.SetImage(c);
        if (LOGO) logo.SetImage(load("logo.png"));
        if (TITLE != "") title.SetImage(quiet_text(TITLE, scaled(26)));
        if (PROGRESS) track.SetImage(line_image.Tile(scaled(320), scaled(3)));
        global.bar_width = 0;
      }
    local.x = OX + W * CENTRE_X;
    local.y = OY + H * CENTRE_Y;
    frame.SetPosition(Math.Int(x - scaled(FRAME_W) / 2), Math.Int(y - scaled(FRAME_H) / 2), 11);
    if (LOGO) centre(logo, logo.GetImage(), x, y, 10);
    # questions sit below the animation, or above it if that is where the room is
    global.PROMPT_Y = OY + H * 0.82;
    if (CENTRE_Y > 0.62) global.PROMPT_Y = OY + H * 0.2;
    if (TITLE != "")
      {
        local.gap = scaled(FRAME_H) / 2 + scaled(44);
        if (y + gap < OY + H * 0.76) y += gap; else y -= gap;
        centre(title, title.GetImage(), x, y, 12);
      }
    centre(caps, caps.GetImage(), OX + W / 2, PROMPT_Y + scaled(64), 52);
    if (PROGRESS) centre(track, track.GetImage(), OX + W / 2, PROMPT_Y + scaled(3) / 2, 20);
    show_frame(0);

    # write again what was on the screen
    if (asking)
      {
        local.again = asked;
        global.asked = "";
        ask(again);
        if (typed > 0) show_bullets(typed);
        else if (answer != "") on_question(again, answer);
      }
    if (message != "") on_message(message);
  }

layout();
on_normal();
Plymouth.SetRefreshFunction(refresh);
Plymouth.SetDisplayNormalFunction(on_normal);
Plymouth.SetDisplayPasswordFunction(on_password);
Plymouth.SetDisplayQuestionFunction(on_question);
Plymouth.SetDisplayMessageFunction(on_message);
Plymouth.SetHideMessageFunction(on_hide_message);
Plymouth.SetSystemUpdateFunction(on_update);
Plymouth.SetBootProgressFunction(on_progress);
Plymouth.SetDisplayHotplugFunction(layout);
"""


def _fill(template: str, values: dict[str, Any]) -> bytes:
    """Only numbers, checked colours and the title get here. A gap that was forgotten is an error, not a broken splash."""

    def value(match: re.Match[str]) -> str:
        found = values[match[1]]
        return f"{found:.4f}".rstrip("0").rstrip(".") if isinstance(found, float) else str(found)

    return re.sub(r"@([A-Z_]+)@", value, template).encode("ascii")


def write_theme(values: dict[str, Any], pictures: dict[str, Picture]) -> dict[str, bytes]:
    def channels(color: str) -> str:
        return ", ".join(f"{v / 255:.4f}" for v in bytes.fromhex(color[1:]))

    # A password prompt nobody can read locks people out, so its colours are not left to taste
    on_panel = lambda color: contrast(color, values["background"])  # noqa: E731
    prompt = values["text"] if on_panel(values["text"]) >= 4.5 else max("#ffffff", "#000000", key=on_panel)
    accent = values["accent"] if on_panel(values["accent"]) >= 2.5 else prompt
    first = pictures["frame-000.png"]
    script = _fill(SCRIPT, {
        "HEADER": HEADER, "FPS": values["fps"], "FRAMES": values["frames"],
        "LOOP": min(values["loop_from"], values["frames"] - 1),
        "FRAME_X": float(values["frame_x"]), "FRAME_Y": float(values["frame_y"]), "FRAME_W": first.width, "FRAME_H": first.height,
        "DESIGN": values["design_height"], "BACKGROUND": int("background.png" in pictures), "LOGO": int("logo.png" in pictures),
        "PROGRESS": int(values["progress"]), "TITLE": values["title"].strip(), "TOP": channels(values["background"]),
        "BOTTOM": channels(values["background_bottom"]), "TEXT": channels(values["text"]), "PROMPT": channels(prompt)})
    theme = _fill(PLYMOUTH_FILE, {"HEADER": HEADER, "FOLDER": THEME, "CONSOLE_BACKGROUND": values["background"][1:],
                                  "CONSOLE_TEXT": prompt[1:]})
    files = {name: picture.data for name, picture in pictures.items()}
    files.setdefault("bullet.png", dot_png(accent))
    return {**files, "panel.png": solid_png(values["background"], 224), "line.png": solid_png(accent),
            "onigiri.script": script, "onigiri.plymouth": theme}


def digest(files: dict[str, bytes]) -> str:
    total = hashlib.sha256()
    for name in sorted(files):
        total.update(f"{name}\0{len(files[name])}\0".encode() + files[name])
    return total.hexdigest()


# By default these steps wait for the splash program forever. If it is stuck, it is ended and the start goes on. None of them
# runs while the disk password is asked. When switching off there are only 5 seconds, because systemd itself gets stuck once
# the splash has not read about 19 KB of its messages.
LIMIT_LOAD = f"""\
# {HEADER}
# A splash that hangs while it is loaded would stop the start for good, before the disk password is asked: end it. It is loaded
# once the graphics driver is there, long after "plymouth show-splash" has answered. So wait for the devices, then ask for a sign
# of life. When it is ended, systemd removes the pid file, and then asks for the password on the text screen.
[Service]
PIDFile=/run/plymouth/pid
ExecStartPost=-/usr/bin/udevadm settle --timeout=10
ExecStartPost=-/usr/bin/plymouth --ping
ExecStartPost=-/usr/bin/plymouth --ping
TimeoutStartSec=20
TimeoutStopSec=2
SendSIGKILL=yes
"""
LIMIT_START = f"""\
# {HEADER}
# Do not wait forever for a stuck splash: after 15 seconds end it, so that the start goes on.
[Service]
TimeoutStartSec=15
ExecStopPost=-/bin/sh -c '[ "$$SERVICE_RESULT" = timeout ] && read -r p < /run/plymouth/pid && read -r c < /proc/$$p/comm \
&& [ "$$c" = plymouthd ] && kill -KILL "$$p"'
"""
LIMIT_END = f"""\
# {HEADER}
# A stuck splash must not keep the computer on.
[Service]
TimeoutStartSec=5
KillSignal=SIGKILL
"""


# ---------------------------------------------------------------------------------------------------- limine.conf
# Read like Limine reads it (common/lib/config.c): spaces around a line and CR do not count, names are not case sensitive.
_LOOK = re.compile(rb"[ \t]*(?:interface_(?:branding|help)[a-z_]*|term_[a-z_]+|wallpaper(?:_style)?|backdrop)[ \t]*:", re.I)
_MARK = re.compile(rb"[ \t]*#[ \t]*(?:>>>|<<<)[ \t]+(?:onigiri|ink theme)\b", re.I)
_OURS = re.compile(rb"[ \t]*#[ \t]*>>>[ \t]+onigiri\b|[^#]*boot\(\):/onigiri-menu\.", re.I)
MARK_BEGIN = b"# >>> onigiri: the look of this menu. Written by Onigiri, `onigiri boot undo` brings the old one back\n"
MARK_END = b"# <<< onigiri\n"


def lines_of(data: bytes) -> list[bytes]:
    """With their ends. Only a newline ends a line, a CR in front of it is part of it."""
    return re.findall(rb"[^\n]*\n|[^\n]+\Z", data)


@dataclass(frozen=True)
class Conf:
    """limine.conf as the lines above the first entry and everything from there on."""

    header: tuple[bytes, ...]  # with their line ends
    entries: bytes

    @classmethod
    def parse(cls, data: bytes) -> Conf:
        if b"\0" in data or data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
            raise Refused("limine.conf is not a plain text file, so it is left alone")
        lines = lines_of(data)
        first = next((i for i, line in enumerate(lines) if line.lstrip(b" \t\r").startswith(b"/")), len(lines))
        return cls(tuple(lines[:first]), b"".join(lines[first:]))

    @property
    def data(self) -> bytes:
        return b"".join(self.header) + self.entries

    @property
    def look(self) -> tuple[bytes, ...]:
        return tuple(line for line in self.header if _LOOK.match(line) or _MARK.match(line))

    @property
    def rest(self) -> tuple[bytes, ...]:
        """Timeout, default entry, comments, macros: not ours."""
        return tuple(line for line in self.header if not (_LOOK.match(line) or _MARK.match(line)))

    @property
    def ours(self) -> bool:
        return any(_OURS.match(line) for line in self.header)

    def setting(self, name: str) -> str | None:
        """The first one counts, as for Limine."""
        for line in self.header:
            key, colon, value = line.decode("utf-8", "replace").partition(":")
            if colon and key.strip().lower() == name:
                return value.strip()
        return None

    def with_look(self, lines: Iterable[bytes]) -> Conf:
        return Conf((*lines, *self.rest), self.entries)


def look_lines(look: MenuLook) -> list[bytes]:
    """The marked lines for limine.conf. The checksum behind a file name makes Limine skip a damaged file."""
    lines = [f"{name}: {value}\n".encode("ascii") for name, value in look.options.items()]
    if "onigiri-menu.f16" in look.files and "term_font_size" not in look.options:
        lines.append(b"term_font_size: 8x16\n")
    for option, name in MENU_FILES.values():
        if name in look.files:
            lines.append(f"{option}: boot():/{name}#{hashlib.blake2b(look.files[name]).hexdigest()}\n".encode())
    return [MARK_BEGIN, *lines, MARK_END]


class Entry(NamedTuple):
    title: str
    key: str
    value: str

    @property
    def snapshot(self) -> bool:
        return " > Snapshots" in self.title or "/limine_history/" in self.value


_ENTRY_KEYS = {"protocol", "path", "kernel_path", "image_path", "module_path", "dtb_path", "cmdline", "kernel_cmdline"}


def read_entries(conf: bytes) -> list[Entry]:
    titles: list[str] = []
    found = []
    for line in conf.decode("utf-8", "surrogateescape").split("\n"):
        line = line.strip(" \t\r")
        if line.startswith("/"):
            title = line.lstrip("/")
            depth = len(line) - len(title)
            titles = [*(titles + [""] * depth)[:depth - 1], title.removeprefix("+").strip()]
        elif titles and not line.startswith("#"):
            key, colon, value = line.partition(":")
            if colon and key.strip().lower() in _ENTRY_KEYS and value.strip():
                found.append(Entry(" > ".join(titles), key.strip().lower(), value.strip()))
    return found


def without_hashes(entries: Iterable[Entry]) -> list[Entry]:
    """The normal entries, to compare before and after a kernel image was rebuilt. Snapshots come and go on their own."""
    return [e._replace(value=re.sub(r"#[0-9a-fA-F]{128}$", "", e.value)) for e in entries if not e.snapshot]


# ---------------------------------------------------------------------------------------------------- are the boot files fine?
@dataclass
class Report:
    failed: list[str] = field(default_factory=list)  # a normal entry would not start
    warned: list[str] = field(default_factory=list)  # old snapshots
    good: list[str] = field(default_factory=list)  # titles
    elsewhere: bool = False  # some normal entries point to another partition
    unchecked: bool = False  # and it is not mounted, so nobody has looked at them
    damaged: set[str] = field(default_factory=set)  # files behind the failures


class BootFiles:
    """Checks that everything limine.conf points to is there and matches its checksum. Only reads."""

    def __init__(self, system: System, esp: str):
        self.sys, self.esp = system, esp
        self._images: dict[str, bool] = {}  # checksum -> can be read as a boot image
        self._places: dict[str, str | None] = {}  # partition as limine.conf names it -> where it is mounted

    def look_into(self, path: str) -> tuple[str, bytes] | None:
        """Checksum and beginning of a file, None if there is none."""
        try:
            total, head = hashlib.blake2b(), b""
            with open(self.sys.at(path), "rb") as handle:
                while block := handle.read(4 * MB):
                    head = head or block[:128 * 1024]
                    total.update(block)
            return total.hexdigest(), head
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None

    def _kernel_problem(self, path: str, head: bytes, own: str) -> str:
        if head[514:518] != b"HdrS":
            return "is not a Linux kernel"
        # The version inside the file. The system needs the drivers of exactly this version. Only true for its own kernels
        start = struct.unpack_from("<H", head, 526)[0] + 512
        version = head[start:start + 128].split(b"\0")[0].split(b" ")[0].decode("ascii", "replace")
        known = re.fullmatch(r"[0-9]+\.[0-9][\w.+-]*", version)
        if path.startswith(own) and known and not self.sys.is_dir(f"/usr/lib/modules/{version}"):
            return f"is kernel {version}, but this system has no drivers for it, so it would not start properly"
        return ""

    def _image_problem(self, path: str, checksum: str) -> str:
        if checksum not in self._images:
            listed = boot_image_content(self.sys, path) if self.sys.available("lsinitcpio") else {"init"}
            self._images[checksum] = listed is not None and "init" in listed
        return "" if self._images[checksum] else "cannot be read as a boot image"

    def _mounted(self, partition: str) -> str | None:
        """Where the partition of a path in limine.conf is mounted: boot(), or uuid(...) if /boot is one of its own."""
        if partition.lower() == "boot()":
            return self.esp
        if partition not in self._places:
            match = re.fullmatch(r"[gu]uid\(([0-9a-f-]{36})\)", partition.lower())
            found = self.sys.run("findmnt", "-nro", "TARGET", "-S", f"PARTUUID={match[1]}") if match else None
            place = found.out.split("\n")[0].strip() if found and found.ok else ""
            self._places[partition] = place if place.startswith("/") else None
        return self._places[partition]

    def enroll_again(self) -> bool:
        """After limine.conf went back to what it was: a checksum of it inside Limine has to follow. Does it fit in the end?"""
        with contextlib.suppress(OSError):
            conf = self.sys.read(f"{self.esp}/limine.conf") or b""
            # The tool also signs Limine for Secure Boot, so it has to end well
            return not self.not_enrolled(conf) or (self.sys.run("limine-enroll-config", timeout=120).ok
                                                   and not self.not_enrolled(conf))
        return False

    def not_enrolled(self, conf: bytes) -> list[str]:
        """Copies of Limine that carry the checksum of another limine.conf. They stop before they show any menu."""
        return [path for path, checksum in enrolled_checksums(self.sys, self.esp).items()
                if checksum != hashlib.blake2b(conf).hexdigest()]

    def report(self, conf: bytes, snapshots: bool = True, enrolled: bool = True) -> Report:
        result = Report()
        machine = machine_id(self.sys)
        wanted: dict[str, list[tuple[Entry, str]]] = {}
        titles: dict[str, bool] = {}
        for entry in read_entries(conf):
            if not entry.snapshot:
                titles.setdefault(entry.title, False)
            if not entry.key.endswith("path") or entry.snapshot and not snapshots:
                continue
            partition, _, rest = entry.value.removeprefix("$").partition(":/")
            name, _, checksum = rest.partition("#")
            place = self._mounted(partition)
            if place is not None:
                wanted.setdefault(f"{place.rstrip('/')}/{name}", []).append((entry, checksum.lower()))
            if place != self.esp and not entry.snapshot:
                result.elsewhere = True
                result.unchecked = result.unchecked or place is None
        with ThreadPoolExecutor(4) as pool:
            seen = dict(zip(wanted, pool.map(self.look_into, wanted)))
        for path, uses in wanted.items():
            short = path.removeprefix(self.esp.rstrip("/"))
            for entry, checksum in uses:
                problem = ""
                if seen[path] is None:
                    problem = f"{short} is missing"
                elif not seen[path][1]:
                    problem = f"{short} is empty"
                elif checksum and seen[path][0] != checksum:
                    problem = f"{short} does not match its checksum"
                elif not entry.snapshot and re.search(r"/vmlinuz[^/]*$", path):
                    problem = self._kernel_problem(path, seen[path][1], f"{self.esp.rstrip('/')}/{machine}/")
                    problem = problem and f"{short} {problem}"
                elif not entry.snapshot and re.search(r"/initramfs[^/]*$", path):
                    problem = self._image_problem(path, seen[path][0])
                    problem = problem and f"{short} {problem}"
                if problem and entry.snapshot:
                    result.warned.append(f"old snapshot entry, {entry.title}: {problem}")
                elif problem:
                    result.failed.append(f"{entry.title}: {problem}")
                    result.damaged.add(path)
                    titles[entry.title] = True
        kernels = {e.title for e in read_entries(conf) if not e.snapshot and e.key != "protocol" and e.key.endswith("path")}
        result.good = sorted(title for title in kernels if not titles[title])
        result.failed = sorted(set(result.failed))
        if not kernels:
            result.failed.append("limine.conf has no entry that could be started")
        if enrolled:
            result.failed += [" ".join(wrongly_enrolled(path)) for path in self.not_enrolled(conf)]
        return result


def efi_files(system: System, esp: str) -> list[str]:
    found = []
    for name in system.names(esp):
        if name.lower() == "efi":
            base = system.at(f"{esp}/{name}")
            for folder, folders, files in os.walk(base):
                inside = os.path.relpath(folder, base)
                if inside.count("/") >= 3:
                    folders.clear()
                found += [os.path.normpath(f"{esp}/{name}/{inside}/{file}") for file in files]
    return sorted(found)


def enrolled_checksums(system: System, esp: str) -> dict[str, str]:
    """Limine can carry a checksum of limine.conf inside itself. Which of its files do, and which checksum is it?"""
    found = {}
    for path in efi_files(system, esp):
        if path.lower().endswith(".efi"):
            with contextlib.suppress(OSError):  # nor could the firmware start it. Read, not mapped: a bad sector would end us there
                checksum = _built_in(system.at(path))
                if checksum.strip(b"0\0"):
                    found[path] = checksum.decode("ascii", "replace").lower()
    return found


def wrongly_enrolled(path: str) -> tuple[str, str]:
    """Limine's own tool looks after EFI/limine only. Another copy can start again once the checksum is taken out."""
    own = "/efi/limine/" in path.lower()
    return (f"{path} has the checksum of another limine.conf built in, so it would not start.",
            "This repairs it: sudo limine-enroll-config" if own else f"This takes it out: sudo limine enroll-config --reset {path}")


def _built_in(file: Path) -> bytes:
    mark, seen = b"++CONFIG_B2SUM_SIGNATURE++", b""
    with open(file, "rb") as handle:
        while block := handle.read(MB):
            seen = seen[-len(mark) - 128:] + block
            start = seen.find(mark)
            if start >= 0:
                seen += handle.read(len(mark) + 128)
                return seen[start + len(mark):start + len(mark) + 128]
    return b""


def machine_id(system: System) -> str:
    text = system.text("/etc/machine-id").strip()
    return text if re.fullmatch("[0-9a-f]{32}", text) else "unknown"


def boot_image_content(system: System, path: str) -> set[str] | None:
    """The files in a boot image (initramfs), None if it cannot be read."""
    result = system.run("lsinitcpio", "-l", str(system.at(path)), timeout=180)
    names = {line.removeprefix("./") for line in result.out.splitlines() if line and not line.endswith("/")}
    return names if result.ok and names else None


# ---------------------------------------------------------------------------------------------------- is it safe to start?
class Guards:
    """Reasons not to touch anything. Each one raises Refused with a way out."""

    def __init__(self, system: System):
        self.sys = system

    def snapshot(self) -> None:
        root = self.sys.mount("/")
        if root and (root.kind == "overlay" or ".snapshots" in root.inside or any(".snapshots" in o for o in root.options)):
            raise Refused("this is a snapshot, not the normal system",
                          "Restart and pick one of the entries at the very top of the boot menu. Do not install updates here.")

    def updating(self) -> None:
        """An old lock file alone means nothing (normal after going back to a snapshot); some program has to hold it."""
        lock = "/var/lib/pacman/db.lck"
        if not os.path.lexists(self.sys.at(lock)):
            return
        for process in self.sys.names("/proc"):
            if process.isdigit():
                for fd in self.sys.names(f"/proc/{process}/fd"):
                    with contextlib.suppress(OSError):
                        if os.readlink(self.sys.at(f"/proc/{process}/fd/{fd}")) == lock:
                            raise Refused("a package update is running", "Do not restart yet. Let it finish, then try again.",
                                          safe=False)

    def battery(self) -> None:
        for name in self.sys.names("/sys/class/power_supply"):
            folder = f"/sys/class/power_supply/{name}"
            charge = self.sys.text(f"{folder}/capacity").strip()
            empties = name.startswith("BAT") and self.sys.text(f"{folder}/status").strip() == "Discharging"
            if empties and charge.isdigit() and int(charge) < 20:
                raise Refused(f"the battery is at {charge} %", "Plug in the charger first.")

    def _is_fat(self, path: str) -> bool:
        self.sys.names(path)  # wakes an automatic mount
        mount = self.sys.mount(path)
        return bool(mount) and mount.kind in ("vfat", "msdos")

    def esp(self) -> str:
        """The boot partition, mounted and writable, with limine.conf at its top and nowhere else."""
        chosen = limine_setting(self.sys, "ESP_PATH").rstrip("/")
        usable = re.fullmatch(r"(/[\w.-]+)+", chosen) and ".." not in chosen
        places = [chosen] if usable else ["/boot", "/efi", "/boot/efi", "/limine"]
        found = [place for place in places if self._is_fat(place)]
        if not found:
            raise Refused(f"the boot partition is not mounted ({' or '.join(places)})", self._repair(places[0]))
        found = [place for place in found if self.sys.is_file(f"{place}/limine.conf")] or found[:1]
        if len({self.sys.mount(place).device for place in found}) > 1:
            raise Refused(f"there are two boot partitions with a limine.conf: {' and '.join(found)}",
                          "Set ESP_PATH in /etc/default/limine to the right one.")
        esp = found[0]
        if not self.sys.is_file(f"{esp}/limine.conf"):
            hint, safe = self._lost(esp)
            raise Refused(f"there is no limine.conf at the top of {esp}", hint, safe)
        self.still_mounted(esp)
        return esp

    def _lost(self, esp: str) -> tuple[str, bool]:
        """No menu file. The running system does not need it, the next start does. Says what to do, and if a restart is safe."""
        if not self.sys.is_dir(f"{esp}/EFI/limine") and not self.sys.available("limine"):
            return "Onigiri themes the boot menu Limine. This computer seems to start with something else.", True
        found = {}
        for name in ("limine.conf.onigiri-copy", "limine.conf.onigiri-before", "limine.conf.old"):
            with contextlib.suppress(OSError):
                data = self.sys.read(f"{esp}/{name}") or b""
                if [e for e in read_entries(data) if not e.snapshot and e.key != "protocol"]:
                    found[name] = len(BootFiles(self.sys, esp).report(data, snapshots=False, enrolled=False).good)
        if found:  # any of them may be old. The first one of those that start the most
            return (f"Do not restart yet. Run: sudo cp {esp}/{max(found, key=found.get)} {esp}/limine.conf && sync   "
                    "Then: sudo limine-mkinitcpio"), False
        return "If this computer starts with Limine, do not restart yet. Run: sudo limine-mkinitcpio", False

    @staticmethod
    def _repair(esp: str) -> str:
        return f"Usually this repairs it: sudo umount {esp}; sudo fsck -a {esp}; sudo mount {esp}"

    def still_mounted(self, esp: str) -> None:
        if not self._is_fat(esp) or "rw" not in self.sys.mount(esp).options:
            raise Refused(f"{esp} is not mounted as a writable boot partition", self._repair(esp))

    def second_config(self, esp: str) -> None:
        """Limine takes the first limine.conf it finds, and the one at the top of the partition comes last."""
        found = [path for path in efi_files(self.sys, esp) if path.lower().endswith("/limine.conf")]
        for folder in ("boot/limine", "boot", "limine"):
            path = esp
            for part in folder.split("/"):  # names are not case sensitive for Limine
                path = next((f"{path}/{n}" for n in self.sys.names(path) if n.lower() == part), "")
            found += [f"{path}/{n}" for n in self.sys.names(path) if path and n.lower() == "limine.conf"]
        if found:
            raise Refused(f"there is a second menu file, {found[0]}, and Limine may be reading that one",
                          "Keep one of the two. If you are not sure which, ask before you delete anything.")

    def enrolled(self, esp: str) -> None:
        """Limine can carry a checksum of limine.conf inside itself. Then it refuses to start with a changed file."""
        inside = enrolled_checksums(self.sys, esp)
        now = hashlib.blake2b(self.sys.read(f"{esp}/limine.conf") or b"").hexdigest()
        for path in (path for path, checksum in inside.items() if checksum != now):  # the next start would stop there
            message, way_out = wrongly_enrolled(path)
            raise Refused(message.rstrip("."), f"Do not restart yet. {way_out}   Then try again.", safe=False)
        if limine_setting(self.sys, "ENABLE_ENROLL_LIMINE_CONFIG", central=True).lower().startswith("yes"):
            raise Refused("your boot menu is protected against changes (ENABLE_ENROLL_LIMINE_CONFIG in /etc/default/limine)",
                          "Onigiri leaves protected menus alone.")
        if inside:
            raise Refused("a checksum of limine.conf is built into Limine, so it would not start with a changed one",
                          "Onigiri leaves protected menus alone.")

    def measured(self, conf: Conf) -> None:
        """With measured boot, the TPM notices every change of limine.conf and may keep the disk key to itself."""
        if (conf.setting("measured_boot") or "").lower() == "yes":
            raise Refused("this boot menu is measured (measured_boot in limine.conf)",
                          "After a change your disk could ask for its recovery key, so Onigiri leaves it alone.")

    def room(self, path: str, needed: int) -> None:
        if self.sys.free(path) < needed:
            raise Refused(f"there is not enough room on {path}: {needed // MB + 1} MB are needed", "Free some space first.")


def limine_setting(system: System, name: str, central: bool = False) -> str:
    """A setting of the Limine tools, read in their order (limine-common-functions): the last one wins."""

    def parts(folder: str) -> list[str]:
        return [f"{folder}/{name}" for name in system.names(folder) if name.endswith(".conf")]

    files = ["/etc/default/limine"]
    if not central:
        files = [*parts("/usr/share/limine-entry-tool.d"), "/etc/limine-entry-tool.conf", *parts("/etc/limine-entry-tool.d"),
                 "/etc/default/limine"]
    value = ""
    for path in files:
        for match in re.finditer(rf"^[ \t]*{name}[ \t]*=[ \t]*(.*)$", system.text(path), re.M):
            value = match[1].strip().strip("\"'").strip()
    return value


# ---------------------------------------------------------------------------------------------------- the way back
class Memory:
    """The exact old content of everything a change may touch."""

    def __init__(self, system: System):
        self.sys = system
        self._files: dict[str, tuple[bytes, int] | None] = {}
        self._trees: dict[str, dict[str, bytes] | None] = {}

    def file(self, *paths: str) -> None:
        for path in paths:
            data = self.sys.read(path, MAX_REQUEST)
            self._files[path] = None if data is None else (data, stat.S_IMODE(self.sys.at(path).stat().st_mode))

    def tree(self, path: str) -> None:
        self._trees[path] = read_tree(self.sys, path)

    def content(self, path: str) -> bytes | None:
        kept = self._files[path]
        return kept[0] if kept else None

    def expect(self, path: str, data: bytes) -> None:
        """Put this back instead: somebody else has changed other parts of the file meanwhile."""
        self._files[path] = (data, 0o644)

    def changed(self) -> list[str]:
        different = [path for path in self._files if self._now(path) != self.content(path)]
        return different + [path for path, files in self._trees.items() if read_tree(self.sys, path) != files]

    def _now(self, path: str) -> bytes | None:
        try:
            return self.sys.read(path, MAX_REQUEST)
        except OSError:
            return b"\0unreadable"

    def put_back(self, fat: bool = False) -> None:
        """Every file gets its turn, also if an earlier one fails. changed() tells afterwards what is still wrong."""
        for path, files in self._trees.items():
            with contextlib.suppress(OSError):
                if read_tree(self.sys, path) != files:
                    replace_tree(self.sys, path, files)
                self.sys.remove_folder(f"{path}.new")
                self.sys.remove_folder(f"{path}.old")
        for path, kept in self._files.items():
            with contextlib.suppress(OSError):
                if self._now(path) != self.content(path):
                    if kept is None:
                        self.sys.remove(path)
                    else:
                        self.sys.make_folder(os.path.dirname(path))
                        self.sys.put(path, kept[0], None if fat else kept[1])
                if kept is None and path in LIMITS.values():
                    self.sys.remove_if_empty(os.path.dirname(path))


def read_tree(system: System, path: str) -> dict[str, bytes] | None:
    """A theme folder: plain files only. Anything else in it is a reason to stop."""
    if not os.path.lexists(system.at(path)):
        return None
    if os.path.islink(system.at(path)):
        raise OSError(f"{path} is a link")
    files = {name: system.read(f"{path}/{name}", MAX_REQUEST) for name in system.names(path)}
    return {name: data for name, data in files.items() if data is not None}


def replace_tree(system: System, path: str, files: dict[str, bytes] | None) -> None:
    """The new folder is complete before it takes the place of the old one."""
    system.remove_folder(f"{path}.new")
    system.remove_folder(f"{path}.old")
    if files is not None:
        system.make_folder(f"{path}.new")
        for name, data in files.items():
            system.put(f"{path}.new/{name}", data)
    if os.path.lexists(system.at(path)):
        system.rename_folder(path, f"{path}.old")
    if files is not None:
        system.rename_folder(f"{path}.new", path)
    system.remove_folder(f"{path}.old")


# ---------------------------------------------------------------------------------------------------- changing the menu
@dataclass(frozen=True)
class MenuGoal:
    lines: tuple[bytes, ...] | None  # look lines; None: the original look
    files: dict[str, bytes] = field(default_factory=dict)

    @classmethod
    def of(cls, look: MenuLook) -> MenuGoal:
        return cls(tuple(look_lines(look)), look.files)


class MenuChange:
    """One change of the menu's look: prepare (only reads), apply, and roll_back or finish."""

    part = "menu"
    FILES = tuple(name for _, name in MENU_FILES.values())

    def __init__(self, system: System, goal: MenuGoal, talk: Talk, careful: bool = True):
        self.sys, self.goal, self.talk = system, goal, talk
        self.careful = careful  # False when going back: damage that is there already is no reason to stay themed
        self.guards = Guards(system)
        self.esp = ""
        self.needed = False
        self.warnings: list[str] = []
        self.lost_original = False
        self.memory: Memory | None = None  # from the moment something may have changed

    @property
    def path(self) -> str:
        return f"{self.esp}/limine.conf"

    @property
    def saved(self) -> str:
        return f"{self.path}.onigiri-before"

    def original(self) -> Conf | None:
        """The menu file as it was before Onigiri: next to the real one, or our own copy of its upper part."""
        for path in (self.saved, f"{STATE}/original/limine-header.conf"):
            data = self.sys.read(path)
            if data is not None:
                return Conf.parse(data)
        return None

    def prepare(self) -> None:
        self.guards.snapshot()
        self.guards.updating()
        self.esp = self.guards.esp()
        self.guards.second_config(self.esp)
        self.guards.enrolled(self.esp)
        self.files = BootFiles(self.sys, self.esp)
        self._plan(self.sys.read(self.path) or b"")
        self.talk.progress("Checking the boot files")
        self.report = self.files.report(self.before)
        if self.report.failed and self.careful:
            raise Refused(f"a boot file is damaged already. {self.report.failed[0]}",
                          "Nothing was changed. Do not restart yet, run 'sudo limine-mkinitcpio' to build the boot images again, "
                          "then try again.", safe=False)

    def _plan(self, before: bytes) -> None:
        self.before = before
        now = Conf.parse(before)
        if not read_entries(now.entries):
            raise Refused(f"{self.path} has no boot entries, so it is left alone", *self.guards._lost(self.esp))
        self.guards.measured(now)
        original = self.original()
        self.lost_original = self.goal.lines is None and now.ours and original is None
        if self.goal.lines is not None:
            new = now.with_look(self.goal.lines)
        elif not now.ours:  # somebody has chosen another look since, and it stays
            new = now
        elif original and original.rest == now.rest:
            new = Conf(original.header, now.entries)  # the old file to the letter
        else:
            new = now.with_look(original.look if original else ())
        new_again = Conf.parse(new.data)
        if new_again.entries != now.entries or new_again.rest != now.rest or read_entries(new.data) != read_entries(before):
            raise Refused("more than the look of the menu would change, so nothing was done")
        self.now, self.new, self.themed = now, new, new.ours
        # Keep the original look. Never save our own, nor a file without any look over one that has it
        self.keeps_original = self.themed and not now.ours and (original is None or bool(now.look))
        same_files = all(self.sys.read(f"{self.esp}/{name}", MAX_REQUEST) == self.goal.files.get(name) for name in self.FILES)
        leftover = not self.themed and original is not None
        self.needed = new.data != before or not same_files or leftover
        if self.needed:
            self.guards.room(self.esp, 20 * MB + sum(map(len, self.goal.files.values())))
        self._warn()

    def _warn(self) -> None:
        """These settings are yours, so they are only pointed out. The way back in docs/RECOVERY.md needs them."""
        self.warnings = []
        if not self.themed:
            return
        wait = self.now.setting("timeout")
        number = re.match(r"[0-9]*\.?[0-9]*", wait or "5")[0] or "0"
        if wait != "no" and float(number if number != "." else 0) < 3:
            self.warnings.append(f"The boot menu waits only {wait} seconds. If a start ever fails you need it: set 'timeout: 5' "
                                 f"in {self.path}.")
        if (self.now.setting("quiet") or "").lower() == "yes":
            self.warnings.append("The boot menu stays hidden (quiet) until you press a key in the first seconds.")
        if (self.now.setting("editor_enabled") or "").lower() == "no":
            self.warnings.append("The editor of the boot menu is off, so one of the ways to repair a start is missing.")

    def differences(self) -> list[str]:

        def text(line: bytes) -> str:
            return re.sub(r"#([0-9a-f]{8})[0-9a-f]{120}$", r"#\1...", line.decode("utf-8", "replace").strip())

        old, new = self.now.look, self.new.look
        return [f"- {text(line)}" for line in old if line not in new] + [f"+ {text(line)}" for line in new if line not in old]

    def apply(self) -> None:
        with self._boot_lock():
            fresh = self.sys.read(self.path) or b""
            if fresh != self.before:  # another boot tool was here meanwhile
                self.prepare()
            if not self.needed:
                return
            self.memory = Memory(self.sys)
            self.memory.file(*(f"{self.esp}/{name}" for name in self.FILES), self.saved, f"{STATE}/original/limine-header.conf",
                             self.path)
            self.talk.progress("Changing the boot menu")
            if self.keeps_original:
                self.sys.make_folder(f"{STATE}/original", 0o700)
                self.sys.put(f"{STATE}/original/limine-header.conf", b"".join(self.now.header), 0o600)
                self.sys.put(self.saved, self.before, None)
            elif self.themed and (original := self.original()):  # the old look, with the entries of today
                self.sys.put(self.saved, Conf(original.header, self.now.entries).data, None)
            for name, data in self.goal.files.items():
                if self.memory.content(f"{self.esp}/{name}") != data:
                    self.sys.put(f"{self.esp}/{name}", data, None)
            self.sys.put(self.path, self.new.data, None)
            self.sys.sync(self.esp)
            self._verify()

    def _boot_lock(self, wait: float = 60) -> contextlib.AbstractContextManager[None]:
        return self.sys.lock(BOOT_LOCK, wait, "another boot tool is busy")

    def _verify(self) -> None:
        self.guards.still_mounted(self.esp)
        if self.sys.read(self.path) != self.new.data:
            raise Refused("limine.conf did not arrive on the disk as it should")
        for name, data in self.goal.files.items():
            if self.sys.read(f"{self.esp}/{name}", MAX_REQUEST) != data:
                raise Refused(f"{name} did not arrive on the disk as it should")
        after = self.files.report(self.new.data)
        fresh = [problem for problem in after.failed if problem not in self.report.failed]
        if fresh:
            raise Refused(f"the check afterwards failed. {fresh[0]}")

    def roll_back(self) -> bool:
        if not self.memory:
            return True
        with self._boot_lock(PATIENCE):
            data = self.sys.read(self.path)
            if data not in (None, self.before, self.new.data):
                with contextlib.suppress(Refused):  # not even text: the old file is better in any case
                    now = Conf.parse(data)
                    if now.entries != self.now.entries and read_entries(data):  # somebody else's doing: take back only the look
                        self.memory.expect(self.path, (Conf(self.now.header, now.entries) if now.rest == self.now.rest
                                                       else now.with_look(self.now.look)).data)
            self.memory.put_back(fat=True)
            fits = self.files.enroll_again()  # enrolling may have been turned on while the splash was being built
            with contextlib.suppress(OSError):
                self.sys.sync(self.esp)
            self.guards.still_mounted(self.esp)
            return fits and not self.memory.changed()

    def finish(self) -> None:
        """After success: what belongs to the old look and is no longer used."""
        if not self.needed:
            return
        gone = [name for name in self.FILES if name not in self.goal.files]
        gone += [name for name in self.sys.names(self.esp) if name.endswith(".onigiri-new")]  # left behind by a power cut
        if not self.themed:
            gone += [os.path.basename(self.saved)]
            self.sys.remove(f"{STATE}/original/limine-header.conf")
        for name in gone:
            self.sys.remove(f"{self.esp}/{name}")

    def summary(self) -> str:
        if not self.needed:
            return "The boot menu looks like this already." if self.themed else "The boot menu does not have a look from Onigiri."
        if self.themed:
            return ("The boot menu has its new look. Some of its entries lead to another partition, which was not checked."
                    if self.report.unchecked else "The boot menu has its new look.")
        return ("The look of Onigiri is gone. There was no copy of the old one, so the menu is plain now." if self.lost_original
                else "The previous look of the boot menu is back.")


# ---------------------------------------------------------------------------------------------------- changing the splash
@dataclass
class Kernel:
    name: str  # of the package
    version: str
    folder: str  # on the boot partition
    running: bool
    in_menu: bool
    healthy: bool  # its boot files check out
    themed: bool | None  # has Onigiri's splash; None: the boot image cannot be read
    limited: bool = False  # has Onigiri's time limits, perhaps without the splash


@dataclass(frozen=True)
class SplashGoal:
    theme: str  # "onigiri", or the name of an installed theme to go back to; "": the original one
    files: dict[str, bytes] | None = None  # for "onigiri"; None: keep the installed one
    all_kernels: bool = False


class SplashChange:
    """One change of the splash. Limine's own tools build and register the boot image; the result is compared with the old one."""

    part = "splash"

    def __init__(self, system: System, goal: SplashGoal, talk: Talk):
        self.sys, self.goal, self.talk = system, goal, talk
        self.installing = goal.theme == "onigiri"
        self.guards = Guards(system)
        self.esp = self.work = ""
        self.todo: list[Kernel] = []
        self.warnings: list[str] = []
        self.needed = False
        self.fallback: list[str] = []
        self.begun = False  # from here on there is something to put back
        self.spared = False
        self.trouble = ""  # why it could not be put back
        self.used: set[str] = set()
        self.trial: dict[str, set[str]] = {}
        self.copied: dict[str, list[str]] = {}
        self.repaired: list[Kernel] = []  # were damaged, and stay as Limine's tool has built them
        self.state = read_state(system)

    @property
    def spare(self) -> str:
        """limine.conf as it was, on the boot partition while Limine's tool rewrites the real one. For step 5 of RECOVERY.md."""
        return f"{self.esp}/limine.conf.onigiri-copy"

    # ---- before
    def prepare(self) -> None:
        self.guards.snapshot()
        self.guards.updating()
        self.guards.battery()
        self.supported()
        self.esp = self.guards.esp()
        if self.installing:
            self.guards.second_config(self.esp)  # it would keep the checksum of the old boot image
            self.guards.enrolled(self.esp)
        self.files = BootFiles(self.sys, self.esp)
        self.conf = self.sys.read(f"{self.esp}/limine.conf") or b""
        Conf.parse(self.conf)  # is it text at all?
        self.talk.progress("Checking the kernels and their boot images")
        self.report = self.files.report(self.conf)
        self.entries = without_hashes(read_entries(self.conf))
        if not self.entries:
            raise Refused(f"{self.esp}/limine.conf has no boot entries", *self.guards._lost(self.esp))
        if self.report.failed and self.installing:
            raise Refused(f"a boot file is damaged already. {self.report.failed[0]}",
                          "Do not restart yet. If a change of the splash was cut off, 'onigiri boot undo' repairs it. Otherwise "
                          "run: sudo limine-mkinitcpio", safe=False)
        self.kernels = find_kernels(self.sys, self.esp, self.entries, self.report)
        self.target = self._target()
        self._choose()
        self.needed = bool(self.todo) or self._settings_differ()
        if self.needed:
            self._room()
        self.fallback = [k.name for k in self.kernels if k not in self.todo and k.in_menu and k.themed is False]
        if self.installing:
            self._warn()
        if self.todo and self.installing:
            self._trial()

    def supported(self) -> None:
        has_script = self.sys.is_file("/usr/lib/plymouth/script.so")
        if not has_script or not self.sys.available("plymouthd", "plymouth-set-default-theme"):
            raise Refused("Plymouth is not installed, or its script plugin is missing",
                          "Install the package plymouth and turn it on first.")
        if not self.sys.available("limine-mkinitcpio", "mkinitcpio", "lsinitcpio", "pacman"):
            raise Refused("Onigiri can only change the splash on systems that build their boot images with limine-mkinitcpio",
                          "That is how CachyOS does it. Others are left alone, because Onigiri could not check the result.")
        if limine_setting(self.sys, "ENABLE_UKI").lower().startswith("yes"):
            raise Refused("this computer starts unified kernel images (ENABLE_UKI), which Onigiri does not handle")
        hooks = "\n".join(self.sys.text(path) for path in ("/etc/mkinitcpio.conf", *(
            f"/etc/mkinitcpio.conf.d/{n}" for n in self.sys.names("/etc/mkinitcpio.conf.d") if n.endswith(".conf"))))
        if not re.search(r"^[ \t]*HOOKS\+?=.*[( \"']plymouth[ )\"']", hooks, re.M):
            raise Refused("the boot images are built without Plymouth, so a splash would not show up",
                          "Add 'plymouth' to HOOKS in /etc/mkinitcpio.conf, after 'systemd' or 'udev', and run: "
                          "sudo limine-mkinitcpio")
        if not self.sys.run("pacman", "-Qq", "pacman").ok:
            raise Refused("pacman does not work right now, and no boot image can be built without it")

    def _target(self) -> str:
        """The theme that will be set."""
        if self.installing:
            if self.goal.files is None and not self.sys.is_file(f"{THEME}/onigiri.script"):
                raise Refused("the splash is not installed yet", "Install it first, without the option for all kernels.")
            return "onigiri"
        usual = _theme_in(self.sys.text("/usr/share/plymouth/plymouthd.defaults"))
        wanted = [self.goal.theme, _theme_in(self.sys.text(f"{STATE}/original/plymouthd.conf")), usual]
        if self.goal.theme and not self._usable(self.goal.theme):
            raise Refused(f"the splash {self.goal.theme!r} is no longer installed")
        return next((t for t in (*wanted, "bgrt", "spinner", "text") if self._usable(t)), "details")

    def _usable(self, theme: str) -> bool:
        named = isinstance(theme, str) and re.fullmatch(r"[\w.+-]+", theme) and theme != "onigiri"
        return bool(named) and self.sys.is_file(f"{THEMES}/{theme}/{theme}.plymouth")

    def _choose(self) -> None:
        """Which kernels get a new boot image."""
        running = next((k for k in self.kernels if k.running), None)
        if not self.kernels:
            raise Refused("pacman lists no installed kernel")
        if not self.installing:
            # A kernel without an entry here may well start from another partition. Its files cannot be judged, nor put back
            damaged = [k for k in self.kernels if not k.healthy and (k.in_menu or not self.report.elsewhere)]
            self.todo = damaged + [k for k in self.kernels if k not in damaged and (k.themed or k.limited)]
            known = {k.name for k in self.kernels}
            left = [name for name in themed_images(self.sys, self.esp, self.entries) if name not in known]
            if left:
                raise Refused(f"the boot image of {left[0]} has Onigiri's splash, but that kernel is not installed as a package",
                              f"Install it again with 'sudo pacman -S {left[0]}', then try again.")
            return
        if not running:
            raise Refused("the running kernel is no longer installed, probably because an update replaced it",
                          "Restart once, then try again.")
        ahead = next((k for k in self.kernels if k.themed), None)
        if ahead and not running.themed:
            raise Refused(f"{ahead.name} has Onigiri's splash already, but you started with {running.name}, your fallback",
                          f"Restart and pick {ahead.name} in the boot menu first. If {ahead.name} did not start well, use "
                          "'onigiri boot undo'.")
        chosen = [running]
        theme = digest(self.goal.files if self.goal.files is not None else read_tree(self.sys, THEME) or {})
        if self.goal.all_kernels:  # comes last, after this very start has shown the splash
            seen = self.state.get("theme") == theme and restarted_since(self.sys, self.state, running.name)
            if not running.themed or not seen:
                raise Refused("the other kernels come last",
                              "Install the splash, restart, and look at it once. If all is well, do this again.")
            chosen = self.kernels
        for kernel in chosen:
            if not kernel.in_menu or not kernel.healthy:
                raise Refused(f"the boot entry of {kernel.name} is not where Onigiri expects it",
                              f"Expected: {kernel.folder}/initramfs")
        done = self.state.get("images", {}) if self.state.get("theme") == theme and not self._settings_differ() else {}
        checksum = lambda k: self.files.look_into(f"{k.folder}/initramfs")[0]  # noqa: E731
        self.todo = [k for k in chosen if "boot" not in done.get(k.name, {}) or done[k.name]["checksum"] != checksum(k)]

    def _settings_differ(self) -> bool:
        themed = _theme_in(self.sys.text(PLYMOUTH_CONF)) == "onigiri"
        if not self.installing:
            return themed or self.sys.is_dir(THEME) or any(self.sys.is_file(path) for path in LIMITS.values())
        if self.goal.files is not None and read_tree(self.sys, THEME) != self.goal.files:
            return True
        return not themed or any(self.sys.read(path) != limit for path, limit in self._limits().items())

    @staticmethod
    def _limits() -> dict[str, bytes]:
        return {path: (LIMIT_LOAD if unit == "start" else LIMIT_START if unit in LIMIT_UNITS[:5] else LIMIT_END).encode()
                for unit, path in LIMITS.items()}

    def _room(self) -> None:
        sizes = [sum(self.sys.at(f"{k.folder}/{n}").stat().st_size for n in self.sys.names(k.folder)) for k in self.todo] or [0]
        theme = sum(map(len, (self.goal.files or {}).values()))
        self.guards.room(self.esp, 2 * (max(sizes) + theme) + 50 * MB)
        self.guards.room("/tmp", 2 * (max(sizes) + theme) + 200 * MB)  # limine-mkinitcpio builds here
        self.guards.room(WORK, 2 * sum(sizes) + 2 * theme + 200 * MB)

    def _warn(self) -> None:
        if "splash" not in self.sys.text("/proc/cmdline").split():
            self.warnings.append("The kernel was started without the option 'splash', so the splash will not show up. "
                                 "Add it to KERNEL_CMDLINE in /etc/default/limine.")
        if not self.fallback:
            self.warnings.append("No other kernel keeps the old splash as a fallback." if len(self.kernels) > 1 else
                                 "You have only one kernel. A second one (linux-lts, for example) is a good safety net.")

    def _trial(self) -> None:
        """Would a boot image built now be complete? Nothing on the boot partition changes for this."""
        self._workplace()
        self.used = drivers_in_use(self.sys)
        for kernel in self.todo:
            self.talk.progress(f"Trial build for {kernel.name}, nothing is changed yet")
            output = f"{self.work}/trial-{kernel.name}"
            # The full path matters: CachyOS has a wrapper of the same name that reports success even if the build failed
            built = self.sys.run("/usr/bin/mkinitcpio", "--nocolor", "--nopost", "--no-cmdline", "--kernel", kernel.version,
                                 "--generate", str(self.sys.at(output)), timeout=900, patient=False)
            self.sys.checkpoint()
            content = boot_image_content(self.sys, output) if built.ok else None
            if content is None:
                raise Refused(f"building a boot image fails on this system, and not because of the theme: {built.tail()}",
                              "The next system update would run into this too, so it is worth a look.")
            now = boot_image_content(self.sys, f"{kernel.folder}/initramfs") or set()
            self._complete(kernel, content, now, "a new boot image")
            if "usr/bin/plymouthd" not in content:
                raise Refused("the boot images are built without Plymouth, so a splash would not show up")
            if not self._fonts() <= content:
                raise Refused("the boot image would lack a font, so a question for a password could not be read",
                              "Install fonts such as noto-fonts and ttf-dejavu.")
            self.trial[kernel.name] = content
            with contextlib.suppress(OSError):
                os.unlink(self.sys.at(output))

    def _fonts(self) -> set[str]:
        """Newer versions of Plymouth crash without the second font, and then nobody can type the password of an encrypted disk."""
        names = ["Plymouth.ttf"]
        hooks = (self.sys.text(f"/usr/lib/initcpio/install/{name}") for name in ("plymouth", "sd-plymouth"))
        if any("Plymouth-monospace.ttf" in hook for hook in hooks):
            names.append("Plymouth-monospace.ttf")
        return {f"usr/share/fonts/{name}" for name in names}

    def _complete(self, kernel: Kernel, new: set[str], old: set[str], what: str) -> None:
        lost = sorted({driver_name(f) for f in old} & self.used - {driver_name(f) for f in new} - {""})
        if lost:
            raise Refused(f"{what} for {kernel.name} would lack drivers that are in use: {', '.join(lost[:5])}",
                          "If you unplugged something since the last start, restart once and try again.")

    def _workplace(self) -> None:
        """A folder only root can look into."""
        if not self.work:
            self.work = f"{WORK}/{os.path.basename(tempfile.mkdtemp(prefix='onigiri-boot-', dir=self.sys.at(WORK)))}"

    # ---- the change itself
    def apply(self) -> None:
        if not self.needed:
            return
        self.guards.updating()
        self._workplace()
        self.used = self.used or drivers_in_use(self.sys)
        with self.sys.lock(BOOT_LOCK, 60, "another boot tool is busy"):  # they delete limine.conf just before the new one comes
            self.conf = self.sys.read(f"{self.esp}/limine.conf") or b""  # the menu may have got its new look a moment ago
        if without_hashes(read_entries(self.conf)) != self.entries:
            raise Refused("another program has just changed the boot entries", "Wait a minute and try again.")
        self.conf_old = self.sys.read(f"{self.esp}/limine.conf.old")  # Limine's tools keep their own copy there
        self.memory = Memory(self.sys)
        self.memory.tree(THEME)
        self.memory.file(PLYMOUTH_CONF, f"{STATE}/state.json", f"{STATE}/original/plymouthd.conf", *LIMITS.values())
        self.old_content = {}
        for kernel in self.todo:
            self._copy(kernel)
            old = boot_image_content(self.sys, f"{kernel.folder}/initramfs") if kernel.healthy else None
            self.old_content[kernel.name] = old or set()
        self.begun = True
        if self.todo and not (self.report.failed and self.sys.is_file(self.spare)):  # after a power cut the older one is better
            self.spared = True
            self.sys.put(self.spare, self.conf, None)
        self.talk.progress("Changing the splash")
        if self.installing:
            self._install_theme()
        else:
            self._select(self.target)
            self._remove_limits()  # before the image is built, or they would live on in there
        for path in ("/etc/plymouth", THEMES, "/etc/systemd/system"):
            self.sys.sync(path)  # on the disk before a boot image that relies on it
        for kernel in self.todo:
            self.sys.checkpoint()
            self._build(kernel)
        if not self.installing:
            self._remove_theme()

    def _copy(self, kernel: Kernel) -> None:
        """All boot files of this kernel, damaged or not."""
        os.mkdir(self.sys.at(f"{self.work}/{kernel.name}"), 0o700)
        self.copied[kernel.name] = []
        for name in self.sys.names(kernel.folder):
            if self.sys.is_file(f"{kernel.folder}/{name}"):
                source, copy = self.sys.at(f"{kernel.folder}/{name}"), self.sys.at(f"{self.work}/{kernel.name}/{name}")
                shutil.copyfile(source, copy)
                if self.files.look_into(f"{kernel.folder}/{name}") != self.files.look_into(f"{self.work}/{kernel.name}/{name}"):
                    raise Refused(f"could not make a copy of {kernel.folder}/{name}")
                self.copied[kernel.name].append(name)

    def _install_theme(self) -> None:
        if _theme_in(self.sys.text(PLYMOUTH_CONF)) != "onigiri":  # never keep our own setting as "the original"
            self.sys.make_folder(f"{STATE}/original", 0o700)
            self.sys.put(f"{STATE}/original/plymouthd.conf", self.sys.read(PLYMOUTH_CONF) or b"", 0o600)
        if self.goal.files is not None and read_tree(self.sys, THEME) != self.goal.files:
            replace_tree(self.sys, THEME, self.goal.files)
            self.state["images"] = {}
        self.state["theme"] = digest(read_tree(self.sys, THEME) or {})
        for path, limit in self._limits().items():
            self.sys.make_folder(os.path.dirname(path))
            self.sys.put(path, limit)
        self._reload()
        self._select("onigiri")

    def _reload(self) -> None:
        if not self.sys.run("systemctl", "daemon-reload", timeout=90).ok:
            raise Refused("systemd did not accept the time limits for the splash")

    def _select(self, theme: str) -> None:
        """Change only the line Theme= in plymouthd.conf, or bring back the exact old file."""
        now = self.sys.read(PLYMOUTH_CONF) or b""
        if theme == "onigiri" or _theme_in(now.decode("utf-8", "replace")) == "onigiri":  # a splash you chose since then stays
            new = with_theme(now, theme)
            original = self.sys.read(f"{STATE}/original/plymouthd.conf")
            if original and theme == _theme_in(original.decode("utf-8", "replace")) and with_theme(original, "onigiri") == now:
                new = original
            self.sys.put(PLYMOUTH_CONF, new)
        chosen = self.sys.run("plymouth-set-default-theme").out.strip()
        if chosen != theme if theme == "onigiri" else chosen in ("", "onigiri"):
            raise Refused(f"the splash {theme!r} could not be selected")

    def _build(self, kernel: Kernel) -> None:
        """Limine's own tool builds the image, copies it to the boot partition and writes its checksum into limine.conf.

        It does not wait for the disk. While the old limine.conf is held open its place is not reused, so after a power cut
        there is an old or a new one, but never none.
        """
        self.talk.progress(f"Building the boot image of {kernel.name}, this takes a moment")
        old = self.sys._hold(self.sys.at(f"{self.esp}/limine.conf"))
        try:
            self.sys.effect(f"build {kernel.name}")
            built = self.sys.run("limine-mkinitcpio", kernel.name, timeout=1800)
            self.sys.sync(self.esp)
        finally:
            if old is not None:
                os.close(old)
        if not built.ok:
            raise Refused(f"building the boot image of {kernel.name} failed: {built.tail()}")
        self._check(kernel)
        images = self.state.setdefault("images", {})
        images[kernel.name] = {"boot": boot_id(self.sys), "checksum": self.files.look_into(f"{kernel.folder}/initramfs")[0]}
        if self.installing:
            self.sys.put(f"{STATE}/state.json", json.dumps(self.state, indent=1).encode(), 0o600)

    def _check(self, kernel: Kernel) -> None:
        """The new boot image against the old one and the trial."""
        self.guards.still_mounted(self.esp)
        conf = self.sys.read(f"{self.esp}/limine.conf") or b""
        report = self.files.report(conf)
        fresh = [problem for problem in report.failed if problem not in self.report.failed]
        fresh += [path for path in report.damaged if path.startswith(kernel.folder + "/")]
        if fresh or not report.good:
            raise Refused(f"a boot file does not check out. {(fresh or report.failed)[0]}")
        before, after = self.entries, without_hashes(read_entries(conf))
        if not self.installing:  # the tool may refresh the kernel options from /etc/default/limine
            before, after = ([e for e in entries if "cmdline" not in e.key] for entries in (before, after))
            if not set(before) <= set(after):
                raise Refused("a boot entry got lost", "If you changed /etc/default/limine since the last update, run "
                              f"'sudo limine-mkinitcpio {kernel.name}' and try again.")
        elif before != after:
            raise Refused("the boot entries changed in an unexpected way",
                          "If you changed the kernel options since the last update, run "
                          f"'sudo limine-mkinitcpio {kernel.name}', restart, and try again.")
        old_header, new_header = Conf.parse(self.conf).header, Conf.parse(conf).header
        if [line.split() for line in old_header if line.strip()] != [line.split() for line in new_header if line.strip()]:
            raise Refused("the settings of the boot menu changed in an unexpected way")

        content = boot_image_content(self.sys, f"{kernel.folder}/initramfs")
        if content is None:
            raise Refused(f"the new boot image of {kernel.name} cannot be read")
        old = self.old_content[kernel.name]
        self._complete(kernel, content, old, "the new boot image")
        needed = {"init"} | {f for f in old if re.fullmatch(r"usr/lib/systemd/systemd|usr/bin/(mount|modprobe|udevadm|sh)", f)}
        if self.installing:
            trial = self.trial.get(kernel.name, set())
            needed |= {"usr/bin/plymouthd", "usr/bin/plymouth", "usr/lib/plymouth/script.so", "usr/lib/plymouth/renderers/drm.so",
                       "etc/plymouth/plymouthd.conf"} | self._fonts()
            needed |= {f for f in trial if re.fullmatch(r"usr/lib/plymouth/(text|details|label[\w-]*)\.so", f)}
            needed |= {f"{THEME[1:]}/{name}" for name in self.sys.names(THEME)}
            for unit in ("start", "switch-root"):
                if f"usr/lib/systemd/system/plymouth-{unit}.service" in trial:  # not there in images that start without systemd
                    needed.add(LIMITS[unit][1:])
            have = {plain_name(f) for f in content}
            needed |= {f for f in trial if re.match(r"init$|usr/bin/|usr/lib/(systemd|udev|modules)/|etc/", f)
                       and not f.endswith(".service.d/onigiri.conf") and plain_name(f) not in have}
        lacking = sorted(needed - content)
        if lacking:
            raise Refused(f"the new boot image of {kernel.name} lacks {', '.join(lacking[:5])}")
        if not self.installing and content & {f"{THEME[1:]}/onigiri.script", *(path[1:] for path in LIMITS.values())}:
            raise Refused(f"the boot image of {kernel.name} still has Onigiri's splash")

    def _remove_limits(self) -> None:
        for path in LIMITS.values():
            self.sys.remove(path)
            self.sys.remove_if_empty(os.path.dirname(path))
        self._reload()

    def _remove_theme(self) -> None:
        self.sys.checkpoint()
        replace_tree(self.sys, THEME, None)
        self.sys.remove(f"{STATE}/state.json")
        self.sys.remove(f"{STATE}/original/plymouthd.conf")

    # ---- afterwards
    def roll_back(self) -> bool:
        if not self.begun:
            self.clean_up()
            return True
        self.memory.put_back()
        self.sys.run("systemctl", "daemon-reload", timeout=90)
        try:
            self.guards.updating()
            gone = [k for k in self.todo if not self.sys.is_file(f"/usr/lib/modules/{k.version}/modules.builtin")]
        except Refused:
            gone = self.todo
        if gone:
            self.trouble = ("A package update was started at the same time and works on the same files. Let it finish before you "
                            "restart.")
            return False
        self._images_back()
        safe = not self.memory.changed() and self._images_are_back() and not self.trouble
        if safe:
            with contextlib.suppress(OSError):
                if self.spared:  # an older one from before a power cut is still needed
                    self.sys.remove(self.spare)
            self.clean_up()
        return safe

    def _images_back(self) -> None:
        with self.sys.lock(BOOT_LOCK, PATIENCE, "another boot tool is busy"):
            self.repaired = [kernel for kernel in self.todo if self._is_repaired(kernel)]
            for kernel in self._to_put_back():
                copies = self.copied[kernel.name]
                for name in copies:
                    copy, place = f"{self.work}/{kernel.name}/{name}", f"{kernel.folder}/{name}"
                    if self.files.look_into(place) != self.files.look_into(copy):
                        with contextlib.suppress(OSError):
                            self.sys.make_folder(kernel.folder)
                            self.sys.put(place, self.sys.at(copy).read_bytes(), None)
                for name in set(self.sys.names(kernel.folder)) - set(copies):
                    if self.sys.is_file(f"{kernel.folder}/{name}"):
                        with contextlib.suppress(OSError):
                            self.sys.remove(f"{kernel.folder}/{name}")
                self.sys.remove_if_empty(kernel.folder)
            path = f"{self.esp}/limine.conf"
            now = self.sys.read(path) or b""
            old = self._old_menu(now)
            if not self._starts_more(now, old):  # if an image could not be put back, the new menu file may be the one that fits
                with contextlib.suppress(OSError):
                    if now != old:
                        self.sys.put(path, old, None)
                    if old == self.conf and self.conf_old is None:
                        self.sys.remove(f"{path}.old")
                    elif old == self.conf and self.sys.read(f"{path}.old") != self.conf_old:
                        self.sys.put(f"{path}.old", self.conf_old, None)
            if not self.files.enroll_again():
                self.trouble = "Limine could not be protected again. Run 'sudo limine-enroll-config'."
            with contextlib.suppress(OSError):
                self.sys.sync(self.esp)

    def _is_repaired(self, kernel: Kernel) -> bool:
        """Damaged before, whole now. Nobody is helped by getting the damaged files back."""
        if kernel.healthy or not self.sys.is_file(f"{kernel.folder}/initramfs"):
            return False
        with contextlib.suppress(OSError):
            entries = read_entries(self.sys.read(f"{self.esp}/limine.conf") or b"")
            report = self.files.report(self.sys.read(f"{self.esp}/limine.conf") or b"", snapshots=False, enrolled=False)
            return (_in_menu(entries, f"/{machine_id(self.sys)}/{kernel.name}/initramfs")
                    and not any(path.startswith(f"{kernel.folder}/") for path in report.damaged))
        return False

    def _to_put_back(self) -> list[Kernel]:
        return [kernel for kernel in self.todo if kernel not in self.repaired]

    def _starts_more(self, one: bytes, other: bytes) -> bool:
        """Everything that the other menu file starts, and something else. Never count failures: a file cut off has few, too."""
        with contextlib.suppress(OSError):
            here, there = (set(self.files.report(conf, snapshots=False, enrolled=False).good) for conf in (one, other))
            return here > there
        return False

    def _old_menu(self, now: bytes) -> bytes:
        """limine.conf for the old boot images. What others changed meanwhile stays: snapshots, the image of another kernel."""
        fitting = now
        for kernel in self._to_put_back():
            for name in self.copied[kernel.name]:
                place = f"boot():{kernel.folder.removeprefix(self.esp.rstrip('/'))}/{name}".encode()
                line = re.escape(place) + rb"#[0-9a-fA-F]{128}(?![0-9a-fA-F])"
                if old := re.search(line, self.conf):
                    fitting = re.sub(line, old[0], fitting)
        cut_off = self.conf.startswith(fitting)
        if self._only_snapshots_differ(fitting) and not cut_off:
            return fitting
        return fitting if self._starts_more(fitting, self.conf) else self.conf

    def _only_snapshots_differ(self, now: bytes) -> bool:
        """limine-snapper-sync may have added or dropped a snapshot meanwhile. That is its business."""
        try:
            old, new = Conf.parse(self.conf), Conf.parse(now)
        except Refused:
            return False
        normal = lambda conf: [e for e in read_entries(conf.data) if not e.snapshot]  # noqa: E731
        return old.header == new.header and normal(old) == normal(new) and read_entries(self.conf) != read_entries(now)

    def _images_are_back(self) -> bool:
        with contextlib.suppress(Refused, OSError):
            self.guards.still_mounted(self.esp)
            now = self.sys.read(f"{self.esp}/limine.conf") or b""
            same = all(self.files.look_into(f"{k.folder}/{n}") == self.files.look_into(f"{self.work}/{k.name}/{n}")
                       for k in self._to_put_back() for n in self.copied[k.name])
            fits = (now == self.conf or self._only_snapshots_differ(now) and not self.conf.startswith(now)
                    or bool(self.repaired) and self._starts_more(now, self.conf))
            return same and fits and set(self.files.report(now).failed) <= set(self.report.failed)
        return False

    def finish(self) -> None:
        """After success: also what an earlier run left behind because the power went out."""
        self.clean_up()
        for kernel in self.kernels:
            for name in self.sys.names(kernel.folder):
                if name.endswith(".onigiri-new"):
                    self.sys.remove(f"{kernel.folder}/{name}")
        for name in self.sys.names(WORK):
            if re.fullmatch(r"onigiri-boot-\w+", name) and self.sys.at(f"{WORK}/{name}").lstat().st_uid == os.geteuid():
                self.sys.remove_folder(f"{WORK}/{name}")

    def clean_up(self) -> None:
        if self.work:
            with contextlib.suppress(OSError):
                self.sys.remove_folder(self.work)
            self.work = ""

    def summary(self) -> str:
        names = ", ".join(k.name for k in self.todo)
        if not self.needed:
            return "This splash is installed already." if self.installing else "The splash does not come from Onigiri."
        if not self.installing:
            return f"The splash is {self.target} again" + (f", and the boot image was built again for {names}." if names else ".")
        text = f"The splash is in the boot image of {names}." if names else "The splash is installed."
        if not self.fallback:
            return f"{text} Restart to see it."
        return (f"{text} {', '.join(self.fallback)} keeps the old one for now, as your fallback. Restart once before you install "
                "any updates: they may give the new splash to every kernel.")


def _theme_in(conf: str) -> str:
    """The theme that plymouthd.conf sets: the first Theme= below [Daemon]."""
    section = ""
    for line in conf.splitlines():
        line = line.split("#")[0].strip()
        if line.startswith("["):
            section = line
        match = re.match(r"Theme[ \t]*=[ \t]*(.*)", line)
        if match and section == "[Daemon]":
            return match[1].strip()
    return ""


def with_theme(conf: bytes, theme: str) -> bytes:
    """plymouthd.conf with only its Theme= line changed. A second one, which would never count, is dropped."""
    wanted, lines, inside, done = f"Theme={theme}\n".encode(), [], False, False
    for line in lines_of(conf):
        text = line.strip()
        if text.startswith(b"["):
            if inside and not done:
                lines.append(wanted)
                done = True
            inside = text.split(b"#")[0].strip() == b"[Daemon]"
        elif inside and re.match(rb"Theme[ \t]*=", text):
            if not done:
                lines.append(wanted)
                done = True
            continue
        lines.append(line if line.endswith(b"\n") else line + b"\n")
    if not done:
        lines += ([] if inside else [b"[Daemon]\n"]) + [wanted]
    return b"".join(lines)


def find_kernels(system: System, esp: str, entries: list[Entry], report: Report) -> list[Kernel]:
    release = system.text("/proc/sys/kernel/osrelease").strip()
    machine, found = machine_id(system), []
    for version in system.names("/usr/lib/modules"):
        path = f"/usr/lib/modules/{version}/modules.builtin"
        if not system.is_file(path):
            continue
        owner = system.run("pacman", "-Qqo", path)
        # pacman may put warnings in front of the name, about a repository that was never synchronized for example
        name = next((n for n in owner.out.split("\n")[::-1] if re.fullmatch(r"[a-z0-9@_+][a-z0-9@._+-]*", n)), "")
        if not owner.ok or not name:
            continue
        folder = f"{esp}/{machine}/{name}"
        content = boot_image_content(system, f"{folder}/initramfs") if system.is_file(f"{folder}/initramfs") else None
        found.append(Kernel(name, version, folder, version == release, _in_menu(entries, f"/{machine}/{name}/initramfs"),
                            content is not None and not any(path.startswith(folder + "/") for path in report.damaged),
                            None if content is None else f"{THEME[1:]}/onigiri.script" in content,
                            not content.isdisjoint(path[1:] for path in LIMITS.values()) if content else False))
    return found


def _in_menu(entries: list[Entry], path: str) -> bool:
    return any(e.value.removeprefix("$").split("#")[0] == f"boot():{path}" for e in entries if e.key == "module_path")


def themed_images(system: System, esp: str, entries: list[Entry]) -> list[str]:
    """Kernels in the menu whose boot image has Onigiri's splash, also those that no package knows."""
    machine, found = machine_id(system), []
    for name in system.names(f"{esp}/{machine}"):
        for image in ("initramfs", "initramfs-fallback"):
            if _in_menu(entries, f"/{machine}/{name}/{image}") and name not in found:
                if f"{THEME[1:]}/onigiri.script" in (boot_image_content(system, f"{esp}/{machine}/{name}/{image}") or ()):
                    found.append(name)
    return found


def plain_name(path: str) -> str:
    return re.sub(r"[0-9]+", "N", path)  # version numbers may differ


def driver_name(path: str) -> str:
    match = re.fullmatch(r"usr/lib/modules/.*/([^/]+)\.ko(\.\w+)?", path)
    return plain_name(match[1].replace("-", "_")) if match else ""


def drivers_in_use(system: System) -> set[str]:
    """Loaded drivers that something uses or that take care of a device."""
    used = set()
    for line in system.text("/proc/modules").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        holders = [f"/sys/module/{parts[0]}/drivers/{d}" for d in system.names(f"/sys/module/{parts[0]}/drivers")]
        devices = (f"{folder}/{name}" for folder in holders for name in system.names(folder) if name != "module")
        if parts[2] != "0" or any(os.path.islink(system.at(device)) for device in devices):
            used.add(plain_name(parts[0].replace("-", "_")))
    return used


def boot_id(system: System) -> str:
    """Another one after each start. A time would not do: the clock can be set."""
    return system.text("/proc/sys/kernel/random/boot_id").strip()


def restarted_since(system: System, state: dict[str, Any], kernel: str) -> bool:
    """Has the computer been started since Onigiri built the boot image of this kernel?"""
    built = state.get("images", {}).get(kernel, {}).get("boot")
    return bool(built and boot_id(system)) and built != boot_id(system)


def read_state(system: System) -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        state = json.loads(system.read(f"{STATE}/state.json") or b"{}")
        if isinstance(state, dict):
            return state
    return {}


# ---------------------------------------------------------------------------------------------------- the commands
class Helper:
    def __init__(self, system: System | None = None, talk: Talk | None = None):
        self.sys, self.talk = system or System(), talk or Talk()

    def handle(self, command: str, argument: str = "", raw: bytes = b"") -> dict[str, Any]:
        """Always an answer, never an exception."""
        reply = self._answer(command, argument, raw)
        only_looks = ("status", "list", "backup") if reply["ok"] else ("status", "list")
        if reply.get("safe_to_restart", True) and command not in only_looks:
            self._look_again(reply)
        return reply

    def _look_again(self, reply: dict[str, Any]) -> None:
        """Done, or nothing was changed. But does the computer start? The damage may be older, or out of reach."""
        guards = Guards(self.sys)
        with contextlib.suppress(Refused):
            guards.snapshot()
            try:
                esp = guards.esp()
                self._look_at(esp, reply)
            except Refused as error:
                if not error.safe:
                    reply["safe_to_restart"] = False
                    reply["hint"] = f"{reply.get('hint', '')} {error.message[0].upper()}{error.message[1:]}. {error.hint}".strip()
            except OSError as error:
                reply["safe_to_restart"] = False
                reply["hint"] = f"{reply.get('hint', '')} Do not restart yet, the boot files cannot be read: {error}.".strip()

    def _look_at(self, esp: str, reply: dict[str, Any]) -> None:
        files, conf = BootFiles(self.sys, esp), self.sys.read(f"{esp}/limine.conf") or b""
        report = files.report(conf, snapshots=False)
        if not report.failed:
            if "changed" in reply and not report.unchecked:
                reply["message"] += " All boot files check out, it is safe to restart."
            return
        if self._starts(files, conf, report):
            why = f"An entry of the boot menu does not work: {report.failed[0]}."  # none of this system's kernels
        else:
            why = f"Do not restart yet, a boot file is damaged. {report.failed[0]}"
            reply["safe_to_restart"] = False
            reply["hint"] = f"{reply.get('hint', '')} {why}".strip()
        if reply["ok"]:
            reply["warnings"] = [*reply.get("warnings", ()), why]

    def _starts(self, files: BootFiles, conf: bytes, report: Report) -> bool:
        """Do the kernels of this system start? An old entry of something else may be dead for years."""
        ours = f"/{machine_id(self.sys)}/"
        return bool(report.good) and not files.not_enrolled(conf) and not any(ours in path for path in report.damaged)

    def _answer(self, command: str, argument: str, raw: bytes) -> dict[str, Any]:
        try:
            request = {} if command in ("status", "list") else parse_request(raw)
            with contextlib.ExitStack() as stack:
                if command not in ("status", "list"):
                    stack.enter_context(self.sys.lock(LOCK, 5, "another Onigiri is changing the boot files right now"))
                return {"ok": True, **getattr(self, f"do_{command}")(request, *([argument] if command == "restore" else []))}
        except Refused as error:
            return {"ok": False, "error": error.message, "hint": error.hint, "safe_to_restart": error.safe}
        except OSError as error:
            return {"ok": False, "error": str(error), "hint": "", "safe_to_restart": True}  # before the first change
        except Exception as error:
            # Not foreseen, but whatever had been begun was put back before the error got here
            return {"ok": False, "error": f"unexpected problem: {type(error).__name__}: {error}", "hint": "",
                    "safe_to_restart": True}

    def _parts(self, request: dict[str, Any]) -> list[str]:
        parts = request.get("parts")
        if parts is None:
            return ["menu", "splash"]
        if not isinstance(parts, list) or not parts or not all(p in ("menu", "splash") for p in parts):
            raise Refused("parts can be 'menu' and 'splash'")
        return parts

    def _wanted(self, request: dict[str, Any]) -> list[MenuChange | SplashChange]:
        changes: list[MenuChange | SplashChange] = []
        everywhere = request.get("all_kernels", False)
        if request.get("menu") is not None:
            changes.append(MenuChange(self.sys, MenuGoal.of(menu_look(request["menu"])), self.talk))
        if request.get("splash") is not None or everywhere:
            theme = splash_theme(request["splash"]) if request.get("splash") is not None else None
            changes.append(SplashChange(self.sys, SplashGoal("onigiri", theme, everywhere), self.talk))
        if not changes:
            raise Refused("the request says nothing about the menu or the splash")
        return changes

    def _transact(self, changes: list[MenuChange | SplashChange], title: str, optional: MenuChange | None = None) -> dict[str, Any]:
        """All of it or nothing. Only the optional one may be out of reach, and only if there is something else to do."""
        backup, notes = "", []
        try:
            for change in list(changes):
                self.sys.checkpoint()
                try:
                    change.prepare()
                except Refused as error:
                    if change is not optional or not any(other.needed for other in changes if other is not change):
                        raise
                    changes.remove(change)
                    notes.append(f"The menu was left alone: {error.message}.")
            if any(change.needed for change in changes):
                backup = self._save("auto", title)
                self._perform(changes)
        finally:
            for change in changes:
                if isinstance(change, SplashChange) and not change.begun:
                    change.clean_up()  # the trial build
        warnings = [warning for change in changes for warning in change.warnings]
        for change in changes:
            try:
                change.finish()
            except OSError as error:  # the change itself is complete and checked
                warnings.append(f"Some old files could not be deleted: {error}")
        with contextlib.suppress(OSError, Refused):
            self._sweep_partition()
        splash = next((change for change in changes if isinstance(change, SplashChange)), None)
        done = [change for change in changes if change.needed]
        return {"changed": [change.part for change in done],
                "message": " ".join([*(change.summary() for change in done or changes), *notes]), "warnings": warnings,
                "backup": backup,
                "rebuilt": [k.name for k in splash.todo] if splash else [],
                "fallback": splash.fallback if splash else []}

    def _sweep_partition(self) -> None:
        """What a power cut left there, also if only one part was changed now or the other one is out of reach."""
        esp = Guards(self.sys).esp()
        for name in self.sys.names(esp):
            if re.fullmatch(r"(limine\.conf|onigiri-menu\.).*\.onigiri-new", name):
                self.sys.remove(f"{esp}/{name}")
        if not BootFiles(self.sys, esp).report(self.sys.read(f"{esp}/limine.conf") or b"", snapshots=False).failed:
            self.sys.remove(f"{esp}/limine.conf.onigiri-copy")

    def _perform(self, changes: list[MenuChange | SplashChange]) -> None:
        begun: list[MenuChange | SplashChange] = []
        with self.sys.awake():
            self.sys.checkpoint()
            try:
                self._mark(True)
                for change in changes:
                    begun.append(change)
                    change.apply()
                    self.sys.checkpoint()
                self._mark(False)
            except BaseException as error:
                self.talk.progress("Putting everything back")
                safe = all([self._rolled_back(change) for change in reversed(begun)])
                if safe:
                    with contextlib.suppress(OSError):
                        self._mark(False)
                raise self._explain(error, begun, safe) from error

    def _rolled_back(self, change: MenuChange | SplashChange) -> bool:
        try:
            return change.roll_back()
        except Exception:
            return False

    @staticmethod
    def _explain(error: BaseException, begun: list[MenuChange | SplashChange], safe: bool) -> Refused:
        message = error.message if isinstance(error, Refused) else f"{type(error).__name__}: {error}"
        if safe:
            hint = error.hint if isinstance(error, Refused) else ""
            return Refused(message, f"Everything is back as it was. {hint}".strip())
        esp = next((c.esp for c in begun if c.esp), "/boot")
        splash = next((c for c in begun if isinstance(c, SplashChange)), None)
        hint = "Not everything could be put back. Run 'onigiri boot undo' now. If that does not work, docs/RECOVERY.md helps."
        if splash and splash.trouble:
            hint = f"{splash.trouble} Then run 'onigiri boot undo'."
        if splash and splash.work:
            hint += f" The old boot images are in {splash.work}."
        elif any(isinstance(c, MenuChange) for c in begun):
            hint += f" A copy of the old menu file is {esp}/limine.conf.onigiri-before."
        return Refused(message, hint, safe=False)

    def _mark(self, on: bool) -> None:
        """Stays behind if the power goes out in the middle, so that the next status can say so."""
        if on:
            self.sys.make_folder(STATE, 0o700)
            self.sys.put(f"{STATE}/changing", b"", 0o600)
        else:
            self.sys.remove(f"{STATE}/changing")

    # ---- install, check, undo
    def do_install(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._transact(self._wanted(request), "before install")

    def do_check(self, request: dict[str, Any]) -> dict[str, Any]:
        """Everything up to the first change, including a trial build. Changes nothing."""
        changes = self._wanted(request)
        reply: dict[str, Any] = {"message": "Everything is ready. Nothing was changed.", "warnings": []}
        try:
            for change in changes:
                self.sys.checkpoint()
                change.prepare()
                reply["warnings"] += change.warnings
                if isinstance(change, MenuChange):
                    reply["menu"] = {"needed": change.needed, "changes": change.differences()}
                else:
                    reply["splash"] = {"needed": change.needed, "rebuild": [k.name for k in change.todo],
                                       "fallback": change.fallback}
        finally:
            for change in changes:
                if isinstance(change, SplashChange):
                    change.clean_up()
        return reply

    def do_undo(self, request: dict[str, Any]) -> dict[str, Any]:
        """The splash first: that also repairs boot images that were cut off in the middle."""
        parts = self._parts(request)
        changes: list[MenuChange | SplashChange] = []
        notes = []
        if "splash" in parts:
            splash = SplashChange(self.sys, SplashGoal(""), self.talk)
            try:
                splash.supported()
                changes.append(splash)
            except Refused as error:  # Plymouth was removed since, for example. The menu can come back all the same
                if parts == ["splash"] and splash._settings_differ():
                    raise
                if parts == ["splash"] or splash._settings_differ():
                    notes.append(f"The splash was left alone: {error.message}.")
        menu = MenuChange(self.sys, MenuGoal(None), self.talk, careful=False) if "menu" in parts else None
        if menu:
            changes.append(menu)
        reply = self._transact(changes, "before undo", optional=menu)
        reply["message"] = " ".join([*([reply["message"]] if changes else []), *notes])
        with contextlib.suppress(OSError):
            self._sweep()
        return reply

    def _sweep(self) -> None:
        """Remains of a run that was cut off, for example by a power cut. What it had begun is repaired or gone now."""
        originals = [f"{STATE}/original/{name}" for name in ("limine-header.conf", "plymouthd.conf")]
        for path in (PLYMOUTH_CONF, *LIMITS.values(), f"{STATE}/state.json", f"{STATE}/changing", *originals):
            self.sys.remove(f"{path}.onigiri-new")
        for path in LIMITS.values():
            self.sys.remove_if_empty(os.path.dirname(path))
        for folder in (f"{THEME}.new", f"{THEME}.old"):
            self.sys.remove_folder(folder)
        if _theme_in(self.sys.text(PLYMOUTH_CONF)) != "onigiri":  # then there is nothing left to go back from
            self.sys.remove(f"{STATE}/state.json")
            self.sys.remove(f"{STATE}/original/plymouthd.conf")
        self._mark(False)

    # ---- looking
    def do_status(self, request: dict[str, Any]) -> dict[str, Any]:
        guards = Guards(self.sys)
        in_place: list[str] = []
        menu: dict[str, Any] = {"problem": None, "look": "unknown", "settings": {}}
        splash: dict[str, Any] = {"problem": None, "theme": _theme_in(self.sys.text(PLYMOUTH_CONF)), "kernels": [],
                                  "all_kernels": False}
        reply: dict[str, Any] = {"version": PROTOCOL, "menu": menu, "splash": splash, "damaged": [], "starts": None,
                                 "in_place": in_place,
                                 "backups": self._backups()}
        reply["busy"] = self.sys.locked(LOCK)
        reply["interrupted"] = self.sys.is_file(f"{STATE}/changing") and not reply["busy"]  # the power went out in the middle
        if splash["theme"] == "onigiri" or self.sys.is_dir(THEME):
            in_place.append("splash")
        esp = ""
        try:
            guards.snapshot()
            place = guards.esp()
            conf = Conf.parse(self.sys.read(f"{place}/limine.conf") or b"")
            esp = place
            menu["look"] = "onigiri" if conf.ours else "other" if conf.look else "plain"
            menu["settings"] = {name: conf.setting(name) for name in MENU_OPTIONS if conf.setting(name) is not None}
            if conf.ours or any(self.sys.is_file(f"{esp}/{name}") for name in MenuChange.FILES):
                in_place.append("menu")
            guards.second_config(esp)
            guards.enrolled(esp)
            guards.measured(conf)
        except (Refused, OSError) as error:
            menu["problem"] = getattr(error, "message", str(error))
        try:
            SplashChange(self.sys, SplashGoal("onigiri"), self.talk).supported()
        except Refused as error:
            splash["problem"] = error.message
        if esp:
            self._boot_state(esp, reply)
        else:
            splash["problem"] = splash["problem"] or menu["problem"]
        return reply

    def _boot_state(self, esp: str, reply: dict[str, Any]) -> None:
        data = self.sys.read(f"{esp}/limine.conf") or b""
        files = BootFiles(self.sys, esp)
        report = files.report(data, snapshots=False)
        reply["damaged"], reply["starts"] = report.failed, not report.failed or self._starts(files, data, report)
        if not self.sys.available("pacman", "lsinitcpio"):
            return
        entries = without_hashes(read_entries(data))
        kernels = find_kernels(self.sys, esp, entries, report)
        reply["splash"]["kernels"] = [{"name": k.name, "version": k.version, "running": k.running, "onigiri": k.themed,
                                       "healthy": k.healthy} for k in kernels]
        if any(k.themed for k in kernels) and "splash" not in reply["in_place"]:
            reply["in_place"].append("splash")
        running = next((k for k in kernels if k.running), None)
        if running and running.themed and any(k.themed is False for k in kernels):  # time for the other kernels
            reply["splash"]["all_kernels"] = restarted_since(self.sys, read_state(self.sys), running.name)

    # ---- backups: how things look, never what is started. Kernels may have been updated since
    def _save(self, kind: str, note: str) -> str:
        """What the menu and the splash look like now."""
        folder = f"{STATE}/backups"
        self.sys.make_folder(STATE, 0o700)
        self.sys.make_folder(folder, 0o700)
        content: dict[str, bytes] = {}
        about: dict[str, Any] = {"time": int(time.time()), "kind": kind, "note": note,
                                 "theme": _theme_in(self.sys.text(PLYMOUTH_CONF))}
        try:
            esp = Guards(self.sys).esp()
            conf = Conf.parse(self.sys.read(f"{esp}/limine.conf") or b"")
            content["menu.conf"] = b"".join(conf.look)
            about["menu"] = "onigiri" if conf.ours else "other" if conf.look else "plain"
            for name in MenuChange.FILES:
                data = self.sys.read(f"{esp}/{name}", MAX_REQUEST)
                if data is not None and name.encode() in content["menu.conf"]:
                    content[name] = data
        except Refused:
            about["menu"] = None
        if about["theme"] == "onigiri":
            content |= {f"splash-{name}": data for name, data in (read_tree(self.sys, THEME) or {}).items()}
        about["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        name = base = time.strftime("%Y%m%d-%H%M%S", time.localtime(about["time"]))
        count = 1
        while os.path.lexists(self.sys.at(f"{folder}/{name}")):
            count += 1
            name = f"{base}-{count}"
        try:
            self.sys.make_folder(f"{folder}/{name}", 0o700)
            for file, data in content.items():
                self.sys.put(f"{folder}/{name}/{file}", data, 0o600)
            # last, because a backup without it does not count
            self.sys.put(f"{folder}/{name}/about.json", json.dumps(about, indent=1).encode(), 0o600)
        except OSError:
            with contextlib.suppress(OSError):
                self.sys.remove_folder(f"{folder}/{name}")
            raise
        automatic = [b["id"] for b in self._backups() if b["kind"] == "auto"]
        for old in automatic[KEEP_AUTOMATIC:]:
            with contextlib.suppress(OSError):
                self.sys.remove_folder(f"{folder}/{old}")
        return name

    def _about(self, backup: str) -> dict[str, Any]:
        with contextlib.suppress(OSError, ValueError):
            about = json.loads(self.sys.read(f"{STATE}/backups/{backup}/about.json") or b"")
            if isinstance(about, dict) and isinstance(about.get("files"), dict):
                return about
        return {}

    def _backups(self) -> list[dict[str, Any]]:
        """Newest first."""
        found = [(name, self._about(name)) for name in self.sys.names(f"{STATE}/backups")]
        return [{"id": name, "time": about.get("time"), "kind": about.get("kind"), "note": about.get("note", ""),
                 "menu": about.get("menu"), "splash": about.get("theme")} for name, about in sorted(found, reverse=True) if about]

    def do_list(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"backups": self._backups()}

    def do_backup(self, request: dict[str, Any]) -> dict[str, Any]:
        note = request.get("note", "")
        if not isinstance(note, str) or len(note) > 200 or not note.isprintable():
            raise Refused("the note has to be one short line")
        name = self._save("manual", note)
        return {"id": name, "message": f"The look of the boot menu and the splash is saved as {name}."}

    def do_restore(self, request: dict[str, Any], name: str) -> dict[str, Any]:
        """Bring back a look. The entries stay those of today."""
        about = self._about(name) if re.fullmatch(r"[0-9]{8}-[0-9]{6}(-[0-9]{1,3})?", name) else {}
        if not about:
            raise Refused(f"there is no backup called {name[:40]!r}", "'onigiri boot list' shows them all.")
        content = {}
        for file, checksum in about["files"].items():
            if not re.fullmatch(r"[\w-]+(\.[\w-]+)+", file):
                raise Refused("this backup is damaged")
            content[file] = self.sys.read(f"{STATE}/backups/{name}/{file}", MAX_REQUEST)
            if content[file] is None or hashlib.sha256(content[file]).hexdigest() != checksum:
                raise Refused("this backup is damaged", "Pick another one.")
        changes: list[MenuChange | SplashChange] = []
        parts = self._parts(request)
        if "menu" in parts and about.get("menu"):
            lines = tuple(lines_of(content["menu.conf"]))
            if not all(_LOOK.match(line) or _MARK.match(line) for line in lines):
                raise Refused("this backup is damaged", "Pick another one.")
            pictures = {name: content[name] for name in MenuChange.FILES if name in content}
            changes.append(MenuChange(self.sys, MenuGoal(lines, pictures), self.talk))
        if "splash" in parts and about.get("theme"):
            files = {file.removeprefix("splash-"): data for file, data in content.items() if file.startswith("splash-")}
            if about["theme"] == "onigiri" and "onigiri.script" in files:
                changes.append(SplashChange(self.sys, SplashGoal("onigiri", files), self.talk))
            elif about["theme"] != "onigiri" and SplashChange(self.sys, SplashGoal(about["theme"]), self.talk)._settings_differ():
                changes.append(SplashChange(self.sys, SplashGoal(about["theme"]), self.talk))
        if not changes:
            raise Refused("this backup holds nothing that could be brought back here")
        return self._transact(changes, f"before restore {name}")


# ---------------------------------------------------------------------------------------------------- start
COMMANDS = ("status", "list", "check", "install", "undo", "backup", "restore")


def check_own_file(path: str) -> None:
    """If somebody else could change this file, or a folder above it, they would be root after the next password."""
    place = os.path.realpath(path)
    while True:
        info = os.lstat(place)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise Refused(f"{place} does not belong to root alone, so this helper cannot be trusted",
                          "Install it again: sudo packaging/install-boot-helper")
        if place == "/":
            return
        place = os.path.dirname(place)


def firm_ground() -> None:
    """Whoever starts this program also hands down limits, ignored signals and open files, and pkexec passes them on.

    With SIGCHLD ignored, for example, every failed program would look like a success. And a limit on processor time or file
    size could end the work half way.
    """
    for number in (0, 1, 2):  # else the next opened file could take their place and receive our messages
        try:
            os.fstat(number)
        except OSError:
            os.open("/dev/null", os.O_RDWR)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    signal.pthread_sigmask(signal.SIG_SETMASK, ())
    try:
        for limit in (resource.RLIMIT_CPU, resource.RLIMIT_FSIZE, resource.RLIMIT_AS, resource.RLIMIT_DATA):
            resource.setrlimit(limit, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
        resource.setrlimit(resource.RLIMIT_NOFILE, (4096, 4096))
        os.setpriority(os.PRIO_PROCESS, 0, 0)
    except (OSError, ValueError):
        raise Refused("the helper was started with limits that could stop it half way",
                      "Start it from a normal session.") from None
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # memory may hold what others should not read
    native_personality()
    os.umask(0o022)
    os.chdir("/")


def native_personality() -> None:
    """A program can be told that this is a 32-bit computer or an old kernel, and pkexec passes that on.

    mkinitcpio would believe it and build a boot image in which no 64-bit program finds its loader.
    """
    try:
        call = ctypes.CDLL(None, use_errno=True).personality
        call.argtypes, call.restype = [ctypes.c_ulong], ctypes.c_int
        call(0)
        now = call(0)  # tells what it was. 0xFFFFFFFF would only ask, but is forbidden where personalities are locked
    except (OSError, AttributeError):
        now = -1
    if now != 0:
        raise Refused("the helper was started as if this were another kind of computer", "Start it from a normal session.")


def watch_signals(system: System) -> None:
    """A signal never interrupts a step, it is noticed between two of them."""

    def remember(number: int, frame: Any) -> None:
        system.stopped = signal.Signals(number).name

    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, remember)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)


def main(argv: list[str]) -> int:
    os.environ.clear()
    # No /usr/local: CachyOS keeps a mkinitcpio wrapper there that asks questions and hides failures. A broken locale would
    # make bash print warnings, which Limine's entry tool writes into limine.conf as checksums
    os.environ.update(PATH="/usr/bin:/usr/sbin", LC_ALL="C.UTF-8", HOME="/root")
    plain = sys.stdout is not None and sys.stdout.isatty()
    if plain:
        sys.stdout.reconfigure(errors="backslashreplace")
    talk = Talk(plain=plain)
    command = argv[1] if len(argv) > 1 else ""
    if command not in COMMANDS or len(argv) != (3 if command == "restore" else 2):
        print("usage: boot-helper status | list | check | install | undo | backup | restore <id>", file=sys.stderr)
        return 2
    try:
        if os.geteuid() != 0:
            raise Refused("the boot helper has to run as root", "Onigiri starts it for you: onigiri boot --help")
        if not sys.flags.isolated:
            raise Refused("start the helper itself, not through python")
        check_own_file(__file__)
        firm_ground()
    except Refused as error:
        talk.answer({"ok": False, "error": error.message, "hint": error.hint, "safe_to_restart": True})
        return 1
    system = System()
    watch_signals(system)
    silent = command in ("status", "list") or sys.stdin is None or sys.stdin.isatty()
    raw = b"" if silent else sys.stdin.buffer.read(MAX_REQUEST + 1)
    reply = Helper(system, talk).handle(command, argv[2] if command == "restore" else "", raw)
    talk.answer(reply)
    return 0 if reply["ok"] else 1 if reply["safe_to_restart"] else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
