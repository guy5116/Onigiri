"""Shell colours and prompts: fish, bash and zsh, Tide, Starship, ripgrep.

fish, bash and zsh get a file of our own, read at the end of their config so that it wins. Tide keeps its look in fish
universal variables; what was there before is written down, so that it can be put back. Starship and ripgrep have no
includes, but both let a later part of the same file win, so marked blocks are enough.
"""

from __future__ import annotations

import json
import re
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.errors import TargetError
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets import noctalia
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.theme import Theme


class Look:
    """A theme's colours the way terminal programs use them: as text, readable on the terminal background."""

    def __init__(self, theme: Theme):
        self.theme = theme
        self.background: str = theme["terminal.background"]
        self.dark = c.is_dark(self.background)
        on = lambda key: theme.readable(key, self.background)  # noqa: E731
        self.text = on("terminal.foreground")
        self.subtext, self.muted, self.error, self.accent = map(on, ("colors.subtext", "colors.muted", "colors.error",
                                                                     "colors.accent"))
        self.red, self.green, self.yellow, self.blue, self.magenta, self.cyan = (on(f"terminal.color{i}") for i in range(1, 7))
        # With a red accent, commands and the prompt would look like errors. The text colour stands out instead.
        self.lead = self.text if _similar(self.accent, self.error) else self.accent

    def fit(self, color: str, ratio: float = 4.5) -> str:
        return c.ensure_contrast(color, self.background, ratio)

    def ink(self, *backgrounds: str) -> str:
        """Text that is readable on all of these. The theme's own two colours are preferred to black and white."""
        def worst(color: str) -> float:
            return min(c.contrast(color, b) for b in backgrounds)

        own = max(self.background, self.text, key=worst)
        return own if worst(own) >= 4.5 else max(own, "#000000", "#ffffff", key=worst)


def _similar(a: str, b: str) -> bool:
    return sum((x - y) ** 2 for x, y in zip(c.oklab(a), c.oklab(b))) ** 0.5 < 0.085


def find_greys(colors: Iterable[str]) -> set[str]:
    """The colours of a design that are meant as shades between its text and background.

    Many palettes tint them: the greys of Catppuccin and Tokyo Night are bluish, those of Gruvbox brownish. So a weak colour
    also counts as grey if most weak colours share its tint. Among plain greys, a weak blue is a blue.
    """
    known = {color: c.oklch(color) for color in colors}
    tinted = [hue for _, chroma, hue in known.values() if 0.012 <= chroma < 0.065]
    plain = sum(chroma < 0.012 for _, chroma, _ in known.values())
    families = {hue: sum(_turn(hue, other) < 30 for other in tinted) for hue in tinted}
    tint = max(families, key=families.__getitem__, default=0.0)
    has_tint = families.get(tint, 0) > max(1, plain)

    def grey(lightness: float, chroma: float, hue: float) -> bool:
        if chroma < 0.025 or (chroma < 0.05 and not 0.48 < lightness < 0.82):
            return True
        return has_tint and chroma < 0.07 and _turn(hue, tint) < (30 if chroma < 0.045 else 12)

    return {color for color, lch in known.items() if grey(*lch)}


_HUES = {"red": 25, "yellow": 90, "green": 145, "cyan": 200, "blue": 255, "magenta": 325}


def repaint(colors: Sequence[str], look: Look, roles: Sequence[str] = ()) -> list[str]:
    """The colours of an existing design, translated to the theme, one for one.

    Greys keep their place between background and text. The most prominent colour becomes the accent and its lighter and
    darker relatives stay lighter and darker. Any other colour becomes the theme's colour of that hue, and stays soft if it was.
    roles may name an attribute of Look ("green") for a colour whose meaning is known.
    """
    roles = list(roles) or [""] * len(colors)
    greys = find_greys(colors)
    shades = [c.oklch(color)[0] for color in colors if color in greys]
    made_for_light = _is_for_light(shades, [c.oklch(color)[0] for color in colors if color not in greys])
    usual = (0.45, 0.97) if made_for_light else (0.145, 0.9)  # the text of light themes is seldom really black
    darkest, lightest = min([usual[0], *shades]), max([usual[1], *shades])
    weight: Counter[str] = Counter()
    for color, role in zip(colors, roles):
        if not role and color not in greys:
            weight[color] += c.oklch(color)[1]
    main = weight.most_common(1)[0][0] if weight else None

    def translate(color: str, role: str) -> str:
        lightness, chroma, hue = c.oklch(color)
        if color in greys:
            place = (lightness - darkest) / (lightest - darkest)
            place = 1 - place if made_for_light else place
            new = c.mix(look.background, look.text, place)
            return look.fit(new, 4.5 if place > 0.7 else 3) if place > 0.45 else new
        if role:
            return getattr(look, role)
        main_lightness, main_chroma, main_hue = c.oklch(main)
        if _turn(hue, main_hue) < 25:
            step = lightness - main_lightness
            if abs(step) < 0.03 and chroma > main_chroma * 0.8:
                return look.accent
            return look.fit(c.adjust(look.accent, lightness=step if look.dark != made_for_light else -step,
                                     chroma=min(1.0, chroma / main_chroma)), 2)
        nearest = getattr(look, min(_HUES, key=lambda name: _turn(hue, _HUES[name])))
        return nearest if chroma > main_chroma * 0.8 else look.fit(c.adjust(nearest, chroma=chroma / main_chroma))

    return [translate(color, role) for color, role in zip(colors, roles)]


def _is_for_light(shades: list[float], strong: list[float]) -> bool:
    """Whether a design was made for a light background, told by the lightness of its greys and of its other colours."""
    if not shades:
        return False
    if not strong:  # a single dark grey is more likely a quiet line on a dark background than text on a light one
        return max(shades) < 0.6 and len(set(shades)) > 1
    return sum(shades) / len(shades) < 0.7 and sum(strong) / len(strong) < 0.6


def _turn(a: float, b: float) -> float:
    """The angle between two hues, 0 to 180."""
    return abs((a - b + 180) % 360 - 180)


