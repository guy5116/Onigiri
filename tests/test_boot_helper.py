"""The boot helper, on a pretended computer in a temporary folder.

The pretended tools behave like the real ones: they build boot images out of what is configured, copy them to the boot
partition and write new checksums into limine.conf. That makes it possible to let every single step go wrong, one after the
other, and to look whether the computer would still start and whether everything is back as it was.
"""

import base64
import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tracemalloc
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import pytest

from onigiri.boot import helper as h

REPO = Path(__file__).parents[1]
MACHINE = "0123456789abcdef0123456789abcdef"
MAIN, LTS = "linux-cachyos", "linux-cachyos-lts"
VERSIONS = {MAIN: "7.1.2-3-cachyos", LTS: "6.18.9-1-cachyos-lts"}
FOLDER = f"/boot/{MACHINE}"
ZERO = b"0" * 128
LIMINE = "/boot/EFI/limine/limine_x64.efi"

INK_LOOK = """\
# >>> ink theme >>>
interface_branding: tea house
interface_branding_colour: C98F6B
wallpaper: boot():/ink.png#%s
wallpaper_style: stretched
term_palette: 101014;ff7d7d;76be86;cba553;73b0ee;ca94d6;3ebfc6;adacab
term_background: ff101014
# <<< ink theme <<<
""" % ("ab" * 64)
HEAD = "timeout: 5\n# mine, keep it\nremember_last_entry: yes\n"
THEME_FILES = {"/usr/share/plymouth/themes/ink/ink.plymouth": "[Plymouth Theme]\nModuleName=script\n",
               "/usr/share/plymouth/themes/ink/ink.script": "# ink\n",
               "/usr/share/plymouth/themes/bgrt/bgrt.plymouth": "[Plymouth Theme]\nModuleName=two-step\n",
               "/usr/share/plymouth/plymouthd.defaults": "[Daemon]\nTheme=bgrt\nShowDelay=0\n"}
PLYMOUTHD = "# my notes\n[Daemon]\nTheme=ink\nShowDelay=0\n"


# ---------------------------------------------------------------------------------------------------- the pretended computer
class Boom(OSError):
    pass


