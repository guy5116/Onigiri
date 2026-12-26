"""fastfetch, and fetch with its spinning logo.

fastfetch has no includes, so your own config is repainted: every fixed colour in it is translated to the theme, comments
and layout stay. Translating colours again and again would make them drift, so a comment block at the end of the file keeps
the colours (and any part a theme replaced) as they were. Every theme starts from those, and `onigiri eject` puts them back.

fetch reads its settings from top to bottom and the last one wins, so there a marked block at the end is enough.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.errors import ConflictError, TargetError
from onigiri.schema import Field
from onigiri.stage import Stage
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.targets.shell import Look, from_index, repaint
from onigiri.theme import Theme


# ---- JSON with comments, just enough to know where every value starts and ends
@dataclass(frozen=True)
class Node:
    start: int
    end: int
    value: dict[str, Node] | list[Node] | None  # None: a string, number, true, false or null

    def get(self, *path: str) -> Node | None:
        node: Node | None = self
        for key in path:
            node = node.value.get(key) if node and isinstance(node.value, dict) else None
        return node


_SPACE = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.S)
_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')
_ATOM = re.compile(r"[-+.\w]+")


def parse_jsonc(text: str) -> Node:
    """Raises ValueError with a line number if this is not JSON with comments."""

    def fail(at: int, what: str) -> ValueError:
        return ValueError(f"line {text.count(chr(10), 0, at) + 1}: {what}")

    def skip(at: int) -> int:
        return _SPACE.match(text, at).end()

    def string(at: int) -> int:
        match = _STRING.match(text, at)
        if not match:
            raise fail(at, "a text in quotes is expected here")
        return match.end()

    def value(at: int) -> Node:
        opening = text[at:at + 1]
        if opening == '"':
            return Node(at, string(at), None)
        if opening not in ("{", "["):
            match = _ATOM.match(text, at)
            if not match:
                raise fail(at, "a value is missing")
            return Node(at, match.end(), None)
        named, unnamed = {}, []
        closing = "}" if opening == "{" else "]"
        here = skip(at + 1)
        while text[here:here + 1] != closing:
            name = ""
            if opening == "{":
                end = string(here)
                name = json.loads(text[here:end], strict=False)
                here = skip(end)
                if text[here:here + 1] != ":":
                    raise fail(here, "a colon is missing")
                here = skip(here + 1)
            node = value(here)
            named[name] = node
            unnamed.append(node)
            here = skip(node.end)
            if text[here:here + 1] == ",":
                here = skip(here + 1)
            elif text[here:here + 1] != closing:
                raise fail(here, f"a comma or {closing} is missing")
        return Node(at, here + 1, named if opening == "{" else unnamed)

    try:
        root = value(skip(0))
    except RecursionError:
        raise ValueError("it is nested far too deeply") from None
    rest = skip(root.end)
    if rest != len(text):
        raise fail(rest, "there is something after the end")
    if not isinstance(root.value, dict):
        raise fail(root.start, "it does not start with {")
    return root


# ---- colours inside it. Only fixed ones: names and the 16 terminal colours follow the terminal by themselves.
_SGR = re.compile(r"(?<!\d)[34]8;(?:2;\d{1,3};\d{1,3};\d{1,3}|5;\d{1,3})(?!\d)")
_SHORT = r"#[0-9a-fA-F]{6}|#[0-9a-fA-F]{3}|@\d{1,3}"
_INLINE = re.compile(rf"(?<=\{{#)(?:{_SHORT})(?=\}})")
_WHOLE = re.compile(rf"(?<=^\")(?:{_SHORT})(?=\"$)")
_STATES = {"green": "green", "yellow": "yellow", "red": "error"}


def _to_hex(code: str) -> str | None:
    """The colour behind '38;2;1;2;3', '48;5;200', '#abc' or '@200', or None if it is not a fixed colour."""
    if code.startswith("#"):
        return c.normalize(code)
    numbers = [int(n) for n in code.lstrip("@").split(";")]
    if len(numbers) == 5:
        return c.from_rgb(*numbers[2:]) if max(numbers[2:]) < 256 else None
    return from_index(numbers[-1])


@dataclass(frozen=True)
class Spot:
    """One colour in the file."""

    start: int
    end: int
    color: str
    role: str  # the state it stands for ("green", "yellow", "error"), if the setting tells


def find_colors(text: str, root: Node) -> list[Spot]:
    def strings(node: Node, path: tuple[str, ...]) -> Iterator[tuple[Node, tuple[str, ...]]]:
        if isinstance(node.value, dict):
            for key, child in node.value.items():
                yield from strings(child, (*path, key))
        elif isinstance(node.value, list):
            for child in node.value:
                yield from strings(child, path)
        elif text[node.start] == '"':
            yield node, path

    spots = []
    for node, path in strings(root, ()):
        raw = text[node.start:node.end]
        is_color = "color" in path[-2:] or path[-1:] and path[-1].endswith("Color")
        role = _STATES.get(path[-1], "") if len(path) > 2 and path[-3] in ("percent", "temp") and path[-2] == "color" else ""
        for pattern in (_SGR, _INLINE, *([_WHOLE] if is_color else [])):
            for match in pattern.finditer(raw):
                color = _to_hex(match.group())
                if color:
                    spots.append(Spot(node.start + match.start(), node.start + match.end(), color, role))
    return sorted(spots, key=lambda spot: spot.start)


def _swap(text: str, spots: Sequence[Spot], new: Sequence[str]) -> str:
    for spot, code in reversed(list(zip(spots, new))):
        text = text[:spot.start] + code + text[spot.end:]
    return text


def _like(old: str, color: str) -> str:
    """A colour in the way of writing that the old one had."""
    return c.sgr(color, background=old.startswith("4")) if old[0] in "34" else color


# ---- the memory at the end of the file
@dataclass
class Memory:
    were: list[str] = field(default_factory=list)  # colour codes as they stood in the file
    are: list[str] = field(default_factory=list)  # what we made of them
    # path, fingerprint of our text, the text before (None: there was no such setting)
    parts: list[tuple[tuple[str, ...], str, str | None]] = field(default_factory=list)


_BLOCK = "fastfetch"
_PART = re.compile(r"// ([\w.]+) \[([0-9a-f]{12})\] (was|is new)$")


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _short(code: str) -> str:
    """f2f2f2 for 38;2;242;242;242, to keep the block small. Unusual spellings stay as they are."""
    color = _to_hex(code)
    return c.bare(color) if color and c.sgr(color) == code else code


def _long(code: str) -> str:
    return c.sgr(code) if re.fullmatch(r"[0-9a-f]{6}", code) else code


def write_memory(memory: Memory) -> str:
    lines = ["// What was here before, so that it can be put back. Everything above is still yours to edit."]
    for title, codes in (("colours were", memory.were), ("colours are", memory.are)):
        short = [_short(code) for code in codes]
        lines += [f"// {title}: {' '.join(short[i:i + 14])}" for i in range(0, len(short), 14)]
    for path, fingerprint, before in memory.parts:
        lines.append(f"// {'.'.join(path)} [{fingerprint}] {'is new' if before is None else 'was'}")
        lines += [f"//| {line}" for line in (before or "").split("\n")] if before is not None else []
    return "\n".join(lines)


def read_memory(block: str) -> Memory:
    memory = Memory()
    for line in block.split("\n"):
        part = _PART.match(line)
        if line.startswith("// colours were: "):
            memory.were += map(_long, line.split()[3:])
        elif line.startswith("// colours are: "):
            memory.are += map(_long, line.split()[3:])
        elif part:
            memory.parts.append((tuple(part[1].split(".")), part[2], None if part[3] == "is new" else ""))
        elif line.startswith("//| ") and memory.parts and memory.parts[-1][2] is not None:
            path, fingerprint, before = memory.parts[-1]
            memory.parts[-1] = path, fingerprint, f"{before}\n{line[4:]}"
    memory.parts = [(path, mark, before[1:] if before else before) for path, mark, before in memory.parts]
    return memory


def _new_line(path: tuple[str, ...], raw: str) -> str:
    return f'\n{"  " * len(path)}"{path[-1]}": {raw},'


def put(text: str, path: tuple[str, ...], raw: str) -> tuple[str, str | None]:
    """Give a setting a new value. Returns the text and the old value; None if the setting had to be added."""
    root = parse_jsonc(text)
    node = root.get(*path)
    if node:
        return text[:node.start] + raw + text[node.end:], text[node.start:node.end]
    parent = root.get(*path[:-1])
    return text[:parent.start + 1] + _new_line(path, raw) + text[parent.start + 1:], None


def restore(text: str, memory: Memory) -> str:
    """The file as it would be without us. What you changed since stays the way you made it."""
    for path, fingerprint, before in reversed(memory.parts):
        root = parse_jsonc(text)
        node = root.get(*path)
        if not node or _fingerprint(text[node.start:node.end]) != fingerprint:
            continue
        if before is not None:
            text = text[:node.start] + before + text[node.end:]
            continue
        start, line = root.get(*path[:-1]).start + 1, _new_line(path, text[node.start:node.end])
        if text.startswith(line, start):
            text = text[:start] + text[start + len(line):]
    spots = find_colors(text, parse_jsonc(text))
    now = [text[spot.start:spot.end] for spot in spots]
    before = list(now)
    if len(memory.were) == len(memory.are):
        for ours, theirs, size in difflib.SequenceMatcher(None, memory.are, now, autojunk=False).get_matching_blocks():
            before[theirs:theirs + size] = memory.were[ours:ours + size]
    return _swap(text, spots, before)


# ---- what a theme can put into it
_FIRST_LINES = f"// {HEADER}\n"
_SCHEMA = "https://github.com/fastfetch-cli/fastfetch/raw/dev/doc/json_schema.json"
_IMAGE_WIDTH = 34


def _pretty(value: dict | list) -> str:
    """One line per entry, the way people write these files."""
    one = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731
    if isinstance(value, dict):
        return "{\n" + ",\n".join(f"    {one(key)}: {one(entry)}" for key, entry in value.items()) + "\n  }"
    return "[\n" + ",\n".join(f"    {one(entry)}" for entry in value) + "\n  ]"


def _logo_colors(look: Look) -> dict[str, str]:
    """Most logos use two or three colours, the first for the largest part."""
    return {"1": c.sgr(look.accent), "2": c.sgr(c.mix(look.accent, look.text, 0.55)), "3": c.sgr(look.muted)}


def _display(look: Look, layout: str, separator: str | None) -> dict:
    line = c.sgr(look.theme["colors.border"])
    key = {"compact": {"type": "icon", "width": 4}, "full": {"type": "both", "width": 18}, "boxes": {"width": 16}}[layout]
    return {
        "separator": "" if separator is None else separator,
        "key": key,
        "color": {"keys": c.sgr(look.lead), "title": f"1;{c.sgr(look.lead)}", "output": c.sgr(look.subtext), "separator": line},
        "percent": {"type": 3, "color": {name: c.sgr(getattr(look, role)) for name, role in _STATES.items()}},
        "bar": {"width": 12, "char": {"elapsed": "━", "total": "─"}, "border": None,
                "color": {"elapsed": c.sgr(look.accent), "total": line}},
    }


def _modules(look: Look, layout: str) -> list:
    line = c.sgr(look.theme["colors.border"])
    title = {"type": "title", "format": f"{{#1;{c.sgr(look.lead)}}}{{user-name}}{{#{c.sgr(look.muted)}}}@"
                                        f"{{#1;{c.sgr(look.text)}}}{{host-name}}"}
    dots = {"type": "colors", "symbol": "circle"}
    system = {"type": "os", "format": "{pretty-name}"}
    if layout == "compact":
        return [title, system, "kernel", "wm", "shell", "uptime", {"type": "memory", "format": "{used} / {total}"}, "break", dots]
    disk, battery = {"type": "disk", "key": "Disk", "folders": "/"}, {"type": "battery", "key": "Battery"}
    if layout == "full":
        rule = {"type": "separator", "string": "─", "outputColor": line}
        return [title, rule, system, "host", "kernel", "uptime", "packages", "wm", "shell", "terminal", "terminalfont", rule,
                "cpu", "gpu", "memory", "swap", disk, battery, rule, dots]

    def box(name: str, *modules: tuple[str, str] | tuple[str, str, dict]) -> list[dict]:
        rows = [{"type": kind, "key": f"{{#{line}}}│{{#keys}} {{icon}} {label}", **(more[0] if more else {})}
                for kind, label, *more in modules]
        top = f"{{#{line}}}╭─ {{#1;{c.sgr(look.text)}}}{name}{{#{line}}} {'─' * (36 - len(name))}"
        return [{"type": "custom", "format": top}, *rows, {"type": "custom", "format": f"{{#{line}}}╰{'─' * 39}"}]

    return [title,
            *box("System", ("os", "OS", {"format": "{pretty-name}"}), ("kernel", "Kernel"), ("packages", "Packages"),
                 ("uptime", "Uptime")),
            *box("Desktop", ("wm", "Desktop"), ("terminal", "Terminal"), ("shell", "Shell"), ("terminalfont", "Font")),
            *box("Machine", ("cpu", "CPU"), ("gpu", "GPU"), ("memory", "Memory"), ("disk", "Disk", {"folders": "/"}),
                 ("battery", "Battery")),
            dots]


class Fastfetch(Target):
    id = "fastfetch"
    name = "fastfetch"
    section = "fastfetch"
    summary = "Colours of your fastfetch config, and its logo and layout if the theme says so."
    fields = (
        Field("fastfetch.layout", "enum", "Layout", "What is shown. Your own list comes back when a theme does not set this.",
              choices=("compact", "full", "boxes")),
        Field("fastfetch.logo", "enum", "Logo", "auto: your system's logo. small: a smaller one. image: the picture below.",
              choices=("auto", "small", "none", "image")),
        Field("fastfetch.logo_image", "path", "Logo picture",
              "For Logo: image. Full path of a picture. Shown in kitty and Ghostty."),
        Field("fastfetch.logo_width", "int", "Width of the picture", min=8, max=100, unit="columns"),
        Field("fastfetch.separator", "line", "Separator", "Text between a name and its value.", advanced=True),
    )

    def _folder(self, ctx: Ctx) -> Path:
        return ctx.config / "fastfetch"

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has("fastfetch") else "fastfetch is not installed"

    # ---- which files
    def _configs(self, stage: Stage, *, notes: bool = False) -> list[Path]:
        """The usual config, those that your shell starts fastfetch with, for example inside kitty only, and any we changed."""
        ctx = stage.ctx
        found = [self._folder(ctx) / "config.jsonc"]
        for script in (ctx.config / "fish/config.fish", ctx.config / "fish/functions/fastfetch.fish",
                       ctx.config / "fish/functions/fish_greeting.fish", ctx.home / ".bashrc", ctx.home / ".zshrc",
                       ctx.config / "zsh/.zshrc"):
            data = stage.read_bytes(script) or b""
            for name in re.findall(r"^[^#\n]*\bfastfetch\b[^#\n]*?\s(?:-c|--config)[ =]+[\"']?([^\s\"';|&)]+)",
                                   data.decode("utf-8", "replace"), re.M):
                path = self._resolve(stage, name)
                if path is None:
                    if notes and name != "none":
                        stage.notes.append(f"{ctx.tilde(script)} starts fastfetch with {name}. That is not in "
                                           f"{ctx.tilde(self._folder(ctx))}, so it keeps its look.")
                elif path not in found:
                    found.append(path)
        mark = f"// >>> onigiri {_BLOCK}".encode()
        found += [path for path in sorted(self._folder(ctx).rglob("*.jsonc"))
                  if path not in found and path.is_file() and mark in (stage.read_bytes(path) or b"")]
        return found

    def _resolve(self, stage: Stage, name: str) -> Path | None:
        name = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/)", lambda _: str(stage.ctx.home), name)
        name = re.sub(r"^(\$XDG_CONFIG_HOME|\$\{XDG_CONFIG_HOME\})(?=/)", lambda _: str(stage.ctx.config), name)
        folder = self._folder(stage.ctx)
        for candidate in (folder / name, folder / f"{name}.jsonc"):
            if ".." not in candidate.parts and candidate.is_relative_to(folder) and candidate.suffix == ".jsonc" \
                    and stage.exists(candidate):
                return candidate
        return None

    # ---- one file
    def _without_us(self, stage: Stage, path: Path) -> str:
        """Take the memory block out and undo what it describes. Returns the text."""
        block = stage.get_block(path, _BLOCK)
        try:
            if block is not None:
                stage.remove_block(path, _BLOCK)
                stage.write(path, restore(stage.read(path) or "", read_memory(block)))
            text = stage.read(path) or ""
            parse_jsonc(text)
        except ValueError as error:
            raise TargetError(f"{stage.ctx.tilde(path)} has a mistake in {error}", "Fix it, then try again.") from None
        return text

    def _repaint(self, stage: Stage, path: Path, look: Look, logo: dict | None) -> None:
        text = self._without_us(stage, path)
        spots = find_colors(text, parse_jsonc(text))
        were = [text[spot.start:spot.end] for spot in spots]
        colors = repaint([spot.color for spot in spots], look, [spot.role for spot in spots])
        memory = Memory(were, [_like(old, color) for old, color in zip(were, colors)])
        text = _swap(text, spots, memory.are)
        for where, raw in self._parts(text, look, logo):
            text, before = put(text, where, raw)
            memory.parts.append((where, _fingerprint(raw), before))
        stage.write(path, text)
        if memory.were or memory.parts:
            stage.set_block(path, _BLOCK, write_memory(memory), comment="//")

    def _parts(self, text: str, look: Look, logo: dict | None) -> list[tuple[tuple[str, ...], str]]:
        """Settings to replace or add, besides the colours that are there."""
        layout, separator = look.theme["fastfetch.layout"], look.theme["fastfetch.separator"]
        parts = [(("logo",), _pretty(logo))] if logo else []
        if layout:
            return [*parts, (("display",), _pretty(_display(look, layout, separator))),
                    (("modules",), _pretty(_modules(look, layout)))]
        colors = {"keys": c.sgr(look.lead), "title": c.sgr(look.lead)}
        display = parse_jsonc(text).get("display")
        if not display or not isinstance(display.value, dict):
            own = {"color": colors} if separator is None else {"separator": separator, "color": colors}
            return [*parts, (("display",), _pretty(own))]
        if "color" not in display.value:
            parts.append((("display", "color"), json.dumps(colors)))
        if separator is not None:
            parts.append((("display", "separator"), json.dumps(separator, ensure_ascii=False)))
        return parts

    def _logo(self, look: Look, stage: Stage) -> dict | None:
        kind = look.theme["fastfetch.logo"]
        padding = {"top": 1, "left": 2, "right": 4}
        if kind in ("auto", "small"):
            return {"type": kind, "color": _logo_colors(look), "padding": padding}
        if kind == "none":
            return {"type": "none"}
        if kind == "image":
            value = look.theme["fastfetch.logo_image"]
            if not value:
                stage.notes.append("fastfetch: the theme asks for a picture but names none. Set fastfetch.logo_image.")
                return None
            path = Path(value).expanduser()
            path = path if path.is_absolute() else (look.theme.folder or Path("/")) / path
            if not path.is_file() or re.search(r"[*?\[]", str(path)):
                stage.notes.append(f"fastfetch: cannot use {stage.ctx.tilde(path)} as the logo. The picture must exist, "
                                   "and its name must not contain * ? or [")
                return None
            return {"type": self._image_type(stage.ctx, path), "source": str(path),
                    "width": look.theme["fastfetch.logo_width"] or _IMAGE_WIDTH, "padding": padding}
        return None

    def _image_type(self, ctx: Ctx, path: Path) -> str:
        if ctx.has("kitty", "ghostty"):
            return "kitty-direct" if path.suffix.lower() == ".png" else "kitty"  # only PNG needs no conversion
        return "sixel" if ctx.has("foot") else "chafa"

    # ---- the target
    def render(self, theme: Theme, stage: Stage) -> None:
        look = Look(theme)
        logo = self._logo(look, stage)
        main, *others = self._configs(stage, notes=True)
        text = stage.read(main)
        if text is None or not text.strip() or text.startswith(_FIRST_LINES):
            stage.write(main, self._new(look, logo))
        else:
            self._repaint(stage, main, look, logo)
        for path in others:
            before = stage.read_bytes(path) or b""
            try:
                self._repaint(stage, path, look, logo)
            except (TargetError, ConflictError) as error:  # not worth stopping for, the main config is fine
                stage.write(path, before)
                stage.notes.append(f"{error.message}. It keeps its look.")

    def _new(self, look: Look, logo: dict | None) -> str:
        """A config for people who have none. fastfetch shows nothing without a list of modules, so there is one."""
        layout = look.theme["fastfetch.layout"] or "full"
        parts = {"logo": logo or {"type": "auto", "color": _logo_colors(look), "padding": {"top": 1, "left": 2, "right": 4}},
                 "display": _display(look, layout, look.theme["fastfetch.separator"]), "modules": _modules(look, layout)}
        body = ",\n".join(f'  "{name}": {_pretty(value)}' for name, value in parts.items())
        return f'{_FIRST_LINES}{{\n  "$schema": "{_SCHEMA}",\n{body}\n}}\n'

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        problems = []
        for path in self._configs(stage):
            mistake = self._mistake(stage.ctx, stage.read_bytes(path))
            if not mistake:
                continue
            name = stage.ctx.tilde(path)
            before = Stage(stage.ctx).read_bytes(path)
            if before and self._mistake(stage.ctx, before):
                problems.append(Problem(self.id, f"{name} already has a mistake: {mistake}",
                                        "It gets the new colours, but fastfetch needs that fixed.", fatal=False))
            else:
                problems.append(Problem(self.id, f"fastfetch does not accept the new {name}: {mistake}"))
        return problems

    def _mistake(self, ctx: Ctx, data: bytes | None) -> str:
        """What fastfetch says about a config. No modules and no logo, so nothing that is named in it gets started."""
        if data is None:
            return ""
        with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
            path = Path(folder) / "check.jsonc"
            path.write_bytes(data)
            result = ctx.runner.run(["fastfetch", "--config", path, "--logo", "none", "--structure", "break"], effect=False)
        if result.ok or 124 <= result.code <= 127:
            return ""
        return (result.err.strip() or result.out.strip() or "no reason given").splitlines()[0].replace(str(path), "it")[:300]

    def eject(self, stage: Stage) -> None:
        for path in self._configs(stage):
            text = stage.read(path)
            if text and text.startswith(_FIRST_LINES):
                stage.delete(path)
            elif text and stage.get_block(path, _BLOCK) is not None:
                try:
                    self._without_us(stage, path)
                except TargetError as error:  # our lines are out by now; one broken file must not hold up all other apps
                    stage.notes.append(f"{error.message}, so it keeps the colours of the theme. The backup has the old ones.")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._folder(ctx)])


# ---- fetch
_FETCH_LISTS = ("os host kernel uptime packages shell display wm theme icons font cursor terminal cpu gpu memory swap disk ip "
                "battery locale --- colors").split()
_LIGHTS = ("top-left", "top-right", "top", "left", "right", "front", "bottom-left", "bottom-right")


class Fetch(Target):
    id = "fetch"
    name = "fetch"
    section = "fetch"
    summary = "Colours of fetch and its spinning logo, and how it spins."
    fields = (
        Field("fetch.label", "color", "Labels", "Names in front of the values.", lambda r: r("colors.accent")),
        Field("fetch.logo", "color", "Logo", "Works together with your own ~/.config/fetch/logo.txt.",
              lambda r: r("colors.text")),
        Field("fetch.logo_shade", "color", "Darker part of the logo", "Likewise.", lambda r: r("colors.subtext")),
        Field("fetch.speed", "float", "Speed", "1 is normal, 0 stands still.", min=0, max=10),
        Field("fetch.spin", "enum", "Spins around", choices=("x", "y", "xy")),
        Field("fetch.shading", "enum", "Drawn with", "ascii: letters and signs. blocks and sextants are finer.",
              choices=("ascii", "blocks", "sextants")),
        Field("fetch.light", "enum", "Light from", choices=_LIGHTS),
        Field("fetch.size", "float", "Size", "1 is normal.", min=0.3, max=4),
        Field("fetch.box", "bool", "Box around the text",
              "If you start fetch with --box, for example through an alias, that wins."),
    )

    def _config(self, ctx: Ctx) -> Path:
        return ctx.config / "fetch/config"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("fetch"):
            return "fetch is not installed"
        if self._config(ctx).parent.is_dir():
            return None
        version = ctx.runner.run(["fetch", "--version"], effect=False, timeout=3)  # other programs have this name too
        return None if re.match(r"fetch \d", version.out) else "the fetch that is installed is not the one with the spinning logo"

    def render(self, theme: Theme, stage: Stage) -> None:
        config = self._config(stage.ctx)
        if stage.read(config) is None:  # with a config, fetch shows only what is listed there
            stage.write(config, "\n".join(_FETCH_LISTS) + "\n")
        look = Look(theme)
        # The logo colours only apply to a logo.txt; fetch's own logos bring their colours from the terminal.
        lines = [f"label_color={self._label(look, look.fit(theme['fetch.label']))}",
                 f"logo_inner={c.sgr(look.fit(theme['fetch.logo'], 3))}",
                 f"logo_outer={c.sgr(look.fit(theme['fetch.logo_shade'], 2))}"]
        for name, key in (("shading_mode", "shading"), ("light", "light"), ("spin", "spin"), ("speed", "speed"), ("size", "size"),
                          ("box", "box")):
            value = theme[f"fetch.{key}"]
            if isinstance(value, bool):
                value = int(value)
            if value is not None:
                lines.append(f"{name}={value:g}" if isinstance(value, float) else f"{name}={value}")
        stage.set_block(config, "fetch", "\n".join(lines), comment="#")

    def _label(self, look: Look, color: str) -> str:
        """fetch cuts this value off after 15 characters. If the colour is longer than that, take the nearest that fits."""
        if len(c.sgr(color)) <= 15:
            return c.sgr(color)
        if color in look.theme.ansi:
            return f"38;5;{look.theme.ansi.index(color)}"
        near = {f"38;5;{i}": from_index(i) for i in range(16, 256)}
        for i in range(3):
            less = c.from_rgb(*(min(v, 99) if i == k else v for k, v in enumerate(c.rgb(color))))
            near[c.sgr(less)] = less
        return min(near, key=lambda code: sum((a - b) ** 2 for a, b in zip(c.oklab(near[code]), c.oklab(color))))

    def eject(self, stage: Stage) -> None:
        config = self._config(stage.ctx)
        if stage.remove_block(config, "fetch") and (stage.read(config) or "").split() == _FETCH_LISTS:
            stage.delete(config)

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._config(ctx).parent])


TARGETS: tuple[Target, ...] = (Fastfetch(), Fetch())