def from_index(index: int) -> str | None:
    """One of the 256 terminal colours. None for the first 16, which every terminal theme defines itself."""
    if 232 <= index < 256:
        return c.from_rgb(*[8 + 10 * (index - 232)] * 3)
    if 16 <= index < 232:
        steps = (0, 95, 135, 175, 215, 255)
        return c.from_rgb(steps[(index - 16) // 36], steps[(index - 16) // 6 % 6], steps[(index - 16) % 6])
    return None


# ---- file listings, grep and fzf: the same for all shells
_KINDS = (  # (name in the script, Look attribute, file endings)
    ("picture", "magenta", "png jpg jpeg gif webp avif jxl svg bmp ico tif tiff heic xcf kra psd"),
    ("media", "blue", "mp3 flac ogg opus wav m4a mp4 mkv webm mov avi"),
    ("archive", "yellow", "zip tar gz tgz bz2 xz zst 7z rar deb rpm iso jar"),
    ("leftover", "muted", "bak tmp swp part orig lock log o pyc"),
)


def _file_types(look: Look) -> dict[str, str]:
    """LS_COLORS codes for everything that is not told by its ending."""
    folder, broken = f"1;{c.sgr(look.lead)}", c.sgr(look.error)
    device = c.sgr(look.yellow)
    return {"di": folder, "tw": folder, "ow": folder, "st": folder, "ln": c.sgr(look.cyan), "ex": c.sgr(look.green),
            "or": broken, "mi": broken, "su": f"1;{broken}", "sg": f"1;{broken}",
            "pi": device, "so": device, "bd": device, "cd": device}


def _eza_columns(look: Look) -> tuple[tuple[str, dict[str, str]], ...]:
    """What eza shows besides names. See man eza_colors."""
    text, subtext, muted = c.sgr(look.text), c.sgr(look.subtext), c.sgr(look.muted)
    red, green, yellow, blue = c.sgr(look.error), c.sgr(look.green), c.sgr(look.yellow), c.sgr(look.blue)
    return (
        ("permissions", {"ur": subtext, "uw": yellow, "ux": green, "ue": green, "gr": muted, "gw": muted, "gx": muted,
                         "tr": muted, "tw": muted, "tx": muted}),
        ("size, owner, date", {"sn": subtext, "sb": muted, "df": subtext, "ds": muted, "uu": text, "un": yellow, "gu": subtext,
                               "gn": muted, "da": muted, "xx": muted, "hd": f"4;{subtext}", "lp": c.sgr(look.cyan)}),
        ("git", {"ga": green, "gm": yellow, "gd": red, "gv": blue, "gt": blue, "gc": red, "Gm": text, "Go": yellow, "Gc": green,
                 "Gd": red}),
    )


def _grep_colors(look: Look) -> str:
    return (f"mt=1;{c.sgr(look.accent)}:fn=1;{c.sgr(look.text)}:ln={c.sgr(look.muted)}:bn={c.sgr(look.muted)}"
            f":se={c.sgr(look.muted)}")


def _fzf_colors(look: Look) -> str:
    """One --color option. It starts with a base scheme, which drops all colours set before it."""
    raised = c.mix(look.background, look.text, 0.12)
    line = look.theme["colors.border"]
    on_raised = {name: c.ensure_contrast(color, raised) for name, color in (("text", look.text), ("accent", look.accent))}
    parts = {
        "fg": look.subtext, "bg": "-1", "hl": look.accent, "fg+": on_raised["text"], "bg+": raised, "hl+": on_raised["accent"],
        "gutter": "-1", "query": look.text, "prompt": look.lead, "pointer": look.accent, "marker": look.green,
        "spinner": look.accent, "info": look.muted, "header": look.muted, "label": look.subtext, "border": line,
        "separator": line, "scrollbar": line, "preview-border": line,
    }
    return "--color=" + ",".join(["dark" if look.dark else "light", *(f"{k}:{v}" for k, v in parts.items())])


# How an option written by _fzf_colors starts, to find one that was inherited from the shell around this one
_OURS_FISH = r" ?--color=(dark|light),fg:#[0-9a-f]{6},bg:-1,hl:\S*"
_OURS_SH = "'--color={},fg:#'??????',bg:-1,hl:'*"


# ---- fish
def _fish_colors(look: Look) -> tuple[tuple[str, dict[str, str]], ...]:
    raised = c.mix(look.background, look.text, 0.16)
    selected, on_selected = look.accent, look.ink(look.accent)
    hex_ = c.bare
    return (
        ("the command line", {
            "fish_color_normal": hex_(look.text),
            "fish_color_command": f"{hex_(look.lead)} --bold",
            "fish_color_keyword": f"{hex_(look.magenta)} --italics",
            "fish_color_param": hex_(look.subtext),
            "fish_color_option": hex_(look.blue),
            "fish_color_quote": hex_(look.green),
            "fish_color_escape": hex_(look.magenta),
            "fish_color_operator": hex_(look.yellow),
            "fish_color_redirection": hex_(look.cyan),
            "fish_color_end": hex_(look.muted),
            "fish_color_comment": f"{hex_(look.muted)} --italics",
            "fish_color_error": hex_(look.error),
            "fish_color_valid_path": "--underline",
            "fish_color_autosuggestion": hex_(look.muted),
            "fish_color_cancel": "--reverse",
            "fish_color_history_current": "--bold",
            "fish_color_search_match": f"--background={hex_(raised)}",
            "fish_color_selection": f"{hex_(look.ink(raised))} --bold --background={hex_(raised)}",
        }),
        ("fish's own prompt", {
            "fish_color_cwd": hex_(look.lead),
            "fish_color_cwd_root": hex_(look.error),
            "fish_color_user": hex_(look.text),
            "fish_color_host": hex_(look.subtext),
            "fish_color_host_remote": hex_(look.yellow),
            "fish_color_status": hex_(look.error),
        }),
        ("the list of completions", {
            "fish_pager_color_progress": f"{hex_(on_selected)} --background={hex_(selected)}",
            "fish_pager_color_prefix": f"{hex_(look.lead)} --bold --underline",
            "fish_pager_color_completion": hex_(look.subtext),
            "fish_pager_color_description": f"{hex_(look.muted)} --italics",
            "fish_pager_color_background": "",
            "fish_pager_color_selected_background": f"--background={hex_(selected)}",
            "fish_pager_color_selected_prefix": f"{hex_(on_selected)} --bold --underline",
            "fish_pager_color_selected_completion": hex_(on_selected),
            "fish_pager_color_selected_description": f"{hex_(on_selected)} --italics",
            "fish_pager_color_secondary_background": "",
            "fish_pager_color_secondary_prefix": "",
            "fish_pager_color_secondary_completion": "",
            "fish_pager_color_secondary_description": "",
        }),
    )


def _wrap(items: Iterable[str], indent: str, width: int = 116) -> str:
    """Words over several lines, each but the last ending in a backslash."""
    lines = [""]
    for item in items:
        if lines[-1] and len(lines[-1]) + len(item) >= width:
            lines.append("")
        lines[-1] += (" " if lines[-1] else "") + item
    return f" \\\n{indent}".join(lines)


def _sudo_prompt(look: Look, escape: str) -> str:
    """For printf. Only the colours come from the theme: nobody else gets to write words next to a password prompt."""
    dot, word, rest = (f"{escape}[{c.sgr(color)}m" for color in (look.accent, look.text, look.muted))
    return f"{dot}● {word}sudo{rest}  password for %%p {escape}[0m"


def fish_file(look: Look) -> str:
    out = [f"# {HEADER}", ""]
    for title, colors in _fish_colors(look):
        width = max(map(len, colors))
        out += [f"# {title}", *(f"set -g {name:<{width}} {value}".rstrip() for name, value in colors.items()), ""]
    out += ["# ls, eza, fd, tree"]
    out += [f"set -l {name:<8} '{c.sgr(getattr(look, role))}'" for name, role, _ in _KINDS]
    types = [f"{k}='{v}'" for k, v in _file_types(look).items()]
    endings = [f'"*."{{{",".join(ends.split())}}}"=${name}"' for name, _, ends in _KINDS]
    out += ["set -gx LS_COLORS (string join : \\\n    " + _wrap(types, "    ") + " \\\n    " + " \\\n    ".join(endings) + ")"]
    columns = [_wrap((f"{k}='{v}'" for k, v in part.items()), "    ") for _, part in _eza_columns(look)]
    out += ["set -gx EZA_COLORS (string join : \\\n    " + " \\\n    ".join(columns) + ")", ""]
    out += ["# grep, and bat with the colours of the terminal", f"set -gx GREP_COLORS '{_grep_colors(look)}'",
            'contains -- "$BAT_THEME" ansi base16 base16-256; or set -gx BAT_THEME ansi', ""]
    out += ["# fzf: your other options stay as they are", f"set -l fzf '{_fzf_colors(look)}'",
            f"set -l rest \"$(string replace -ra -- '{_OURS_FISH}' '' \"$FZF_DEFAULT_OPTS\")\"",
            "set -gx FZF_DEFAULT_OPTS (string trim -- \"$rest $fzf\" | string collect)", ""]
    if look.theme["prompt.sudo"]:
        out += ["# sudo asks for the password in these colours", f"set -gx SUDO_PROMPT (printf '{_sudo_prompt(look, chr(92) + 'e')}')", ""]
    out += ["# open shells notice a new theme at their next prompt",
            "set -g __onigiri_file (status filename)",
            "set -g __onigiri_time (path mtime -- $__onigiri_file)",
            "function __onigiri_refresh --on-event fish_prompt",
            "    set -l now (path mtime -- $__onigiri_file); or return",
            '    test "$now" = "$__onigiri_time"; or source $__onigiri_file',
            "end"]
    return "\n".join(out) + "\n"


def _fish_mistakes(ctx: Ctx, text: str) -> str:
    """What fish says about a script, without running it. Empty if all is well or fish is not there."""
    if not ctx.has("fish"):
        return ""
    with tempfile.TemporaryDirectory(prefix="onigiri-") as folder:
        path = Path(folder) / "check.fish"
        path.write_text(text, encoding="utf-8")
        result = ctx.runner.run(["fish", "--no-config", "--no-execute", path], effect=False)
    # fish answers 127 to a syntax error, the same code as for a missing program, but then it says where the mistake is
    _, found, mistake = result.err.partition(str(path))
    return (mistake.strip() or "no reason given").splitlines()[0] if found else ""


class Fish(Target):
    id = "fish"
    name = "fish"
    section = "terminal"
    summary = "Colours of the command line and completions in fish, and of ls, eza, grep, bat and fzf started from it."
    fields = (
        Field("prompt.sudo", "bool", "sudo in the theme's colours",
              "sudo asks for your password with a coloured dot. For fish, bash and zsh."),
    )

    def _paths(self, ctx: Ctx) -> tuple[Path, Path]:
        return ctx.config / "fish/config.fish", ctx.config / "fish/onigiri.fish"

    def detect(self, ctx: Ctx) -> str | None:
        return None if ctx.has("fish") else "fish is not installed"

    def render(self, theme: Theme, stage: Stage) -> None:
        config, own = self._paths(stage.ctx)
        stage.write(own, fish_file(Look(theme)))
        stage.set_block(config, "fish", "if status is-interactive; and test -r $__fish_config_dir/onigiri.fish\n"
                        "    source $__fish_config_dir/onigiri.fish\nend", comment="#")

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        config, own = self._paths(stage.ctx)
        problems = []
        mistake = _fish_mistakes(stage.ctx, stage.read(own) or "")
        if mistake:
            problems.append(Problem(self.id, f"the new fish colours are not valid: {mistake}"))
        mistake = _fish_mistakes(stage.ctx, stage.read(config) or "")
        if mistake:
            problems.append(Problem(self.id, f"your config.fish has a mistake, so fish does not read it: {mistake}",
                                    "Fix it to see the new colours. `fish --no-execute ~/.config/fish/config.fish` checks it.",
                                    fatal=False))
        if stage.ctx.has("fzf"):
            result = stage.ctx.runner.run(["fzf", "--filter=x", _fzf_colors(Look(theme))], effect=False, input="x\n",
                                          env={"FZF_DEFAULT_OPTS": "", "FZF_DEFAULT_OPTS_FILE": ""})
            if result.code == 2:
                problems.append(Problem(self.id, f"fzf does not accept the new colours: {result.err.strip()[:200]}",
                                        "Your fzf may be too old. Update it, or leave out this part with --skip fish."))
        return problems

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        own = self._paths(ctx)[1]
        if any(f.path == own and f.kind == "create" for f in files):
            return ["fish: terminals that are open now need `exec fish` once. Later themes show up in them by themselves."]
        return []

    def eject(self, stage: Stage) -> None:
        config, own = self._paths(stage.ctx)
        stage.remove_block(config, "fish")
        stage.delete(own)

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([*self._paths(ctx)])


# ---- bash and zsh
_ZSH_STYLES = {  # zsh-syntax-highlighting: style -> (Look attribute, extra)
    "unknown-token": ("error", ""), "reserved-word": ("magenta", ""), "precommand": ("magenta", ""),
    "arg0": ("lead", ",bold"), "command": ("lead", ",bold"), "builtin": ("lead", ",bold"), "function": ("lead", ",bold"),
    "alias": ("lead", ",bold"), "suffix-alias": ("lead", ",bold"), "global-alias": ("cyan", ""),
    "single-hyphen-option": ("blue", ""), "double-hyphen-option": ("blue", ""), "globbing": ("yellow", ""),
    "history-expansion": ("yellow", ""), "single-quoted-argument": ("green", ""), "double-quoted-argument": ("green", ""),
    "dollar-quoted-argument": ("green", ""), "dollar-double-quoted-argument": ("cyan", ""),
    "back-quoted-argument-delimiter": ("magenta", ""), "command-substitution-delimiter": ("magenta", ""),
    "redirection": ("cyan", ""), "commandseparator": ("muted", ""), "comment": ("muted", ""),
}


def sh_file(look: Look) -> str:
    """For bash and zsh. Plain sh, except for a part that only zsh runs."""
    endings = [f"*.{end}={c.sgr(getattr(look, role))}" for _, role, ends in _KINDS for end in ends.split()]
    types = [f"{k}={v}" for k, v in _file_types(look).items()]
    columns = [f"{k}={v}" for _, part in _eza_columns(look) for k, v in part.items()]
    styles = [f"  ZSH_HIGHLIGHT_STYLES[{name}]='fg={getattr(look, role)}{extra}'" for name, (role, extra) in _ZSH_STYLES.items()]
    return "\n".join([
        f"# {HEADER}", "",
        "# ls, eza, fd, tree", f"export LS_COLORS='{':'.join(types + endings)}'", f"export EZA_COLORS='{':'.join(columns)}'", "",
        "# grep, and bat with the colours of the terminal", f"export GREP_COLORS='{_grep_colors(look)}'",
        'case "${BAT_THEME:-}" in ansi | base16 | base16-256) ;; *) export BAT_THEME=ansi ;; esac', "",
        "# fzf: your other options stay as they are",
        "FZF_DEFAULT_OPTS=${FZF_DEFAULT_OPTS:-}",
        *(f"FZF_DEFAULT_OPTS=${{FZF_DEFAULT_OPTS%%{_OURS_SH.format(base)}}}" for base in ("dark", "light")),
        "FZF_DEFAULT_OPTS=${FZF_DEFAULT_OPTS% }",
        f'export FZF_DEFAULT_OPTS="${{FZF_DEFAULT_OPTS:+$FZF_DEFAULT_OPTS }}{_fzf_colors(look)}"', "",
        *(["# sudo asks for the password in these colours",
           f"SUDO_PROMPT=\"$(printf '{_sudo_prompt(look, chr(92) + '033')}')\"", "export SUDO_PROMPT", ""]
          if look.theme["prompt.sudo"] else []),
        "# the plugins zsh-syntax-highlighting and zsh-autosuggestions",
        'if [ -n "${ZSH_VERSION:-}" ]; then', "  typeset -gA ZSH_HIGHLIGHT_STYLES",
        *styles,
        f"  ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE='fg={look.muted}'", "fi"]) + "\n"


class BashZsh(Target):
    id = "bash-zsh"
    name = "bash and zsh"
    section = "terminal"
    summary = "Colours of ls, eza, grep, bat and fzf in bash and zsh, and of the command line in zsh with its usual plugins."
    restart = "bash and zsh: open a new terminal to see the new colours."

    def _own(self, ctx: Ctx) -> Path:
        return ctx.own_config / "shell.sh"

    def _configs(self, ctx: Ctx) -> tuple[Path, ...]:
        return ctx.home / ".bashrc", ctx.home / ".zshrc", ctx.config / "zsh/.zshrc"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("bash", "zsh"):
            return "neither bash nor zsh is installed"
        return None if any(p.is_file() for p in self._configs(ctx)) else "there is no .bashrc or .zshrc"

    def render(self, theme: Theme, stage: Stage) -> None:
        configs = [p for p in self._configs(stage.ctx) if stage.exists(p)]
        if not configs:
            return
        stage.write(self._own(stage.ctx), sh_file(Look(theme)))
        file = '"${XDG_CONFIG_HOME:-$HOME/.config}/onigiri/shell.sh"'
        for config in configs:
            stage.set_block(config, "shell", f"if [ -r {file} ]; then\n  . {file}\nfi", comment="#")

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        text = stage.read(self._own(stage.ctx))
        problems = []
        for shell in ("bash", "zsh"):
            if text and stage.ctx.has(shell):
                result = stage.ctx.runner.run([shell, "-n", "/dev/stdin"], effect=False, input=text)
                if result.code not in (0, 127):
                    problems.append(Problem(self.id, f"{shell} does not accept the new colours: {result.err.strip()[:200]}"))
        return problems

    def eject(self, stage: Stage) -> None:
        for config in self._configs(stage.ctx):
            stage.remove_block(config, "shell")
        stage.delete(self._own(stage.ctx))

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._own(ctx), *self._configs(ctx)])


