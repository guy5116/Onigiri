"""Notifications, bars and lock screens: what the shared tests in test_targets.py do not cover."""

import re
import shutil
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri.stage import Stage
from onigiri.targets import notifications
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
LIGHT = '[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n'
TARGETS = {t.id: t for t in notifications.TARGETS}


@pytest.fixture(autouse=True)
def system(tmp_path, monkeypatch) -> Path:
    """An /etc of our own, empty at first."""
    monkeypatch.setattr(notifications, "SYSTEM", tmp_path / "etc")
    return tmp_path / "etc"


@pytest.fixture
def person(home):
    def install(target: str) -> Path:
        shutil.copytree(CONFIGS / target, home, dirs_exist_ok=True)
        return home

    return install


def apply(target, theme, ctx):
    stage = Stage(ctx)
    TARGETS[target].render(theme, stage)
    for change in stage.file_changes():
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after)
    return stage


def put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def rules(css: str, selector: str) -> dict[str, str]:
    """All declarations for a selector, later ones win."""
    found: dict[str, str] = {}
    for heads, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if selector in [" ".join(head.split()) for head in heads.rsplit(";", 1)[-1].split(",")]:
            found |= dict(re.findall(r"([\w-]+):\s*([^;]+);", body))
    return found


# ---- mako
def mako_options(path: Path) -> list[tuple[str, str, str]]:
    """(section, key, value) in the order mako reads them, or an error where mako would refuse the file."""
    section, found = "", []
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("["):
            section = line
            continue
        key, equals, value = line.partition("=")
        assert equals and re.fullmatch(r"[a-z-]+", key), line
        if key == "include":
            assert not section, "mako allows include only before the first section"
            found += mako_options(Path(value.replace("~", str(path.parents[2]), 1)))
        else:
            found.append((section, key, value))
    return found


def test_mako_wins_over_your_general_colours_but_not_over_your_sections(ctx, person, theme):
    conf = person("mako") / ".config/mako/config"
    apply("mako", theme, ctx)
    options = mako_options(conf)
    ours = options.index(("[urgency=critical]", "border-color", theme["colors.error"]))
    assert options.index(("[urgency=critical]", "default-timeout", "0")) > ours
    assert ("", "border-radius", "6") in options and not any(s and key == "border-radius" for s, key, _ in options)


def test_mako_shape_and_font_only_if_asked(ctx, theme):
    apply("mako", theme.with_values({"notifications.radius": 0, "notifications.border_width": 3, "fonts.ui": "Inter"}), ctx)
    text = (ctx.config / "mako/onigiri").read_text()
    assert text.count("border-radius=0\n") == text.count("border-size=3\n") == text.count("font=Inter 11\n") == 3


def test_mako_old_place(ctx, home, theme):
    old = put(home / ".mako/config", "sort=-time\n")
    apply("mako", theme, ctx)
    assert "include=" in old.read_text() and not (ctx.config / "mako/config").exists()


# ---- dunst
def test_dunst_leaves_your_dunstrc_alone(ctx, person, theme):
    person("dunst")
    stage = apply("dunst", theme, ctx)
    assert [change.path.name for change in stage.file_changes()] == ["90-onigiri.conf"]


def test_dunst_without_a_dunstrc_gets_one(ctx, theme):
    """dunst looks for dunstrc.d only next to a dunstrc."""
    apply("dunst", theme, ctx)
    apply("dunst", theme, ctx)
    assert (ctx.config / "dunst/dunstrc").read_text().count(">>> onigiri") == 1


def test_dunst_keeps_the_packaged_settings(ctx, theme, system, monkeypatch):
    """A dunstrc of your own replaces the packaged one, which would change the font, the place and the actions."""
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    put(system / "dunst/dunstrc", "[global]\n    font = Old 8\n")
    packaged = put(system / "xdg/dunst/dunstrc", '[global]\n    font = Monospace 8\n    offset = (10, 50)\n')
    own = ctx.config / "dunst/dunstrc"
    for _ in range(2):
        apply("dunst", theme, ctx)
        text = own.read_text()
        assert packaged.read_text() in text and text.count("[global]") == 1 and "Old 8" not in text
    stage = Stage(ctx)
    TARGETS["dunst"].eject(stage)
    assert not stage.exists(own)


def test_dunst_copy_belongs_to_the_person(ctx, theme, system, monkeypatch):
    """People change what they find in their dunstrc. No later theme may take that back, nor may eject."""
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    packaged = put(system / "xdg/dunst/dunstrc", "[global]\n    origin = top-right\n    offset = (10, 50)\n")
    own = ctx.config / "dunst/dunstrc"
    put(own, "# >>> onigiri start (managed)\n# only a comment\n# <<< onigiri start\n")  # as an earlier version left it
    apply("dunst", theme, ctx)
    put(own, own.read_text().replace("top-right", "bottom-left"))
    packaged.write_text("[global]\n    origin = center\n")
    assert [change.path.name for change in apply("dunst", theme, ctx).file_changes()] == []
    stage = Stage(ctx)
    TARGETS["dunst"].eject(stage)
    assert stage.read(own) == "[global]\n    origin = bottom-left\n    offset = (10, 50)\n"