class Machine(h.System):
    """A computer in a folder. on_effect and on_run may raise, or change what happens."""

    def __init__(self, root):
        super().__init__(root)
        self.effects, self.commands = [], []
        self.on_effect = lambda number, what: None
        self.on_run = lambda number, argv: None
        self.space = 10 ** 10
        self.asleep = True
        self.builds = 0

    def effect(self, what):
        if re.match("(write|swap) /boot/|build ", what):
            assert not self.asleep, f"the computer could be switched off during: {what}"
        self.effects.append(what)
        self.on_effect(len(self.effects) - 1, what)

    def free(self, path):
        return self.space

    @contextlib.contextmanager
    def awake(self):
        self.asleep = False
        try:
            yield
        finally:
            self.asleep = True

    def run(self, *argv, timeout=60, patient=True):
        self.commands.append(argv)
        answer = self.on_run(len(self.commands) - 1, argv)
        return answer if answer is not None else self.tool(argv)

    def tool(self, argv):
        name = os.path.basename(argv[0])
        try:
            out = getattr(self, "tool_" + name.replace("-", "_"))(*argv[1:])
        except Boom:
            raise
        except (LookupError, OSError) as error:
            return h.Done(1, f"error: {error}")
        return h.Done(0, out or "")

    # ---- the tools
    def tool_sync(self, *args):
        assert args[0] == "-f" and Path(args[1]).is_relative_to(self.root)

    def tool_systemctl(self, *args):
        assert args == ("daemon-reload",)

    def tool_pacman(self, flags, what):
        if flags == "-Qq":
            return what + "\n"
        assert flags == "-Qqo"
        version = what.split("/")[4]
        return next(name for name, v in VERSIONS.items() if v == version) + "\n"

    def tool_plymouth_set_default_theme(self):
        return h._theme_in(self.text(h.PLYMOUTH_CONF)) + "\n"

    def tool_lsinitcpio(self, flag, path):
        data = Path(path).read_bytes()
        if not data.startswith(b"IMAGE\n") or not data.endswith(b"\nEND"):
            raise OSError("not a boot image")
        return "\n".join(data.decode().split("\n")[2:-1]) + "\n"

    def image(self, version):
        """What mkinitcpio would pack: tools, drivers, the chosen splash and its service files."""
        self.builds += 1
        theme = h._theme_in(self.text(h.PLYMOUTH_CONF))
        names = ["init", "usr/bin/plymouthd", "usr/bin/plymouth", "usr/bin/sh", "usr/bin/mount", "usr/lib/systemd/systemd",
                 "usr/lib/plymouth/script.so", "usr/lib/plymouth/label-freetype.so", "usr/lib/plymouth/details.so",
                 "usr/lib/plymouth/renderers/drm.so", "usr/share/fonts/Plymouth.ttf", "usr/share/fonts/Plymouth-monospace.ttf",
                 "etc/plymouth/plymouthd.conf", "usr/lib/systemd/system/plymouth-start.service",
                 "usr/lib/systemd/system/plymouth-switch-root.service", f"usr/lib/modules/{version}/kernel/nvme.ko.zst",
                 f"usr/lib/modules/{version}/kernel/dm-mod.ko.zst"]
        names += [f"{h.THEMES[1:]}/{theme}/{name}" for name in self.names(f"{h.THEMES}/{theme}")]
        names += [path[1:] for path in h.LIMITS.values() if re.search("plymouth-(start|switch-root)[.]", path) and self.is_file(path)]
        packed = "\n".join(names)
        return f"IMAGE\nbuild {self.builds} {random.random()}\n{packed}\nEND".encode()

    def tool_mkinitcpio(self, *args):
        Path(args[args.index("--generate") + 1]).write_bytes(self.image(args[args.index("--kernel") + 1]))

    def tool_limine_mkinitcpio(self, name):
        """Like the real one: not atomic. First the image, then the checksum in limine.conf, and the old file as a copy."""
        with self.lock(h.BOOT_LOCK, 0, "busy"):  # it takes the lock itself, so nobody else may hold it
            place = self.at(f"{FOLDER}/{name}/initramfs")
            conf = self.at("/boot/limine.conf")
            data = self.image(VERSIONS[name])
            place.write_bytes(data[:len(data) // 2])
            self.effect("tool: half of the image")
            place.write_bytes(data)
            self.effect("tool: image without its checksum")
            old = conf.read_bytes()
            self.at("/boot/limine.conf.old").write_bytes(old)
            path = f"boot():/{MACHINE}/{name}/initramfs#"
            conf.write_bytes(re.sub(re.escape(path).encode() + b"[0-9a-f]{128}", path.encode() + b2(data), old))
            self.tool_limine_enroll_config()  # its last hook
            self.effect("tool: done")

    def tool_limine_enroll_config(self):
        """Builds the checksum of limine.conf into Limine, if that is turned on. Otherwise it takes it out."""
        turned_on = "\nENABLE_ENROLL_LIMINE_CONFIG=yes" in self.text("/etc/default/limine")
        file, mark = self.at(LIMINE), b"++CONFIG_B2SUM_SIGNATURE++"
        before, _, after = file.read_bytes().partition(mark)
        checksum = b2(self.at("/boot/limine.conf").read_bytes()) if turned_on else ZERO
        file.write_bytes(before + mark + checksum + after[128:])

    # ---- judging
    def everything(self):
        """All that Onigiri may ever touch, except its own backups and lock files."""
        found = {}
        for top in ("boot", "etc", "usr", "var"):
            for folder, folders, files in os.walk(self.root / top):
                for name in files + folders:
                    path = Path(folder) / name
                    key = str(path.relative_to(self.root))
                    if key.startswith("var/lib/onigiri"):  # the folders themselves may stay
                        if "/backups" in key or path.is_dir():
                            continue
                    mode = 0 if top == "boot" else path.lstat().st_mode  # FAT knows no permissions
                    found[key] = (mode, None if path.is_dir() else path.read_bytes())
        return found

    def starts(self, name):
        """Would Limine start this kernel? Files are there, whole, and match their checksums."""
        conf = self.at("/boot/limine.conf")
        built_in = self.at(LIMINE).read_bytes().partition(b"++CONFIG_B2SUM_SIGNATURE++")[2][:128]
        if built_in != ZERO and not (conf.is_file() and built_in == b2(conf.read_bytes())):
            return False
        entries = h.read_entries(conf.read_bytes()) if conf.is_file() else []
        mine = [e for e in entries if not e.snapshot and f"/{name}/" in e.value and e.key.endswith("path")]
        good = []
        for entry in mine:
            path, _, checksum = entry.value.removeprefix("boot():").partition("#")
            file = self.at("/boot" + path)
            good.append(file.is_file() and hashlib.blake2b(file.read_bytes()).hexdigest() == checksum)
        return len(good) == 2 and all(good)

    def splash_in(self, name):
        listed = self.tool_lsinitcpio("-l", self.at(f"{FOLDER}/{name}/initramfs")).split("\n")
        return next(line.split("/")[4] for line in listed if line.startswith("usr/share/plymouth/themes/"))


def b2(data):
    return hashlib.blake2b(data).hexdigest().encode()


def kernel(version):
    head = bytearray(1024)
    head[514:518] = b"HdrS"
    struct.pack_into("<H", head, 526, 100)
    return bytes(head[:612]) + version.encode() + b" (builder@example) #1\0" + bytes(200)


def write(root, path, data, mode=0o644):
    file = Path(root) / path.lstrip("/")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data.encode() if isinstance(data, str) else data)
    file.chmod(mode)


def limine_conf(machine, look=INK_LOOK, head=HEAD):
    text = [look + head, "\n/+CachyOS\ncomment: CachyOS\ncomment: machine-id=%s order-priority=50\n" % MACHINE]
    for name in VERSIONS:
        text.append(f"  //{name}\n  comment: kernel-id={name}\n  protocol: linux\n")
        for key, file in (("module_path", "initramfs"), ("path", "vmlinuz")):
            checksum = b2(machine.at(f"{FOLDER}/{name}/{file}").read_bytes()).decode()
            text.append(f"  {key}: boot():/{MACHINE}/{name}/{file}#{checksum}\n")
        text.append("  cmdline: quiet splash rw rootflags=subvol=/@ root=UUID=11111111-2222-3333-4444-555555555555\n\n")
    text.append("  //Snapshots\n  comment: Selecting any snapshot\n\n    ///2026-12-01 10:00:00\n      ////linux-cachyos\n"
                "      protocol: linux\n"
                f"      module_path: boot():/{MACHINE}/limine_history/initramfs_sha256_abc#{'cd' * 64}\n"
                f"      path: boot():/{MACHINE}/limine_history/vmlinuz_sha256_abc#{'cd' * 64}\n"
                "      cmdline: quiet rootflags=subvol=/@/.snapshots/12/snapshot root=UUID=11111111-2222-3333-4444-555555555555\n")
    return "".join(text)


MOUNTS = """\
22 1 0:20 /@ / rw,noatime shared:1 - btrfs /dev/nvme0n1p2 rw,ssd,subvol=/@
23 22 0:21 / /proc rw - proc proc rw
40 22 0:40 / /boot rw - autofs systemd-1 rw,fd=1
41 22 259:1 / /boot rw,relatime shared:9 - vfat /dev/nvme0n1p1 rw,fmask=0077,errors=remount-ro
"""


def build_machine(root):
    machine = Machine(root)
    for name in ("limine", "limine-mkinitcpio", "limine-enroll-config", "mkinitcpio", "lsinitcpio", "pacman", "plymouthd",
                 "plymouth-set-default-theme"):
        write(root, f"/usr/bin/{name}", "", 0o755)
    write(root, "/usr/lib/plymouth/script.so", "")
    for path, text in {**THEME_FILES, h.PLYMOUTH_CONF: PLYMOUTHD, "/etc/machine-id": MACHINE + "\n",
                       "/etc/mkinitcpio.conf": "MODULES=()\nHOOKS=(base systemd autodetect kms plymouth block filesystems)\n",
                       "/etc/default/limine": 'ESP_PATH="/boot"\nKERNEL_CMDLINE[default]+="quiet splash"\n',
                       "/etc/systemd/system/plymouth-reboot.service.d/ink.conf": "[Service]\nTimeoutStartSec=5\n",
                       "/proc/self/mountinfo": MOUNTS, "/proc/cmdline": "quiet splash rw\n",
                       "/proc/sys/kernel/osrelease": VERSIONS[MAIN] + "\n", "/proc/sys/kernel/random/boot_id": "11111111-aaaa\n",
                       "/proc/modules": "nvme 1 3 - Live 0x0\ndm_mod 1 0 - Live 0x0\nusb_storage 1 0 - Live 0x0\n"}.items():
        write(root, path, text)
    for folder in ("tmp", "var/tmp", "var/lib/pacman", "run/lock", "sys/class/power_supply", "boot/EFI/BOOT"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    limine = b"MZ" + bytes(500) + b"++CONFIG_B2SUM_SIGNATURE++" + ZERO + bytes(100)
    write(root, "/boot/EFI/BOOT/BOOTX64.EFI", limine)
    write(root, "/boot/EFI/limine/limine_x64.efi", limine)
    for name, version in VERSIONS.items():
        write(root, f"/usr/lib/modules/{version}/modules.builtin", "")
        write(root, f"{FOLDER}/{name}/vmlinuz", kernel(version))
        write(root, f"{FOLDER}/{name}/initramfs", machine.image(version))
    for name in ("initramfs", "vmlinuz"):  # a snapshot that is damaged for a long time must not stop anything
        write(root, f"{FOLDER}/limine_history/{name}_sha256_abc", b"old " + name.encode())
    write(root, "/boot/limine.conf", limine_conf(machine))
    write(root, "/boot/limine.conf.old", limine_conf(machine, look=""))
    write(root, "/usr/lib/initcpio/install/plymouth", "add_file \"$FONT\" '/usr/share/fonts/Plymouth-monospace.ttf'\n")
    return machine


@pytest.fixture(scope="session")
def factory(tmp_path_factory):
    """Fresh copies of the same computer."""
    folder = tmp_path_factory.mktemp("machines")
    build_machine(folder / "template")
    count = iter(range(10 ** 6))

    def fresh(source=None):
        root = folder / f"m{next(count)}"
        shutil.copytree(source.root if source else folder / "template", root, symlinks=True)
        return Machine(root)

    return fresh


@pytest.fixture
def machine(factory):
    return factory()


# ---------------------------------------------------------------------------------------------------- requests
def png(width=4, height=4, kind=6, pixel=b"\x10\x20\x30\xff", extra=(), depth=8, interlace=0, rows=None, raw=None):
    rows = rows if rows is not None else (b"\0" + pixel * width) * height
    chunks = [(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, kind, 0, 0, interlace)), *extra,
              (b"IDAT", raw if raw is not None else zlib.compress(rows)), (b"IEND", b"")]
    return h.PNG + b"".join(chunk(name, body) for name, body in chunks)


def chunk(name, body):
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def font():
    glyphs = random.Random(1)
    return b"".join(bytes(16) if n == 32 else bytes(glyphs.randrange(1, 255) for _ in range(16)) for n in range(256))


def b64(data):
    return base64.b64encode(data).decode()


SETTINGS = {"interface_branding": "rice ball", "interface_branding_colour": "e46767", "interface_help_hidden": "no",
            "term_palette": ";".join(["112233"] * 8), "term_background": "ff101014", "term_foreground": "e8e6e3",
            "term_margin": "40", "wallpaper_style": "stretched", "backdrop": "101014"}


def menu(**more):
    return {"settings": {**SETTINGS, **more}, "files": {"wallpaper.png": b64(png(64, 36)), "font.f16": b64(font())}}


def splash(frames=3, files=None, **more):
    pictures = {f"frame-{i:03}.png": b64(png(pixel=bytes([i, 1, 2, 255]))) for i in range(frames)}
    params = {"fps": 25, "frames": frames, "loop_from": 1, "frame_x": 0.5, "frame_y": 0.4, "background": "#101014",
              "background_bottom": "#18181c", "text": "#e8e6e3", "accent": "#e46767", "design_height": 1080, "title": "rice",
              "progress": True, **more}
    return {"params": params, "files": {**pictures, **(files or {})}}


BOTH = {"version": 1, "menu": menu(), "splash": splash()}


class Listener(h.Talk):
    def __init__(self):
        super().__init__()
        self.said = []

    def progress(self, text):
        self.said.append(text)


def ask(machine, command, request=None, argument=""):
    raw = request if isinstance(request, bytes) else json.dumps(request).encode() if request is not None else b""
    machine.talk = Listener()
    reply = h.Helper(machine, machine.talk).handle(command, argument, raw)
    json.dumps(reply)  # has to fit through the pipe
    assert machine.asleep, "the computer has to be allowed to switch off again"
    return reply


def good(machine, command, request=None, argument=""):
    reply = ask(machine, command, request, argument)
    assert reply["ok"], reply
    return reply


def conf_of(machine):
    return machine.at("/boot/limine.conf").read_text()


def entries_of(machine, name="/boot/limine.conf"):
    text = machine.at(name).read_bytes().decode()
    return re.sub(r"(initramfs)#[0-9a-f]{128}", r"\1", text[text.index("\n/"):])


# ---------------------------------------------------------------------------------------------------- the normal way
def test_install_changes_the_look_and_nothing_else(machine):
    before = machine.everything()
    entries = entries_of(machine)
    reply = good(machine, "install", BOTH)
    assert reply["changed"] == ["menu", "splash"] and reply["rebuilt"] == [MAIN] and reply["fallback"] == [LTS]

    conf = conf_of(machine)
    assert "interface_branding: rice ball\n" in conf and "tea house" not in conf and "ink" not in conf.split("\n/")[0]
    assert "timeout: 5\n# mine, keep it\nremember_last_entry: yes\n" in conf
    assert entries_of(machine) == entries, "the entries stay as they are"
    for option, name in (("wallpaper", "onigiri-menu.png"), ("term_font", "onigiri-menu.f16")):
        checksum = b2(machine.at(f"/boot/{name}").read_bytes()).decode()
        assert f"{option}: boot():/{name}#{checksum}\n" in conf
    assert machine.starts(MAIN) and machine.starts(LTS)
    assert (machine.splash_in(MAIN), machine.splash_in(LTS)) == ("onigiri", "ink")
    assert machine.at(h.PLYMOUTH_CONF).read_text() == PLYMOUTHD.replace("Theme=ink", "Theme=onigiri")

    changed = {path for path, content in machine.everything().items() if before.get(path) != content}
    allowed = (f"boot/{MACHINE}/{MAIN}/initramfs", "boot/limine.conf", "boot/limine.conf.old", "boot/limine.conf.onigiri-before",
               "boot/onigiri-menu.png", "boot/onigiri-menu.f16", "etc/plymouth/plymouthd.conf", "var/lib/onigiri/boot/")
    assert not [p for p in changed if not p.startswith((*allowed, h.THEME[1:])) and not p.endswith("onigiri.conf")
                and not re.fullmatch(r"etc/systemd/system/plymouth-[\w-]+\.service\.d", p)]
    assert set(before) <= set(machine.everything()), "nothing was deleted"
    assert not list(machine.at("/var/tmp").iterdir())


def test_undo_brings_back_every_byte(machine):
    before = machine.everything()
    good(machine, "install", BOTH)
    good(machine, "install", {"menu": menu(interface_branding="second look"), "splash": splash(title="second")})
    reply = good(machine, "undo")
    assert reply["changed"] == ["splash", "menu"]
    after = machine.everything()
    image, copy = f"boot/{MACHINE}/{MAIN}/initramfs", "boot/limine.conf.old"
    assert {k: v for k, v in after.items() if k not in (image, copy, "boot/limine.conf")} == \
        {k: v for k, v in before.items() if k not in (image, copy, "boot/limine.conf")}
    # the boot image was built anew, so its checksum is the only thing that differs
    plain = lambda content: re.sub(rb"initramfs#[0-9a-f]{128}", b"", content["boot/limine.conf"][1])  # noqa: E731
    assert plain(after) == plain(before)
    assert machine.splash_in(MAIN) == "ink" and machine.starts(MAIN) and machine.starts(LTS)
    assert good(machine, "undo")["changed"] == []


def test_the_menu_alone_comes_back_to_the_letter(machine):
    before = machine.everything()
    good(machine, "install", {"menu": menu()})
    assert not [c for c in machine.commands if c[0] == "limine-mkinitcpio"]
    good(machine, "undo", {"parts": ["menu"]})
    assert machine.everything() == before


def test_parts_can_be_undone_one_by_one(machine):
    good(machine, "install", BOTH)
    good(machine, "undo", {"version": 1, "parts": ["splash"]})
    assert machine.splash_in(MAIN) == "ink" and "rice ball" in conf_of(machine)
    good(machine, "undo", {"version": 1, "parts": ["menu"]})
    assert "tea house" in conf_of(machine)


def test_the_same_again_does_nothing(machine):
    good(machine, "install", BOTH)
    before, effects = machine.everything(), len(machine.effects)
    assert good(machine, "install", BOTH)["changed"] == []
    assert machine.everything() == before and len(machine.effects) == effects


def test_check_and_status_change_nothing(machine):
    before = machine.everything()
    reply = good(machine, "check", BOTH)
    assert reply["menu"]["needed"] and "+ interface_branding: rice ball" in reply["menu"]["changes"]
    assert "- interface_branding: tea house" in reply["menu"]["changes"]
    assert reply["splash"] == {"needed": True, "rebuild": [MAIN], "fallback": [LTS]}
    for command in ("status", "list"):
        good(machine, command)
    assert machine.everything() == before
    assert all("/var/tmp/onigiri-boot-" in what for what in machine.effects), "only the folder of the trial build"


def test_status_tells_what_is_there(machine):
    status = good(machine, "status")
    assert status["version"] == 1 and status["in_place"] == [] and status["damaged"] == []
    assert status["menu"]["look"] == "other" and status["menu"]["settings"]["interface_branding"] == "tea house"
    assert status["splash"]["theme"] == "ink" and [k["name"] for k in status["splash"]["kernels"]] == [LTS, MAIN]
    good(machine, "install", BOTH)
    status = good(machine, "status")
    assert sorted(status["in_place"]) == ["menu", "splash"] and status["menu"]["look"] == "onigiri"
    assert {k["name"]: k["onigiri"] for k in status["splash"]["kernels"]} == {MAIN: True, LTS: False}
    assert not status["interrupted"] and not status["busy"] and len(status["backups"]) == 1
    good(machine, "undo")
    assert good(machine, "status")["in_place"] == []


def test_the_other_kernels_come_after_a_good_start(machine):
    everywhere = {"version": 1, "all_kernels": True}
    assert "not installed yet" in ask(machine, "install", everywhere)["error"]
    good(machine, "install", BOTH)
    assert "come last" in ask(machine, "install", everywhere)["error"], "nobody has seen this splash yet"
    assert not good(machine, "status")["splash"]["all_kernels"]
    write(machine.root, "/proc/sys/kernel/random/boot_id", "22222222-bbbb\n")  # restarted
    assert good(machine, "status")["splash"]["all_kernels"]
    assert good(machine, "install", everywhere)["rebuilt"] == [LTS]
    assert machine.splash_in(LTS) == "onigiri" and machine.starts(LTS) and machine.starts(MAIN)
    assert sorted(good(machine, "undo")["rebuilt"]) == [MAIN, LTS]
    assert machine.splash_in(LTS) == machine.splash_in(MAIN) == "ink"


def test_a_new_splash_has_to_prove_itself_again(machine):
    good(machine, "install", BOTH)
    write(machine.root, "/proc/sys/kernel/random/boot_id", "22222222-bbbb\n")
    assert "come last" in ask(machine, "install", {"splash": splash(title="another"), "all_kernels": True})["error"]


def test_a_changed_clock_is_not_a_restart(machine, monkeypatch):
    good(machine, "install", BOTH)
    monkeypatch.setattr(h.time, "time", lambda: 9e9)
    assert not good(machine, "status")["splash"]["all_kernels"]
    assert "come last" in ask(machine, "install", {"version": 1, "all_kernels": True})["error"]


def test_the_fallback_is_never_overwritten_while_it_is_needed(machine):
    good(machine, "install", BOTH)
    write(machine.root, "/proc/sys/kernel/osrelease", VERSIONS[LTS] + "\n")  # the themed kernel did not start
    before = machine.everything()
    assert "your fallback" in ask(machine, "install", {"splash": splash(title="third")})["error"]
    assert machine.everything() == before
    good(machine, "undo")
    assert machine.splash_in(MAIN) == "ink"


def test_a_later_look_of_your_own_survives_undo(machine):
    good(machine, "install", BOTH)
    own = conf_of(machine).split("# <<< onigiri\n")[1]
    write(machine.root, "/boot/limine.conf", "interface_branding: my new one\n" + own)
    write(machine.root, h.PLYMOUTH_CONF, "[Daemon]\nTheme=bgrt\n")
    good(machine, "undo")
    assert conf_of(machine).startswith("interface_branding: my new one\n") and "tea house" not in conf_of(machine)
    assert machine.at(h.PLYMOUTH_CONF).read_text() == "[Daemon]\nTheme=bgrt\n" and machine.splash_in(MAIN) == "bgrt"
    assert good(machine, "status")["in_place"] == []


def test_undo_keeps_what_you_changed_since(machine):
    good(machine, "install", {"menu": menu()})
    write(machine.root, "/boot/limine.conf", conf_of(machine).replace("timeout: 5", "timeout: 9"))
    good(machine, "undo")
    conf = conf_of(machine)
    assert "timeout: 9" in conf and "tea house" in conf and "rice ball" not in conf
    assert machine.starts(MAIN) and machine.starts(LTS)


def test_the_original_is_never_replaced_by_our_own_look(machine):
    good(machine, "install", {"menu": menu()})
    for path in ("/boot/limine.conf.onigiri-before", f"{h.STATE}/original/limine-header.conf"):
        assert "tea house" in machine.at(path).read_text()
    good(machine, "install", {"menu": menu(interface_branding="again")})
    for path in ("/boot/limine.conf.onigiri-before", f"{h.STATE}/original/limine-header.conf"):
        assert "tea house" in machine.at(path).read_text()
    machine.at("/boot/limine.conf.onigiri-before").unlink()  # our second copy is enough
    good(machine, "undo")
    assert "tea house" in conf_of(machine)


def test_undo_without_any_copy_gives_a_plain_menu(machine):
    good(machine, "install", {"menu": menu()})
    machine.at("/boot/limine.conf.onigiri-before").unlink()
    machine.at(f"{h.STATE}/original/limine-header.conf").unlink()
    assert "plain now" in good(machine, "undo")["message"]
    assert conf_of(machine).startswith(HEAD) and machine.starts(MAIN)


# ---------------------------------------------------------------------------------------------------- backups
def test_backup_and_restore(machine):
    saved = good(machine, "backup", {"note": "before the experiments"})["id"]
    good(machine, "install", BOTH)
    themed = good(machine, "backup", {})["id"]
    listed = good(machine, "list")["backups"]
    assert [b["kind"] for b in listed].count("manual") == 2 and listed[-1]["note"] == "before the experiments"

    good(machine, "restore", argument=saved)
    assert "tea house" in conf_of(machine) and machine.splash_in(MAIN) == "ink"
    assert machine.at(h.PLYMOUTH_CONF).read_text() == PLYMOUTHD
    good(machine, "restore", argument=themed)
    assert "rice ball" in conf_of(machine) and machine.splash_in(MAIN) == "onigiri"
    assert machine.starts(MAIN) and machine.starts(LTS)


def test_restore_never_brings_back_old_entries(machine):
    saved = good(machine, "backup", {})["id"]
    good(machine, "install", BOTH)
    machine.tool_limine_mkinitcpio(LTS)  # an update since then
    write(machine.root, "/boot/limine.conf", conf_of(machine).replace("rw rootflags", "ro rootflags"))
    good(machine, "restore", argument=saved)
    assert machine.starts(LTS) and machine.starts(MAIN) and conf_of(machine).count("ro rootflags") == 2


@pytest.mark.parametrize("name", ["", "..", "../../../etc", "20260101-000000", "20260101-000000/../x", "a\nb", "/etc"])
def test_restore_takes_only_names_of_backups(machine, name):
    before = machine.everything()
    assert "no backup" in ask(machine, "restore", argument=name)["error"]
    assert machine.everything() == before


def test_a_damaged_backup_is_not_used(machine):
    good(machine, "install", BOTH)
    saved = good(machine, "backup", {})["id"]
    good(machine, "undo")
    before = machine.everything()
    for name in ("menu.conf", "splash-onigiri.script", "onigiri-menu.png"):
        file = machine.at(f"{h.STATE}/backups/{saved}/{name}")
        content = file.read_bytes()
        file.write_bytes(content + b"timeout: 0\n")
        assert "damaged" in ask(machine, "restore", argument=saved)["error"]
        file.unlink()
        assert "damaged" in ask(machine, "restore", argument=saved)["error"]
        file.write_bytes(content)
    assert machine.everything() == before


def test_automatic_backups_do_not_pile_up(machine):
    keep = good(machine, "backup", {"note": "mine"})["id"]
    for number in range(h.KEEP_AUTOMATIC + 4):
        good(machine, "install", {"menu": menu(interface_branding=f"look {number}")})
    listed = good(machine, "list")["backups"]
    assert len(listed) == h.KEEP_AUTOMATIC + 1 and keep in [b["id"] for b in listed]


@pytest.mark.parametrize("note", ["x" * 201, "two\nlines", "\x1b[31mred", 5, None, ["a"]])
def test_notes_are_plain(machine, note):
    assert not ask(machine, "backup", {"note": note})["ok"]


# ---------------------------------------------------------------------------------------------------- things go wrong
def judge(machine, before, reply, step):
    """After whatever happened: either all of it, checked, or not a trace of it."""
    if reply["ok"]:
        assert machine.starts(MAIN) and machine.starts(LTS), step
        assert machine.splash_in(MAIN) == "onigiri" and "rice ball" in conf_of(machine), step
    else:
        assert reply["safe_to_restart"] or "damaged already" in reply["error"], (step, reply)
        after = machine.everything()
        assert {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} == set(), (step, reply)


def rehearse(factory, request=BOTH, start=None, command="install"):
    rehearsal = factory(start)
    good(rehearsal, command, request)
    return rehearsal


@pytest.mark.parametrize("request_", [BOTH, {"menu": menu()}, {"splash": splash()}], ids=["both", "menu", "splash"])
def test_every_write_may_fail(factory, request_):
    steps = rehearse(factory, request_).effects
    assert len(steps) > 10
    failures = 0
    for step, what in enumerate(steps):
        machine = factory()
        before = machine.everything()

        def fail(number, what):
            if number == step:
                raise Boom("Input/output error")

        machine.on_effect = fail
        reply = ask(machine, "install", request_)
        if not reply["ok"]:
            failures += 1
            judge(machine, before, reply, what)
        else:  # only tidying up afterwards may fail without consequences
            assert machine.starts(MAIN) and machine.starts(LTS), what
    assert failures > len(steps) / 2


def test_every_write_may_fail_when_there_is_a_look_already(factory):
    themed = rehearse(factory)
    second = {"menu": menu(interface_branding="second"), "splash": splash(4, title="second")}
    for step, what in enumerate(rehearse(factory, second, themed).effects):
        machine = factory(themed)
        before = machine.everything()
        machine.on_effect = lambda number, what: (_ for _ in ()).throw(Boom("full")) if number == step else None
        reply = ask(machine, "install", second)
        if not reply["ok"]:
            judge(machine, before, reply, what)


def test_every_write_may_fail_during_undo(factory):
    themed = rehearse(factory)
    for step, what in enumerate(rehearse(factory, None, themed, "undo").effects):
        machine = factory(themed)
        before = machine.everything()
        machine.on_effect = lambda number, what: (_ for _ in ()).throw(Boom("full")) if number == step else None
        reply = ask(machine, "undo")
        assert machine.starts(MAIN) and machine.starts(LTS), what
        if not reply["ok"]:
            judge(machine, before, reply, what)
            assert good(machine, "undo")["changed"], what


def broken_after(machine, argv):
    """The program does its work and then reports a failure."""
    machine.tool(argv)
    return h.Done(1, "it broke at the very end")


@pytest.mark.parametrize("how", [lambda m, argv: h.Done(1, "no"), lambda m, argv: h.Done(124, "too slow"), broken_after],
                         ids=["fails", "hangs", "fails late"])
def test_every_program_may_fail(factory, how):
    for step, argv in enumerate(rehearse(factory).commands):
        machine = factory()
        before = machine.everything()
        machine.on_run = lambda number, argv: how(machine, argv) if number == step else None
        judge(machine, before, ask(machine, "install", BOTH), argv)


def test_every_program_may_lie(factory):
    """It reports success and has done nothing at all."""
    for step, argv in enumerate(rehearse(factory).commands):
        machine = factory()
        before = machine.everything()
        machine.on_run = lambda number, argv: h.Done(0, "") if number == step else None
        judge(machine, before, ask(machine, "install", BOTH), argv)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_signal_may_come_at_any_moment(factory, name):
    rehearsal = rehearse(factory)
    for source, steps in (("on_effect", rehearsal.effects), ("on_run", rehearsal.commands)):
        for step, what in enumerate(steps):
            machine = factory()
            before = machine.everything()

            def interrupt(number, what):
                if number == step:
                    machine.stopped = name

            setattr(machine, source, interrupt)
            judge(machine, before, ask(machine, "install", BOTH), (source, what))


def test_after_a_power_cut_at_any_moment_the_computer_starts_and_undo_repairs_it(factory):
    """A picture of the disk is taken before every step. From each of them it has to go on."""
    machine, pictures = factory(), []
    original = machine.everything()
    machine.on_effect = lambda number, what: pictures.append((what, factory(machine)))
    good(machine, "install", BOTH)
    good(machine, "undo")
    assert len(pictures) > 60
    interrupted = 0
    for what, disk in pictures:
        assert disk.starts(LTS), f"the fallback has to start, whatever happened: {what}"
        assert disk.starts(MAIN) or what.startswith("tool:"), what
        interrupted += good(disk, "status")["interrupted"]
        good(disk, "undo")
        assert disk.starts(MAIN) and disk.starts(LTS), what
        assert "tea house" in conf_of(disk) and disk.splash_in(MAIN) == disk.splash_in(LTS) == "ink", what
        status = good(disk, "status")
        assert status["in_place"] == [] and not status["interrupted"] and status["damaged"] == [], what
        rest = {path for path in disk.everything() if path not in original} - {"boot/limine.conf.old"}
        assert not rest, (what, rest)
    assert interrupted > 40


def test_if_nothing_can_be_put_back_it_says_so(factory):
    steps = rehearse(factory).effects
    warned = 0
    for step, what in enumerate(steps):
        machine = factory()
        before = machine.everything()

        def broken(number, what):
            if number >= step:
                raise Boom("Read-only file system")

        machine.on_effect = broken
        reply = ask(machine, "install", BOTH)
        same = {k: v for k, v in machine.everything().items() if k.startswith("boot/")} == \
            {k: v for k, v in before.items() if k.startswith("boot/")}
        if not reply["ok"] and not same:
            assert reply["safe_to_restart"] is False, what
            assert "onigiri boot undo" in reply["hint"] and "RECOVERY" in reply["hint"]
            warned += 1
            machine.on_effect = lambda number, what: None  # the disk works again
            good(machine, "undo")
            assert machine.starts(MAIN) and "tea house" in conf_of(machine)
    assert warned > 5


def test_an_image_that_cannot_be_put_back_is_not_called_safe(machine):
    """Only this one file resists. The message says where its copy is, and undo helps once the disk works again."""
    original = machine.at(f"{FOLDER}/{MAIN}/initramfs").read_bytes()

    def broken(number, what):
        if "/initramfs" in what:
            raise Boom("Input/output error")

    machine.on_effect = broken
    machine.on_run = lambda number, argv: broken_after(machine, argv) if argv[0] == "limine-mkinitcpio" else None
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and reply["safe_to_restart"] is False
    copies = re.search(r"/var/tmp/onigiri-boot-\w+", reply["hint"])[0]
    assert machine.at(f"{copies}/{MAIN}/initramfs").read_bytes() == original
    assert machine.starts(LTS) and good(machine, "status")["interrupted"]
    machine.on_effect = machine.on_run = lambda number, what: None
    good(machine, "undo")
    assert machine.starts(MAIN) and machine.splash_in(MAIN) == "ink" and not machine.at(copies).exists()


def test_a_build_that_reports_a_failure_is_never_kept(machine):
    before = machine.everything()
    machine.on_run = lambda number, argv: broken_after(machine, argv) if argv[0] == "limine-mkinitcpio" else None
    assert "broke at the very end" in ask(machine, "install", BOTH)["error"]
    assert machine.everything() == before


def test_the_menu_comes_back_although_plymouth_is_gone(machine):
    good(machine, "install", BOTH)
    machine.at("/usr/bin/plymouthd").unlink()
    assert not ask(machine, "undo", {"parts": ["splash"]})["ok"]
    reply = good(machine, "undo")
    assert "tea house" in conf_of(machine) and "splash was left alone" in reply["message"]


def test_nobody_listening_does_not_stop_a_change(machine):
    class Gone:
        def write(self, text):
            raise BrokenPipeError

    for stream in (Gone(), object()):
        reply = h.Helper(machine, h.Talk(stream)).handle("install", raw=json.dumps(BOTH).encode())
        assert reply["ok"] and machine.starts(MAIN)


def test_an_update_at_the_same_time_is_noticed(factory):
    """pacman replaces the kernel while its boot image is being built: its files must not be overwritten with old ones."""
    machine = factory()

    def update(number, argv):
        if argv[0] == "limine-mkinitcpio":
            shutil.rmtree(machine.at(f"/usr/lib/modules/{VERSIONS[MAIN]}"))
            write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"IMAGE\nnew\ninit\nEND")
            return h.Done(1, "error: kernel not found")

    machine.on_run = update
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and reply["safe_to_restart"] is False and "update" in reply["hint"]
    assert machine.at(f"{FOLDER}/{MAIN}/initramfs").read_bytes() == b"IMAGE\nnew\ninit\nEND"
    assert "/var/tmp/onigiri-boot-" in reply["hint"], "the old image is kept until all is well"


