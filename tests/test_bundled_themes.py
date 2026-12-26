"""The themes that come with Onigiri are read by people all day, so they have to be readable, complete and different."""

import itertools
import math

import pytest

from onigiri import color as c
from onigiri import schema
from onigiri.theme import BUILTIN_DIR, dump, parse

THEMES = {path.stem: parse(path.read_text(encoding="utf-8"), path.stem, folder=path.parent, builtin=True)
          for path in sorted(BUILTIN_DIR.glob("*.toml"))}
ROLES = [f.name for f in schema.CORE_FIELDS if f.section == "colors"]
HUES = {1: ("red", 27), 2: ("green", 135), 3: ("yellow", 82), 4: ("blue", 250), 5: ("magenta", 335), 6: ("cyan", 185)}


def distance(a, b):
    return math.dist(c.oklab(a), c.oklab(b))


@pytest.fixture(params=THEMES, ids=str)
def bundled(request):
    return THEMES[request.param]


def test_there_is_a_choice():
    assert len(THEMES) >= 12 and "ume" in THEMES
    assert sum(not t.dark for t in THEMES.values()) >= 3, "some for bright rooms"


def test_complete_and_nothing_but_colours(bundled):
    assert not bundled.warnings and not bundled.author and not bundled.skip
    assert bundled.name.lower() == bundled.slug
    assert 20 < len(bundled.description) < 90 and "\n" not in bundled.description
    wanted = {f"colors.{role}" for role in ROLES} | {f"terminal.color{i}" for i in range(16)}
    assert wanted <= set(bundled.values), "every colour is chosen by hand"
    assert set(bundled.values) - wanted <= {"terminal.selection_bg", "terminal.selection_fg"}


def test_files_look_like_saved_ones(bundled):
    """So that your own copy differs only in what you changed."""
    assert (BUILTIN_DIR / f"{bundled.slug}.toml").read_text(encoding="utf-8") == dump(bundled)


def test_text_is_readable(bundled):
    limits = {"text": 7, "subtext": 4.5, "muted": 3.5, "accent": 4.5, "secondary": 4.5, "success": 4.5, "warning": 4.5,
              "error": 4.5, "info": 4.5}
    background = bundled["colors.background"]
    for role, least in limits.items():
        assert c.contrast(bundled[f"colors.{role}"], background) >= least, role
    for i in range(1, 16):
        assert c.contrast(bundled.ansi[i], background) >= (3.5 if i == 8 else 4.5), i
    for ground in ("surface", "overlay"):
        assert c.contrast(bundled["colors.text"], bundled[f"colors.{ground}"]) >= 7, ground
        assert c.contrast(bundled["colors.subtext"], bundled[f"colors.{ground}"]) >= 4.5, ground
    assert c.contrast(bundled["colors.muted"], bundled["colors.surface"]) >= 3.3
    assert c.contrast(bundled["colors.accent_text"], bundled["colors.accent"]) >= 4.5
    assert c.contrast(bundled["terminal.selection_fg"], bundled["terminal.selection_bg"]) >= 6


def test_takuan_keeps_its_promise():
    theme = THEMES["takuan"]
    surfaces = {"background", "surface", "overlay", "border", "accent_text"}
    readable = [theme[f"colors.{role}"] for role in ROLES if role not in surfaces]
    for ground in ("background", "surface", "overlay"):
        for value in readable + theme.ansi[1:]:
            assert c.contrast(value, theme[f"colors.{ground}"]) >= 7


def test_surfaces_step_evenly(bundled):
    ladder = ("background", "surface", "overlay", "border", "muted", "subtext", "text")
    steps = [c.oklch(bundled[f"colors.{role}"])[0] for role in ladder]
    assert steps == sorted(steps, reverse=not bundled.dark)
    for a, b in zip(steps, steps[1:]):
        assert abs(a - b) > 0.02


def test_terminal_colours_are_what_they_are_called(bundled):
    for i, (name, hue) in HUES.items():
        for index in (i, i + 8):
            _, chroma, angle = c.oklch(bundled.ansi[index])
            assert abs((angle - hue + 180) % 360 - 180) < 45, f"colour {index} is not {name}"
            assert chroma > 0.02, f"colour {index} is grey"
    for a, b in itertools.combinations(range(1, 7), 2):
        assert distance(bundled.ansi[a], bundled.ansi[b]) > 0.05, (a, b)
        assert distance(bundled.ansi[a + 8], bundled.ansi[b + 8]) > 0.05, (a + 8, b + 8)
    for i in range(1, 7):
        assert distance(bundled.ansi[i], bundled.ansi[i + 8]) > 0.04, f"bright {i} looks like the normal one"


def test_no_two_are_nearly_the_same():
    for a, b in itertools.combinations(THEMES.values(), 2):
        ground = distance(a["colors.background"], b["colors.background"])
        accent = distance(a["colors.accent"], b["colors.accent"])
        assert ground + accent > 0.1, f"{a.slug} and {b.slug}"