# ---- Tide
_TOOLS = ("aws", "bun", "crystal", "distrobox", "docker", "elixir", "gcloud", "go", "java", "kubectl", "nix_shell", "node", "php",
          "private_mode", "pulumi", "python", "ruby", "rustc", "shlvl", "terraform", "toolbox", "zig")
_GIT_PARTS = ("branch", "conflicted", "dirty", "operation", "staged", "stash", "untracked", "upstream")

# (between two parts of different colour, between parts of the same colour), each for the left and the right side
_SEPARATORS = {"sharp": (("\ue0b0", "\ue0b2"), ("\ue0b1", "\ue0b3")), "slanted": (("\ue0bc", "\ue0ba"), ("╱", "╱")),
               "round": (("\ue0b4", "\ue0b6"), ("\ue0b5", "\ue0b7")), "straight": (("", ""), ("│", "│"))}
# (left side: first, last; right side: first, last)
_ENDS = {"flat": ("", "", "", ""), "sharp": ("\ue0b2", "\ue0b0", "\ue0b2", "\ue0b0"),
         "slanted": ("\ue0ba", "\ue0bc", "\ue0ba", "\ue0bc"), "round": ("\ue0b6", "\ue0b4", "\ue0b6", "\ue0b4")}
_ICONS = {"pwd_icon": "\uf07c", "pwd_icon_home": "\uf015", "cmd_duration_icon": "\uf252", "git_icon": "\uf1d3"}
_CONNECTIONS = {"none": " ", "dots": "·", "line": "─"}
_TIMES = {"24h": "%T", "12h": "%r"}
_LEFT = ["pwd", "git", "newline", "character"]
_RIGHT = ["status", "cmd_duration", "context", "jobs", "direnv", "bun", "node", "python", "rustc", "java", "php", "pulumi",
          "ruby", "go", "gcloud", "kubectl", "distrobox", "toolbox", "terraform", "aws", "nix_shell", "crystal", "elixir", "zig"]

