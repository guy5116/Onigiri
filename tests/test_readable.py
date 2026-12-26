"""Whatever the colours of a theme are: what Onigiri writes can be read, is accepted a second time, and goes away again.

A colour that somebody chose is used as it is. So the palettes here choose the three that every theme needs and some
surfaces, and leave all other text to Onigiri. How each app lays text over ground is written down in PAIRS and INLINE.
"""

import fnmatch
import json
import os
import random
import re
import shutil
import tomllib
from dataclasses import replace

import pytest
from test_targets import CONFIGS, snapshot, write

from onigiri import color as c
from onigiri import kdl, schema
from onigiri.errors import OnigiriError
from onigiri.stage import Stage
from onigiri.targets import all_targets, apps, get_targets, gtk
from onigiri.targets.shell import Look, tide_colors
from onigiri.theme import parse

GROUNDS = ("colors.surface", "colors.overlay", "colors.border", "terminal.background", "terminal.selection_bg", "terminal.cursor")
ROUNDS = int(os.environ.get("ONIGIRI_FUZZ", 20))  # more rounds: ONIGIRI_FUZZ=1000 dev/test readable
SEEDS = sorted({*range(ROUNDS), 27, 41, 48, 137, 182, 190, 203})  # these once had text that was hard to read


def any_color(rng):
    return rng.choice(("#000000", "#ffffff", "#7f7f7f")) if rng.random() < 0.1 else f"#{rng.randrange(1 << 24):06x}"


def a_background(rng):
    """Not of middle brightness: there even black and white are just readable, which leaves no room for a second surface."""
    while c.contrast(color := any_color(rng), c.readable_on(color)) < 6:
        pass
    return color


def palette(seed):
    """Every third one is an ordinary dark or light theme. The others have a loud background and surfaces of any colour on
    which their text can be read. (If it cannot, people are told, see Theme.hard_to_read.)"""
    rng = random.Random(seed)
    background = a_background(rng) if seed % 3 else c.from_oklch(rng.choice((0.17, 0.96)), 0.02, rng.random() * 360)
    text = c.ensure_contrast(any_color(rng), background, rng.choice((4.5, 7)))
    if c.contrast(text, background) < 4.5:
        text = c.readable_on(background)
    chosen = {"colors.background": background, "colors.text": text, "colors.accent": any_color(rng)}
    if seed % 3:
        for key in rng.sample(GROUNDS, rng.randrange(len(GROUNDS))):
            color = a_background(rng) if key == "terminal.background" else any_color(rng)
            same_side = (c.luminance(color) < c.luminance(text)) == (c.luminance(background) < c.luminance(text))
            if key.startswith("terminal") or same_side and c.contrast(color, text) >= 4.5:
                chosen[key] = color
    plain = parse('[colors]\nbackground = "#000"\ntext = "#fff"\naccent = "#fff"\n', "any")
    return replace(plain, values=chosen, _cache={})


def named(text):
    """All colours of a file by name, whatever its format: `set name "#rrggbb"`, `name=rrggbbff`, `@define-color name #rrggbb;`"""
    found = re.findall(r"""^\s*(?:set |@define-color |theme\[)?["']?([\w.-]+)["']?\]?[ \t]*[=: \t][ \t]*(?:over )?["']?"""
                       r"""#?([0-9a-f]{6})(?:ff)?["']?[;,]?\s*$""", text, re.M)
    return {name: f"#{color}" for name, color in found}


