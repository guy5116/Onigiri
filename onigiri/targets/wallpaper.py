"""The wallpaper, where Noctalia does not draw it: awww, formerly called swww.

awww's daemon remembers its picture, also after a restart, so telling it once is enough. What we told it is noted in
~/.config/onigiri/wallpaper.toml, which is what undo and restore go by. swaybg and friends can only show the picture they
were started with; changing it would mean stopping and starting programs that somebody else manages, so we do not.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from collections.abc import Sequence
from pathlib import Path

from onigiri import images
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.theme import Theme

HEAD = 32  # bytes that tell what kind of picture a file is
_FTYP = {b"avif": "AVIF", b"avis": "AVIF", b"heic": "HEIC", b"heix": "HEIC", b"mif1": "HEIC", b"msf1": "HEIC"}


# ---- the picture itself, also for targets/noctalia.py
def picture_kind(head: bytes) -> str | None:
    """'PNG', 'JPEG'... from the first bytes. The file name proves nothing."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "WEBP"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if head.startswith((b"\xff\x0a", b"\0\0\0\x0cJXL \r\n\x87\n")):
        return "JXL"
    if head[4:8] == b"ftyp":  # also MP4 video, which is not in the table
        return _FTYP.get(head[8:12])
    if head.startswith(b"BM") and len(head) == HEAD:
        return "BMP"
    return None


def check_picture(path: Path) -> None:
    """Raise ThemeError if this file cannot be a wallpaper. Never decodes it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # a pipe must not hang us
    except FileNotFoundError:
        raise ThemeError(f"there is no picture at {path}") from None
    except (OSError, ValueError) as error:
        raise ThemeError(f"cannot read {path}: {getattr(error, 'strerror', None) or error}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ThemeError(f"{path} is not a file")
        if info.st_size > images.MAX_FILE:
            raise ThemeError(f"{path} is larger than {images.MAX_FILE >> 20} MB")
        kind = picture_kind(os.read(fd, HEAD))
    except OSError as error:
        raise ThemeError(f"cannot read {path}: {error.strerror}") from None
    finally:
        os.close(fd)
    if kind is None:
        raise ThemeError(f"{path} is not a picture", "PNG, JPEG, WebP, AVIF, BMP and GIF work.")
    if kind in ("PNG", "JPEG", "WEBP", "GIF", "BMP"):  # Pillow does not always know the others
        try:
            images.check_image(path)  # damaged, or so large that unpacking it would eat all memory
        except ThemeError:
            raise
        except OnigiriError:
            pass  # no Pillow, no closer look


def chosen(theme: Theme) -> tuple[Path | None, ThemeError | None]:
    """The theme's wallpaper if it can be shown, else what is wrong with it. Both None: the theme has none."""
    path = theme.wallpaper()
    if path is None:
        return None, None
    path = Path(os.path.normpath(path))
    try:
        check_picture(path)
    except ThemeError as error:
        return None, error
    return path, None


def problems(target: str, theme: Theme) -> list[Problem]:
    _, error = chosen(theme)
    if error is None:
        return []
    return [Problem(target, f"{error.message}. The wallpaper stays as it is", error.hint or
                    "Choose another one: onigiri set wallpaper.path=...", fatal=False)]


# ---- awww
class Wallpaper(Target):
    id = "wallpaper"
    name = "Wallpaper"
    section = "wallpaper"
    summary = "The picture behind your windows, shown by awww. With Noctalia, Noctalia shows it."
    TOOLS = ("awww", "swww")
    RESIZE = {"crop": "crop", "fit": "fit", "stretch": "stretch", "center": "no", "tile": "crop"}
    _LINE = re.compile(r"(?:.*:\s)?(\S+): \d+x\d+, scale: [\d.]+, currently displaying: image: (/.+)\Z")

    def _file(self, ctx: Ctx) -> Path:
        return ctx.own_config / "wallpaper.toml"

    def _tool(self, ctx: Ctx) -> str | None:
        """The program whose daemon answers."""
        for tool in self.TOOLS:
            if ctx.has(tool) and ctx.runner.run([tool, "query"], effect=False, timeout=4).ok:
                return tool
        return None

    def _showing(self, ctx: Ctx) -> dict[str, str]:
        """Screen name -> picture."""
        tool = self._tool(ctx)
        if not tool:
            return {}
        out = ctx.runner.run([tool, "query"], effect=False, timeout=4).out
        return dict(match.groups() for match in map(self._LINE.match, out.splitlines()) if match)

    def detect(self, ctx: Ctx) -> str | None:
        if ctx.has("noctalia") and ctx.providers["noctalia"].available():
            return "Noctalia shows the wallpaper; it is set together with Noctalia's colours"
        if self._tool(ctx):
            return None
        for tool in self.TOOLS:
            if ctx.has(tool):
                return f"{tool} is installed, but {tool}-daemon is not running"
        for other in ("swaybg", "hyprpaper", "wpaperd", "mpvpaper"):
            if ctx.has(other):
                return f"{other} cannot be told about a new picture; install awww to change wallpapers with themes"
        return "awww is not installed"

    def render(self, theme: Theme, stage: Stage) -> None:
        file = self._file(stage.ctx)
        path, error = chosen(theme)
        if error:
            return
        if path is None:
            if stage.exists(file):
                stage.delete(file)
            return
        fit = theme.get("wallpaper.fit") or "crop"
        if fit == "tile":
            stage.notes.append("awww cannot tile a wallpaper, so it fills the screen instead")
        # What was there before the first theme, so that taking the theme away brings it back
        old = stage.read(file)
        before = self._parse(old).get("before", {}) if old is not None else self._showing(stage.ctx)
        lines = [f"# {HEADER}", f"path = {_quote(str(path))}", f"fit = {_quote(fit)}"]
        if before:
            lines += ["", "# What was there before, by screen", "[before]"]
            lines += [f"{_quote(screen)} = {_quote(picture)}" for screen, picture in sorted(before.items())]
        stage.write(file, "\n".join(lines) + "\n")

    @staticmethod
    def _parse(text: str) -> dict:
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return {}
        before = data.get("before")
        data["before"] = {k: v for k, v in before.items() if isinstance(v, str)} if isinstance(before, dict) else {}
        return data

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        return problems(self.id, theme)

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        change = next((f for f in files if f.path == self._file(ctx)), None)
        tool = self._tool(ctx)
        if change is None or tool is None:
            return []
        if change.after is not None:
            wanted = self._parse(change.after.decode("utf-8", "replace"))
            jobs = [["--resize", self.RESIZE.get(wanted.get("fit"), "crop"), str(wanted.get("path", ""))]]
        else:
            before = self._parse((change.before or b"").decode("utf-8", "replace")).get("before", {})
            jobs = [["--outputs", screen, picture] for screen, picture in before.items()]
        for job in jobs:
            if not job[-1].startswith("/"):
                continue
            result = ctx.runner.run([tool, "img", *job], timeout=20)
            if not result.ok:
                return [f"{tool} did not take the wallpaper: {(result.err or result.out).strip()[:200]}"]
        return []

    def eject(self, stage: Stage) -> None:
        file = self._file(stage.ctx)
        if stage.exists(file):
            stage.delete(file)

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._file(ctx)])


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # the same in TOML


TARGETS: tuple[Target, ...] = (Wallpaper(),)
