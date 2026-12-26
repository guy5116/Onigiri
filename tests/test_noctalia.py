"""The Noctalia shell: its palette file, its settings, and what it is told."""

import json
import re

import pytest

from onigiri import color as c
from onigiri.ctx import Result
from onigiri.stage import Stage
from onigiri.targets import get_targets
from onigiri.targets.noctalia import SCHEME, Noctalia, _meaning, counterpart, does_itself, templates_on, variant
from onigiri.theme import parse

DARK = parse('[colors]\nbackground = "#101014"\ntext = "#e8e6e3"\naccent = "#e46767"\n', "dark")
LIGHT = parse('[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n', "light")
PASTEL = parse('[colors]\nbackground = "#fbf7f4"\ntext = "#3a3335"\naccent = "#f2b8c6"\n', "pastel")
YELLOW = parse('[colors]\nbackground = "#ffffff"\ntext = "#000000"\naccent = "#ffe100"\n', "yellow")


@pytest.fixture
def target():
    return Noctalia()  # a new one, because it remembers the names of the bars


@pytest.fixture
def shell(ctx):
    """What Noctalia says at first, in the words of version 5.8."""
    values = ctx.providers["noctalia"].values
    values.update({"scheme": "wallpaper dysfunctional", "mode": "dark", "wallpaper": "/pics/old one.png",
                   "config:bar.order": "[ 'default', 'side' ]", "config:shell.font_family": "''"})
    return values


def apply(target, theme, ctx, eject=False):
    stage = Stage(ctx)
    target.eject(stage) if eject else target.render(theme, stage)
    files, settings = stage.file_changes(), stage.setting_changes()
    for change in files:
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()
    for change in settings:
        ctx.providers["noctalia"].set({change.key: change.after})
    return stage, files, settings


def palette(ctx):
    return json.loads((ctx.config / "noctalia/palettes/Onigiri.json").read_text())


# ---- colours
@pytest.mark.parametrize("theme", [DARK, LIGHT, YELLOW, PASTEL], ids=lambda t: t.slug)
def test_both_modes_can_be_read(ctx, target, shell, theme):
    apply(target, theme, ctx)
    for mode in ("dark", "light"):
        colors = palette(ctx)[mode]
        for ground, words in (("mSurface", "mOnSurface"), ("mSurfaceVariant", "mOnSurfaceVariant"), ("mHover", "mOnHover"),
                              ("mSecondary", "mOnSecondary"), ("mTertiary", "mOnTertiary"), ("mError", "mOnError")):
            assert c.contrast(colors[ground], colors[words]) >= 4.4, (mode, ground)
        for words in ("mPrimary", "mSecondary", "mTertiary", "mError"):  # Noctalia writes with these as well
            assert c.contrast(colors["mSurface"], colors[words]) >= 4.5 <= c.contrast(colors["mSurfaceVariant"], colors[words])
        assert (c.luminance(colors["mSurface"]) < 0.5) == (mode == "dark")
        flat = [*(v for v in colors.values() if isinstance(v, str)), *colors["terminal"]["normal"].values(),
                *colors["terminal"]["bright"].values()]
        assert len(flat) == 32 and all(re.fullmatch("#[0-9a-f]{6}", v) for v in flat)


def test_the_theme_itself_is_not_changed(ctx, target, shell):
    apply(target, LIGHT, ctx)
    assert palette(ctx)["light"] == variant(LIGHT) and palette(ctx)["light"]["mSurface"] == "#faf6ef"
    assert shell["mode"] == "light" and shell["scheme"] == SCHEME


def test_counterpart_keeps_the_hue():
    for theme in (DARK, LIGHT):
        other = counterpart(theme)
        assert other.dark != theme.dark
        turn = abs(c.oklch(other["colors.accent"])[2] - c.oklch(theme["colors.accent"])[2])
        assert min(turn, 360 - turn) < 12


def test_noctalia_accepts_the_palette(ctx, target, shell):
    if not ctx.has("noctalia"):
        pytest.skip("Noctalia is not installed")
    everything = {"bar.position": "left", "bar.opacity": 0.88, "bar.panels": "glass", "bar.border_width": 1.5,
                  "bar.roundness": 1.2, "bar.capsules": True, "wallpaper.fit": "tile"}
    for theme in (DARK, LIGHT.with_values(everything)):
        stage = Stage(ctx)
        target.render(theme, stage)
        assert target.check(theme, stage) == []


def test_a_refused_palette_stops_the_theme(ctx, target, shell, monkeypatch):
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **o: Result(1, "", "error: palette is missing 'mHover'\n")
                        if argv[1] == "theme" else Result(0, "", ""))
    stage = Stage(ctx)
    target.render(DARK, stage)
    problem, = target.check(DARK, stage)
    assert problem.fatal and "mHover" in problem.message