# target → file → (text, ground, contrast that it needs)
PAIRS = {
    "kitty": {"onigiri.conf": [("color[1-9]", "background"), ("color1?", "background"), ("foreground", "background"),
                               ("url_color", "background"), ("cursor_text_color", "cursor"),
                               ("selection_foreground", "selection_background"), ("mark1_foreground", "mark1_background"),
                               ("active_tab_foreground", "active_tab_background"), ("mark2_foreground", "mark2_background"),
                               ("inactive_tab_foreground", "inactive_tab_background"), ("mark3_foreground", "mark3_background")]},
    "foot": {"onigiri.ini": [("regular[1-7]", "background"), ("bright*", "background"), ("foreground", "background"),
                             ("urls", "background"), ("selection-foreground", "selection-background")]},
    "wezterm": {"onigiri.lua": [("cursor_fg", "cursor_bg"), ("selection_fg", "selection_bg")]},
    "ghostty": {"onigiri.conf": [("cursor-text", "cursor-color"), ("selection-foreground", "selection-background"),
                                 ("foreground", "background")]},
    "fuzzel": {"onigiri.ini": [(name, "background") for name in ("text", "message", "prompt", "placeholder", "input", "match",
                                                                 "counter")]
               + [("selection-text", "selection"), ("selection-match", "selection")]},
    "tofi": {"onigiri": [(f"{name}-color", "background-color") for name in ("text", "prompt", "placeholder", "input", "selection",
                                                                              "default-result", "alternate-result")]},
    "mako": {"onigiri": [("text-color", "background-color"), ("text-color", "progress-color")]},
    "dunst": {"90-onigiri.conf": [("foreground", "background"), ("highlight", "background", 3)]},
    "zathura": {"onigiri": [("*-fg", "*-bg"), ("recolor-darkcolor", "recolor-lightcolor")]},
    "btop": {"onigiri.theme": [("selected_fg", "selected_bg"), ("proc_banner_fg", "proc_banner_bg"),
                               ("followed_fg", "followed_bg")]},
    "swaylock": {"config": [("text-*", "inside-*")]},
    "swaync": {"onigiri.css": [("text-color", ground) for ground in ("cc-bg", "noti-bg", "noti-bg-hover", "noti-bg-focus",
                                                                     "noti-close-bg")]
               + [("text-color-disabled", "cc-bg"), ("text-color-disabled", "noti-bg")]},
    "gtk": {"onigiri.css": [("*_fg_color", "*_bg_color")] + [
        (f"{role}_color", f"{ground}_bg_color") for role in ("accent", "success", "warning", "error", "destructive")
        for ground in ("window", "view", "headerbar", "sidebar", "card", "popover")]},
    "noctalia": {"Onigiri.json": [("mOn*", "m*")] + [
        (f"m{role}", f"m{ground}") for role in ("Primary", "Secondary", "Tertiary", "Error", "OnSurface", "OnSurfaceVariant")
        for ground in ("Surface", "SurfaceVariant")]},
    "claude": {"onigiri.json": [(role, ground) for ground in ("inverseText", "userMessageBackground") for role in (
        "claude", "inactive", "suggestion", "permission", "remember", "success", "error", "warning", "merged", "planMode",
        "autoAccept", "ide", "briefLabel*")] + [("*himmer", "inverseText", 3)]
               + [("text", ground) for ground in ("userMessageBackground*", "diffAdded*", "diffRemoved*", "selectionBg",
                                                  "bashMessageBackgroundColor", "memoryBackgroundColor")]},
}
# Files where text and ground stand next to each other, and what a line there looks like
INLINE = {
    "yazi": ("flavor.toml", r'(?m)^(?!progress_normal).*fg = "(#\w{6})", bg = "(#\w{6})"'),
    "micro": ("onigiri.micro", r'(#\w{6}),(#\w{6})"'),
    "tmux": ("onigiri.conf", r"(?m)^(?!.*border).*fg=(#\w{6}),bg=(#\w{6})"),
    "zellij": ("onigiri.kdl", r'(?s)base "(#\w{6})"\s+background "(#\w{6})"'),
    "wezterm": ("onigiri.lua", r"bg_color = '(#\w{6})', fg_color = '(#\w{6})'"),
    "alacritty": ("onigiri.toml", r'(?:foreground|text) = "(#\w{6})"\n(?:background|cursor) = "(#\w{6})"'),
    "rofi": ("onigiri.rasi", r"background-color: (#\w{6})(?:ff)?;\s+text-color: (#\w{6})"),
    "waybar": ("onigiri.css", r"background: (#\w{6});\s+color: (#\w{6})"),
    "wofi": ("style.css", r"background-color: (#\w{6});\s+(?:background-image: none;\s+)?color: (#\w{6})"),
    "neovim": ("onigiri.lua", r"fg = c\.(\w+), bg = c\.(\w+)"),
    "fish": ("onigiri.fish", r"(\w{6})(?: --[a-z]+)* --background=(\w{6})"),
    "wlogout": ("onigiri.css", r"background-color: (#\w{6});\s+border-color: #\w{6};\s+color: (#\w{6})"),
}


