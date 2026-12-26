"""Terminal apps: btop, cava, yazi, micro, Neovim, tmux, Zellij, bat and Zathura.

They all draw on the terminal's own background, so a see-through terminal stays see-through. The helpers at the top are
also used by notifications.py and claude.py.
"""

from __future__ import annotations

import json
import os
import re
import signal
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.errors import TargetError
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets import noctalia
from onigiri.targets.base import HEADER, Sources, Target
from onigiri.targets.terminals import stay_below
from onigiri.theme import Theme


# ---- colours
_WEAKER = 0.8  # of the contrast of a text may be left on a tinted ground


def tint(base: str, color: str, amount: float, *texts: str, ratio: float = 4.5) -> str:
    """The base with a hint of a colour, weak enough that these texts stay readable on it."""
    wanted = [(text, min(ratio, _WEAKER * c.contrast(text, base))) for text in texts]
    start = c.adjust(base, lightness=max(0.0, 0.13 - c.oklch(base)[0]))  # a hint on top of pure black would stay invisible
    while amount > 0.02:
        mixed = c.mix(start, color, amount)
        if all(c.contrast(text, mixed) >= need for text, need in wanted):
            return mixed
        amount *= 0.85
    return c.normalize(base)


def palette(theme: Theme) -> SimpleNamespace:
    """The theme's colours for programs that live inside the terminal.

    `fg` is for text on `bg`. `text` is the same for surfaces and tinted grounds: with a pale text colour, a little stronger.
    The others can be read on `bg` and on `surface`; on anything else they have to be made to fit.
    """
    bg, fg = theme["terminal.background"], theme["terminal.foreground"]
    text = c.ensure_contrast(fg, bg, 4.5 / _WEAKER)

    def step(key: str, amount: float) -> str:  # a terminal with its own background needs its own surfaces
        return tint(bg, *((theme[key], 1) if bg == theme["colors.background"] else (fg, amount)), text)

    p = SimpleNamespace(bg=bg, fg=fg, text=text, surface=step("colors.surface", 0.06), overlay=step("colors.overlay", 0.12),
                        border=step("colors.border", 0.24))
    for name in ("muted", "subtext", "accent", "secondary", "success", "warning", "error", "info"):
        setattr(p, name, theme.readable(f"colors.{name}", bg, p.surface))
    for i, name in enumerate(("red", "green", "yellow", "blue", "magenta", "cyan"), 1):
        setattr(p, name, theme.readable(f"terminal.color{i}", bg, p.surface))
    p.on_accent = c.text_on(p.accent, theme["colors.accent_text"], bg, fg)
    return p


# ---- running programs
def running(ctx: Ctx, name: str, listens_to: int | None = None) -> list[int]:
    """Your own processes of this program, if asked only those that handle a signal (it would end all others)."""
    found: list[int] = []
    if ctx.sandbox:
        return found
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            status = dict(line.split(":\t", 1) for line in (folder / "status").read_text().splitlines() if ":\t" in line)
            try:
                program = Path(os.readlink(folder / "exe")).name.removesuffix(" (deleted)")
            except PermissionError:  # programs with extra rights, such as btop, hide their path even from you
                program = status["Name"]
            mine = status["Uid"].split()[0] == str(os.getuid())
            if mine and program == name and (listens_to is None or int(status["SigCgt"], 16) >> (listens_to - 1) & 1):
                found.append(int(folder.name))
        except (OSError, KeyError, ValueError):  # it ended while we looked
            continue
    return found


def poke(ctx: Ctx, name: str, sig: signal.Signals) -> None:
    for pid in running(ctx, name, sig):
        ctx.runner.run(["kill", f"-{sig.name.removeprefix('SIG')}", str(pid)])


# ---- single values in files that have no includes
class Before:
    """What a config said before a value in it was replaced, so that eject can put back exactly that.

    Kept in ~/.config/onigiri/before/<target>.json, as the text that was in the file. None: it was not set.
    """

    _WORD = re.compile(r""""(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[^\s"'{}\[\],;=#]+""")

    def __init__(self, stage: Stage, target: str):
        self.stage = stage
        self.path = self.file(stage.ctx, target)
        try:
            values = json.loads(stage.read(self.path) or "{}")
        except ValueError:
            values = {}
        self.values: dict[str, str | None] = {
            k: v for k, v in values.items() if v is None or isinstance(v, str)} if isinstance(values, dict) else {}

    @staticmethod
    def file(ctx: Ctx, target: str) -> Path:
        return ctx.own_config / "before" / f"{target}.json"

    def word(self, key: str) -> str | None:
        """A value that is one text in quotes, or one plain word. This file may come from an imported backup, and anything
        else would put lines of somebody else's into the config."""
        value = self.values.get(key)
        return value if value and self._WORD.fullmatch(value) else None

    def save(self) -> None:
        self.stage.write(self.path, json.dumps(self.values, indent=2, ensure_ascii=False, sort_keys=True) + "\n")

    def forget(self) -> None:
        if self.stage.exists(self.path):
            self.stage.delete(self.path)


def newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def write_or_delete(stage: Stage, path: Path, text: str) -> None:
    """Files that hold nothing any more were created by us."""
    if text.strip():
        stage.write(path, text)
    else:
        stage.delete(path)


_JSON_TOKEN = re.compile(r"""//[^\n]*|/\*.*?\*/  # comments
    |"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'      # text
    |[{}\[\]:,]|[^\s{}\[\]:,"'/]+|\S            # brackets, words, anything else""", re.S | re.X)


@dataclass(frozen=True)
class Member:
    key: str
    start: int
    value: int
    end: int


def json_members(text: str) -> list[Member]:
    """Where the entries of the outermost JSON object are, so that one can be changed without touching the others.

    Understands comments and unquoted keys too, which some apps allow. Raises ValueError if it is no object.
    """
    tokens = [m for m in _JSON_TOKEN.finditer(text) if not m[0].startswith(("//", "/*"))]
    found: list[Member] = []
    try:
        if tokens[0][0] != "{":
            raise ValueError("not a JSON object")
        i = 1
        while tokens[i][0] != "}":
            key = tokens[i]
            if key[0] in "{[]:," or tokens[i + 1][0] != ":":
                raise ValueError("expected a name and a colon")
            last, depth = i + 2, 0
            while True:
                depth += (tokens[last][0] in ("{", "[")) - (tokens[last][0] in ("}", "]"))
                if depth <= 0:
                    break
                last += 1
            name = json.loads(key[0]) if key[0][0] == '"' else key[0].strip("'")
            found.append(Member(name, key.start(), tokens[i + 2].start(), tokens[last].end()))
            i = last + 1
            if tokens[i][0] == ",":
                i += 1
            elif tokens[i][0] != "}":
                raise ValueError("expected a comma")
    except IndexError:
        raise ValueError("the file ends too early") from None
    return found