def test_a_new_snapshot_entry_survives_the_way_back(factory):
    machine = factory()
    extra = "\n    ///2026-12-26 12:00:00\n      ////linux-cachyos\n      protocol: linux\n"

    def snapshot(number, argv):
        if argv[0] == "limine-mkinitcpio":
            path = f"      path: boot():/{MACHINE}/limine_history/v\n"
            write(machine.root, "/boot/limine.conf", conf_of(machine) + extra + path)
            return h.Done(1, "no")

    machine.on_run = snapshot
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and reply["safe_to_restart"]
    conf = conf_of(machine)
    assert extra in conf and "tea house" in conf and "rice ball" not in conf and conf.startswith("# >>> ink theme")


@pytest.mark.parametrize("damage, complaint", [
    (lambda names: names - {"usr/bin/plymouthd"}, "lacks"),
    (lambda names: names - {"usr/share/fonts/Plymouth.ttf"}, "lacks"),
    (lambda names: names - {"usr/share/fonts/Plymouth-monospace.ttf"}, "lacks"),
    (lambda names: names - {"init"}, "cannot be read"),
    (lambda names: {n for n in names if not n.endswith("frame-001.png")}, "lacks"),
    (lambda names: {n for n in names if "nvme" not in n}, "drivers"),
    (lambda names: {n for n in names if not n.endswith("onigiri.conf")}, "lacks"),
])
def test_an_incomplete_boot_image_is_not_kept(machine, damage, complaint):
    before, build, real = machine.everything(), machine.tool_limine_mkinitcpio, machine.image

    def incomplete(name):
        def image(version):
            first, second, *names, end = real(version).decode().split("\n")
            return "\n".join([first, second, *sorted(damage(set(names))), end]).encode()

        machine.image = image
        build(name)

    machine.tool_limine_mkinitcpio = incomplete
    reply = ask(machine, "install", BOTH)
    assert complaint in reply["error"] and reply["safe_to_restart"]
    assert machine.everything() == before


def test_unused_drivers_may_go(machine):
    """usb_storage and dm_mod are loaded, but nothing uses them. Only what is in use has to be in the image."""
    real = machine.image
    machine.image = lambda version: real(version).replace(b"dm-mod", b"other")
    good(machine, "install", BOTH)