# ---- settings
@pytest.mark.parametrize("text, value", [("'center'", "center"), ("760", 760), ("true", True), ("[ 'default' ]", ["default"]),
                                         ("0.8799999952316284", 0.8799999952316284), (None, None), ("not toml", None)])
def test_values_are_read_as_noctalia_prints_them(text, value):
    assert _meaning(text) == value


def test_same_value_in_other_words_is_no_change(ctx, target, shell):
    shell.update({"config:bar.default.background_opacity": "0.8799999952316284", "config:bar.side.background_opacity": "0.88",
                  "config:bar.default.position": '"left"', "config:bar.default.shadow": "false"})
    theme = DARK.with_values({"bar.opacity": 0.88, "bar.position": "left", "bar.shadow": True})
    _, _, settings = apply(target, theme, ctx)
    changed = {s.key: s.after for s in settings if s.key.startswith("config:")}
    assert changed == {"config:bar.default.shadow": "true", "config:bar.side.shadow": "true"}


def test_place_is_for_the_first_bar_only(ctx, target, shell):
    apply(target, DARK.with_values({"bar.position": "bottom", "bar.radius": 12}), ctx)
    assert shell["config:bar.default.position"] == "'bottom'" and "config:bar.side.position" not in shell
    assert shell["config:bar.default.radius"] == shell["config:bar.side.radius"] == "12"


def test_a_bar_with_an_unusual_name(ctx, target, shell):
    """Setting something under a wrong name would create another bar."""
    shell["config:bar.order"] = "[ 'My Bar' ]"
    stage, _, settings = apply(target, DARK.with_values({"bar.radius": 12}), ctx)
    assert "My Bar" in stage.notes[0] and not any(s.key.startswith("config:bar") for s in settings)


def test_a_plain_theme_changes_colours_only(ctx, target, shell):
    _, files, settings = apply(target, DARK, ctx)
    assert {s.key for s in settings} == {"scheme"} and len(files) == 1


def test_font_only_if_noctalia_has_one_of_its_own(ctx, target, shell):
    theme = DARK.with_values({"fonts.ui": "Inter"})
    apply(target, theme, ctx)
    assert shell["config:shell.font_family"] == "''"
    shell["config:shell.font_family"] = "'Cantarell'"
    apply(target, theme, ctx)
    assert shell["config:shell.font_family"] == "'Inter'"


def test_wallpaper(ctx, home, target, shell):
    image = pytest.importorskip("PIL.Image")
    for name in ("one picture.png", "two  spaces.png"):
        image.new("RGB", (40, 30), "#336699").save(home / name)
    themed = {name: DARK.with_values({"wallpaper.path": str(home / name)}) for name in
              ("one picture.png", "two  spaces.png", "missing.png")}
    apply(target, themed["one picture.png"], ctx)
    assert shell["wallpaper"] == str(home / "one picture.png")
    stage, _, _ = apply(target, themed["two  spaces.png"], ctx)
    assert "two spaces" in stage.notes[0] and shell["wallpaper"] == str(home / "one picture.png")
    stage, _, _ = apply(target, themed["missing.png"], ctx)
    problem = next(p for p in target.check(themed["missing.png"], stage) if "no picture" in p.message)
    assert not problem.fatal and shell["wallpaper"] == str(home / "one picture.png")


# ---- there and back
def test_eject_returns_to_the_old_colours(ctx, target, shell):
    before = dict(shell)
    apply(target, LIGHT, ctx)
    apply(target, DARK, ctx)
    assert palette(ctx)["before"] == {"scheme": "wallpaper dysfunctional", "mode": "dark"}, "not our own first theme"
    apply(target, None, ctx, eject=True)
    assert shell == before and not (ctx.config / "noctalia/palettes/Onigiri.json").exists()


def test_eject_respects_a_later_choice(ctx, target, shell):
    apply(target, LIGHT, ctx)
    shell["scheme"] = "builtin Catppuccin"
    apply(target, None, ctx, eject=True)
    assert shell["scheme"] == "builtin Catppuccin" and shell["mode"] == "light"


@pytest.mark.parametrize("text", ["", "[]", "{", '{"before": 3}', '{"before": {"scheme": 7}}'])
def test_a_damaged_palette_is_replaced_or_ejected(ctx, target, shell, text):
    file = ctx.config / "noctalia/palettes/Onigiri.json"
    file.parent.mkdir(parents=True)
    file.write_text(text)
    shell["scheme"] = SCHEME
    apply(target, DARK, ctx)
    assert palette(ctx)["before"] == {}
    file.write_text(text)
    apply(target, None, ctx, eject=True)
    assert shell["scheme"] == "builtin Noctalia"


# ---- afterwards
@pytest.fixture
def told(ctx, monkeypatch):
    """Everything Noctalia is asked to do, with the sandbox's skipping of effects still in place."""
    log = []
    real = ctx.runner.run
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **o: (log.append(" ".join(argv[1:])) or real(argv, **o)))
    monkeypatch.setattr(ctx.runner, "which", lambda name: "/usr/bin/noctalia" if name == "noctalia" else None)
    return log