def json_get(text: str, key: str) -> str | None:
    """The value as it is written in the file. The last one counts if a name is there twice."""
    return next((text[m.value:m.end] for m in reversed(json_members(text)) if m.key == key), None)


def json_set(text: str, key: str, raw: str | None, indent: str = "  ") -> str:
    """Replace one value, or add or (None) remove the entry. Everything else keeps its bytes."""
    if not text.strip():
        nl = newline(text)
        return text if raw is None else f"{{{nl}{indent}{json.dumps(key)}: {raw}{nl}}}{nl}"
    members = json_members(text)
    mine = [i for i, m in enumerate(members) if m.key == key]
    if raw is None:
        for i in reversed(mine):
            if i + 1 < len(members):
                text = text[:members[i].start] + text[members[i + 1].start:]
            elif i:
                text = text[:members[i - 1].end] + text[members[i].end:]
            else:
                text = "{}" + newline(text)
        return text
    if mine:
        return text[:members[mine[-1]].value] + raw + text[members[mine[-1]].end:]
    entry = f"{json.dumps(key)}: {raw}"
    if not members:
        nl, start = newline(text), text.index("{") + 1
        return f"{text[:start]}{nl}{indent}{entry}{nl}{text[text.rindex('}'):]}"
    first = members[0].start
    gap = re.search(r"\s*\Z", text[:first])[0] or " "
    return f"{text[:first]}{entry},{gap}{text[first:]}"


# ---- targets
class App(Target):
    """A program named like its target, with its configs in ~/.config/<id>."""

    section = "apps"
    command = ""
    one_theme = False  # its config picks a single theme, so a template of Noctalia and ours would take turns

    def folder(self, ctx: Ctx) -> Path:
        return ctx.config / self.id

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has(self.command or self.id):
            return f"{self.name} is not installed"
        return noctalia.does_itself(ctx, self.id, self.name) if self.one_theme else None


class NamedTheme(App):
    """Programs that pick a theme file by name with one line in a config without includes, such as `theme "ink"`."""

    config = ""  # the config, in the app's folder
    own = ""  # our theme file, in the app's folder
    line = re.compile("")  # finds the setting; group 1 is its value
    chosen = ""  # the line that selects our theme

    def theme_file(self, theme: Theme) -> str:
        raise NotImplementedError

    def render(self, theme: Theme, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        stage.write(folder / self.own, self.theme_file(theme))
        text = stage.read(folder / self.config) or ""
        before, match = Before(stage, self.id), self.line.search(text)
        if match and "onigiri" == match[1].strip('"'):
            return
        before.values["theme"] = match[1] if match else None
        before.save()
        if match:
            text = text[:match.start(1)] + '"onigiri"' + text[match.end(1):]
        else:
            nl = newline(text)
            text += ("" if not text or text.endswith("\n") else nl) + self.chosen + nl
        stage.write(folder / self.config, text)

    def eject(self, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        text = stage.read(folder / self.config) or ""
        before, match = Before(stage, self.id), self.line.search(text)
        if match and "onigiri" == match[1].strip('"'):
            old = before.word("theme")
            if old is None:
                start, end = text.rfind("\n", 0, match.start()) + 1, text.find("\n", match.end())
                text = text[:start] + (text[end + 1:] if end >= 0 else "")
            else:
                text = text[:match.start(1)] + old + text[match.end(1):]
            write_or_delete(stage, folder / self.config, text)
        before.forget()
        if stage.exists(folder / self.own):
            stage.delete(folder / self.own)

    def sources(self, ctx: Ctx) -> Sources:
        folder = self.folder(ctx)
        return Sources([folder / self.config, (folder / self.own).parent, Before.file(ctx, self.id)])


class Btop(NamedTheme):
    id = "btop"
    name = "btop"
    summary = "Colours of the boxes, graphs and process list."
    one_theme = True
    config = "btop.conf"
    own = "themes/onigiri.theme"
    line = re.compile(r'^[ \t]*color_theme[ \t]*=[ \t]*("[^"\n]*"|[^\s"]+)', re.M)
    chosen = 'color_theme = "onigiri"'

    def theme_file(self, theme: Theme) -> str:
        p = palette(theme)

        def ramp(name: str, start: str, mid: str, end: str) -> str:
            return f'theme[{name}_start]="{start}"\ntheme[{name}_mid]="{mid}"\ntheme[{name}_end]="{end}"\n'

        def shades(name: str, color: str) -> str:
            return ramp(name, c.mix(p.bg, color, 0.45), c.mix(p.bg, color, 0.75), color)

        alarm = (p.success, p.warning, p.error)
        return f"""# {HEADER}

# The terminal's own background shows through
theme[main_bg]=""
theme[main_fg]="{p.fg}"
theme[title]="{p.fg}"
theme[hi_fg]="{p.accent}"
theme[selected_bg]="{p.accent}"
theme[selected_fg]="{p.on_accent}"
theme[inactive_fg]="{p.muted}"
theme[graph_text]="{p.subtext}"
theme[meter_bg]="{p.overlay}"
theme[proc_misc]="{p.subtext}"

# Paused and followed processes
theme[proc_pause_bg]="{p.error}"
theme[proc_follow_bg]="{p.info}"
theme[proc_banner_bg]="{p.accent}"
theme[proc_banner_fg]="{p.bg}"
theme[followed_bg]="{p.info}"
theme[followed_fg]="{p.bg}"

# Box outlines
theme[cpu_box]="{p.border}"
theme[mem_box]="{p.border}"
theme[net_box]="{p.border}"
theme[proc_box]="{p.border}"
theme[div_line]="{p.border}"

# Calm, busy, trouble
{ramp("temp", *alarm)}
{ramp("cpu", *alarm)}
{ramp("used", *alarm)}
{ramp("process", *alarm)}
# Faint to full
{shades("free", p.success)}
{shades("cached", p.cyan)}
{shades("available", p.warning)}
{shades("download", p.info)}
{shades("upload", p.secondary)}"""

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        # Needed, not only nice: when btop quits, it writes the theme it knows back into btop.conf
        poke(ctx, "btop", signal.SIGUSR2)
        return []


class Zellij(NamedTheme):
    id = "zellij"
    name = "Zellij"
    summary = "Colours of the tab bar, frames and menus."
    config = "config.kdl"
    own = "themes/onigiri.kdl"
    line = re.compile(r'^theme[ \t]+("[^"\n]*")', re.M)
    chosen = 'theme "onigiri"'

    def render(self, theme: Theme, stage: Stage) -> None:
        super().render(theme, stage)
        path = self.folder(stage.ctx) / self.config
        if len(set(re.findall(r"^theme_(dark|light)\b", stage.read(path) or "", re.M))) == 2:
            stage.notes.append(f"Zellij keeps using theme_dark and theme_light. Remove them from {stage.ctx.tilde(path)} "
                               "to see Onigiri's colours.")

    def theme_file(self, theme: Theme) -> str:
        p = palette(theme)
        hints = (p.warning, p.cyan, p.success, p.magenta)  # emphasis_0 to emphasis_3

        def part(name: str, base: str, background: str, emphasis: Iterable[str] = hints) -> str:
            lines = [f"base {json.dumps(base)}", f"background {json.dumps(background)}"]
            lines += [f'emphasis_{i} "{c.ensure_contrast(color, background)}"' for i, color in enumerate(emphasis)]
            return f"        {name} {{\n" + "".join(f"            {line}\n" for line in lines) + "        }\n"

        selected = tint(p.bg, p.fg, 0.18, p.text)
        parts = [part("text_unselected", p.fg, p.bg), part("text_selected", p.text, selected),
                 part("ribbon_unselected", p.text, p.overlay), part("ribbon_selected", p.on_accent, p.accent),
                 part("table_title", p.accent, p.bg), part("table_cell_unselected", p.fg, p.bg),
                 part("table_cell_selected", p.text, selected), part("list_unselected", p.fg, p.bg),
                 part("list_selected", p.text, selected), part("frame_unselected", p.muted, p.bg),
                 part("frame_selected", p.accent, p.bg), part("frame_highlight", p.warning, p.bg),
                 part("exit_code_success", p.success, p.bg), part("exit_code_error", p.error, p.bg)]
        people = (p.accent, p.blue, p.green, p.yellow, p.magenta, p.cyan, p.red, p.secondary, p.info, p.warning)
        players = "".join(f'            player_{i} "{color}"\n' for i, color in enumerate(people, 1))
        return (f"// {HEADER}\n\nthemes {{\n    onigiri {{\n{''.join(parts)}"
                f"        multiplayer_user_colors {{\n{players}        }}\n    }}\n}}\n")


class Cava(App):
    id = "cava"
    name = "cava"
    summary = "The colours of the bars, quiet to loud."
    one_theme = True

    def render(self, theme: Theme, stage: Stage) -> None:
        p, path = palette(theme), self.folder(stage.ctx) / "config"
        quiet = c.mix(p.bg, p.fg, 0.3)
        ramp = [c.mix(quiet, p.accent, i / 6) for i in range(7)]
        ramp.append(c.adjust(p.accent, lightness=0.08 if theme.dark else -0.08))  # cava 1.0 shows only the first seven
        lines = ["[color]", "theme = 'none'", "gradient = 1"]
        lines += [f"gradient_color_{i} = '{color}'" for i, color in enumerate(ramp, 1)]
        # Only for people who use them: sideways colours, and a background of their own
        own = (stage.read(path) or "").replace(stage.get_block(path, "colors") or "\0", "")
        if re.search(r"^[ \t]*horizontal_gradient[ \t]*=[ \t]*'?1", own, re.M):
            lines += [f"horizontal_gradient_color_{i} = '{color}'" for i, color in enumerate(ramp, 1)]
        if re.search(r"^[ \t]*background[ \t]*=[ \t]*'#", own, re.M):
            lines.append(f"background = '{p.bg}'")
        stage.set_block(path, "colors", "\n".join(lines), comment="#")

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        poke(ctx, "cava", signal.SIGUSR1)
        return []

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "config", "colors")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx) / "config"])


