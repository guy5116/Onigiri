"""The boot menu and splash, seen from your side: artwork, previews, and talking to the helper that runs as root.

Nothing in here needs root or changes anything outside Onigiri's cache. For the real thing, a request made of plain data goes
to /usr/lib/onigiri/boot-helper through pkexec, which asks for your password. The helper checks everything again.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import queue
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import termios
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from onigiri import fsio
from onigiri.boot import menu, splash, vm
from onigiri.ctx import Ctx
from onigiri.errors import BootError
from onigiri.theme import Theme

HELPER = Path("/usr/lib/onigiri/boot-helper")
SOURCE = Path(__file__).with_name("helper.py")  # what HELPER has to be a copy of
PARTS = ("menu", "splash")
CHANGES = ("install", "undo", "restore")  # the actions after which it matters whether the computer still starts
KEEP_PREVIEWS = 4
_DRAWING = threading.Lock()  # the window may ask for the next preview while one is being drawn
_INSTALLER = Path(__file__).resolve().parents[2] / "packaging/install-boot-helper"
INSTALL = f"sudo {shlex.quote(str(_INSTALLER)) if _INSTALLER.is_file() else 'packaging/install-boot-helper'}"
_REPAIR = f"Install it again: {INSTALL}, or update the Onigiri package."
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")


def _plain(value: object, limit: int = 600) -> str:
    """Text from the helper for the screen: one line, no control characters."""
    return _CONTROL.sub(" ", value).strip()[:limit] if isinstance(value, str) else ""


class Boot:
    def __init__(self, ctx: Ctx, progress: Callable[[str], None] | None = None):
        self.ctx = ctx
        self.progress = progress or (lambda message: None)
        self._heard = False  # the helper is at work

    # ---- is everything there
    def helper_problem(self) -> str | None:
        """None if the helper is installed, belongs to root and is the one that came with this Onigiri; else what to do.

        It is only looked at, never started, so this needs no password.
        """
        try:
            for path, right_kind in ((HELPER.parent, stat.S_ISDIR), (HELPER, stat.S_ISREG)):
                info = path.lstat()
                if not right_kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    return f"{path} could be changed by others than root, so it is not used. {_REPAIR}"
            if not info.st_mode & 0o111:
                return f"{HELPER} cannot be started. {_REPAIR}"
            installed = HELPER.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return f"The boot helper is not installed. Install it with: {INSTALL}"
        except OSError as error:
            return f"{HELPER} cannot be read ({error.strerror}). {_REPAIR}"
        try:
            expected = SOURCE.read_bytes()
        except OSError:
            return "This copy of Onigiri is incomplete: boot/helper.py is missing. Install Onigiri again."
        if hashlib.sha256(installed).digest() != hashlib.sha256(expected).digest():
            return f"The installed boot helper belongs to another version of Onigiri. {_REPAIR}"
        return None

    def supported(self) -> dict[str, str | None]:
        """What can be themed here: None, or the reason why not. The helper looks closer once it runs."""
        return {"menu": self._menu_problem(), "splash": self._splash_problem()}

    def _menu_problem(self) -> str | None:
        if self.ctx.has("limine") or vm.LIMINE.is_file():
            return None
        for program, name in (("grub-mkconfig", "GRUB"), ("grub2-mkconfig", "GRUB")):
            if self.ctx.has(program):
                return f"only the boot loader Limine can be themed so far, and this looks like {name}"
        return "only the boot loader Limine can be themed so far, and it is not installed"

    def _splash_problem(self) -> str | None:
        if not (self.ctx.has("plymouthd") or Path("/usr/sbin/plymouthd").is_file()):
            return "plymouth is not installed"
        if not self.ctx.has("limine-mkinitcpio"):
            return "the splash can only be changed where limine-mkinitcpio builds the boot images, as on CachyOS"
        return None

    # ---- the request
    def _screen(self) -> tuple[int, int]:
        """The size of your screen as the kernel reports it, the built-in one first."""
        if self.ctx.sandbox:
            return 1920, 1080
        found = []
        for connector in sorted(Path("/sys/class/drm").glob("card*-*")):
            try:
                if (connector / "status").read_text().strip() == "connected":
                    width, height = (connector / "modes").read_text().split("\n")[0].split("x")
                    found.append(("eDP" not in connector.name, (int(width), int(height.rstrip("i")))))
            except (OSError, ValueError):
                continue
        return min(found, key=lambda item: item[0])[1] if found else (1920, 1080)

    def build(self, theme: Theme, parts: Sequence[str] = PARTS) -> dict[str, Any]:
        """The request for the helper: colours, numbers and pictures, no paths and no scripts."""
        request: dict[str, Any] = {"version": 1}
        if "menu" in parts:
            self.progress("Drawing the boot menu")
            look = menu.build(theme, self._screen())
            request["menu"] = {"settings": look["settings"], "files": _pack(look["files"])}
        if "splash" in parts:
            self.progress("Drawing the splash")
            look = splash.build(theme)
            request["splash"] = {"params": look["params"], "files": _pack(look["files"])}
        return request

    # ---- the helper
    def status(self) -> dict[str, Any]:
        return self._call("status")

    def check(self, request: Mapping[str, Any]) -> dict[str, Any]:
        """All checks of a real installation, on a copy. Changes nothing."""
        return self._call("check", request=request)

    def install(self, request: Mapping[str, Any] | None = None, all_kernels: bool = False) -> dict[str, Any]:
        """all_kernels: the second step, once this computer has started well with the new splash. Needs no request."""
        if all_kernels:
            return self._call("install", request={"version": 1, "all_kernels": True})
        if not request:
            raise _not_started("there is nothing to install")
        return self._call("install", request=request)

    def undo(self, parts: Sequence[str] = PARTS) -> dict[str, Any]:
        """Back to the look from before Onigiri."""
        wanted = [p for p in PARTS if p in parts]
        if not wanted:
            raise _not_started("say what to bring back: menu, splash or both")
        return self._call("undo", request={"version": 1, "parts": wanted})

    def backup(self, note: str = "") -> dict[str, Any]:
        answer = self._call("backup", request={"version": 1, "note": _plain(note, 200)})
        return {**answer, "id": _plain(answer.get("id") or answer.get("backup"))}

    def backups(self) -> list[dict[str, Any]]:
        found = self._call("list").get("backups")
        return [b for b in found if isinstance(b, dict) and _ID.match(str(b.get("id", "")))] if isinstance(found, list) else []

    def restore(self, id: str) -> dict[str, Any]:
        if not _ID.match(id):
            raise _not_started(f"{id!r} is not the name of a boot backup", "See: onigiri boot list")
        return self._call("restore", id)

    def need_helper(self) -> None:
        """Without it nothing can be changed, and nobody should be asked whether to go on."""
        problem = None if self.ctx.sandbox else self.helper_problem()
        if problem:
            raise _not_started("the boot menu and splash need a small helper that runs as root", problem)

    def _call(self, action: str, *args: str, request: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if self.ctx.sandbox:  # nothing here may ever reach the real boot partition
            self.ctx.runner.log.append(("pkexec", str(HELPER), action, *args))
            return {"ok": True, "sandbox": True, "backup": "sandbox", "backups": [], "warnings": [],
                    "message": f"Sandbox: the helper would have been asked to {action}. Nothing was changed."}
        self.need_helper()
        pkexec = self.ctx.runner.which("pkexec")
        if not pkexec:
            raise _not_started("pkexec is not installed, so nobody can ask for your password", "Install polkit.")
        silent = ["--disable-internal-agent"] if _in_background() else []
        argv = [pkexec, *silent, str(HELPER), action, *args]
        self.ctx.runner.log.append(tuple(argv))
        return self._talk(argv, action, json.dumps(request or {"version": 1}).encode())

    def _talk(self, argv: Sequence[str], action: str, payload: bytes) -> dict[str, Any]:
        """Send the request, pass on the progress, and make sense of the answer whatever it is.

        There is no time limit and nothing is ever killed: writing the boot image takes as long as it takes, and stopping
        half-way is the one thing that must not happen. Sending has its own thread, because the helper may talk meanwhile, and
        listening too, because that way the progress is told by the thread that asked for it.
        """
        answers: list[dict[str, Any]] = []
        news: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._heard = False
        with tempfile.TemporaryFile() as errors, self._patience(), self._doorman():
            try:
                process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
            except OSError as error:
                raise _not_started(f"pkexec could not be started: {error.strerror}") from None
            threading.Thread(target=_send, args=(process.stdin, payload), daemon=True).start()
            threading.Thread(target=_listen, args=(process, answers, news), daemon=True).start()
            for text in iter(news.get, ""):
                self._heard = True
                self._tell(text)
            errors.seek(0)
            complaint = errors.read(1 << 20).decode("utf-8", "replace")
        if not answers:
            raise self._silence(action, process.returncode, complaint)
        answer = answers[-1]
        if answer["ok"] is not True or answer.get("safe_to_restart") is False:
            raise self._failure(action, answer)
        warnings = answer.get("warnings")
        answer["warnings"] = [_plain(text) for text in warnings if _plain(text)] if isinstance(warnings, list) else []
        return answer

    @contextlib.contextmanager
    def _patience(self) -> Iterator[None]:
        """Ctrl-C reaches the helper as well, which stops at the next safe point. We stay to hear how that went."""
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        message = "Not stopping half-way. Waiting for the helper to finish or to put everything back..."
        before = signal.signal(signal.SIGINT, lambda number, frame: self._tell(message) if self._heard else None)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, before or signal.SIG_DFL)

    @contextlib.contextmanager
    def _doorman(self) -> Iterator[None]:
        """Somebody to ask for the password in this terminal, if no program of the desktop does.

        pkexec has its own way to ask there, but with polkit 127 and 128 it refuses the right password (polkit issue 686), and a
        text screen is where people end up when the desktop does not start.
        """
        program, terminal = self.ctx.runner.which("pkttyagent"), None
        if program and not _in_background():
            with contextlib.suppress(OSError):
                terminal = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
        if terminal is None:
            yield
            return
        # Without setpriv it would go on asking if this program is killed, and take the next line for a wrong password
        leash = self.ctx.runner.which("setpriv")
        argv = [*([leash, "--pdeathsig", "TERM"] if leash else []), program, "--process", str(os.getpid()), "--fallback"]
        agent = state = None
        try:
            ready, write = os.pipe()
            try:
                with contextlib.suppress(termios.error):
                    state = termios.tcgetattr(terminal)
                with contextlib.suppress(OSError):
                    agent = subprocess.Popen([*argv, "--notify-fd", str(write)], pass_fds=[write], stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                os.close(write)
                if agent:
                    select.select([ready], [], [], 10)  # it closes its end once it is known to polkit, or if it gives up
            finally:
                os.close(ready)
            yield
        finally:
            if agent:
                asked = agent.poll() is None
                agent.terminate()
                try:
                    agent.wait(5)
                except subprocess.TimeoutExpired:
                    agent.kill()
                    agent.wait()
                # It may have been ended in the middle of the question. From the background (Ctrl+Z and bg meanwhile) this would
                # stop the whole program
                if asked and state and not _in_background():
                    with contextlib.suppress(termios.error):
                        termios.tcsetattr(terminal, termios.TCSANOW, state)
            os.close(terminal)

    def _tell(self, text: str) -> None:
        """A window that is gone, or a full disk behind a pipe, is no reason to stop listening."""
        with contextlib.suppress(Exception):
            self.progress(text)

    @staticmethod
    def _silence(action: str, code: int, complaint: str) -> BootError:
        """No answer. Either pkexec never started the helper, or it crashed, and then nobody knows what state things are in."""
        if code == 126:
            return _verdict(BootError("the password was not given, so nothing was changed"), action, True)
        if code == 127:
            said = next((line.strip() for line in reversed(complaint.splitlines())
                         if line.strip() and "incident has been reported" not in line), "")
            if "No authentication agent" in complaint or "textual authentication agent" in complaint:
                why, hint = "nobody could ask for your password", ("Start this in the foreground of a terminal, or start a polkit "
                                                                   "agent with your session.")
            elif "Not authorized" in complaint:
                why, hint = "the password was not accepted, or this account may not do it", (
                    "Try again. After three failed tries, also with sudo, most systems refuse the right password for ten minutes: "
                    "then wait that long.")
            elif "authority" in complaint.lower() or "PolicyKit1" in complaint:
                why, hint = "polkit, which asks for the password, is not running", "'systemctl status polkit' says why."
            else:
                why, hint = "the system did not allow it", _plain(said, 300)
            if action == "undo":
                hint = f"{hint} This does the same without polkit: sudo {HELPER} undo".strip()
            return _verdict(BootError(f"{why}, so nothing was changed", hint), action, True)
        if code == -signal.SIGINT:  # Ctrl-C at the password; once the helper runs, it catches this signal and answers
            return _verdict(BootError("stopped before anything was changed"), action, True)
        if code == 2:  # it did not even understand what to do
            return _verdict(BootError("the boot helper belongs to another version of Onigiri", _REPAIR), action, True)
        return _verdict(BootError("the boot helper stopped without an answer", _plain(complaint[-600:])), action, None)

    @staticmethod
    def _failure(action: str, answer: Mapping[str, Any]) -> BootError:
        safe, hint = answer.get("safe_to_restart"), _plain(answer.get("hint"))
        if "not restart" in hint.lower():  # never promise more than the helper does
            safe = False
        text = _plain(answer.get("error")) or _plain(answer.get("message")) or "the boot helper reported a problem"
        return _verdict(BootError(text, hint), action, safe if isinstance(safe, bool) else None)

    # ---- previews
    def _preview_file(self, name: str) -> Path:
        return fsio.private_dir(self.ctx.own_cache / "boot") / name

    def preview_menu(self, theme: Theme, size: tuple[int, int] = (1920, 1080)) -> Path:
        """A drawing of the menu on a screen of this size, as PNG."""
        path = self._preview_file("menu.png")
        fsio.atomic_write(path, _png(menu.draw(menu.build(theme, size), size)))
        return path

    def preview_splash(self, theme: Theme, size: tuple[int, int] = (1280, 720)) -> tuple[list[Path], float]:
        """Every picture of the animation as it looks on the screen, and how many of them a second takes.

        Next to them lies animation.png, a small moving PNG of the same.
        """
        look = splash.build(theme)
        digest = hashlib.sha256(json.dumps([look["params"], size], sort_keys=True).encode())
        for name, data in sorted(look["files"].items()):
            digest.update(name.encode() + data)
        folder = self._preview_file(f"splash-{digest.hexdigest()[:16]}")
        count, fps = look["params"]["frames"], float(look["params"]["fps"])
        paths = [folder / f"{i:03}.png" for i in range(count)]
        with _DRAWING:
            if not (folder / "animation.png").is_file():
                self._film(look, size, folder, paths)
            os.utime(folder)
            old = sorted(folder.parent.glob("splash-*"), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in old[KEEP_PREVIEWS:]:
                shutil.rmtree(path, ignore_errors=True)
        return paths, fps

    def _film(self, look: dict[str, Any], size: tuple[int, int], folder: Path, paths: Sequence[Path]) -> None:
        """Into a new folder that gets its name at the end, so that a half-finished one is never shown."""
        fresh = Path(tempfile.mkdtemp(prefix="splash-new-", dir=folder.parent))
        try:
            small = []
            for path, picture in zip(paths, splash.compose(look, size, self._sans())):
                picture.save(fresh / path.name, compress_level=1)
                picture.thumbnail((640, 640))
                small.append(picture)
            duration = 1000 / look["params"]["fps"]
            small[0].save(fresh / "animation.png", save_all=True, append_images=small[1:], duration=duration, loop=0)
            shutil.rmtree(folder, ignore_errors=True)
            os.replace(fresh, folder)
        except BaseException:
            shutil.rmtree(fresh, ignore_errors=True)
            raise

    def _sans(self) -> str | None:
        """The font file that Plymouth will find for the text under the animation."""
        found = self.ctx.runner.run(["fc-match", "-f", "%{file}", "Sans"], effect=False)
        return found.out if found.ok and Path(found.out).is_file() else None

    def vm_preview(self, request: Mapping[str, Any], seconds: float = 30) -> Path:
        """A photo of the real Limine with this look, started in a virtual machine. seconds is the most it may take."""
        part = request.get("menu")
        if not part:
            raise BootError("there is no boot menu in this request to look at")
        self.progress("Starting the boot menu in a virtual machine")
        look = {"settings": part["settings"], "files": {name: base64.b64decode(data) for name, data in part["files"].items()}}
        return vm.shoot(self.ctx, look, self._preview_file("menu-vm.png"), seconds=seconds)


def _in_background() -> bool:
    """Started with "&", or by a script that has ended. A question in the terminal would stop this whole program, the window as
    well, or be answered with nothing, which counts as a wrong password."""
    try:
        terminal = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return os.tcgetpgrp(terminal) != os.getpgrp()
    except OSError:
        return True
    finally:
        os.close(terminal)


def _pack(files: Mapping[str, bytes]) -> dict[str, str]:
    return {name: base64.b64encode(data).decode("ascii") for name, data in files.items()}


def _png(image: Any) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    return buffer.getvalue()


def _send(pipe: Any, payload: bytes) -> None:
    with contextlib.suppress(OSError):  # the helper hung up early; its answer says why
        pipe.write(payload)
    with contextlib.suppress(OSError):
        pipe.close()


def _listen(process: subprocess.Popen, answers: list[dict[str, Any]], news: queue.SimpleQueue[str]) -> None:
    """Sort what the helper says into answers and progress, until it is done. An empty text is the last one."""
    try:
        with process.stdout:
            while line := process.stdout.readline(1 << 20):
                message = _parse(line) or {}
                if "ok" in message:
                    answers.append(message)
                elif text := _plain(message.get("progress")):
                    news.put(text)
        process.wait()
    finally:
        news.put("")


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return message if isinstance(message, dict) else None


def _not_started(message: str, hint: str = "") -> BootError:
    """The helper never ran, so nothing can have changed."""
    error = BootError(message, hint)
    error.safe_to_restart = True
    return error


def _verdict(error: BootError, action: str, safe: bool | None) -> BootError:
    """Say plainly whether the computer can be restarted. That is the first thing anyone wants to know."""
    if action not in CHANGES and safe is None:
        safe = True  # it only looked
    error.safe_to_restart = safe
    if safe:
        if action in CHANGES:
            error.hint = f"Your computer starts as before, it is safe to restart. {error.hint}".strip()
        return error
    what = "DO NOT RESTART YET" if safe is False else "BEFORE YOU RESTART, run `onigiri boot status --full`"
    error.message = f"{what}: {error.message}"
    error.args = (error.message,)
    if "RECOVERY.md" not in error.hint:
        error.hint = f"{error.hint} docs/RECOVERY.md explains step by step how to get back.".strip()
    return error