def test_dunst_colours_are_quoted(ctx, theme):
    apply("dunst", theme, ctx)
    for line in (ctx.config / "dunst/dunstrc.d/90-onigiri.conf").read_text().splitlines()[1:]:
        assert "#" not in line or re.search(r'= "#[0-9a-f]{6}"$', line), "an unquoted # starts a comment"


# ---- style sheets
def test_waybar_imports_last(ctx, person, theme):
    sheet = person("waybar") / ".config/waybar/style.css"
    before = sheet.read_text()
    apply("waybar", theme, ctx)
    assert sheet.read_text().startswith(before) and sheet.read_text().count("@import") == 2


def test_waybar_without_a_sheet_keeps_the_packaged_layout(ctx, theme, system):
    packaged = put(system / "xdg/waybar/style.css", "#clock { padding: 0 10px; }\n")
    for _ in range(2):  # the second time there is a sheet, and it is still ours
        apply("waybar", theme, ctx)
        text = (ctx.config / "waybar/style.css").read_text()
        assert text.index(f'@import url("file://{packaged}");') < text.index('@import url("onigiri.css");')


def test_waybar_without_any_sheet_imports_nothing_that_is_missing(ctx, theme):
    apply("waybar", theme, ctx)
    assert (ctx.config / "waybar/style.css").read_text().count("@import") == 1, "Waybar would not start"


def test_waybar_themes_the_dark_and_light_sheet(ctx, theme):
    for name in ("style-dark.css", "style-light.css"):
        put(ctx.config / "waybar" / name, "* { min-height: 0; }\n")
    apply("waybar", theme, ctx)
    assert not (ctx.config / "waybar/style.css").exists()
    assert all("onigiri.css" in (ctx.config / "waybar" / name).read_text() for name in ("style-dark.css", "style-light.css"))


@pytest.mark.parametrize("background, pills", [("transparent", True), ("rgba(0, 0, 0, 0)", True), ("rgba(0,0,0,0.0)", True),
                                               ("alpha(@base, 0)", True), ("rgba(0, 0, 0, 0.5)", False), ("#1e1e2e", False)])
def test_waybar_keeps_floating_modules_floating(ctx, theme, background, pills):
    put(ctx.config / "waybar/style.css", f"window#waybar {{\n  color: #fff;\n  background: {background};\n}}\n")
    apply("waybar", theme, ctx)
    css = (ctx.config / "waybar/onigiri.css").read_text()
    assert ("background" in rules(css, "window#waybar")) is not pills
    assert rules(css, "window#waybar .module")["background"] == (theme["colors.background"] if pills else "transparent")


@pytest.mark.parametrize("target", ["waybar", "swaync", "wlogout"])
def test_sheets_are_well_formed_and_readable(ctx, theme, target):
    for t in (theme, parse(LIGHT, "light")):
        apply(target, t, ctx)
        css = (ctx.config / target / "onigiri.css").read_text()
        assert css.count("{") == css.count("}") and "None" not in css
        for body in re.findall(r"\{([^{}]*)\}", css):
            pair = dict(re.findall(r"^\s*(background|background-color|color): (#[0-9a-f]{6});", body, re.M))
            if len(pair) == 2:
                assert c.contrast(*pair.values()) >= 4.4, body


def test_waybar_uses_no_css_variables(ctx, theme):
    """GTK 3 does not know them, and Waybar does not start with an unknown property."""
    apply("waybar", theme, ctx)
    assert "--" not in (ctx.config / "waybar/onigiri.css").read_text()


def test_wlogout_buttons_stay_dark_for_the_white_icons(ctx):
    apply("wlogout", parse(LIGHT, "light"), ctx)
    css = (ctx.config / "wlogout/onigiri.css").read_text()
    assert c.contrast(rules(css, "button")["background-color"], "#ffffff") > 7
    assert c.contrast(rules(css, "button:hover")["background-color"], "#ffffff") > 4.5
    assert "background-image" not in css and "background:" not in css, "the icons are background images"


# ---- swaylock
KNOWN = {f"{part}-{state}color" for part in ("inside", "line", "ring", "text") for state in ("", "clear-", "ver-", "wrong-")} | {
    "color", "key-hl-color", "bs-hl-color", "separator-color"}


def test_swaylock_gets_only_options_it_knows(ctx, person, theme):
    """With an unknown one it prints its help and does not lock."""
    conf = person("swaylock") / ".config/swaylock/config"
    before = conf.read_text()
    apply("swaylock", theme, ctx)
    assert conf.read_text().startswith(before)
    for line in conf.read_text().removeprefix(before).splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            assert key in KNOWN and re.fullmatch(r"[0-9a-f]{6}([0-9a-f]{2})?", value), line


def test_swaylock_does_not_shadow_a_system_config(ctx, theme, system):
    put(system / "swaylock/config", "daemonize\n")
    stage = apply("swaylock", theme, ctx)
    assert not stage.file_changes() and "Copy it" in stage.notes[0]


def test_swaylock_old_place(ctx, home, theme):
    old = put(home / ".swaylock/config", "daemonize\n")
    apply("swaylock", theme, ctx)
    assert "ring-color=" in old.read_text() and not (ctx.config / "swaylock/config").exists()


def test_nothing_is_started_in_the_sandbox(ctx):
    for target in notifications.TARGETS:
        assert target.reload(ctx, [], []) == []
    assert ctx.runner.log == []