class Yazi(App):
    id = "yazi"
    name = "Yazi"
    summary = "A flavor for the file manager."
    restart = "Open Yazi windows keep the old colours until you reopen them."
    one_theme = True

    _TABLE = re.compile(r"^[ \t]*\[[ \t]*flavor[ \t]*\][^\n]*\n?", re.M)
    _NEXT = re.compile(r"^[ \t]*\[", re.M)

    def _own(self, ctx: Ctx) -> Path:
        return self.folder(ctx) / "flavors/onigiri.yazi/flavor.toml"

    @staticmethod
    def _line(key: str) -> re.Pattern[str]:
        return re.compile(rf"""^[ \t]*{key}[ \t]*=[ \t]*("[^"\n]*"|'[^'\n]*')[^\n]*\n?""", re.M)

    def _table(self, text: str) -> tuple[int, int] | None:
        """Where the lines of the [flavor] table are."""
        head = self._TABLE.search(text)
        if not head:
            return None
        end = self._NEXT.search(text, head.end())
        return head.end(), end.start() if end else len(text)

    def _check(self, stage: Stage, path: Path, text: str) -> dict:
        try:
            flavor = tomllib.loads(text).get("flavor", {})
        except (tomllib.TOMLDecodeError, RecursionError) as error:
            raise TargetError(f"{stage.ctx.tilde(path)} is not valid: {error}",
                              "Fix it, or leave Yazi out with --skip yazi.") from None
        return flavor if isinstance(flavor, dict) else {}

    def render(self, theme: Theme, stage: Stage) -> None:
        path = self.folder(stage.ctx) / "theme.toml"
        stage.write(self._own(stage.ctx), self._flavor(theme))
        text = stage.read(path) or ""
        now = self._check(stage, path, text)
        if stage.get_block(path, "flavor") is not None or not self._table(text) and not now:
            stage.set_block(path, "flavor", '[flavor]\ndark  = "onigiri"\nlight = "onigiri"', comment="#")
            return
        before = Before(stage, self.id)
        for key in ("dark", "light"):
            if now.get(key) == "onigiri":
                continue
            span = self._table(text)
            if not span:
                break
            match = self._line(key).search(text, *span)
            before.values[key] = match[1] if match else None
            if match:
                text = text[:match.start(1)] + '"onigiri"' + text[match.end(1):]
            else:
                nl = newline(text)
                head = text[:span[0]] if text[:span[0]].endswith("\n") else text[:span[0]] + nl
                text = f'{head}{key} = "onigiri"{nl}{text[span[0]:]}'
            before.save()
        now = self._check(stage, path, text)
        if now.get("dark") != "onigiri" or now.get("light") != "onigiri":
            raise TargetError(f"the flavor in {stage.ctx.tilde(path)} is written in a way Onigiri does not understand",
                              "Write it as a [flavor] table with one line each for dark and light.")
        stage.write(path, text)

    def eject(self, stage: Stage) -> None:
        path, before = self.folder(stage.ctx) / "theme.toml", Before(stage, self.id)
        stage.remove_block(path, "flavor")
        text = stage.read(path) or ""
        for key in ("light", "dark"):
            span = self._table(text)
            match = self._line(key).search(text, *span) if span else None
            if match and match[1].strip("\"'") == "onigiri":
                old = before.word(key)
                text = (text[:match.start()] + text[match.end():] if old is None
                        else text[:match.start(1)] + old + text[match.end(1):])
        if text:
            stage.write(path, text)
        before.forget()
        if stage.exists(self._own(stage.ctx)):
            stage.delete(self._own(stage.ctx))

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx), Before.file(ctx, self.id)])

    def _flavor(self, theme: Theme) -> str:
        p = palette(theme)

        def pill(color: str) -> str:
            return f'{{ fg = "{c.text_on(color, p.bg, p.fg)}", bg = "{color}", bold = true }}'

        def alt(color: str) -> str:
            return f'{{ fg = "{c.ensure_contrast(color, p.overlay)}", bg = "{p.overlay}" }}'

        hovered = tint(p.bg, p.fg, 0.16, p.text)
        orphan = tint(p.bg, p.error, 0.45, p.text)
        archives = "zip,rar,7z*,tar,gzip,xz,zstd,bzip*,lzma,compress,archive,cpio,arj,xar,ms-cab*"
        return f"""# {HEADER}
# No background is set, so the terminal's own shows through.

[mgr]
cwd = {{ fg = "{p.accent}", bold = true }}

find_keyword  = {{ fg = "{p.accent}", bold = true, underline = true }}
find_position = {{ fg = "{p.secondary}", bg = "reset", bold = true, italic = true }}

symlink_target = {{ fg = "{p.cyan}", italic = true }}

marker_copied   = {{ fg = "{p.success}", bg = "{p.success}" }}
marker_cut      = {{ fg = "{p.error}", bg = "{p.error}" }}
marker_marked   = {{ fg = "{p.info}", bg = "{p.info}" }}
marker_selected = {{ fg = "{p.accent}", bg = "{p.accent}" }}

count_copied   = {pill(p.success)}
count_cut      = {pill(p.error)}
count_selected = {pill(p.accent)}

border_style = {{ fg = "{p.border}" }}

[tabs]
active   = {pill(p.accent)}
inactive = {{ fg = "{p.text}", bg = "{p.overlay}" }}

[mode]
normal_main = {pill(p.accent)}
normal_alt  = {alt(p.accent)}
select_main = {pill(p.secondary)}
select_alt  = {alt(p.secondary)}
unset_main  = {pill(p.warning)}
unset_alt   = {alt(p.warning)}

[indicator]
parent  = {{ fg = "{p.text}", bg = "{p.overlay}" }}
current = {{ fg = "{p.text}", bg = "{hovered}", bold = true }}
preview = {{ underline = true }}

[status]
perm_sep   = {{ fg = "{p.muted}" }}
perm_type  = {{ fg = "{p.info}" }}
perm_read  = {{ fg = "{p.warning}" }}
perm_write = {{ fg = "{p.error}" }}
perm_exec  = {{ fg = "{p.success}" }}

progress_label  = {{ fg = "{c.fit(p.text, p.surface, p.border)}", bold = true }}
progress_normal = {{ fg = "{p.border}", bg = "{p.surface}" }}
progress_error  = {{ fg = "{p.error}", bg = "{p.surface}" }}

[which]
border          = {{ fg = "{p.border}" }}
cand            = {{ fg = "{p.accent}", bold = true }}
rest            = {{ fg = "{p.muted}" }}
desc            = {{ fg = "{p.fg}" }}
separator_style = {{ fg = "{p.muted}" }}

[confirm]
border  = {{ fg = "{p.accent}" }}
title   = {{ fg = "{p.accent}", bold = true }}
list    = {{ fg = "{p.subtext}" }}
btn_yes = {pill(p.accent)}
btn_no  = {{ fg = "{p.subtext}" }}

[spot]
border   = {{ fg = "{p.border}" }}
title    = {{ fg = "{p.accent}", bold = true }}
tbl_col  = {{ fg = "{p.info}" }}
tbl_cell = {pill(p.accent)}

[notify]
title_info  = {{ fg = "{p.info}" }}
title_warn  = {{ fg = "{p.warning}" }}
title_error = {{ fg = "{p.error}" }}

[pick]
border   = {{ fg = "{p.border}" }}
active   = {{ fg = "{p.accent}", bold = true }}
inactive = {{ fg = "{p.subtext}" }}

[input]
border   = {{ fg = "{p.accent}" }}
title    = {{ fg = "{p.accent}", bold = true }}
value    = {{ fg = "{p.fg}" }}
selected = {{ reversed = true }}

[cmp]
border   = {{ fg = "{p.border}" }}
active   = {pill(p.accent)}
inactive = {{ fg = "{p.subtext}" }}

[tasks]
border  = {{ fg = "{p.border}" }}
title   = {{ fg = "{p.accent}", bold = true }}
hovered = {{ fg = "{p.accent}", bold = true, underline = true }}

[help]
border  = {{ fg = "{p.border}" }}
chord   = {{ fg = "{p.accent}", bold = true }}
action  = {{ fg = "{p.subtext}" }}
hovered = {{ fg = "{p.text}", bg = "{p.overlay}", bold = true }}

[filetype]
rules = [
	# Pictures, sound and video, archives, documents
	{{ mime = "**/image/*", fg = "{p.magenta}" }},
	{{ mime = "**/{{audio,video}}/*", fg = "{p.cyan}" }},
	{{ mime = "**/application/{{{archives}}}", fg = "{p.yellow}" }},
	{{ mime = "**/application/{{pdf,doc,rtf}}", fg = "{p.secondary}" }},
	# Not there (yet), broken links, programs
	{{ mime = "vfs/{{absent,stale}}", fg = "{p.muted}" }},
	{{ url = "*", is = "orphan", fg = "{p.text}", bg = "{orphan}" }},
	{{ url = "*", is = "exec", fg = "{p.success}" }},
	{{ url = "*", is = "dummy", fg = "{p.text}", bg = "{orphan}" }},
	{{ url = "*/", is = "dummy", fg = "{p.text}", bg = "{orphan}" }},
	# Folders, everything else
	{{ url = "*/", fg = "{p.accent}", bold = true }},
	{{ url = "*", fg = "{p.fg}" }},
]
"""