def pairs(target, files):
    """(what, text, ground, contrast it needs) for all text that a target colours."""
    for path, content in files.items():
        for text in content.split('"light": {') if target == "noctalia" else [content]:  # a palette for each mode
            colors = named(text)
            for text_name, ground_name, *least in PAIRS.get(target, {}).get(path.name, ()):
                for name in fnmatch.filter(colors, text_name):
                    grounds = [ground_name]
                    if "*" in text_name and "*" in ground_name:
                        grounds = [name.replace(text_name.strip("*"), ground_name.strip("*"))]
                    for ground in fnmatch.filter(colors, grounds[0]):
                        if ground != name:
                            yield f"{name} on {ground}", colors[name], colors[ground], *(least or [4.5])
            name, pattern = INLINE.get(target, ("", ""))
            if path.name == name:
                for pair in re.findall(pattern, text):
                    a, b = (colors.get(part) or f"#{part.lstrip('#')}" for part in pair)
                    if a != b and pair != ("border", "surface"):  # Yazi's markers are bars, and lines may be faint
                        yield " on ".join(pair), a, b, 4.5


def rendered(target, theme, ctx):
    stage = Stage(ctx)
    target.render(theme, stage)
    write(stage)
    return stage


@pytest.fixture
def everything_installed(ctx, monkeypatch):
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")


@pytest.mark.parametrize("id", sorted({*PAIRS, *INLINE}))
def test_text_can_be_read_on_what_it_stands_on(ctx, home, everything_installed, id):
    target, hard, seen = get_targets([id])[0], {}, 0
    ctx.claude.mkdir()
    for seed in SEEDS:
        theme = palette(seed)
        stage = rendered(target, theme, ctx)
        files = {change.path: change.after.decode() for change in stage.file_changes() if change.after}
        for what, text, ground, least in pairs(id, files):
            seen += 1
            if c.contrast(text, ground) < least - 0.01:
                hard.setdefault(what, (seed, text, ground, round(c.contrast(text, ground), 2)))
    assert seen >= len(SEEDS), "the patterns above find nothing in these files any more"
    assert not hard


def test_qt_and_kde_can_be_read():
    hard = {}
    on = {0: 10, 6: 9, 8: 1, 13: 12, 14: 9, 15: 9, 19: 18, 20: 9}  # places of text and its ground in a list of qt6ct
    for seed in SEEDS:
        theme = palette(seed)
        for line in gtk.qt_palette(theme).splitlines()[2:]:
            roles = [f"#{color.strip()[3:]}" for color in line.split("=")[1].split(",")]
            hard |= {(seed, text): (roles[text], roles[ground]) for text, ground in on.items()
                     if c.contrast(roles[text], roles[ground]) < 4.49}
        for group in gtk.kde_colors(theme).split("\n\n"):
            colors = {name: c.from_rgb(*map(int, rgb.split(","))) for name, rgb in re.findall(r"(\w+)=([\d,]+)", group)}
            hard |= {(seed, group[:30], name): (color, colors["BackgroundNormal"]) for name, color in colors.items()
                     if name.startswith("Foreground") and c.contrast(color, colors["BackgroundNormal"]) < 4.49}
    assert not hard