def test_a_failed_trial_touches_nothing(machine):
    before = machine.everything()
    broken = h.Done(1, "==> ERROR: module not found: 'nvidia'")
    machine.on_run = lambda number, argv: broken if "mkinitcpio" in argv[0] else None
    reply = ask(machine, "install", BOTH)
    assert "module not found" in reply["error"] and "not because of the theme" in reply["error"]
    assert machine.everything() == before and not [c for c in machine.commands if c[0] == "limine-mkinitcpio"]


def test_a_tool_that_rewrites_the_menu_settings_is_stopped(machine):
    before, build = machine.everything(), machine.tool_limine_mkinitcpio

    def meddling(name):
        build(name)
        write(machine.root, "/boot/limine.conf", conf_of(machine).replace("timeout: 5", "timeout: 0"))

    machine.tool_limine_mkinitcpio = meddling
    assert "settings of the boot menu" in ask(machine, "install", BOTH)["error"]
    assert machine.everything() == before


@pytest.mark.parametrize("change", [
    lambda text: re.sub(r"(?ms)^  //linux-cachyos-lts\n.*?(?=^  //Snapshots)", "", text),
    lambda text: text.replace("//linux-cachyos-lts", "//something else"),
    lambda text: text.replace("cmdline: quiet splash rw", "cmdline: quiet splash ro", 1),
    lambda text: text + "/Another\n  protocol: linux\n  path: boot():/x\n",
], ids=["entry lost", "entry renamed", "other options", "new entry"])
def test_a_tool_that_changes_the_entries_is_stopped(machine, change):
    before, build = machine.everything(), machine.tool_limine_mkinitcpio

    def meddling(name):
        build(name)
        write(machine.root, "/boot/limine.conf", change(conf_of(machine)))

    machine.tool_limine_mkinitcpio = meddling
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and reply["safe_to_restart"]
    assert machine.everything() == before


def test_undo_does_not_lose_an_entry_either(machine):
    good(machine, "install", BOTH)
    before, build = machine.everything(), machine.tool_limine_mkinitcpio

    def meddling(name):
        build(name)
        write(machine.root, "/boot/limine.conf", re.sub(r"(?ms)^  //linux-cachyos-lts\n.*?(?=^  //Snapshots)", "", conf_of(machine)))

    machine.tool_limine_mkinitcpio = meddling
    assert "entry got lost" in ask(machine, "undo")["error"]
    assert machine.everything() == before


@pytest.mark.parametrize("name", ["limine.conf", "onigiri-menu.png", "onigiri-menu.f16"])
@pytest.mark.parametrize("damage", [b"", b"\0" * 700, None], ids=["empty", "zeros", "gone"])
def test_a_disk_that_loses_what_was_written_is_noticed(machine, name, damage):
    before, times = machine.everything(), iter(range(100))

    def lose(number, argv):
        if argv[0] == "sync" and next(times) == 0:
            machine.at(f"/boot/{name}").unlink()
            if damage is not None:
                write(machine.root, f"/boot/{name}", damage)

    machine.on_run = lose
    reply = ask(machine, "install", {"menu": menu()})
    assert not reply["ok"] and reply["safe_to_restart"], reply
    assert machine.everything() == before


ENROLLING = ("/etc/default/limine", 'ESP_PATH="/boot"\nENABLE_ENROLL_LIMINE_CONFIG=yes\n')


def test_a_checksum_built_into_limine_fits_after_everything_that_may_fail_during_undo(factory):
    """Enrolling was turned on after the install. If undo stops half way, Limine has to accept the menu file all the same."""
    themed = rehearse(factory, {"splash": splash()})
    write(themed.root, *ENROLLING)
    themed.tool_limine_enroll_config()
    assert themed.starts(MAIN)
    done = rehearse(factory, {"parts": ["splash"]}, themed, "undo")
    assert done.starts(MAIN) and done.splash_in(MAIN) == "ink"
    for step, what in enumerate(done.effects):
        machine = factory(themed)
        machine.on_effect = lambda number, what: setattr(machine, "stopped", "SIGINT") if number == step else None
        reply = ask(machine, "undo", {"parts": ["splash"]})
        assert reply["ok"] or reply["safe_to_restart"], (what, reply)
        assert machine.starts(MAIN) and machine.starts(LTS), what


def test_a_wrong_checksum_inside_limine_is_never_called_safe(machine):
    good(machine, "install", {"splash": splash()})
    write(machine.root, *ENROLLING)
    machine.tool_limine_enroll_config()

    def broken(number, argv):
        if argv[0] == "limine-enroll-config":
            return h.Done(1, "no")
        if argv[0] == "limine-mkinitcpio":
            return broken_after(machine, argv)

    machine.on_run = broken
    reply = ask(machine, "undo")
    assert not reply["ok"] and not machine.starts(MAIN) and reply["safe_to_restart"] is False
    assert "checksum of another limine.conf" in good(machine, "status")["damaged"][0]


@pytest.mark.parametrize("reason", ["second config", "enrolling on", "measured"])
def test_the_splash_can_be_undone_although_the_menu_is_out_of_reach(machine, reason):
    good(machine, "install", {"splash": splash()})
    REASONS[reason][0](machine)
    machine.tool_limine_enroll_config()
    conf = conf_of(machine).split("\n/")[0]
    reply = good(machine, "undo")
    assert reply["changed"] == ["splash"] and "menu was left alone" in reply["message"]
    assert machine.splash_in(MAIN) == "ink" and machine.starts(MAIN) and conf_of(machine).split("\n/")[0] == conf
    assert not ask(machine, "undo")["ok"], "now there is nothing else to do, so the reason counts"


def elsewhere(machine):
    """/boot is a partition of its own, and the menu lies on another one: Limine's tools then write uuid(...) paths."""
    write(machine.root, "/boot/limine.conf", conf_of(machine).replace(f"boot():/{MACHINE}/linux", "uuid(aaaa-bbbb):/linux"))
    for name in VERSIONS:
        shutil.rmtree(machine.at(f"{FOLDER}/{name}"))


def test_kernels_on_another_partition_are_not_built_again(machine):
    elsewhere(machine)
    before = machine.everything()
    reply = good(machine, "install", {"menu": menu()})
    assert "not checked" in reply["message"] and "check out" not in reply["message"]
    builds = machine.builds
    good(machine, "undo")
    assert machine.builds == builds and not [argv for argv in machine.commands if argv[0] == "limine-mkinitcpio"]
    assert machine.everything() == before


def test_the_new_menu_file_stays_if_the_old_image_cannot_come_back(machine):
    """The partition is full by then. The new image is fine, and only the new menu file has its checksum."""
    good(machine, "install", BOTH)

    def full(number, what):
        if what.startswith("write") and "/initramfs" in what:
            raise Boom("No space left on device")

    machine.on_effect = full
    machine.on_run = lambda number, argv: broken_after(machine, argv) if argv[0] == "limine-mkinitcpio" else None
    reply = ask(machine, "undo")
    assert not reply["ok"] and reply["safe_to_restart"] is False
    assert machine.starts(MAIN) and machine.starts(LTS)
    machine.on_effect = machine.on_run = lambda number, what: None
    good(machine, "undo")
    assert machine.splash_in(MAIN) == "ink" and "tea house" in conf_of(machine) and machine.starts(MAIN)


def test_a_new_snapshot_entry_survives_the_way_back_after_a_build(factory):
    machine = factory()
    extra = (f"\n    ///2026-12-26 12:00:00\n      ////linux-cachyos\n      protocol: linux\n"
             f"      path: boot():/{MACHINE}/limine_history/v\n")

    def snapshot(number, argv):
        if argv[0] == "limine-mkinitcpio":
            machine.tool(argv)
            write(machine.root, "/boot/limine.conf", conf_of(machine) + extra)
            return h.Done(1, "no")

    before = conf_of(machine)
    machine.on_run = snapshot
    reply = ask(machine, "install", {"splash": splash()})
    assert not reply["ok"] and reply["safe_to_restart"]
    assert conf_of(machine) == before + extra and machine.starts(MAIN) and machine.splash_in(MAIN) == "ink"


def stop_after_the_build(machine, also):
    def on_effect(number, what):
        if what == "tool: done" and not machine.stopped:
            machine.stopped = "SIGINT"
            also()

    machine.on_effect = on_effect


def test_another_kernel_built_after_ours_still_starts(machine):
    """An update finishes while our new image is checked. Its new checksum has to survive the way back."""
    stop_after_the_build(machine, lambda: None)
    real, updated = machine.tool_lsinitcpio, []

    def listing(flag, path):
        if machine.stopped and not updated:
            updated.append(True)
            machine.on_effect = lambda number, what: None
            machine.tool_limine_mkinitcpio(LTS)
        return real(flag, path)

    machine.tool_lsinitcpio = listing
    assert not ask(machine, "install", {"splash": splash()})["ok"]
    assert updated and machine.starts(MAIN) and machine.starts(LTS) and machine.splash_in(MAIN) == "ink"


def test_an_empty_menu_file_is_never_left_behind(machine):
    """Both images are damaged, and the tool that should repair them dies after it has emptied limine.conf."""
    good(machine, "install", BOTH)
    for name in (MAIN, LTS):
        write(machine.root, f"{FOLDER}/{name}/initramfs", b"half")

    def dies(number, argv):
        if argv[0] == "limine-mkinitcpio":
            write(machine.root, "/boot/limine.conf", "")
            return h.Done(1, "died")

    machine.on_run = dies
    before = conf_of(machine)
    reply = ask(machine, "undo")
    assert not reply["ok"] and conf_of(machine) == before


def test_the_menu_file_is_not_read_while_a_tool_replaces_it(machine):
    """They delete the old one just before the new one comes, and hold the lock meanwhile."""
    real = machine.read

    def read(path, limit=h.MAX_CONF):
        if path == "/boot/limine.conf" and sys._getframe(1).f_code.co_name == "apply" and not machine.locked(h.BOOT_LOCK):
            return None
        return real(path, limit)

    machine.read = read
    good(machine, "install", {"splash": splash()})
    assert machine.starts(MAIN) and machine.starts(LTS)


def test_a_dropped_fallback_entry_comes_with_a_way_out(machine):
    """MKINITCPIO_FALLBACK was turned off since: Limine's tool takes that entry out, as it should."""
    good(machine, "install", {"splash": splash()})
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs-fallback", machine.at(f"{FOLDER}/{MAIN}/initramfs").read_bytes())
    checksum = b2(machine.at(f"{FOLDER}/{MAIN}/initramfs-fallback").read_bytes()).decode()
    entry = (f"  //fallback\n  protocol: linux\n  module_path: boot():/{MACHINE}/{MAIN}/initramfs-fallback#{checksum}\n"
             f"  path: boot():/{MACHINE}/{MAIN}/vmlinuz\n\n")
    first, rest = conf_of(machine).split(f"  //{LTS}\n", 1)
    write(machine.root, "/boot/limine.conf", f"{first}{entry}  //{LTS}\n{rest}")

    def drops(number, argv):
        if argv[0] == "limine-mkinitcpio":
            write(machine.root, "/boot/limine.conf", conf_of(machine).replace(entry, ""))

    machine.on_run = drops
    reply = ask(machine, "undo")
    assert "got lost" in reply["error"] and "sudo limine-mkinitcpio" in reply["hint"] and reply["safe_to_restart"]
    machine.on_run = lambda number, argv: None
    assert entry in conf_of(machine) and good(machine, "status")["damaged"] == [], "everything is back and fits"


def test_every_step_of_the_splash_has_a_limit(machine):
    good(machine, "install", {"splash": splash()})
    for unit in h.LIMIT_UNITS:
        assert "TimeoutStartSec=" in machine.at(f"/etc/systemd/system/plymouth-{unit}.service.d/onigiri.conf").read_text(), unit
    limit = machine.at("/etc/systemd/system/plymouth-start.service.d/onigiri.conf").read_text()
    assert "SendSIGKILL=yes" in limit and "PIDFile=/run/plymouth/pid" in limit, "or systemd asks a dead program for the password"
    assert limit.index("udevadm settle") < limit.index("plymouth --ping"), "it is loaded once the graphics driver is there"


def test_undo_takes_the_limits_out_of_the_new_image_too(machine):
    good(machine, "install", {"splash": splash()})

    def inside():
        return {name for name in h.boot_image_content(machine, f"{FOLDER}/{MAIN}/initramfs") if name.endswith("onigiri.conf")}

    assert inside()
    good(machine, "undo")
    assert not inside() and not any(machine.is_file(path) for path in h.LIMITS.values())


def test_limits_alone_are_taken_out_of_the_image_too(machine):
    """Somebody changed the splash by hand, as the last way in RECOVERY.md says, and used undo after that."""
    good(machine, "install", {"splash": splash()})
    write(machine.root, h.PLYMOUTH_CONF, h.with_theme(machine.read(h.PLYMOUTH_CONF), "spinner"))
    machine.tool(("limine-mkinitcpio", MAIN))
    content = h.boot_image_content(machine, f"{FOLDER}/{MAIN}/initramfs")
    assert f"{h.THEME[1:]}/onigiri.script" not in content and any(name.endswith("onigiri.conf") for name in content)
    good(machine, "undo")
    assert not any(name.endswith("onigiri.conf") for name in h.boot_image_content(machine, f"{FOLDER}/{MAIN}/initramfs"))


@pytest.mark.parametrize("name, words", [("SIGINT", "Ctrl+C"), ("SIGHUP", "terminal was closed"), ("SIGTERM", "by the system")])
def test_who_stopped_it_is_said_in_plain_words(machine, name, words):
    def stop(number, argv):
        machine.stopped = name

    machine.on_run = stop
    assert words in ask(machine, "install", BOTH)["error"]