class Micro(App):
    id = "micro"
    name = "micro"
    summary = "Editor colours and syntax highlighting."
    restart = "Open micro windows keep the old colours until you reopen them."
    one_theme = True

    def render(self, theme: Theme, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        settings = folder / "settings.json"
        text = stage.read(settings) or ""
        try:
            now = json_get(text, "colorscheme") if text.strip() else None
            if now is None or now.strip("\"'") != "onigiri":
                before = Before(stage, self.id)
                before.values["colorscheme"] = now
                before.save()
                text = json_set(text, "colorscheme", '"onigiri"', "    ")
                if json_get(text, "colorscheme") != '"onigiri"':
                    raise ValueError("could not set the colorscheme")
                stage.write(settings, text)
        except ValueError as error:
            raise TargetError(f"{stage.ctx.tilde(settings)} is not valid: {error}",
                              "Fix it, or leave micro out with --skip micro.") from None
        stage.write(folder / "colorschemes/onigiri.micro", self._scheme(theme))

    def eject(self, stage: Stage) -> None:
        folder, before = self.folder(stage.ctx), Before(stage, self.id)
        settings, own = folder / "settings.json", folder / "colorschemes/onigiri.micro"
        text = stage.read(settings) or ""
        try:
            if text.strip() and (json_get(text, "colorscheme") or "").strip("\"'") == "onigiri":
                text = json_set(text, "colorscheme", before.word("colorscheme"))
                write_or_delete(stage, settings, text if json_members(text) else "")
        except ValueError:
            stage.notes.append(f"{stage.ctx.tilde(settings)} is damaged and was left as it is.")
        before.forget()
        if stage.exists(own):
            stage.delete(own)

    def sources(self, ctx: Ctx) -> Sources:
        folder = self.folder(ctx)
        return Sources([folder / "settings.json", folder / "bindings.json", folder / "init.lua", folder / "colorschemes",
                        Before.file(ctx, self.id)])

    def _scheme(self, theme: Theme) -> str:
        p = palette(theme)
        line, column = tint(p.bg, p.fg, 0.07, p.text), tint(p.bg, p.fg, 0.04, p.text)
        found = tint(p.bg, p.accent, 0.35, p.text)
        return f"""# {HEADER}
# `default` has no background, so the terminal's own shows through.

color-link default "{p.fg}"
color-link comment "italic {p.muted}"

color-link identifier "{p.accent}"
color-link identifier.class "{p.blue}"
color-link identifier.var "{p.fg}"
color-link identifier.macro "{p.cyan}"

color-link constant "{p.yellow}"
color-link constant.string "{p.green}"
color-link constant.string.url "underline {p.blue}"
color-link constant.specialChar "{p.cyan}"

color-link statement "{p.magenta}"
color-link symbol "{p.subtext}"
color-link symbol.tag "{p.red}"
color-link type "{p.blue}"
color-link type.keyword "{p.magenta}"
color-link preproc "{p.cyan}"
color-link preproc.shebang "italic {p.muted}"
color-link special "{p.cyan}"
color-link underlined "underline {p.blue}"
color-link error "bold {p.error}"
color-link todo "bold {p.on_accent},{p.accent}"

# Around the text
color-link selection "{theme['terminal.selection_fg']},{theme['terminal.selection_bg']}"
color-link statusline "{p.on_accent},{p.accent}"
color-link statusline.inactive "{p.text},{p.overlay}"
color-link statusline.suggestions "{p.text},{p.overlay}"
color-link tabbar "{p.text},{p.surface}"
color-link tabbar.active "bold {p.on_accent},{p.accent}"
color-link divider "{p.border}"
color-link scrollbar "{p.border}"
color-link message "{p.fg}"
color-link error-message "bold {c.text_on(p.error, p.bg, p.fg)},{p.error}"

color-link line-number "{p.muted}"
color-link current-line-number "bold {p.accent}"
color-link cursor-line "{line}"
color-link color-column "{column}"
color-link indent-char "{p.border}"
color-link match-brace "bold {c.ensure_contrast(p.accent, p.overlay)},{p.overlay}"
color-link hlsearch "{p.text},{found}"
color-link tab-error "{p.error}"
color-link trailingws "{p.error}"

# Changes and problems
color-link diff-added "{p.success}"
color-link diff-modified "{p.warning}"
color-link diff-deleted "{p.error}"
color-link gutter-info "{p.info}"
color-link gutter-warning "{p.warning}"
color-link gutter-error "{p.error}"
"""


class Neovim(App):
    """Two files of our own and no change to init.lua: Neovim reads after/plugin last, also with lazy.nvim."""

    id = "neovim"
    name = "Neovim"
    command = "nvim"
    summary = "A colorscheme for code, diagnostics and common plugins."
    restart = "Open Neovim windows keep the old colours until you reopen them or type :colorscheme onigiri"

    def folder(self, ctx: Ctx) -> Path:
        return ctx.config / "nvim"

    def _files(self, ctx: Ctx) -> tuple[Path, Path]:
        return self.folder(ctx) / "colors/onigiri.lua", self.folder(ctx) / "after/plugin/onigiri.lua"

    def render(self, theme: Theme, stage: Stage) -> None:
        scheme, hook = self._files(stage.ctx)
        stage.write(scheme, self._scheme(theme))
        stage.write(hook, f"""-- {HEADER}
-- Picks Onigiri's colorscheme after your own config has run. To keep yours, put this into init.lua:
--   vim.g.onigiri = false
if vim.g.onigiri ~= false then
  pcall(vim.cmd.colorscheme, "onigiri")
end
""")

    def eject(self, stage: Stage) -> None:
        for path in self._files(stage.ctx):
            if stage.exists(path):
                stage.delete(path)

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx)])

    def _scheme(self, theme: Theme) -> str:
        p = palette(theme)
        sel, delete = tint(p.bg, p.fg, 0.2, p.text), tint(p.bg, p.error, 0.18, p.text)
        roles = {**vars(p), "sel": sel, "accent_on_sel": c.ensure_contrast(p.accent, sel), "line": tint(p.bg, p.fg, 0.06, p.text),
                 "search": tint(p.bg, p.accent, 0.35, p.text), "word": tint(p.bg, p.info, 0.25, p.text),
                 "add": tint(p.bg, p.success, 0.18, p.text), "change": tint(p.bg, p.info, 0.15, p.text),
                 "change_word": tint(p.bg, p.info, 0.35, p.text), "delete": delete, "deleted": c.ensure_contrast(p.error, delete)}
        colors = "\n".join(f'  {name} = "{color}",' for name, color in roles.items())
        terminal = ", ".join(f'"{color}"' for color in theme.ansi)
        return (_NEOVIM.replace("@HEADER@", HEADER).replace("@MODE@", theme.mode)
                .replace("@COLORS@", colors).replace("@TERMINAL@", terminal))