def test_terminal_programs_can_be_read():
    """Text without a ground of its own stands on the terminal's background."""
    hard = {}
    for seed in SEEDS:
        theme = palette(seed)
        look, colors = Look(theme), {}
        for source in (vars(look), vars(apps.palette(theme))):
            colors |= {name: color for name, color in source.items() if c.is_color(color) and name not in (
                "background", "bg", "surface", "overlay", "border", "on_accent")}
        hard |= {f"{name} {seed}": (color, look.background) for name, color in colors.items()
                 if c.contrast(color, look.background) < 4.49}
        for style in ("lean", "classic", "rainbow"):
            pieces = {name: look.background if color == "normal" else f"#{color}"
                      for name, color in tide_colors(look, style).items()}
            for name, color in pieces.items():
                part, _, state = name.partition("_color")
                ground = pieces.get(f"{part}_bg_color{state}", pieces.get(f"{part}_bg_color", look.background))
                if "_bg_color" not in name and not name.startswith("prompt_") and c.contrast(color, ground) < 4.49:
                    hard[f"Tide {style} {name} {seed}"] = color, ground
    assert not hard


# ---- every field, every target
WORDS = ("Some Name-2", "a", "100% (yes), #1 = ok; [x]", "- *", "0", "true", "null", "Ünï ⏻ 漢字", "x" * 60, " two  spaces ", "/",
         "@", ":", "//", "--", ";", "#", "[main]", "%", "a=b", "&")


def wild(seed):
    """A theme with any number of settings, and all kinds of values that the schema lets through."""
    rng = random.Random(seed)
    values = dict(palette(seed).values)
    share = rng.choice((0.1, 0.5, 1))
    for key, field in schema.fields().items():
        if rng.random() > share or key in values or field.kind == "path":
            continue
        ends = [end for end in (field.min, field.max) if end is not None] or [0, 1e9, -3]
        candidates = {"color": [any_color(rng)], "bool": [True, False], "enum": field.choices, "int": [*map(int, ends), 1],
                      "float": [*ends, sum(ends) / len(ends), 1.0], "name": WORDS, "line": WORDS,
                      "list": [[], list(field.choices or WORDS), [rng.choice(field.choices or WORDS)]],
                      "map": [{}, {"Mod+F12": "close-window", "Print": "screenshot"}]}[field.kind]
        while True:  # some words are refused, which is fine
            try:
                values[key] = field.check(rng.choice(candidates))
                break
            except OnigiriError:
                pass
    return replace(palette(seed), values=values, _cache={})


SYNTAX = {".toml": tomllib.loads, ".json": json.loads, ".kdl": kdl.parse}


@pytest.mark.parametrize("target", all_targets(), ids=lambda target: target.id)
def test_any_theme_goes_in_and_out(ctx, home, everything_installed, target):
    """No crash, files that can be parsed, no change the second time, and nothing left behind by one theme or at the end."""
    if (CONFIGS / target.id).is_dir():
        shutil.copytree(CONFIGS / target.id, home, dirs_exist_ok=True)
    yours, settings = snapshot(home), {name: dict(provider.values) for name, provider in ctx.providers.items()}
    for seed in SEEDS:
        theme = wild(seed)
        stage = rendered(target, theme, ctx)
        for change in stage.file_changes():
            if change.after is not None and change.path.suffix in SYNTAX:
                SYNTAX[change.path.suffix](change.after.decode())
        again = rendered(target, theme, ctx)
        assert not again.file_changes() and not again.setting_changes(), seed
        if seed % 5 == 0:
            with_history = snapshot(home)
            stage = Stage(ctx)
            target.eject(stage)
            write(stage)
            for name, values in settings.items():  # the engine puts these back
                ctx.providers[name].values = dict(values)
            left = snapshot(home)
            assert left.keys() == yours.keys(), seed
            assert {name for name in yours if left[name].rstrip(b"\n") != yours[name].rstrip(b"\n")} == set(), seed
            rendered(target, theme, ctx)
            assert snapshot(home) == with_history, "an earlier theme left something behind"