# Tide copies these into every running shell; only `tide reload` renews them there
_CACHED = ("left_prompt_items", "right_prompt_items", "left_prompt_frame_enabled", "right_prompt_frame_enabled",
           "prompt_add_newline_before", "prompt_color_frame_and_connection", "prompt_color_separator_same_color",
           "prompt_icon_connection", "prompt_pad_items", "prompt_transient_enabled", "git_color_branch", "pwd_bg_color",
           "pwd_color_anchors", "pwd_color_dirs", "pwd_color_truncated_dirs", "pwd_icon", "pwd_icon_home")
_TIDE_HOOK = f"""# {HEADER}

# Tide remembers some of its colours in every running shell. With this, open terminals follow a new theme at their next prompt.
status is-interactive; or exit

function __onigiri_tide_changed {' '.join(f'--on-variable tide_{name}' for name in _CACHED)}
    set -g __onigiri_tide_stale
end

function __onigiri_tide_reload --on-event fish_prompt
    set -e __onigiri_tide_stale; and functions -q tide; and tide reload
end
"""


def tide_colors(look: Look, style: str) -> dict[str, str]:
    """Every colour variable of Tide 6, without the tide_ in front.

    rainbow has a pill per part, classic is one bar, lean is only text.
    """
    theme = look.theme
    quiet = theme["colors.overlay"]
    out: dict[str, str] = {}

    def pill(name: str, background: str, color: str, state: str = "") -> None:
        out[f"{name}_bg_color{state}"], out[f"{name}_color{state}"] = background, color

    def on(background: str, color: str) -> str:
        return c.ensure_contrast(color, background, 4.5)

    if style == "rainbow":
        clean, changed, urgent = theme["colors.success"], theme["colors.warning"], theme["colors.error"]
        ink = look.ink(clean, changed, urgent)  # the text of the git part is the same in all three states
        clean, changed, urgent = on(ink, clean), on(ink, changed), on(ink, urgent)
        accent, calm, blue = theme["colors.accent"], theme["colors.subtext"], theme["colors.info"]
        pill("os", accent, on(accent, theme["colors.accent_text"]))
        out |= {"git_bg_color": clean, "git_bg_color_unstable": changed, "git_bg_color_urgent": urgent}
        out |= {f"git_color_{part}": ink for part in _GIT_PARTS}
        pill("status", theme["colors.surface"], on(theme["colors.surface"], look.green))
        pill("status", urgent, ink, "_failure")
        pill("cmd_duration", theme["colors.border"], on(theme["colors.border"], look.text))
        pill("time", calm, look.ink(calm))
        pill("direnv", quiet, on(quiet, look.yellow))
        pill("direnv", urgent, ink, "_denied")
        for mode, color in (("default", calm), ("insert", accent), ("replace", urgent), ("visual", blue)):
            pill("vi_mode", color, look.ink(color), f"_{mode}")
        shown = quiet
    else:
        shown = quiet if style == "classic" else look.background
        green, yellow, red, blue = (on(shown, color) for color in (look.green, look.yellow, look.error, look.blue))
        pill("os", shown, on(shown, look.lead))
        out |= {f"git_bg_color{state}": shown for state in ("", "_unstable", "_urgent")}
        out |= {f"git_color_{part}": green for part in _GIT_PARTS}
        out |= {"git_color_conflicted": red, "git_color_operation": red, "git_color_dirty": yellow, "git_color_staged": yellow,
                "git_color_untracked": blue}
        pill("status", shown, green)
        pill("status", shown, red, "_failure")
        pill("cmd_duration", shown, on(shown, look.subtext))
        pill("time", shown, on(shown, look.muted))
        pill("direnv", shown, yellow)
        pill("direnv", shown, red, "_denied")
        for mode, color in (("default", look.subtext), ("insert", look.lead), ("replace", red), ("visual", blue)):
            pill("vi_mode", shown, on(shown, color), f"_{mode}")

    # the same in every style
    strong = look.text if style == "rainbow" else look.lead
    out |= {"pwd_bg_color": shown, "pwd_color_anchors": on(shown, strong), "pwd_color_dirs": on(shown, look.subtext),
            "pwd_color_truncated_dirs": theme.readable("colors.muted", shown)}
    out |= {"context_bg_color": shown, "context_color_default": on(shown, look.subtext),
            "context_color_root": on(shown, look.error), "context_color_ssh": on(shown, look.blue)}
    pill("jobs", shown, on(shown, look.green))
    for tool in _TOOLS:
        pill(tool, shown, on(shown, look.subtext))
    out |= {"character_color": look.lead, "character_color_failure": look.error,
            "prompt_color_frame_and_connection": theme["colors.border"], "prompt_color_separator_same_color": look.muted}
    if style == "lean":  # "normal" is the terminal's own background, which may be see-through
        out |= {name: "normal" for name in out if "_bg_color" in name}
    return {name: value if value == "normal" else c.bare(value) for name, value in out.items()}