_NEOVIM = """-- @HEADER@
-- Floating windows are solid; the text itself sits on the terminal's own background.

vim.cmd("highlight clear")
vim.g.colors_name = nil
vim.o.background = "@MODE@"
if vim.env.TERM ~= "linux" then
  vim.o.termguicolors = true
end

local c = {
@COLORS@
}
local none = vim.g.neovide and c.bg or "NONE"

local groups = {
  -- Editor
  Normal = { fg = c.fg, bg = none },
  NormalNC = { fg = c.fg, bg = none },
  NormalFloat = { fg = c.text, bg = c.surface },
  FloatBorder = { fg = c.border, bg = c.surface },
  FloatTitle = { fg = c.accent, bg = c.surface, bold = true },
  FloatFooter = { fg = c.muted, bg = c.surface },
  WinSeparator = { fg = c.border },
  Cursor = { fg = c.on_accent, bg = c.accent },
  CursorLine = { bg = c.line },
  CursorColumn = { bg = c.line },
  ColorColumn = { bg = c.line },
  LineNr = { fg = c.muted },
  CursorLineNr = { fg = c.accent, bold = true },
  SignColumn = { fg = c.muted },
  FoldColumn = { fg = c.muted },
  Folded = { fg = c.subtext, bg = c.surface },
  EndOfBuffer = { fg = c.border },
  NonText = { fg = c.border },
  Whitespace = { fg = c.border },
  SpecialKey = { fg = c.muted },
  Conceal = { fg = c.muted },
  Visual = { bg = c.sel },
  Search = { fg = c.text, bg = c.search },
  CurSearch = { fg = c.on_accent, bg = c.accent, bold = true },
  IncSearch = { link = "CurSearch" },
  Substitute = { link = "CurSearch" },
  MatchParen = { fg = c.accent_on_sel, bg = c.sel, bold = true },
  Pmenu = { fg = c.text, bg = c.surface },
  PmenuSel = { fg = c.text, bg = c.sel, bold = true },
  PmenuSbar = { bg = c.surface },
  PmenuThumb = { bg = c.border },
  PmenuMatch = { fg = c.accent, bold = true },
  PmenuMatchSel = { fg = c.accent_on_sel, bold = true },
  StatusLine = { fg = c.text, bg = c.surface },
  StatusLineNC = { fg = c.subtext, bg = c.surface },
  TabLine = { fg = c.subtext, bg = c.surface },
  TabLineFill = { bg = none },
  TabLineSel = { fg = c.on_accent, bg = c.accent, bold = true },
  WinBar = { fg = c.subtext },
  WinBarNC = { fg = c.muted },
  Title = { fg = c.accent, bold = true },
  Directory = { fg = c.blue },
  QuickFixLine = { bg = c.sel },
  ErrorMsg = { fg = c.error },
  WarningMsg = { fg = c.warning },
  MoreMsg = { fg = c.success },
  ModeMsg = { fg = c.subtext },
  Question = { fg = c.info },
  SpellBad = { sp = c.error, undercurl = true },
  SpellCap = { sp = c.warning, undercurl = true },
  SpellLocal = { sp = c.info, undercurl = true },
  SpellRare = { sp = c.magenta, undercurl = true },

  -- Changes
  DiffAdd = { bg = c.add },
  DiffChange = { bg = c.change },
  DiffDelete = { fg = c.deleted, bg = c.delete },
  DiffText = { fg = c.text, bg = c.change_word },
  Added = { fg = c.success },
  Changed = { fg = c.info },
  Removed = { fg = c.error },

  -- Code
  Comment = { fg = c.muted, italic = true },
  Constant = { fg = c.yellow },
  String = { fg = c.green },
  Character = { fg = c.green },
  Number = { fg = c.yellow },
  Boolean = { fg = c.yellow },
  Identifier = { fg = c.fg },
  Function = { fg = c.accent },
  Statement = { fg = c.magenta },
  Keyword = { fg = c.magenta },
  Operator = { fg = c.subtext },
  Exception = { fg = c.red },
  PreProc = { fg = c.cyan },
  Type = { fg = c.blue },
  Special = { fg = c.cyan },
  Tag = { fg = c.red },
  Delimiter = { fg = c.subtext },
  Underlined = { fg = c.blue, underline = true },
  Bold = { bold = true },
  Italic = { italic = true },
  Todo = { fg = c.on_accent, bg = c.accent, bold = true },
  Error = { fg = c.error },

  -- Treesitter
  ["@variable"] = { fg = c.fg },
  ["@variable.builtin"] = { fg = c.red, italic = true },
  ["@variable.parameter"] = { fg = c.fg, italic = true },
  ["@variable.member"] = { fg = c.subtext },
  ["@property"] = { fg = c.subtext },
  ["@constant"] = { fg = c.yellow },
  ["@constant.builtin"] = { fg = c.yellow },
  ["@constant.macro"] = { fg = c.cyan },
  ["@module"] = { fg = c.blue },
  ["@label"] = { fg = c.cyan },
  ["@string.documentation"] = { fg = c.muted, italic = true },
  ["@string.regexp"] = { fg = c.cyan },
  ["@string.escape"] = { fg = c.cyan },
  ["@string.special.url"] = { fg = c.blue, underline = true },
  ["@type.builtin"] = { fg = c.blue, italic = true },
  ["@attribute"] = { fg = c.cyan },
  ["@function.builtin"] = { fg = c.accent, italic = true },
  ["@function.macro"] = { fg = c.cyan },
  ["@constructor"] = { fg = c.blue },
  ["@keyword"] = { fg = c.magenta },
  ["@keyword.import"] = { fg = c.cyan },
  ["@keyword.return"] = { fg = c.red },
  ["@keyword.exception"] = { fg = c.red },
  ["@keyword.operator"] = { fg = c.magenta },
  ["@punctuation.special"] = { fg = c.cyan },
  ["@comment.documentation"] = { fg = c.muted, italic = true },
  ["@comment.error"] = { fg = c.error, bold = true },
  ["@comment.warning"] = { fg = c.warning, bold = true },
  ["@comment.note"] = { fg = c.info, bold = true },
  ["@markup.heading"] = { fg = c.accent, bold = true },
  ["@markup.heading.2"] = { fg = c.blue, bold = true },
  ["@markup.heading.3"] = { fg = c.green, bold = true },
  ["@markup.strong"] = { bold = true },
  ["@markup.italic"] = { italic = true },
  ["@markup.strikethrough"] = { strikethrough = true },
  ["@markup.quote"] = { fg = c.subtext, italic = true },
  ["@markup.link"] = { fg = c.blue },
  ["@markup.link.url"] = { fg = c.blue, underline = true },
  ["@markup.raw"] = { fg = c.green },
  ["@markup.list"] = { fg = c.accent },
  ["@tag"] = { fg = c.red },
  ["@tag.builtin"] = { fg = c.red },
  ["@tag.attribute"] = { fg = c.yellow },
  ["@tag.delimiter"] = { fg = c.muted },
  ["@diff.plus"] = { link = "Added" },
  ["@diff.minus"] = { link = "Removed" },
  ["@diff.delta"] = { link = "Changed" },

  -- Language servers. Variables stay with treesitter, which knows more about them
  ["@lsp.type.variable"] = {},
  ["@lsp.type.comment"] = {},
  ["@lsp.type.enumMember"] = { link = "@constant" },
  ["@lsp.type.macro"] = { link = "@function.macro" },
  ["@lsp.type.namespace"] = { link = "@module" },
  ["@lsp.type.parameter"] = { link = "@variable.parameter" },
  ["@lsp.type.property"] = { link = "@property" },
  ["@lsp.typemod.function.defaultLibrary"] = { link = "@function.builtin" },
  ["@lsp.typemod.variable.defaultLibrary"] = { link = "@variable.builtin" },
  LspReferenceText = { bg = c.word },
  LspReferenceRead = { bg = c.word },
  LspReferenceWrite = { bg = c.word, underline = true },
  LspInlayHint = { fg = c.muted, italic = true },
  LspCodeLens = { fg = c.muted, italic = true },
  LspSignatureActiveParameter = { fg = c.accent, bold = true },

  -- Problems
  DiagnosticError = { fg = c.error },
  DiagnosticWarn = { fg = c.warning },
  DiagnosticInfo = { fg = c.info },
  DiagnosticHint = { fg = c.cyan },
  DiagnosticOk = { fg = c.success },
  DiagnosticUnderlineError = { sp = c.error, undercurl = true },
  DiagnosticUnderlineWarn = { sp = c.warning, undercurl = true },
  DiagnosticUnderlineInfo = { sp = c.info, undercurl = true },
  DiagnosticUnderlineHint = { sp = c.cyan, undercurl = true },
  DiagnosticUnnecessary = { fg = c.muted },
  DiagnosticDeprecated = { strikethrough = true },

  -- Plugins. Most others use the groups above
  TelescopeNormal = { link = "NormalFloat" },
  TelescopeBorder = { link = "FloatBorder" },
  TelescopeTitle = { link = "FloatTitle" },
  TelescopePromptPrefix = { fg = c.accent, bg = c.surface },
  TelescopeSelection = { link = "PmenuSel" },
  TelescopeMatching = { fg = c.accent, bold = true },
  FzfLuaNormal = { link = "NormalFloat" },
  FzfLuaBorder = { link = "FloatBorder" },
  SnacksPickerMatch = { fg = c.accent, bold = true },
  SnacksPickerDir = { fg = c.muted },
  SnacksIndent = { fg = c.overlay },
  SnacksIndentScope = { fg = c.accent },
  SnacksDashboardHeader = { fg = c.accent },
  SnacksDashboardKey = { fg = c.accent, bold = true },
  SnacksDashboardIcon = { fg = c.blue },
  SnacksDashboardDesc = { fg = c.fg },
  SnacksDashboardFooter = { fg = c.muted },
  CmpItemAbbr = { fg = c.fg },
  CmpItemAbbrDeprecated = { fg = c.muted, strikethrough = true },
  CmpItemAbbrMatch = { fg = c.accent, bold = true },
  CmpItemAbbrMatchFuzzy = { fg = c.accent },
  CmpItemMenu = { fg = c.muted },
  CmpItemKind = { fg = c.blue },
  CmpItemKindFunction = { fg = c.accent },
  CmpItemKindMethod = { fg = c.accent },
  CmpItemKindVariable = { fg = c.fg },
  CmpItemKindKeyword = { fg = c.magenta },
  CmpItemKindText = { fg = c.subtext },
  CmpItemKindSnippet = { fg = c.green },
  BlinkCmpLabelMatch = { fg = c.accent, bold = true },
  BlinkCmpKind = { fg = c.blue },
  BlinkCmpMenuBorder = { link = "FloatBorder" },
  BlinkCmpDocBorder = { link = "FloatBorder" },
  GitSignsAdd = { fg = c.success },
  GitSignsChange = { fg = c.info },
  GitSignsDelete = { fg = c.error },
  GitSignsCurrentLineBlame = { fg = c.muted, italic = true },
  NeoTreeNormal = { fg = c.fg, bg = none },
  NeoTreeNormalNC = { fg = c.fg, bg = none },
  NeoTreeRootName = { fg = c.accent, bold = true },
  NeoTreeGitModified = { fg = c.info },
  NeoTreeGitUntracked = { fg = c.success },
  NvimTreeNormal = { fg = c.fg, bg = none },
  NvimTreeRootFolder = { fg = c.accent, bold = true },
  WhichKey = { fg = c.accent, bold = true },
  WhichKeyGroup = { fg = c.blue },
  WhichKeyDesc = { fg = c.fg },
  WhichKeySeparator = { fg = c.muted },
  IblIndent = { fg = c.overlay },
  IblScope = { fg = c.accent },
  FlashLabel = { fg = c.on_accent, bg = c.accent, bold = true },
  LazyButtonActive = { fg = c.on_accent, bg = c.accent, bold = true },
  LazyH1 = { fg = c.on_accent, bg = c.accent, bold = true },
  MasonHeader = { fg = c.on_accent, bg = c.accent, bold = true },
  MasonHighlight = { fg = c.accent },
  NotifyBackground = { bg = c.bg },
  MiniStatuslineModeNormal = { fg = c.on_accent, bg = c.accent, bold = true },
}

for name, style in pairs(groups) do
  vim.api.nvim_set_hl(0, name, style)
end

-- The built-in terminal
for i, color in ipairs({ @TERMINAL@ }) do
  vim.g["terminal_color_" .. (i - 1)] = color
end

vim.g.colors_name = "onigiri"
"""