def test_a_change_says_whether_it_is_safe_to_restart(machine):
    assert "safe to restart" in good(machine, "install", {"menu": menu()})["message"]
    assert "safe to restart" in good(machine, "install", {"splash": splash()})["message"]
    assert "safe to restart" in good(machine, "undo")["message"]
    assert "restart" not in good(machine, "check", BOTH)["message"]


def test_status_says_whether_this_system_starts(machine):
    assert good(machine, "status")["starts"] is True
    write(machine.root, "/boot/limine.conf", conf_of(machine) + "/Old\n  protocol: linux\n  path: boot():/gone\n")
    reply = good(machine, "status")
    assert reply["starts"] is True and "Old" in reply["damaged"][0], "it never worked and does not matter"
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"half")
    assert good(machine, "status")["starts"] is False
    machine.at("/boot/limine.conf").unlink()
    assert good(machine, "status")["starts"] is None


def test_the_copy_of_the_menu_file_has_the_entries_of_today(machine):
    good(machine, "install", BOTH)
    write(machine.root, "/boot/limine.conf", conf_of(machine).replace("rw rootflags", "ro rootflags"))
    good(machine, "install", {"menu": menu(interface_branding="again")})
    copy = machine.at("/boot/limine.conf.onigiri-before").read_text()
    assert "tea house" in copy and "again" not in copy and copy.count("ro rootflags") == 2


def test_the_menu_file_is_copied_before_it_is_rewritten(machine):
    """The build may lose limine.conf in a power cut. Then a copy with today's entries lies next to it."""
    before, seen = conf_of(machine), []
    copy = machine.at("/boot/limine.conf.onigiri-copy")
    machine.on_effect = lambda number, what: seen.append(copy.read_text()) if what.startswith("tool:") else None
    good(machine, "install", {"splash": splash()})
    assert set(seen) == {before} and not copy.exists()


# ---------------------------------------------------------------------------------------------------- a long life
class Life:
    """One computer, and whatever comes: updates, snapshots, power cuts, broken tools, other settings. Every step is checked."""

    def __init__(self, factory, seed):
        self.factory, self.luck, self.number, self.log = factory, random.Random(seed), 0, []
        self.m = factory()
        self.known, self.own, self.other, self.looks = set(self.m.everything()), INK_LOOK, None, {}

    def alive(self):
        return {name for name in VERSIONS if self.m.starts(name)}

    def header(self):
        return h.Conf.parse(conf_of(self.m).encode())

    def edit(self, text):
        write(self.m.root, "/boot/limine.conf", text)
        self.m.tool_limine_enroll_config()

    # ---- what happens to a computer
    def restart(self):
        name = self.luck.choice(sorted(self.alive()))
        write(self.m.root, "/proc/sys/kernel/osrelease", VERSIONS[name] + "\n")
        write(self.m.root, "/proc/sys/kernel/random/boot_id", f"{self.luck.random()}\n")

    def update(self):
        for name in self.luck.sample(sorted(VERSIONS), self.luck.randrange(1, 3)):
            self.m.tool_limine_mkinitcpio(name)

    def snapshot(self):
        first, *others = re.split(r"(?m)^(?=    ///)", conf_of(self.m))
        self.number += 1
        new = f"    ///2026-12-26 {self.number}\n      ////x\n      path: boot():/{MACHINE}/limine_history/v{self.number}\n"
        self.edit(first + "".join(others[1:] if len(others) > 2 else [new, *others]))

    def enroll(self):
        turned_on = "ENROLL" in self.m.text("/etc/default/limine")
        write(self.m.root, "/etc/default/limine", 'ESP_PATH="/boot"\n' if turned_on else ENROLLING[1])
        self.m.tool_limine_enroll_config()

    def second_file(self):
        file = self.m.at("/boot/EFI/BOOT/limine.conf")
        file.unlink() if file.exists() else file.write_text("timeout: 1\n")

    def own_look(self):
        self.number += 1
        self.own = f"interface_branding: mine {self.number}\n"
        self.edit(self.header().with_look([self.own.encode()]).data.decode())

    def damage(self):
        for name in sorted(self.alive())[1:]:  # never the last one
            write(self.m.root, f"{FOLDER}/{name}/initramfs", self.luck.choice([b"", b"half"]))

    # ---- what goes wrong while the helper works
    def trouble(self, kind, step, part, pictures):
        m = self.m

        def effect(number, what):
            if kind == "power" and number == step:
                pictures.append((what, self.factory(m)))
            if kind == "signal" and number == step:
                m.stopped = "SIGINT"
            if (kind == "write" and number == step) or (kind == "disk" and number >= step) or (kind == "image" and "/initramfs" in what):
                raise Boom("No space left on device")

        def run(number, argv):
            if kind == "enroll" and argv[0] == "limine-enroll-config":
                return h.Done(1, "no")
            if argv[0] != "limine-mkinitcpio" or kind not in ("tool", "late", "lies", "cut", "image", "snapshot"):
                return None
            if kind not in ("tool", "lies"):
                m.tool(argv)
            if kind == "cut":  # limine.conf is only written in part
                write(m.root, "/boot/limine.conf", conf_of(m)[:int(len(conf_of(m)) * part)])
            if kind == "snapshot":
                self.snapshot()
            return h.Done(0 if kind == "lies" else 1, "no")

        m.on_effect, m.on_run = effect, run

    def helper(self):
        m, luck = self.m, self.luck
        self.number += 1
        command = luck.choice(["install", "install", "install", "undo", "undo", "check", "backup", "restore"])
        parts = luck.choice([["menu"], ["splash"], ["menu", "splash"]])
        looks = {"menu": menu(interface_branding=f"look {self.number}"), "splash": splash(title=f"t{self.number % 3}")}
        request = {part: looks[part] for part in parts} if command in ("install", "check") else {}
        argument = luck.choice(sorted(self.looks)) if command == "restore" and self.looks else ""
        if command == "install" and luck.random() < 0.2:
            request = {"all_kernels": True}
        if command == "undo":
            request = {"parts": parts}
        if command == "restore":  # if it is cut off, either look may be there
            self.other = self.looks.get(argument)
        kind, pictures = luck.choice(["", "", "", "power", "power", "write", "disk", "signal", "image", "tool", "late", "lies", "cut",
                                      "snapshot", "enroll"]), []
        before, alive, now, rest = m.everything(), self.alive(), self.header(), self.header().rest
        self.trouble(kind, int(luck.expovariate(1 / 25)), luck.random(), pictures)
        m.effects.clear()
        reply = ask(m, command, request, argument)
        m.on_effect = m.on_run = lambda number, what: None
        m.stopped = ""
        self.log.append((command, parts, kind, reply.get("error") or reply.get("message"), reply.get("safe_to_restart")))
        if pictures:  # the power went out, so nobody has seen the answer
            (what, self.m), = pictures
            self.log.append(("power cut", what))
            assert len(self.alive()) >= len(alive) - what.startswith("tool:")
            return self.restart() if self.alive() else self.repair()
        assert self.alive() or not alive, "nothing starts any more"
        if reply.get("safe_to_restart", command != "backup"):
            assert len(self.alive()) == 2, "that is not safe"
            assert self.header().rest == rest
            if not reply["ok"] and len(alive) == 2 and kind not in ("write", "disk", "snapshot"):  # what was repaired stays
                after = m.everything()
                assert not {k for k in after.keys() | before.keys() if after.get(k) != before.get(k)
                            and (k in after or not re.search("onigiri-(new|copy|boot)|onigiri.new|/changing", k))}
        if name := reply.get("backup") or reply.get("id"):
            self.looks[name] = None if now.ours else b"".join(now.look).decode()
        if reply["ok"] and command == "restore" and "menu" in reply["changed"]:
            self.own = self.looks[argument] or self.own
        if not reply["ok"] and not reply["safe_to_restart"]:
            self.repair()

    def repair(self):
        """What people are told to do. Whatever had happened, the look from before comes back, and nothing of ours stays."""
        if "ENROLL" in self.m.text("/etc/default/limine"):
            self.enroll()
        self.m.at("/boot/EFI/BOOT/limine.conf").unlink(missing_ok=True)
        reply = good(self.m, "undo")
        assert len(self.alive()) == 2 and reply.get("safe_to_restart", True), reply
        look = b"".join(self.header().look).decode()
        assert look in (self.own, self.other) and self.m.splash_in(MAIN) == self.m.splash_in(LTS) == "ink"
        self.own = look
        assert not {path for path in self.m.everything() if path not in self.known} and not self.m.names("/var/tmp")

    def step(self):
        self.luck.choice([self.helper] * 9 + [self.restart, self.update, self.snapshot, self.enroll, self.second_file, self.own_look,
                                              self.damage])()
        status = good(self.m, "status")
        assert bool(status["damaged"]) == (len(self.alive()) < 2), status["damaged"]


@pytest.mark.parametrize("seed", range(int(os.environ.get("ONIGIRI_LIVES", 8))))
def test_a_long_life(factory, seed):
    life = Life(factory, seed)
    try:
        for _ in range(25):
            life.step()
        life.repair()
    except Exception:
        print(*life.log[-6:], sep="\n")
        raise


def test_only_one_at_a_time(machine):
    with machine.lock(h.LOCK, 0, ""):
        machine.stopped = ""
        clock = iter(range(10 ** 6))
        original, h.time.monotonic = h.time.monotonic, lambda: next(clock)
        try:
            assert "right now" in ask(machine, "install", BOTH)["error"]
        finally:
            h.time.monotonic = original
        assert good(machine, "status")["busy"]


# ---------------------------------------------------------------------------------------------------- reasons to refuse
def edit(path, old, new):
    def change(machine):
        text = machine.at(path).read_text()
        assert old in text
        write(machine.root, path, text.replace(old, new))
    return change


def put(path, data):
    return lambda machine: write(machine.root, path, data)


def enrolled(machine):
    file = machine.at("/boot/EFI/limine/limine_x64.efi")
    file.write_bytes(file.read_bytes().replace(ZERO, b"ab" * 64))


def pacman_runs(machine):
    write(machine.root, "/var/lib/pacman/db.lck", "")
    machine.at("/proc/4242/fd").mkdir(parents=True)
    machine.at("/proc/4242/fd/3").symlink_to("/var/lib/pacman/db.lck")


def link_config(machine):
    machine.at("/boot/limine.conf").rename(machine.at("/boot/real.conf"))
    machine.at("/boot/limine.conf").symlink_to("real.conf")


def low_battery(machine):
    write(machine.root, "/sys/class/power_supply/BAT0/capacity", "12\n")
    write(machine.root, "/sys/class/power_supply/BAT0/status", "Discharging\n")


MOUNTINFO = "/proc/self/mountinfo"
REASONS = {
    "not mounted": (edit(MOUNTINFO, "vfat", "ext4"), "not mounted"),
    "read-only": (edit(MOUNTINFO, "nvme0n1p1 rw", "nvme0n1p1 ro"), "writable"),
    "mounted read-only": (edit(MOUNTINFO, "/boot rw,relatime", "/boot ro,relatime"), "writable"),
    "snapshot as overlay": (edit(MOUNTINFO, "/@ / rw,noatime shared:1 - btrfs", "/ / rw shared:1 - overlay"), "snapshot"),
    "snapshot by subvolume": (edit(MOUNTINFO, "/@ /", "/@/.snapshots/7/snapshot /"), "snapshot"),
    "pacman": (pacman_runs, "update is running"),
    "second config": (put("/boot/EFI/BOOT/limine.conf", "timeout: 1\n"), "second menu file"),
    "second config, odd case": (put("/boot/Limine/LIMINE.CONF", "timeout: 1\n"), "second menu file"),
    "second config in boot": (put("/boot/boot/limine.conf", ""), "second menu file"),
    "enrolled checksum": (enrolled, "checksum of another limine.conf"),
    "enrolling on": (edit("/etc/default/limine", "ESP_PATH", "ENABLE_ENROLL_LIMINE_CONFIG=yes\nESP_PATH"), "protected"),
    "measured": (edit("/boot/limine.conf", "timeout: 5", "measured_boot: yes"), "measured"),
    "no entries": (lambda m: write(m.root, "/boot/limine.conf", conf_of(m).split("\n/")[0]), "no "),
    "only snapshots": (lambda m: write(m.root, "/boot/limine.conf", re.sub(
        r"(?ms)^  //linux.*?(?=^  //Snapshots)", "", conf_of(m))), "no "),
    "no config": (lambda m: m.at("/boot/limine.conf").unlink(), "no limine.conf"),
    "linked config": (link_config, "is a link"),
    "binary config": (put("/boot/limine.conf", b"timeout: 5\n\0\0/x\n"), "plain text"),
    "utf-16 config": (put("/boot/limine.conf", "timeout: 5\n/x\n".encode("utf-16")), "plain text"),
    "damaged image": (put(f"{FOLDER}/{LTS}/initramfs", b"IMAGE\nx\ninit\nEND"), "does not match"),
    "empty image": (put(f"{FOLDER}/{MAIN}/initramfs", b""), "empty"),
    "missing kernel": (lambda m: m.at(f"{FOLDER}/{MAIN}/vmlinuz").unlink(), "missing"),
    "kernel without drivers": (lambda m: shutil.rmtree(m.at(f"/usr/lib/modules/{VERSIONS[LTS]}")), "no drivers"),
    "full disk": (lambda m: setattr(m, "space", 5 * h.MB), "not enough room"),
}
MENU_ONLY = {"measured"}
NOT_SAFE = {"pacman", "linked config", "enrolled checksum", "binary config", "utf-16 config", "no config", "no entries",
            "only snapshots", "damaged image", "empty image", "missing kernel", "kernel without drivers"}