def _tide_style(before: dict[str, list[str] | None]) -> str:
    """Which of Tide's three styles somebody uses, told by the backgrounds."""
    pwd, git = before["pwd_bg_color"], before["git_bg_color"]
    if pwd is None:
        return "rainbow"
    if pwd in ([], ["normal"], [""]):
        return "lean"
    return "classic" if pwd == git else "rainbow"


def _tide_layout(theme: Theme, before: dict[str, list[str] | None]) -> dict[str, list[str]]:
    """Variables for the settings that a theme does have an opinion on, and nothing else."""
    out: dict[str, list[str]] = {}
    old = _tide_style(before)
    style = theme["prompt.style"] or old
    left, right = list(before["left_prompt_items"] or _LEFT), list(before["right_prompt_items"] or _RIGHT)

    def yes_no(value: bool) -> list[str]:
        return ["true" if value else "false"]

    def separators(name: str) -> None:
        for kind, sides in zip(("diff_color", "same_color"), _SEPARATORS[name]):
            out[f"left_prompt_separator_{kind}"], out[f"right_prompt_separator_{kind}"] = [sides[0]], [sides[1]]

    def ends(*glyphs: str) -> None:
        names = ("left_prompt_prefix", "left_prompt_suffix", "right_prompt_prefix", "right_prompt_suffix")
        out.update({name: [glyph] for name, glyph in zip(names, glyphs)})

    if style != old:  # coming from another style, its shapes would not fit; these are Tide's own defaults
        out["prompt_pad_items"] = yes_no(style != "lean")
        if style == "lean":
            out |= {f"{side}_prompt_separator_{kind}": [" "]
                    for side in ("left", "right") for kind in ("diff_color", "same_color")}
            out |= {f"{side}_prompt_frame_enabled": yes_no(False) for side in ("left", "right")}
            ends("", " " if "newline" in left else "", " ", "")
        else:
            separators("sharp")
            ends("", "\ue0b0", "\ue0b2", "")
    if style != "lean":
        if theme["prompt.separators"]:
            separators(theme["prompt.separators"])
        if theme["prompt.ends"]:
            ends(*_ENDS[theme["prompt.ends"]])
        if theme["prompt.frame"] is not None:
            out |= {f"{side}_prompt_frame_enabled": yes_no(theme["prompt.frame"]) for side in ("left", "right")}

    icons = theme["prompt.icons"]
    if icons is not None:
        left = (["os"] if icons else []) + [item for item in left if item != "os"]
        out |= {name: [glyph] if icons else [] for name, glyph in _ICONS.items()}
    if theme["prompt.lines"] == 2 and "newline" not in left:
        left = [item for item in left if item != "character"] + ["newline", "character"]
        if style == "lean":
            out["left_prompt_suffix"] = [" "]
    elif theme["prompt.lines"] == 1:
        left = [item for item in left if item != "newline"]
        if style == "lean":
            out["left_prompt_suffix"] = [""]
        else:  # like Tide's own setup: the end of the bar takes the place of the prompt character
            left = ["vi_mode"] * ("vi_mode" not in left) + [item for item in left if item != "character"]
            out |= {f"{side}_prompt_frame_enabled": yes_no(False) for side in ("left", "right")}
    time = theme["prompt.time"]
    if time:
        right = [item for item in right if item != "time"] + ([] if time == "off" else ["time"])
        out["time_format"] = [_TIMES.get(time, "")]
    if left != before["left_prompt_items"] and (icons is not None or theme["prompt.lines"]):
        out["left_prompt_items"] = left
    if right != before["right_prompt_items"] and time:
        out["right_prompt_items"] = right

    if theme["prompt.character"]:
        out["character_icon"] = [theme["prompt.character"]]
    if theme["prompt.newline"] is not None:
        out["prompt_add_newline_before"] = yes_no(theme["prompt.newline"])
    if theme["prompt.connection"]:
        out["prompt_icon_connection"] = [_CONNECTIONS[theme["prompt.connection"]]]
    if theme["prompt.transient"] is not None:
        out["prompt_transient_enabled"] = yes_no(theme["prompt.transient"])
    return out