class Tmux(App):
    id = "tmux"
    name = "tmux"
    summary = "Status bar, borders and copy mode."

    def _config(self, ctx: Ctx, stage: Stage | None = None) -> Path:
        """The one that tmux reads."""
        old = ctx.home / ".tmux.conf"
        return old if (stage.exists(old) if stage else old.exists()) else self.folder(ctx) / "tmux.conf"

    def _own(self, ctx: Ctx) -> Path:
        return self.folder(ctx) / "onigiri.conf"

    def render(self, theme: Theme, stage: Stage) -> None:
        p, own = palette(theme), self._own(stage.ctx)
        stage.write(own, f"""# {HEADER}
# -q: older versions of tmux skip what they do not know.

# Status bar
set -gq status-style "fg={p.text},bg={p.surface}"
set -gq window-status-style "fg={p.text},bg={p.surface}"
set -gq window-status-current-style "fg={p.on_accent},bg={p.accent},bold"
set -gq window-status-activity-style "fg={p.warning},bg={p.surface}"
set -gq window-status-bell-style "fg={p.error},bg={p.surface},bold"

# Panes
set -gq pane-border-style "fg={p.border}"
set -gq pane-active-border-style "fg={p.accent}"
set -gq display-panes-colour "{p.muted}"
set -gq display-panes-active-colour "{p.accent}"
set -gq clock-mode-colour "{p.accent}"

# Messages, menus, selected and found text
set -gq message-style "fg={p.text},bg={p.overlay}"
set -gq message-command-style "fg={p.text},bg={p.overlay}"
set -gq menu-style "fg={p.text},bg={p.surface}"
set -gq menu-selected-style "fg={p.on_accent},bg={p.accent}"
set -gq menu-border-style "fg={p.border},bg={p.surface}"
set -gq popup-border-style "fg={p.border}"
set -gq mode-style "fg={theme['terminal.selection_fg']},bg={theme['terminal.selection_bg']}"
set -gq copy-mode-match-style "fg={p.text},bg={tint(p.bg, p.accent, 0.35, p.text)}"
set -gq copy-mode-current-match-style "fg={p.on_accent},bg={p.accent}"
""")
        config = self._config(stage.ctx, stage)
        stay_below(stage, config, "colors", r"^source-file .*/themes/noctalia\.conf")
        stage.set_block(config, "colors", f'source-file -q "{stage.ctx.tilde(own)}"', comment="#")

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        if not running(ctx, "tmux"):
            return []
        own = self._own(ctx)
        if own.exists() and ctx.runner.run(["tmux", "source-file", str(own)]).ok:
            return []
        return ["Running tmux sessions keep the old colours until tmux is restarted."]

    def eject(self, stage: Stage) -> None:
        for path in (stage.ctx.home / ".tmux.conf", self.folder(stage.ctx) / "tmux.conf"):
            stage.remove_block(path, "colors")
        if stage.exists(self._own(stage.ctx)):
            stage.delete(self._own(stage.ctx))

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([ctx.home / ".tmux.conf", self.folder(ctx) / "tmux.conf", self._own(ctx)])


