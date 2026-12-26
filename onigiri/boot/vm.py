"""The real Limine with the new look, started in a virtual machine and photographed.

Nothing on this computer is involved: a folder in the runtime directory plays the boot partition, QEMU opens it read-only,
there is no network, no window and no root. The menu entries are made up and could not start anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from onigiri import fsio
from onigiri.boot import menu
from onigiri.ctx import Ctx
from onigiri.errors import BootError

LIMINE = Path("/usr/share/limine/BOOTX64.EFI")
FIRMWARE = (  # code, empty variables; Arch, Debian and Ubuntu, Fedora, openSUSE
    ("/usr/share/edk2/x64/OVMF_CODE.4m.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
    ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
    ("/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/ovmf/OVMF_VARS.fd"),
    ("/usr/share/qemu/ovmf-x86_64-4m-code.bin", "/usr/share/qemu/ovmf-x86_64-4m-vars.bin"),
)
QEMU = "qemu-system-x86_64"
# The entries of menu.SAMPLE start nothing: their kernel does not exist.
_NOTHING = "protocol: linux\n{0}path: boot():/there-is-no-kernel-here"


def firmware() -> tuple[Path, Path] | None:
    for code, variables in FIRMWARE:
        if Path(code).is_file() and Path(variables).is_file():
            return Path(code), Path(variables)
    return None


def missing(ctx: Ctx) -> str | None:
    """What has to be installed first, or None if the preview can run."""
    if platform.machine() != "x86_64":
        return "the virtual machine preview works on x86-64 computers only"
    lacking = [name for name, there in (("QEMU (Arch: qemu-system-x86)", ctx.has(QEMU)),
                                        ("UEFI firmware for it (Arch: edk2-ovmf)", firmware() is not None),
                                        ("Limine (Arch: limine)", LIMINE.is_file()), ("coreutils", ctx.has("timeout"))) if not there]
    return f"the preview needs {' and '.join(lacking)}" if lacking else None


def configuration(look: Mapping[str, Any], files: Mapping[str, str], resolution: tuple[int, int],
                  entries: Sequence[menu.Entry] = menu.SAMPLE) -> str:
    """A limine.conf with this look and harmless entries. files maps "wallpaper.png" to its path on the boot partition."""
    lines = ["timeout: 5", f"default_entry: {menu.SELECTED + 1}", "interface_resolution: {}x{}".format(*resolution)]
    lines += [f"{key}: {value}" for key, value in look["settings"].items()]
    for name, option in (("wallpaper.png", "wallpaper"), ("font.f16", "term_font")):
        if name in files:  # with the checksum behind '#', the way Limine wants it on the real boot partition
            lines.append(f"{option}: boot():{files[name]}#{hashlib.blake2b(look['files'][name]).hexdigest()}")
    for entry in entries:
        slashes, inner = "/" * (entry.level + 1), "  " * (entry.level + 1)
        lines += ["", f"{slashes}{'+' if entry.open else ''}{entry.name}"]
        if entry.comment:
            lines.append(f"{inner}comment: {entry.comment}")
        if entry.open is None:
            lines += [inner + _NOTHING.format(inner)]
        elif not entry.open:
            lines += [f"{slashes}/1 day ago", f"{inner}  " + _NOTHING.format(inner + "  ")]
    return "\n".join(lines) + "\n"


class Machine:
    """A QEMU that answers questions (QMP) over its standard input and output, and never outlives us.

    `timeout` in front of it is the last resort: it ends QEMU even if Onigiri itself is killed.
    """

    def __init__(self, argv: Sequence[str], seconds: float, log: Path):
        self.log = log
        self.deadline = time.monotonic() + seconds
        with log.open("wb") as errors:
            self.process = subprocess.Popen(["timeout", "--kill-after=2", f"{seconds + 5:.0f}", *argv, "-qmp", "stdio"],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, start_new_session=True)

    def __enter__(self) -> Machine:
        try:
            self.ask("qmp_capabilities")
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)  # its state is worthless, so there is nothing to shut down nicely
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()

    def ask(self, command: str, **arguments: Any) -> Any:
        try:
            self.process.stdin.write(json.dumps({"execute": command, "arguments": arguments}).encode() + b"\n")
            self.process.stdin.flush()
            while line := self.process.stdout.readline():
                answer = json.loads(line)
                if "return" in answer:
                    return answer["return"]
                if "error" in answer:
                    raise BootError(f"the virtual machine did not do {command}: {answer['error'].get('desc', '')}")
        except (OSError, ValueError):
            pass
        reason = self.log.read_text("utf-8", "replace").strip().splitlines()
        raise BootError("the virtual machine stopped", reason[-1][:300] if reason else "")

    def photo(self, folder: Path) -> Any:
        Image = menu.pillow()
        path = folder / "screen.ppm"
        self.ask("screendump", filename=str(path))
        with Image.open(io.BytesIO(path.read_bytes())) as image:
            return image.convert("RGB")

    def wait_for(self, ready: Callable[[Any], bool], folder: Path) -> Any:
        """The first picture that is ready and has stopped changing, or None if the time is up."""
        last = None
        while time.monotonic() < self.deadline:
            image = self.photo(folder)
            if ready(image):
                if last is not None and last.size == image.size and last.tobytes() == image.tobytes():
                    return image
                last = image
            time.sleep(0.2)
        return None


def command(code: Path, variables: Path, partition: Path, resolution: tuple[int, int]) -> list[str]:
    drive = lambda **options: json.dumps(options)  # noqa: E731  as JSON, any path is fine; the short form trips over commas
    return [
        QEMU, "-nodefaults", "-no-user-config", "-display", "none", "-nic", "none", "-no-reboot", "-cpu", "max", "-m", "512",
        "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
        "-accel", "kvm", "-accel", "tcg", "-machine", "q35,pflash0=code,pflash1=vars",
        "-blockdev", drive(driver="raw", **{"node-name": "code", "read-only": True}, file={"driver": "file", "filename": str(code)}),
        "-blockdev", drive(driver="raw", **{"node-name": "vars"}, file={"driver": "file", "filename": str(variables)}),
        "-blockdev", drive(driver="vvfat", **{"node-name": "esp", "read-only": True}, dir=str(partition)),
        "-device", "virtio-blk-pci,drive=esp,bootindex=0",
        "-device", "VGA,edid=on,xres={},yres={},vgamem_mb=64".format(*resolution),
    ]


def shoot(ctx: Ctx, look: Mapping[str, Any], destination: Path, *, resolution: tuple[int, int] = (1920, 1080),
          seconds: float = 30, config: Callable[[str], str] | None = None) -> Path:
    """Start Limine with this look and save what it shows as PNG. config may change limine.conf first (tests use that)."""
    reason = missing(ctx)
    if reason:
        raise BootError(reason, "Install that, or use the drawn preview: onigiri boot preview")
    code, variables = firmware()
    resolution = (resolution[0] // 8 * 8, resolution[1])  # QEMU's graphics card garbles other widths
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    with tempfile.TemporaryDirectory(prefix="onigiri-vm-", dir=runtime if runtime and os.path.isdir(runtime) else None) as name:
        folder = Path(name)
        partition = folder / "esp"
        (partition / "EFI/BOOT").mkdir(parents=True)
        shutil.copyfile(LIMINE, partition / "EFI/BOOT/BOOTX64.EFI")
        shutil.copyfile(variables, folder / "vars.fd")
        paths = {}
        for file, data in look["files"].items():
            paths[file] = f"/onigiri-{hashlib.sha256(data).hexdigest()[:12]}{Path(file).suffix}"
            (partition / paths[file][1:]).write_bytes(data)
        text = configuration(look, paths, resolution)
        (partition / "limine.conf").write_text(config(text) if config else text, "utf-8")

        settings = look["settings"]
        shown = [tuple(bytes.fromhex(settings[key])) for key in ("term_foreground", "interface_help_colour")]

        def is_menu(image: Any) -> bool:
            colors = {color: count for count, color in image.getcolors(image.width * image.height)}
            return all(colors.get(color, 0) > 100 for color in shown)

        argv = command(code, folder / "vars.fd", partition, resolution)
        ctx.runner.log.append(tuple(argv))  # not through Runner.run, because the two have to talk to each other
        with Machine(argv, seconds, folder / "qemu.log") as machine:
            image = machine.wait_for(is_menu, folder)
            if image is None:
                last = machine.photo(folder)
    if image is None:
        failed = destination.with_name(destination.stem + "-failed.png")
        _save(last, failed)
        raise BootError(f"Limine did not show its menu within {seconds:g} seconds",
                        f"This is what was on the screen instead: {ctx.tilde(failed)}")
    _save(image, destination)
    return destination


def _save(image: Any, path: Path) -> None:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    fsio.atomic_write(path, buffer.getvalue())