_TIDE_LAYOUT = ("left_prompt_items", "right_prompt_items", "character_icon", "time_format", *_ICONS, "prompt_pad_items",
                "prompt_add_newline_before", "prompt_icon_connection", "prompt_transient_enabled",
                *(f"{side}_prompt_{name}" for side in ("left", "right") for name in
                  ("prefix", "suffix", "frame_enabled", "separator_diff_color", "separator_same_color")))
_TIDE_COLORS = ("os_bg_color", "os_color", "pwd_bg_color", "pwd_color_anchors", "pwd_color_dirs", "pwd_color_truncated_dirs",
                "git_bg_color", "git_bg_color_unstable", "git_bg_color_urgent", *(f"git_color_{part}" for part in _GIT_PARTS),
                "status_bg_color", "status_color", "status_bg_color_failure", "status_color_failure", "cmd_duration_bg_color",
                "cmd_duration_color", "context_bg_color", "context_color_default", "context_color_root", "context_color_ssh",
                "jobs_bg_color", "jobs_color", "time_bg_color", "time_color", "direnv_bg_color", "direnv_color",
                "direnv_bg_color_denied", "direnv_color_denied",
                *(f"vi_mode_{kind}_{mode}" for kind in ("bg_color", "color")
                  for mode in ("default", "insert", "replace", "visual")),
                *(f"{tool}_{kind}" for tool in _TOOLS for kind in ("bg_color", "color")),
                "character_color", "character_color_failure", "prompt_color_frame_and_connection",
                "prompt_color_separator_same_color")


# Tide puts these into code that it evaluates, inside quotes (_tide_pwd.fish and fish_prompt.fish)
_PASTED = {"prompt_icon_connection", "pwd_icon", "pwd_icon_home"}
_CODE = "\"'\\$()" + "".join(map(chr, (*range(32), 127)))