class Bat(App):
    """bat can use the terminal's 16 colours, which are themed already."""

    id = "bat"
    name = "bat"
    summary = "Highlights code with the terminal's own colours."
    one_theme = True

    def render(self, theme: Theme, stage: Stage) -> None:
        stage.set_block(self.folder(stage.ctx) / "config", "colors", '--theme="ansi"', comment="#")

    def eject(self, stage: Stage) -> None:
        stage.remove_block(self.folder(stage.ctx) / "config", "colors")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx) / "config"])


class Zathura(App):
    id = "zathura"
    name = "Zathura"
    summary = "Colours around documents, and for recoloured pages (Ctrl+R)."
    restart = "Open Zathura windows keep the old colours until you reopen them."

    def render(self, theme: Theme, stage: Stage) -> None:
        folder, bg, fg = self.folder(stage.ctx), theme["colors.background"], theme["colors.text"]
        accent, on_accent = theme["colors.accent"], theme["colors.accent_text"]
        surface = tint(bg, theme["colors.surface"], 1, fg)
        text = theme.readable("colors.text", surface)

        def see_through(color: str) -> str:
            return "rgba({},{},{},0.4)".format(*c.rgb(color))

        def bar(name: str, color: str) -> str:
            return f'set {name}-bg "{color}"\nset {name}-fg "{c.text_on(color, bg, fg)}"'

        stage.write(folder / "onigiri", f"""# {HEADER}

set default-bg "{bg}"
set default-fg "{fg}"
set statusbar-bg "{surface}"
set statusbar-fg "{text}"
set inputbar-bg "{surface}"
set inputbar-fg "{text}"

{bar("notification", surface)}
{bar("notification-error", theme["colors.error"])}
{bar("notification-warning", theme["colors.warning"])}

set completion-bg "{surface}"
set completion-fg "{text}"
set completion-group-bg "{bg}"
set completion-group-fg "{fg}"
set completion-highlight-bg "{accent}"
set completion-highlight-fg "{on_accent}"

set index-bg "{bg}"
set index-fg "{fg}"
set index-active-bg "{accent}"
set index-active-fg "{on_accent}"

set highlight-color "{see_through(theme["colors.warning"])}"
set highlight-active-color "{see_through(accent)}"

# Pages keep their own colours until you press Ctrl+R
set recolor-lightcolor "{bg}"
set recolor-darkcolor "{fg}"
set render-loading-bg "{bg}"
set render-loading-fg "{fg}"
""")
        stage.set_block(folder / "zathurarc", "colors", "include onigiri", comment="#")

    def eject(self, stage: Stage) -> None:
        folder = self.folder(stage.ctx)
        stage.remove_block(folder / "zathurarc", "colors")
        if stage.exists(folder / "onigiri"):
            stage.delete(folder / "onigiri")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self.folder(ctx) / "zathurarc", self.folder(ctx) / "onigiri"])


TARGETS: tuple[Target, ...] = (Btop(), Cava(), Yazi(), Micro(), Neovim(), Tmux(), Zellij(), Bat(), Zathura())