SPLASH_REASONS = {
    "low battery": (low_battery, "battery"),
    "no plymouth": (lambda m: m.at("/usr/bin/plymouthd").unlink(), "Plymouth is not installed"),
    "no limine tools": (lambda m: m.at("/usr/bin/limine-mkinitcpio").unlink(), "limine-mkinitcpio"),
    "no hook": (edit("/etc/mkinitcpio.conf", "plymouth ", ""), "without Plymouth"),
    "hook in a comment": (edit("/etc/mkinitcpio.conf", "HOOKS", "HOOKS=(base)\n#HOOKS"), "without Plymouth"),
    "unified images": (edit("/etc/default/limine", "ESP_PATH", "ENABLE_UKI=yes\nESP_PATH"), "unified"),
    "kernel updated away": (put("/proc/sys/kernel/osrelease", "7.0.0-1-cachyos\n"), "no longer installed"),
}


@pytest.mark.parametrize("part", ["menu", "splash"])
@pytest.mark.parametrize("reason", REASONS)
def test_reasons_to_refuse(machine, reason, part):
    if part == "splash" and reason in MENU_ONLY:
        pytest.skip("Limine's own tools take care of these when a kernel changes")
    prepare, words = REASONS[reason]
    prepare(machine)
    before = machine.everything()
    for command in ("check", "install"):
        reply = ask(machine, command, {part: BOTH[part]})
        assert not reply["ok"] and words in reply["error"], reply
        assert reply["safe_to_restart"] is (reason not in NOT_SAFE)
        assert reply["safe_to_restart"] is ("do not restart yet" not in reply["hint"].lower()), "the hint says the same"
        assert machine.everything() == before
    good(machine, "status")


@pytest.mark.parametrize("reason", SPLASH_REASONS)
def test_reasons_to_refuse_a_splash(machine, reason):
    prepare, words = SPLASH_REASONS[reason]
    prepare(machine)
    before = machine.everything()
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and words in reply["error"], reply
    assert machine.everything() == before, "then the menu stays as it was, too"
    good(machine, "install", {"menu": menu()})


def test_an_old_lock_file_alone_is_no_reason(machine):
    write(machine.root, "/var/lib/pacman/db.lck", "")
    good(machine, "install", BOTH)


def test_a_damaged_old_snapshot_is_no_reason(machine):
    assert machine.at(f"{FOLDER}/limine_history/vmlinuz_sha256_abc").read_bytes() == b"old vmlinuz"  # its checksum is wrong
    good(machine, "check", BOTH)


def test_undo_works_although_a_boot_file_is_damaged(machine):
    good(machine, "install", BOTH)
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"half")
    assert not machine.starts(MAIN) and good(machine, "status")["damaged"]
    good(machine, "undo")
    assert machine.starts(MAIN) and machine.splash_in(MAIN) == "ink"


def test_notes_about_settings_that_make_repairs_harder(machine):
    edit("/boot/limine.conf", "timeout: 5", "timeout: 0\neditor_enabled: no\nquiet: yes")(machine)
    edit("/proc/cmdline", "splash", "")(machine)
    notes = " ".join(good(machine, "check", BOTH)["warnings"])
    assert "timeout: 5" in notes and "editor" in notes and "hidden" in notes and "option 'splash'" in notes


def cut_menu(keep):
    """The partition is full: Limine's tool could write only the first part of limine.conf, and no image can be put back."""
    def prepare(machine):
        def run(number, argv):
            if argv[0] == "limine-mkinitcpio":
                machine.tool(argv)
                write(machine.root, "/boot/limine.conf", conf_of(machine)[:keep(conf_of(machine))])
                return h.Done(1, "No space left on device")

        def effect(number, what):
            if what.startswith("write") and "/initramfs" in what:
                raise Boom("No space left on device")

        machine.on_run, machine.on_effect = run, effect
    return prepare


@pytest.mark.parametrize("keep", [lambda text: 0, lambda text: text.index(f"  //{LTS}")], ids=["nothing", "one kernel"])
def test_a_menu_file_that_was_cut_off_never_wins(machine, keep):
    """It has fewer entries, so it has fewer problems, too."""
    good(machine, "install", BOTH)
    write(machine.root, "/boot/limine.conf", conf_of(machine) + "/Old\n  protocol: linux\n  path: boot():/gone\n")
    cut_menu(keep)(machine)
    reply = ask(machine, "undo")
    assert reply["safe_to_restart"] is False and machine.starts(LTS)


def test_a_menu_file_cut_off_among_the_snapshots_is_not_kept(machine):
    before = conf_of(machine)
    machine.on_run = lambda number, argv: (cut(argv) if argv[0] == "limine-mkinitcpio" else None)

    def cut(argv):
        machine.tool(argv)
        write(machine.root, "/boot/limine.conf", conf_of(machine)[:conf_of(machine).index("limine_history/vmlinuz")])
        return h.Done(1, "No space left on device")

    assert ask(machine, "install", {"splash": splash()})["safe_to_restart"] and conf_of(machine) == before


def test_the_menu_file_comes_back_although_something_cannot_be_read(machine, monkeypatch):
    before, look, broken = conf_of(machine), h.BootFiles.look_into, []

    def look_into(self, path):
        if broken and "limine_history" in path:
            raise OSError(5, "Input/output error")
        return look(self, path)

    def run(number, argv):
        if argv[0] == "limine-mkinitcpio":
            broken.append(1)
            return broken_after(machine, argv)

    monkeypatch.setattr(h.BootFiles, "look_into", look_into)
    machine.on_run = run
    ask(machine, "install", {"splash": splash()})
    assert conf_of(machine) == before and machine.starts(MAIN)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_an_efi_file_that_cannot_be_read_does_not_block_the_way_back(machine):
    good(machine, "install", BOTH)
    write(machine.root, "/boot/EFI/vendor/tool.efi", "x", 0)
    good(machine, "status")
    good(machine, "undo")
    assert machine.splash_in(MAIN) == "ink" and "tea house" in conf_of(machine)


def test_the_built_in_checksum_is_found_wherever_it_lies(machine):
    for size in (0, 1, h.MB - 200, h.MB - 140, h.MB - 27, h.MB - 10, h.MB, 2 * h.MB - 100):
        write(machine.root, "/boot/EFI/x/limine.efi", bytes(size) + b"++CONFIG_B2SUM_SIGNATURE++" + b"ab" * 64 + b"\0rest")
        assert h.enrolled_checksums(machine, "/boot") == {"/boot/EFI/x/limine.efi": "ab" * 64}, size


@pytest.mark.parametrize("command, trouble", [
    ("undo", low_battery), ("undo", lambda m: setattr(m, "on_run", lambda n, argv: h.Done(1, "") if argv[0] == "limine-mkinitcpio" else None)),
    ("install", low_battery), ("install", lambda m: m.at("/usr/bin/plymouthd").unlink()),
], ids=["undo, battery", "undo, build fails", "install, battery", "install, no plymouth"])
def test_what_was_damaged_before_is_not_called_safe(machine, command, trouble):
    good(machine, "install", BOTH)
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"half")
    write(machine.root, "/boot/limine.conf.onigiri-copy", "older, from before the power cut")
    trouble(machine)
    reply = ask(machine, command, {"splash": splash()} if command == "install" else {"parts": ["splash"]})
    assert not reply["ok"] and reply["safe_to_restart"] is False and "does not match its checksum" in reply["hint"]
    assert machine.at("/boot/limine.conf.onigiri-copy").read_text().startswith("older"), "it is still needed"


def test_a_menu_that_comes_back_beside_a_damaged_image_says_so(machine):
    good(machine, "install", BOTH)
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"half")
    assert good(machine, "undo", {"parts": ["menu"]})["safe_to_restart"] is False


def test_an_entry_that_never_worked_is_mentioned_and_no_more(machine):
    good(machine, "install", BOTH)
    write(machine.root, "/boot/limine.conf", conf_of(machine) + "/Old\n  protocol: linux\n  path: boot():/gone\n")
    reply = good(machine, "undo")
    assert "Old: /gone is missing" in reply["warnings"][-1] and reply.get("safe_to_restart", True)


def test_a_warning_of_pacman_does_not_hide_the_kernels(machine):
    """It comes before the name if a repository was just added and never synchronized."""
    def warns(number, argv):
        if argv[:2] == ("pacman", "-Qqo"):
            return h.Done(0, "warning: database file for 'extra' does not exist (use '-Sy' to download)\n" + machine.tool(argv).out)

    machine.on_run = warns
    assert good(machine, "install", {"splash": splash()})["rebuilt"] == [MAIN]
    assert [k["name"] for k in good(machine, "status")["splash"]["kernels"]]


def test_the_way_out_for_a_checksum_that_does_not_fit(machine):
    """Limine's tool renews only the one in EFI/limine."""
    good(machine, "install", {"splash": splash()})
    enrolled(machine)
    assert "sudo limine-enroll-config" in ask(machine, "install", {"menu": menu()})["hint"]
    write(machine.root, LIMINE, machine.at("/boot/EFI/BOOT/BOOTX64.EFI").read_bytes())
    write(machine.root, "/boot/EFI/BOOT/BOOTX64.EFI", machine.at(LIMINE).read_bytes().replace(ZERO, b"ab" * 64))
    assert "--reset /boot/EFI/BOOT/BOOTX64.EFI" in good(machine, "status")["damaged"][0]


def test_while_somebody_else_works_on_the_boot_files_it_is_not_safe(machine, monkeypatch):
    clock = iter(range(10 ** 6))
    monkeypatch.setattr(h.time, "monotonic", lambda: next(clock))
    with machine.lock(h.LOCK, 0, ""):
        assert ask(machine, "install", BOTH)["safe_to_restart"] is False


def test_nothing_of_a_power_cut_stays_behind(factory):
    machine, pictures = factory(), []
    known = set(machine.everything())
    machine.on_effect = lambda number, what: pictures.append((what, factory(machine)))
    good(machine, "install", {"splash": splash()})
    for what, disk in pictures:
        good(disk, "undo")
        assert not {path for path in disk.everything() if path not in known}, what


def test_an_old_copy_does_not_send_people_to_kernels_that_are_gone(machine):
    conf = conf_of(machine)
    write(machine.root, "/boot/limine.conf.onigiri-copy", conf.replace(MACHINE, "f" * 32))
    write(machine.root, "/boot/limine.conf.onigiri-before", conf)
    machine.at("/boot/limine.conf").unlink()
    assert "limine.conf.onigiri-before /boot/limine.conf" in ask(machine, "undo")["hint"]
    write(machine.root, "/boot/limine.conf.onigiri-copy", conf)
    assert "limine.conf.onigiri-copy /boot/limine.conf" in ask(machine, "undo")["hint"]


def test_a_state_file_of_the_version_before(machine):
    good(machine, "install", BOTH)
    state = json.loads(machine.at(f"{h.STATE}/state.json").read_text())
    for image in state["images"].values():
        del image["boot"]
    write(machine.root, f"{h.STATE}/state.json", json.dumps(state))
    assert good(machine, "install", BOTH)["rebuilt"] == [MAIN], "so that the next start counts"
    write(machine.root, "/proc/sys/kernel/random/boot_id", "22222222-bbbb\n")
    assert good(machine, "install", {"all_kernels": True})["rebuilt"] == [LTS]


def test_without_a_boot_id_nothing_counts_as_a_restart(machine):
    good(machine, "install", BOTH)
    machine.at("/proc/sys/kernel/random/boot_id").unlink()
    assert "come last" in ask(machine, "install", {"all_kernels": True})["error"]


def test_enrolling_that_is_turned_on_during_the_build_does_not_outlive_the_way_back(machine):
    def meanwhile(number, argv):
        if argv[0] == "limine-mkinitcpio":
            write(machine.root, *ENROLLING)
            return broken_after(machine, argv)

    machine.on_run = meanwhile
    reply = ask(machine, "install", BOTH)
    assert not reply["ok"] and reply["safe_to_restart"] and machine.starts(MAIN) and "tea house" in conf_of(machine)


def test_an_image_that_was_repaired_stays_repaired(machine):
    good(machine, "install", BOTH)
    write(machine.root, f"{FOLDER}/{MAIN}/initramfs", b"half")

    def stop(number, argv):
        if argv[0] == "limine-mkinitcpio":
            done = machine.tool(argv)
            machine.stopped = "SIGINT"
            return done

    machine.on_run = stop
    reply = ask(machine, "undo")
    assert not reply["ok"] and machine.starts(MAIN) and machine.starts(LTS) and reply["safe_to_restart"], reply


def test_without_a_menu_file_nothing_is_safe(machine):
    good(machine, "install", BOTH)
    machine.at("/boot/limine.conf").unlink()
    low_battery(machine)
    reply = ask(machine, "undo", {"parts": ["splash"]})
    assert not reply["ok"] and "battery" in reply["error"] and reply["safe_to_restart"] is False, reply


def test_a_menu_file_that_cannot_be_read_is_not_safe(machine):
    good(machine, "install", BOTH)
    low_battery(machine)
    machine.at("/boot/limine.conf").chmod(0)
    reply = ask(machine, "undo", {"parts": ["splash"]})
    machine.at("/boot/limine.conf").chmod(0o644)
    assert not reply["ok"] and reply["safe_to_restart"] is False, reply


def test_a_damaged_image_on_another_partition_is_noticed(machine):
    """The menu lies on /boot here, the kernels on /kernels. Limine's tools then write uuid(...) paths."""
    partition, other = "22222222-2222-3333-4444-555555555555", machine.at("/kernels")
    other.mkdir()
    machine.at(FOLDER).rename(other / MACHINE)
    machine.at(FOLDER).mkdir()
    write(machine.root, "/boot/limine.conf", conf_of(machine).replace("boot():", f"uuid({partition}):"))
    machine.tool_findmnt = lambda *args: "/kernels\n" if args[-1] == f"PARTUUID={partition}" else ""
    assert good(machine, "status")["damaged"] == []
    assert "All boot files check out" in good(machine, "install", {"menu": menu()})["message"]
    write(other, f"{MACHINE}/{MAIN}/initramfs", b"half")
    assert "does not match its checksum" in good(machine, "status")["damaged"][0]
    for command, request in (("install", {"splash": splash()}), ("undo", None)):
        assert ask(machine, command, request)["safe_to_restart"] is False, command