class Tide(Target):
    id = "tide"
    name = "Tide"
    section = "prompt"
    summary = "Colours of the Tide prompt in fish, and its shape if the theme says so."
    fields = (
        Field("prompt.style", "enum", "Style",
              "lean: coloured text only. classic: one bar. rainbow: every part has its own colour.",
              choices=("lean", "classic", "rainbow")),
        Field("prompt.character", "enum", "Prompt character", "The sign in front of what you type.",
              choices=("❯", "›", "»", "➜", "→", "▶", "●", "λ", "$", "%")),
        Field("prompt.lines", "int", "Lines", "2 puts what you type on a line of its own.", min=1, max=2),
        Field("prompt.newline", "bool", "Blank line before the prompt"),
        Field("prompt.time", "enum", "Clock", "On the right side.", choices=("off", "24h", "12h")),
        Field("prompt.icons", "bool", "Icons", "The system's logo, and signs for folders, git and durations. Needs a Nerd Font."),
        Field("prompt.separators", "enum", "Separators", "Between the parts. Not used by the lean style. Needs a Nerd Font.",
              choices=tuple(_SEPARATORS)),
        Field("prompt.ends", "enum", "Ends", "Where the bar starts and stops. Not used by the lean style. Needs a Nerd Font.",
              choices=tuple(_ENDS)),
        Field("prompt.frame", "bool", "Frame",
              "Lines that tie the two lines of the prompt together. Not used by the lean style."),
        Field("prompt.connection", "enum", "Middle", "What fills the gap between the left and the right side.",
              choices=tuple(_CONNECTIONS)),
        Field("prompt.transient", "bool", "Short old prompts", "Prompts shrink to the prompt character once you press Enter."),
    )

    def _hook(self, ctx: Ctx) -> Path:
        return ctx.config / "fish/conf.d/onigiri-tide.fish"

    def _memory(self, ctx: Ctx) -> Path:
        return ctx.own_config / "tide-before.json"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("fish"):
            return "fish is not installed"
        return None if (ctx.config / "fish/functions/tide.fish").exists() else "Tide is not installed in fish"

    def _remembered(self, stage: Stage) -> dict[str, dict[str, list[str] | None]]:
        """Variable -> what it was before us, and what we made of it."""
        try:
            data = json.loads(stage.read(self._memory(stage.ctx)) or "{}")
        except ValueError:
            return {}
        known = {*_TIDE_COLORS, *_TIDE_LAYOUT}

        def fine(name: str, value: object) -> bool:
            """This file may come from an imported backup, and what is in it goes back into Tide's variables."""
            if value is None:
                return True
            risky = _CODE if name in _PASTED else "\0"
            return isinstance(value, list) and all(isinstance(v, str) and not set(risky) & set(v) for v in value)

        return {name: entry for name, entry in (data.items() if isinstance(data, dict) else ())
                if name in known and isinstance(entry, dict) and fine(name, entry.get("before"))
                and isinstance(entry.get("ours"), list)}

    def _now(self, stage: Stage, names: Iterable[str]) -> dict[str, list[str] | None]:
        """All at once: every question to fish starts one."""
        values = stage.ctx.providers["fish"].get([f"tide_{name}" for name in names])
        return {key.removeprefix("tide_"): None if value is None else json.loads(value) for key, value in values.items()}

    def _set(self, stage: Stage, name: str, value: list[str] | None) -> None:
        stage.set_setting("fish", f"tide_{name}", None if value is None else json.dumps(value, ensure_ascii=False))

    def render(self, theme: Theme, stage: Stage) -> None:
        memory = self._remembered(stage)
        now = self._now(stage, (*_TIDE_COLORS, *_TIDE_LAYOUT))
        # A value that is still ours stands for the one it replaced. Anything else was changed by you since.
        before = {name: memory[name]["before"] if name in memory and memory[name]["ours"] == value else value
                  for name, value in now.items()}
        wanted = {name: [value] for name, value in tide_colors(Look(theme), theme["prompt.style"] or _tide_style(before)).items()}
        wanted |= _tide_layout(theme, before)
        for name, value in now.items():
            if name in wanted:
                self._set(stage, name, wanted[name])
            elif value != before[name]:
                self._set(stage, name, before[name])  # an earlier theme set this, this one does not
        kept = {name: {"before": before[name], "ours": wanted[name]} for name in sorted(wanted)}
        lines = [f"  {json.dumps(name)}: {json.dumps(entry, ensure_ascii=False)}" for name, entry in kept.items()]
        stage.write(self._memory(stage.ctx), "{\n" + ",\n".join(lines) + "\n}\n")
        stage.write(self._hook(stage.ctx), _TIDE_HOOK)

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        mistake = _fish_mistakes(stage.ctx, stage.read(self._hook(stage.ctx)) or "")
        return [Problem(self.id, f"the file for Tide is not valid: {mistake}")] if mistake else []

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        hook = self._hook(ctx)
        if any(f.path == hook and f.kind == "create" for f in files):
            return ["Tide: run `tide reload` once in terminals that are open now. Later themes show up in them by themselves."]
        return []

    def eject(self, stage: Stage) -> None:
        memory = self._remembered(stage)
        if memory and stage.ctx.has("fish"):
            now = self._now(stage, memory)
            for name, entry in memory.items():
                if now[name] == entry["ours"] != entry["before"]:
                    self._set(stage, name, entry["before"])
        stage.delete(self._memory(stage.ctx))
        stage.delete(self._hook(stage.ctx))

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._hook(ctx), self._memory(ctx)],
                       [("fish", f"tide_{name}") for name in (*_TIDE_COLORS, *_TIDE_LAYOUT)])


# ---- Starship
_PALETTE_LINE = re.compile(r"^(?=[ \t]*palette[ \t]*=)", re.M)
_SET_ASIDE = "#onigiri# "
_STARSHIP_ROLES = ("background", "text", "accent", "accent_text", "surface", "overlay", "border", "muted", "subtext", "secondary",
                   "success", "warning", "error", "info")