def test_new_colours_under_the_same_name_need_a_nudge(ctx, target, shell, told):
    _, files, settings = apply(target, DARK, ctx)
    assert target.reload(ctx, files, settings) == [] and "msg config-reload" not in told, "selecting it reads it"
    _, files, settings = apply(target, YELLOW.with_values({"colors.background": "#000000", "colors.text": "#ffffff"}), ctx)
    assert not settings
    target.reload(ctx, files, settings)
    assert told.count("msg config-reload") == 1


def test_a_favourite_with_its_own_colours_is_explained(ctx, target, shell, monkeypatch):
    _, files, settings = apply(target, DARK, ctx)
    monkeypatch.setattr(ctx, "sandbox", False)
    monkeypatch.setattr(ctx.runner, "which", lambda name: None)
    for showing, expected in (("wallpaper dysfunctional", 1), (SCHEME, 0), ("", 0)):
        monkeypatch.setattr(ctx.runner, "run", lambda argv, **o: Result(0, showing + "\n", ""))
        assert len([m for m in target.reload(ctx, files, settings) if "favourites" in m]) == expected
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **o: Result(0, "builtin Noctalia\n", ""))
    _, files, settings = apply(target, None, ctx, eject=True)
    assert target.reload(ctx, files, settings) == [], "after ejecting, other colours are what was asked for"


def test_the_login_screen_is_mentioned_not_touched(ctx, target, shell, told, monkeypatch):
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")
    _, files, settings = apply(target, DARK, ctx)
    message, = target.reload(ctx, files, settings)
    assert "greeter-sync" in message and not any("greeter" in line for line in told)
    shell["config:shell.greeter_sync.auto_sync"] = "true"
    assert target.reload(ctx, files, settings) == []
    assert target.reload(ctx, [], []) == []


def test_detect(ctx, target, installed):
    installed()
    assert "not installed" in target.detect(ctx)
    installed("noctalia")
    assert target.detect(ctx) is None


# ---- its templates for other apps
def test_which_apps_noctalia_colours_itself(ctx, installed):
    installed("noctalia")
    config, state = ctx.config / "noctalia", ctx.state / "noctalia/settings.toml"
    config.mkdir(parents=True)
    state.parent.mkdir(parents=True)
    assert templates_on(ctx) == set()
    (config / "a.toml").write_text('[theme.templates]\nbuiltin_ids = ["btop", "gtk4"]\n')
    (config / "b.toml").write_text("not [ toml")
    assert templates_on(ctx) == {"btop", "gtk4"}
    assert "Noctalia colours btop itself" in does_itself(ctx, "btop", "btop") and does_itself(ctx, "cava", "Cava") is None
    state.write_text('[theme.templates]\nbuiltin_ids = ["cava"]\n')  # what was clicked wins over what was written
    assert templates_on(ctx) == {"cava"}
    for text in ("[theme.templates]\nenable_builtin_templates = false\n", '[theme.templates]\nbuiltin_ids = "cava"\n'):
        state.write_text(text)
        assert templates_on(ctx) == set()
    state.write_text('theme = "odd"\n')
    assert templates_on(ctx) == {"btop", "gtk4"}
    installed()
    assert does_itself(ctx, "btop", "btop") is None


@pytest.mark.parametrize("kind, app", [("builtin", "btop"), ("builtin", "cava"), ("community", "yazi"), ("community", "micro"),
                                       ("community", "bat"), ("community", "starship")])
def test_apps_that_noctalia_colours_are_left_to_it(ctx, installed, kind, app):
    """Its script picks its own theme again after every change of the colours, so ours would only last for a moment."""
    installed("noctalia", app)
    ctx.config.mkdir(parents=True, exist_ok=True)
    (ctx.config / "starship.toml").touch()
    [other] = get_targets([app])
    assert other.detect(ctx) is None
    settings = ctx.config / "noctalia/settings.toml"
    settings.parent.mkdir(parents=True)
    settings.write_text(f'[theme.templates]\n{kind}_ids = ["{app}"]\n')
    assert "Noctalia" in other.detect(ctx)
    settings.write_text(f'[theme.templates]\n{kind}_ids = ["{app}"]\nenable_{kind}_templates = false\n')
    assert other.detect(ctx) is None


def test_it_is_missed_if_it_is_used_but_does_not_run(ctx, target, installed):
    installed("noctalia")
    ctx.providers["noctalia"].silent = True
    assert target.detect(ctx) == "Noctalia is not running" and not target.missed(ctx)  # installed, never started
    (ctx.state / "noctalia").mkdir(parents=True)
    (ctx.state / "noctalia/settings.toml").touch()
    assert "onigiri apply" in target.missed(ctx)
    installed()
    assert not target.missed(ctx)