def test_windows_on_another_disk_is_no_reason_to_doubt_the_rest(machine):
    write(machine.root, "/boot/limine.conf", conf_of(machine) + "/Windows\n  protocol: efi\n  path: guid(aaaa):/EFI/x.efi\n")
    assert "Some of its entries" in good(machine, "install", {"menu": menu()})["message"]


def test_a_second_menu_file_would_keep_the_old_checksum(machine):
    write(machine.root, "/boot/EFI/limine/limine.conf", conf_of(machine))
    assert "second menu file" in ask(machine, "install", {"splash": splash()})["error"]


def test_a_failed_signature_is_not_called_safe(machine):
    good(machine, "install", {"splash": splash()})
    write(machine.root, *ENROLLING)
    machine.tool_limine_enroll_config()
    machine.on_run = lambda number, argv: broken_after(machine, argv) if argv[0].startswith("limine-") else None
    assert ask(machine, "undo", {"parts": ["splash"]})["safe_to_restart"] is False


@pytest.mark.skipif(not shutil.which("setarch"), reason="needs setarch")
def test_firm_ground_includes_the_kind_of_computer():
    code = (f"import sys\nsys.path.insert(0, {str(REPO)!r})\nfrom onigiri.boot import helper as h\nh.firm_ground()\n"
            "print(h.System().run('uname', '-m').out.strip())\n")
    done = subprocess.run(["setarch", "linux32", sys.executable, "-c", code], capture_output=True, text=True)
    assert done.stdout.strip() == os.uname().machine, done.stderr


# ---------------------------------------------------------------------------------------------------- limine.conf
def test_windows_line_ends_and_odd_spelling(machine):
    conf = conf_of(machine).replace(INK_LOOK, "  Interface_Branding : Tea\nTERM_PALETTE:\t101014;ff7d7d\n").replace("\n", "\r\n")
    machine.at("/boot/limine.conf").write_bytes(conf.encode())
    before = machine.everything()
    good(machine, "install", {"menu": menu()})
    now = machine.at("/boot/limine.conf").read_bytes()
    assert b"Tea" not in now and b"TERM_PALETTE" not in now and b"timeout: 5\r\n" in now
    assert now[now.index(b"\r\n/"):] == conf.encode()[conf.encode().index(b"\r\n/"):]
    good(machine, "undo")
    assert machine.everything() == before


@pytest.mark.parametrize("header", ["", "\n\n", "timeout: 5", "\t \n#\n", "${X}=1\ninterface_branding: ${X}\n", "wallpaper:\n"])
def test_unusual_headers_come_back(machine, header):
    conf = conf_of(machine)
    write(machine.root, "/boot/limine.conf", header + conf[conf.index("\n/"):])
    before = machine.everything()
    good(machine, "install", {"menu": menu()})
    assert conf_of(machine)[conf_of(machine).index("\n/"):] == conf[conf.index("\n/"):]
    good(machine, "undo")
    assert machine.everything() == before


def test_look_settings_inside_entries_are_left_alone():
    data = b"backdrop: 000000\n/Linux\n  comment: x\nterm_palette: 1\n  wallpaper: y\n"
    conf = h.Conf.parse(data)
    assert conf.look == (b"backdrop: 000000\n",)
    assert conf.with_look(()).data == data.removeprefix(b"backdrop: 000000\n")


def test_random_config_files_keep_everything_that_is_not_look():
    words = ["timeout: 3", "# note", "", "term_palette: 1", "wallpaper: a#b", "/Entry", "//Sub", "  backdrop: 1", "cmdline: a / b",
             "\tinterface_help_hidden: yes", "# >>> onigiri: x", "# <<< onigiri", "verbose: yes", "terminal: x", "\x0bterm_font: 1"]
    luck = random.Random(7)
    for _ in range(500):
        data = "".join(luck.choice(words) + luck.choice(["\n", "\r\n", "\n\n"]) for _ in range(luck.randrange(12))).encode()
        conf = h.Conf.parse(data)
        assert conf.data == data
        new = h.Conf.parse(conf.with_look(h.look_lines(h.MenuLook({"backdrop": "123456"}, {}))).data)
        assert new.rest == conf.rest and new.entries == conf.entries and new.ours
        assert h.Conf.parse(new.with_look(conf.look).data).rest == conf.rest


def test_entries_are_read_like_limine_does(machine):
    entries = h.read_entries(conf_of(machine).encode())
    assert [e.title for e in entries if e.key == "path"] == [
        "CachyOS > linux-cachyos", "CachyOS > linux-cachyos-lts", "CachyOS > Snapshots > 2026-12-01 10:00:00 > linux-cachyos"]
    assert [e.snapshot for e in entries if e.key == "path"] == [False, False, True]


@pytest.mark.parametrize("before, after", [
    ("[Daemon]\nTheme=ink\n", "[Daemon]\nTheme=onigiri\n"),
    ("[Daemon]\nTheme = ink\nTheme=b\nShowDelay=0", "[Daemon]\nTheme=onigiri\nShowDelay=0\n"),
    ("", "[Daemon]\nTheme=onigiri\n"),
    ("[Other]\nTheme=x\n", "[Other]\nTheme=x\n[Daemon]\nTheme=onigiri\n"),
    ("#[Daemon]\n#Theme=fade-in\n", "#[Daemon]\n#Theme=fade-in\n[Daemon]\nTheme=onigiri\n"),
    ("[Daemon]\nShowDelay=0\n[Other]\nA=1\n", "[Daemon]\nShowDelay=0\nTheme=onigiri\n[Other]\nA=1\n"),
])
def test_only_the_theme_line_changes(before, after):
    assert h.with_theme(before.encode(), "onigiri").decode() == after
    assert h._theme_in(after) == "onigiri"


# ---------------------------------------------------------------------------------------------------- hostile requests
def refused(machine, request, command="install"):
    before = machine.everything()
    reply = ask(machine, command, request)
    assert not reply["ok"] and reply["safe_to_restart"], reply
    assert machine.everything() == before and machine.effects == []
    assert "Traceback" not in reply["error"] and "unexpected" not in reply["error"], reply
    return reply["error"]


@pytest.mark.parametrize("raw", [
    b"{", b"[]", b"5", b"null", b"\xff\xfe", b'{"menu": NaN}', b'{"version": 1, "version": 1}', b'{"menu":' * 5000, b"[" * 200000,
    b'{"version": 2, "menu": {}}', b'{"path": "/etc/shadow"}', b'{"script": "x"}', b'{"menu": []}', b'{"splash": "x"}',
    b'{"all_kernels": 1}', b'{"menu": {"settings": {}}}', b'{"menu": {"cmdline": "init=/bin/sh"}}', b"{}", b"", b'{"version": "1"}',
    b'{"menu": {"files": {"wallpaper.png": 5}}}', b'{"menu": {"files": {"wallpaper.png": "a b"}}}', b"1" * 5000,
])
def test_damaged_requests(machine, raw):
    refused(machine, raw)


def test_a_huge_request(machine):
    assert "too large" in refused(machine, b" " * (h.MAX_REQUEST + 1))


@pytest.mark.parametrize("name", [
    "timeout", "default_entry", "editor_enabled", "cmdline", "path", "quiet", "serial", "verbose", "hash_mismatch_panic", "term_font",
    "wallpaper", "interface_resolution", "TERM_MARGIN", "term_palette ", "${X}", "/Linux", "#", "", "remember_last_entry",
    "randomise_memory"])
def test_only_look_settings_are_accepted(machine, name):
    refused(machine, {"menu": {"settings": {name: "0"}}})


@pytest.mark.parametrize("name, value", [
    ("interface_branding", "a\n/Evil\n  cmdline: init=/bin/sh"), ("interface_branding", "a\r/Evil"), ("interface_branding", "${ARCH}"),
    ("interface_branding", "a\0b"), ("interface_branding", "x" * 201), ("interface_branding", " a"), ("interface_branding", "\u2028/x"),
    ("interface_branding", "a\\b"), ("interface_branding", "caf\u00e9"), ("interface_branding", ["a"]),
    ("interface_branding_colour", "e46767\n"), ("interface_branding_colour", "red"), ("interface_help_hidden", "maybe"),
    ("term_palette", "112233"), ("term_palette", ";".join(["112233"] * 9)), ("term_background", "101014; x"),
    ("term_font_scale", "9x9"), ("term_font_scale", "0x0"), ("term_font_size", "1x1"), ("term_margin", "99999"),
    ("term_margin", "-1"), ("term_margin", "\u0661"), ("backdrop", 101014), ("backdrop", None), ("wallpaper_style", "/etc/passwd"),
])
def test_values_have_narrow_patterns(machine, name, value):
    refused(machine, {"menu": menu(**{name: value})})


def test_an_invisible_menu_is_refused(machine):
    for background in ("101014", "00101014", "20101014"):
        assert "could not be read" in refused(machine, {"menu": menu(term_foreground="121216", term_background=background)})
    good(machine, "check", {"menu": menu(term_foreground="121216", term_background="ff101014")})  # ff is see-through


def test_the_branding_may_be_any_plain_text(machine):
    text = "Hi! #1 [50%] (a & b) ~ it's: a/b, c=d; e_f-g.h? *^|+@"
    good(machine, "install", {"menu": menu(interface_branding=text.replace("'", ""))})
    assert f"interface_branding: {text.replace(chr(39), '')}\n" in conf_of(machine)
    assert machine.starts(MAIN)


RGB = {"kind": 2, "pixel": b"\x10\x20\x30"}
GOOD_PNG = png()
BAD_PICTURES = {
    "not a png": b"GIF89a" + bytes(50),
    "empty": b"",
    "cut off": GOOD_PNG[:-20],
    "one byte flipped": GOOD_PNG[:45] + b"\x99" + GOOD_PNG[46:],
    "more behind the end": GOOD_PNG + b"#!/bin/sh",
    "too wide": png(3841, 1),
    "too high": png(1, 2161),
    "zero": png(0, 4, rows=b""),
    "16 bit": png(depth=16),
    "interlaced": png(interlace=1),
    "grey": png(kind=0),
    "bomb": png(rows=bytes(50_000_000)),
    "too little": png(rows=bytes(10)),
    "bad filter": png(rows=(b"\x07" + bytes(16)) * 4),
    "bad stream": png(raw=b"\x78\x9c\xff\xff\xff"),
    "palette missing": png(kind=3, pixel=b"\0"),
    "palette odd": png(kind=3, pixel=b"\0", extra=[(b"PLTE", bytes(4))]),
    "palette too long": png(kind=3, pixel=b"\0", extra=[(b"PLTE", bytes(771))]),
    "unknown part": png(extra=[(b"EVIL", b"x")]),
    "two heads": png(extra=[(b"IHDR", bytes(13))]),
    "length lies": h.PNG + struct.pack(">I", 2 ** 31) + b"IHDR" + bytes(50),
    "transparency too long": png(kind=3, pixel=b"\0", extra=[(b"PLTE", bytes(3)), (b"tRNS", bytes(9))]),
    "no pixels": h.PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 6, 0, 0, 0)) + chunk(b"IEND", b""),
    "short head": h.PNG + chunk(b"IHDR", b"\0") + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""),
    "data behind the stream": png(raw=zlib.compress((b"\0" + bytes(16)) * 4) + b"more"),
}


@pytest.mark.parametrize("name", BAD_PICTURES)
def test_bad_pictures(machine, name):
    picture = b64(BAD_PICTURES[name])
    refused(machine, {"menu": {"settings": SETTINGS, "files": {"wallpaper.png": picture}}})
    refused(machine, {"splash": splash(files={"frame-001.png": picture})})


def test_random_damage_never_gets_through():
    luck, original = random.Random(3), png(8, 8, extra=[(b"tEXt", b"hello")])
    for _ in range(3000):
        data = bytearray(original)
        for _ in range(luck.randrange(1, 4)):
            where = luck.randrange(len(data))
            data[where:where + luck.randrange(3)] = bytes(luck.randrange(256) for _ in range(luck.randrange(3)))
        try:
            assert h.clean_png(bytes(data), "x", (100, 100)).data == h.clean_png(original, "x", (100, 100)).data
        except h.Refused:
            pass


def test_a_damaged_palette_is_noticed():
    """The pixels have a checksum of their own, the colours only that of the PNG."""
    data = bytearray(png(kind=3, pixel=b"\0", extra=[(b"PLTE", bytes(3))]))
    data[data.index(b"PLTE") + 5] ^= 1
    with pytest.raises(h.Refused, match="damaged"):
        h.clean_png(bytes(data), "x", (9, 9))


def test_no_pixel_points_behind_the_end_of_the_palette():
    clean = h.clean_png(png(kind=3, pixel=b"\7", extra=[(b"PLTE", bytes(6))]), "x", (9, 9)).data
    at = clean.index(b"PLTE")
    assert struct.unpack(">I", clean[at - 4:at])[0] == 768
    assert h.clean_png(clean, "x", (9, 9)).data == clean


@pytest.mark.parametrize("size, fine", [((1, 500), False), ((500, 1), False), ((40, 100), True), ((100, 40), True)])
def test_the_background_is_not_enlarged_to_gigabytes(machine, size, fine):
    request = {"version": 1, "splash": splash(files={"background.png": b64(png(*size))})}
    assert ask(machine, "check", request)["ok"] is fine