_USUAL_NAMES = {"fg": "text", "foreground": "text", "bg": "background", "base": "background", "mantle": "background",
                "crust": "background", "surface0": "surface", "surface1": "overlay", "surface2": "border", "overlay0": "muted",
                "overlay1": "muted", "overlay2": "subtext", "subtext0": "subtext", "subtext1": "subtext"}


def _is_toml(text: str) -> bool:
    try:
        return tomllib.loads(text) is not None
    except tomllib.TOMLDecodeError:
        return False


class Starship(Target):
    id = "starship"
    name = "Starship"
    section = "prompt"
    summary = "The colour palette of your Starship prompt. Its layout stays as it is."

    def _config(self, ctx: Ctx) -> Path:
        return ctx.config / "starship.toml"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("starship"):
            return "Starship is not installed"
        if not self._config(ctx).is_file():
            return "Starship has no config; it already follows the terminal colours"
        return noctalia.does_itself(ctx, "starship", self.name)

    def _without_us(self, stage: Stage) -> None:
        config = self._config(stage.ctx)
        for block in ("starship", "palette"):
            stage.remove_block(config, block)
        text = stage.read(config)
        if text and _SET_ASIDE in text:
            back, gone = (re.sub(pattern, "", text, flags=re.M) for pattern in (f"^{_SET_ASIDE}", rf"^{_SET_ASIDE}.*\n?"))
            stage.write(config, gone if _is_toml(gone) and not _is_toml(back) else back)  # a newer choice may stand elsewhere

    def _parse(self, stage: Stage) -> dict:
        config = self._config(stage.ctx)
        try:
            return tomllib.loads(stage.read(config) or "")
        except tomllib.TOMLDecodeError as error:
            raise TargetError(f"{stage.ctx.tilde(config)} has a mistake: {error}", "Fix it, then try again.") from None

    def render(self, theme: Theme, stage: Stage) -> None:
        config = self._config(stage.ctx)
        if not stage.exists(config):
            return
        self._without_us(stage)
        old = self._parse(stage)
        if "palette" in old:
            stage.write(config, self._set_palette_aside(stage, old))
        colors = self._colors(Look(theme), old)
        stage.set_block(config, "starship", 'palette = "onigiri"', comment="#", at="start")
        width = max(map(len, colors))
        stage.set_block(config, "palette", "\n".join(
            ["[palettes.onigiri]", *(f'{name:<{width}} = "{value}"' for name, value in colors.items())]), comment="#")
        if self._parse(stage).get("palettes", {}).get("onigiri") != colors:
            raise TargetError(f"{stage.ctx.tilde(config)} is written in a way Onigiri cannot add a palette to",
                              "Leave it out with --skip starship.")

    def _set_palette_aside(self, stage: Stage, old: dict) -> str:
        """Comment out the line that picks a palette. The same words may also stand inside a multi-line format."""
        text = stage.read(self._config(stage.ctx)) or ""
        rest = {key: value for key, value in old.items() if key != "palette"}
        for match in _PALETTE_LINE.finditer(text):
            changed = text[:match.start()] + _SET_ASIDE + text[match.start():]
            try:
                if tomllib.loads(changed) == rest:
                    return changed
            except tomllib.TOMLDecodeError:
                continue
        raise TargetError(f"Onigiri cannot find where {stage.ctx.tilde(self._config(stage.ctx))} picks its palette",
                          'Write it as a line of its own: palette = "name"')

    def _colors(self, look: Look, old: dict) -> dict[str, str]:
        ansi = look.theme.ansi
        names = ("black", "red", "green", "yellow", "blue", "purple", "cyan", "white")
        colors = dict(zip(names, ansi)) | {f"bright-{name}": color for name, color in zip(names, ansi[8:])}
        colors |= {role: look.theme[f"colors.{role}"] for role in _STARSHIP_ROLES}
        # Your styles may use names from the palette you had. They keep working, with colours of the theme.
        palettes = old.get("palettes")
        before = palettes.get(old.get("palette")) if isinstance(palettes, dict) else None
        names = [name for name in before or {} if name not in colors and re.fullmatch(r"[\w-]{1,40}", name, re.A)]
        fixed = {name: color for name in names if (color := self._fixed(before[name]))}
        new = dict(zip(fixed, repaint(list(fixed.values()), look)))
        for name in names:
            role = _USUAL_NAMES.get(name)
            colors[name] = look.theme[f"colors.{role}"] if role else new.get(name, look.accent)
        return colors

    def _fixed(self, value: object) -> str | None:
        text = str(value)
        if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
            return c.normalize(text)
        return from_index(int(text)) if re.fullmatch(r"[0-9]{1,3}", text) else None

    def eject(self, stage: Stage) -> None:
        self._without_us(stage)

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([self._config(ctx)])


# ---- ripgrep
class Ripgrep(Target):
    id = "ripgrep"
    name = "ripgrep"
    section = "terminal"
    summary = "Colours of matches, file names and line numbers in rg."

    def _configs(self, ctx: Ctx) -> tuple[Path, ...]:
        """There is no fixed place, only $RIPGREP_CONFIG_PATH. These are the usual ones."""
        return ctx.config / "ripgrep/config", ctx.config / "ripgrep/ripgreprc", ctx.home / ".ripgreprc"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("rg"):
            return "ripgrep is not installed"
        if any(path.is_file() for path in self._configs(ctx)):
            return None
        return "ripgrep has no config; it already follows the terminal colours"

    def render(self, theme: Theme, stage: Stage) -> None:
        look = Look(theme)
        parts = (("match", look.accent, True), ("path", look.text, True), ("line", look.muted, False),
                 ("column", look.muted, False))
        lines = []
        for name, color, bold in parts:
            lines += [f"--colors={name}:none", f"--colors={name}:fg:{','.join(map(str, c.rgb(color)))}"]
            lines += [f"--colors={name}:style:bold"] * bold
        for config in self._configs(stage.ctx):
            if stage.exists(config):
                stage.set_block(config, "ripgrep", "\n".join(lines), comment="#")

    def eject(self, stage: Stage) -> None:
        for config in self._configs(stage.ctx):
            stage.remove_block(config, "ripgrep")

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([*self._configs(ctx)])


TARGETS: tuple[Target, ...] = (Fish(), BashZsh(), Tide(), Starship(), Ripgrep())