def test_a_picture_that_unpacks_to_gigabytes_never_gets_the_memory():
    bomb = png(rows=bytes(100_000_000))
    assert len(bomb) < 200_000
    tracemalloc.start()
    with pytest.raises(h.Refused):
        h.clean_png(bomb, "x", (3840, 2160))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 2_000_000


def test_pictures_are_written_anew_without_their_extras():
    image = pytest.importorskip("PIL.Image")
    import io
    secret = b"somebody's name"
    for kind, extra in ((RGB, []), ({}, []), ({"kind": 3, "pixel": b"\1"}, [(b"PLTE", bytes(range(6))), (b"tRNS", b"\x80")])):
        dirty = png(**kind, extra=[(b"tEXt", b"Author\0" + secret), *extra, (b"iTXt", secret)])
        clean = h.clean_png(dirty, "x", (9, 9))
        assert secret in dirty and secret not in clean.data
        a, b = (image.open(io.BytesIO(data)).convert("RGBA").tobytes() for data in (dirty, clean.data))
        assert a == b


@pytest.mark.parametrize("data", [b"", bytes(4096), b"\xff" * 4096, font()[:-1], font() + b"\0", b"\x18" * 4096])
def test_bad_fonts(machine, data):
    refused(machine, {"menu": {"settings": SETTINGS, "files": {"font.f16": b64(data)}}})


@pytest.mark.parametrize("name", ["../x.png", "/etc/passwd", "limine.conf", "wallpaper.jpg", "", "wallpaper.png\0"])
def test_menu_files_have_fixed_names(machine, name):
    refused(machine, {"menu": {"settings": SETTINGS, "files": {name: b64(GOOD_PNG)}}})


@pytest.mark.parametrize("change", [
    {"fps": 0}, {"fps": 51}, {"fps": 2.5}, {"fps": True}, {"fps": "25"},
    {"frames": 0}, {"frames": 121}, {"frames": 2}, {"frames": 4}, {"loop_from": -1},
    {"frame_x": 1.5}, {"frame_y": "0;"}, {"frame_y": float("1e999")}, {"background": "red"},
    {"background": "#101014\n"}, {"text": '#";x()'}, {"accent": None}, {"title": 'x"; Plymouth.Quit(); #'}, {"title": "a\nb"},
    {"title": "x" * 41}, {"title": 5}, {"title": "@FPS@"}, {"progress": 1}, {"design_height": 0}, {"design_height": 99999},
    {"script": "evil"}, {"ScriptFile": "/tmp/x"},
])
def test_splash_numbers_and_words_are_checked(machine, change):
    request = splash()
    request["params"].update(change)
    refused(machine, {"splash": request})


@pytest.mark.parametrize("name", ["onigiri.script", "onigiri.plymouth", "../frame-000.png", "frame-0000.png", "panel.png",
                                  "frame-003.png", "x.png", "frame-00\u0661.png"])
def test_splash_files_have_fixed_names(machine, name):
    refused(machine, {"splash": splash(files={name: b64(GOOD_PNG)})})


def test_frames_have_one_size_and_a_limit(machine):
    assert "equally large" in refused(machine, {"splash": splash(files={"frame-001.png": b64(png(5, 5))})})
    large = b64(png(1900, 1000, rows=bytes((1900 * 4 + 1) * 1000)))
    assert "too large" in refused(machine, {"splash": splash(14, files={f"frame-{i:03}.png": large for i in range(14)})})


# ---------------------------------------------------------------------------------------------------- the script of the splash
def script(**params):
    return h.splash_theme(splash(**params))["onigiri.script"].decode()


def test_the_script_has_no_gaps_and_fits_together():
    text = script(files={"logo.png": b64(GOOD_PNG), "background.png": b64(GOOD_PNG)})
    code = re.sub(r'"[^"\n]*"', '""', re.sub(r"#.*", "", text))
    assert "@" not in code and text.isascii()
    for a, b in ("()", "{}", "[]"):
        assert code.count(a) == code.count(b)
    for name in set(re.findall(r"Function\((\w+)\)", code)):
        assert f"fun {name}" in code
    files = h.splash_theme(splash(files={"logo.png": b64(GOOD_PNG), "background.png": b64(GOOD_PNG)}))
    assert set(re.findall(r'"([\w-]+\.png)"', text)) <= set(files)


def test_a_question_for_a_password_is_always_answered_for():
    text = script()
    for name in ("Password", "Question", "Message", "Normal"):
        assert f"Plymouth.SetDisplay{name}Function(" in text


@pytest.mark.parametrize("text, background", [("#101014", "#101014"), ("#ffffff", "#f0f0f0"), ("#000000", "#0a0a0a"),
                                              ("#e8e6e3", "#101014")])
def test_the_question_can_be_read_with_any_colours(text, background):
    colors = re.search(r"fun prompt_text\(string, size\) \{ return Image\.Text\(string, ([\d.]+), ([\d.]+), ([\d.]+)",
                       script(text=text, background=background)).groups()
    shown = "".join(f"{round(float(c) * 255):02x}" for c in colors)
    assert h.contrast(shown, background) >= 4.5


def test_the_theme_loads_with_nothing_but_checked_values():
    text = script(title="My PC 2.0", loop_from=120, frame_x=0, frame_y=1)
    assert 'TITLE = "My PC 2.0";' in text and "LOOP = 2;" in text and "CENTRE_X = 0;" in text and "CENTRE_Y = 1;" in text
    assert h.splash_theme(splash())["onigiri.plymouth"].startswith(b"# Written by Onigiri.")


# ---------------------------------------------------------------------------------------------------- System, the real one
def test_programs_are_stopped_when_they_hang(tmp_path):
    system = h.System(tmp_path)
    assert system.run("sh", "-c", "echo out; echo err >&2; exit 3") == h.Done(3, "out\nerr\n")
    done = system.run("sh", "-c", "sleep 30 & sleep 30", timeout=0.3)
    assert done.code == 124 and "longer" in done.out
    assert system.run("this-does-not-exist").code == 127
    system.stopped = "SIGINT"
    assert system.run("sh", "-c", "sleep 0.5; echo done").ok, "a tool in the middle of its work is not disturbed"
    assert system.run("sleep", "30", patient=False).code == 124


def test_put_waits_for_the_disk_in_the_right_order(tmp_path, monkeypatch):
    """On FAT the new name reaches the disk with the file, not with the folder. And the old file has to be open until then."""
    system, seen = h.System(tmp_path), []
    (tmp_path / "conf").write_text("old")
    inode = (tmp_path / "conf").stat().st_ino
    real_fsync, real_replace, real_close = os.fsync, os.replace, os.close

    def fsync(fd):
        seen.append("folder" if os.path.isdir(f"/proc/self/fd/{fd}") else "file")
        real_fsync(fd)

    def close(fd):
        if os.fstat(fd).st_ino == inode:
            seen.append("let go of the old one")
        real_close(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "close", close)
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append("swap"), real_replace(a, b)))
    system.put("/conf", b"new", None)
    assert seen == ["file", "swap", "file", "folder", "let go of the old one"]
    assert (tmp_path / "conf").read_bytes() == b"new"


def test_put_never_follows_a_link(tmp_path):
    system = h.System(tmp_path)
    (tmp_path / "secret").write_text("root only")
    (tmp_path / "link").symlink_to("secret")
    with pytest.raises(OSError):
        system.read("/link")
    with pytest.raises(OSError):
        system.put("/link", b"x")
    (tmp_path / "file.onigiri-new").symlink_to("secret")  # prepared by somebody
    system.put("/file", b"new")
    assert (tmp_path / "secret").read_text() == "root only" and not (tmp_path / "file").is_symlink()


def test_only_own_folders_can_be_deleted(tmp_path):
    system = h.System(tmp_path)
    for path in ("/", "/boot", "/etc", h.THEMES, f"{h.THEMES}/ink", f"{h.THEMES}/onigiri/..", f"{h.STATE}/backups/", "/var/tmp"):
        with pytest.raises(ValueError):
            system.remove_folder(path)


def test_mounts_are_read_with_their_spaces(tmp_path):
    write(tmp_path, "/proc/self/mountinfo", "1 0 8:1 / /mnt/my\\040disk rw - vfat /dev/sda1 rw\nbroken\n" + MOUNTS)
    system = h.System(tmp_path)
    assert system.mount("/mnt/my disk").kind == "vfat" and system.mount("/boot").kind == "vfat"


# ---------------------------------------------------------------------------------------------------- how it is started
HELPER = REPO / "onigiri/boot/helper.py"


def start(*args, env=None, wrapper=()):
    return subprocess.run([*wrapper, sys.executable, "-I", str(HELPER), *args], capture_output=True, text=True, timeout=30,
                          stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})


@pytest.mark.parametrize("args", [[], ["help"], ["install", "/tmp/x"], ["--root=/tmp"], ["restore"], ["restore", "a", "b"],
                                  ["_perform"]])
def test_only_known_commands(args):
    done = start(*args)
    assert done.returncode == 2 and "usage" in done.stderr and not done.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="only for normal accounts")
def test_without_root_it_does_nothing():
    for env in ({}, {"ONIGIRI_ROOT": "/tmp", "ONIGIRI_SANDBOX": "1", "PYTHONPATH": "/tmp"}):
        done = start("status", env=env)
        assert done.returncode == 1 and "root" in json.loads(done.stdout)["error"]


def test_it_refuses_to_run_from_a_place_others_can_write_to():
    root = ["unshare", "-Ur"]
    if not shutil.which("unshare") or subprocess.run([*root, "true"], capture_output=True).returncode:
        pytest.skip("no user namespaces here")
    done = start("status", wrapper=root)  # root by name only: the folder above belongs to somebody else
    assert done.returncode == 1 and "root alone" in json.loads(done.stdout)["error"]


def test_no_way_to_another_root_folder_from_outside():
    source = HELPER.read_text()
    assert source.startswith("#!/usr/bin/python3 -I\n")
    assert re.findall(r"environ\b.*", source) == [
        "environ.clear()", 'environ.update(PATH="/usr/bin:/usr/sbin", LC_ALL="C.UTF-8", HOME="/root")']
    assert "System()" in source.split("def main")[1] and "shell=True" not in source and "getenv" not in source


def test_it_stands_on_firm_ground():
    """Ignored signals, limits and closed files that were handed down must not weaken it."""
    code = ("import resource, sys\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "from onigiri.boot import helper as h\n"
            "try: h.firm_ground()\n"
            "except h.Refused: print('refused'); sys.exit()\n"
            "print(h.System().run('false').code, resource.getrlimit(resource.RLIMIT_CPU)[0])\n")

    def handed_down(what):
        command = ["bash", "-c", f'{what}; exec "$@"', "bash", sys.executable, "-c", code]
        return subprocess.run(command, capture_output=True, text=True).stdout.strip()

    assert handed_down('trap "" CHLD') in ("1 -1", "refused")
    if os.geteuid():
        assert handed_down("ulimit -t 9") == "refused", "limits that cannot be lifted are a reason not to start"


@pytest.mark.skipif(not shutil.which("setarch"), reason="needs setarch")
def test_it_does_not_believe_that_this_is_another_computer():
    """mkinitcpio would ask 'uname -m' and build a boot image without the way to the 64-bit loader."""
    code = ("import os, sys\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "from onigiri.boot import helper as h\n"
            "h.native_personality()\n"
            "print(h.System().run('uname', '-mr').out.strip())\n")
    plain = subprocess.run(["uname", "-mr"], capture_output=True, text=True).stdout.strip()
    spoofed = subprocess.run(["setarch", "linux32", "--uname-2.6", sys.executable, "-c", code], capture_output=True, text=True)
    assert spoofed.stdout.strip() == plain, spoofed.stderr


# ---------------------------------------------------------------------------------------------------- packaging
POLICY = REPO / "packaging/io.github.guy5116.onigiri.policy"
INSTALLER = REPO / "packaging/install-boot-helper"


def test_the_policy_asks_for_the_password_every_time():
    actions = ET.parse(POLICY).getroot().findall("action")
    found = {}
    for action in actions:
        notes = {a.get("key"): a.text for a in action.findall("annotate")}
        assert notes["org.freedesktop.policykit.exec.path"] == "/usr/lib/onigiri/boot-helper"
        rights = [action.findtext(f"defaults/{who}") for who in ("allow_any", "allow_inactive", "allow_active")]
        found[notes["org.freedesktop.policykit.exec.argv1"]] = (action.get("id"), rights)
        assert action.findtext("message") and "allow_gui" not in ET.tostring(action, encoding="unicode")
    assert set(found) == set(h.COMMANDS), "a command without an action would run as a generic program"
    assert found["install"][0] == "io.github.guy5116.onigiri.boot"
    assert len({name for name, _ in found.values()}) == len(h.COMMANDS)
    for command, (_, rights) in found.items():
        assert rights == ["auth_admin", "auth_admin", "auth_admin_keep" if command == "status" else "auth_admin"]


def test_the_installer_needs_root_and_is_valid():
    assert subprocess.run(["bash", "-n", INSTALLER]).returncode == 0 and os.access(INSTALLER, os.X_OK)
    if os.geteuid():
        done = subprocess.run([INSTALLER], capture_output=True, text=True)
        assert done.returncode != 0 and "sudo" in done.stderr + done.stdout


def test_nothing_personal_in_the_files():
    for path in (HELPER, POLICY, INSTALLER, REPO / "docs/BOOT.md", REPO / "docs/RECOVERY.md", Path(__file__)):
        text = path.read_text()
        assert not re.search(r"/home/(?!you|custom)\w+|[0-9a-f]{8}-(?!2222)[0-9a-f]{4}-[0-9a-f]{4}-", text), path
