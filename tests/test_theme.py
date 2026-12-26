import os

import pytest

from onigiri import color as c
from onigiri import schema, theme as t
from onigiri.errors import ThemeError

MINIMAL = '[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="#e46767"\n'


def test_three_colours_are_enough(theme):
    for key, field in schema.fields().items():
        value = theme.get(key)
        if field.kind == "color" and field.default is not None:
            assert c.is_color(value), key
    assert theme.mode == "dark"
    assert c.contrast(theme["colors.error"], theme["colors.background"]) >= 4.4


def test_light_themes_work():
    light = t.parse(MINIMAL.replace("#101014", "#faf8f5").replace("#e8e6e3", "#22201e").replace("#e46767", "#b03a3a"), "light")
    assert light.mode == "light"
    for role in ("error", "success", "warning", "info", "muted"):
        assert c.contrast(light[f"colors.{role}"], light["colors.background"]) >= 3.5, role


def test_unset_means_leave_alone(theme):
    for key in ("terminal.font", "terminal.opacity", "cursor.theme", "wallpaper.path", "fonts.ui"):
        assert theme.get(key) is None


@pytest.mark.parametrize("bad", [
    '[terminal]\nfont = "x\\nshell curl evil"', "[terminal]\nfont = 'a\"b'", "[terminal]\nopacity = 7", "[terminal]\nopacity = nan",
    '[terminal]\nopacity = "1"', '[colors]\nsurface = "red"', '[cursor]\nsize = 3.5', '[cursor]\nsize = true',
    '[wallpaper]\npath = "/tmp/$(id).png"', '[terminal]\nfont = "$(id)"', '[terminal]\nfont = "a;b"', '[terminal]\nfont = "a#b"',
    '[terminal]\nfont = "-x"',
])
def test_dangerous_or_wrong_values_are_refused(bad):
    base = MINIMAL if not bad.startswith("[colors]") else ""
    with pytest.raises(ThemeError):
        t.parse(base + (bad if base else MINIMAL + bad.split("\n", 1)[1]), "bad")


@pytest.mark.parametrize("text", ["", "x =", '[colors]\nbackground="#000"', "schema = 99\n" + MINIMAL, 'schema = "a"\n' + MINIMAL,
                                  "a=" + "[" * 5000 + "]" * 5000, 'name = "a\\u0007b"\n' + MINIMAL])
def test_broken_files_say_so(text):
    with pytest.raises(ThemeError):
        t.parse(text, "bad")


def test_unknown_settings_are_only_a_warning():
    parsed = t.parse(MINIMAL + '[future]\nthing = 1\n[terminal]\nwarp = 9\n', "x")
    assert len(parsed.warnings) == 2


def test_round_trip(ctx, theme):
    changed = theme.with_values({"terminal.opacity": 0.86, "terminal.font": "MesloLGS Nerd Font", "cursor.size": 32,
                                 "keys.binds": {"Mod+T": 'spawn "kitty"', "Mod+Q": "close-window"}})
    again = t.parse(t.dump(changed), "test")
    assert again.values == changed.values
    assert t.dump(again) == t.dump(changed)


def test_library(ctx, theme):
    library = t.Library(ctx)
    made = library.create("Über Rosé!", theme)
    assert made.slug == "uber-rose"
    assert library.load("uber-rose").values == theme.values
    with pytest.raises(ThemeError):
        library.create("uber rose", theme)
    library.delete("uber-rose")
    assert "uber-rose" not in library.slugs()


@pytest.mark.parametrize("slug", ["../x", "a/b", "", ".hidden", "A", "x" * 65, "a\n"])
def test_slugs_cannot_escape(ctx, slug):
    with pytest.raises(ThemeError):
        t.Library(ctx).load(slug)


def test_wallpaper_moves_along(ctx, theme, tmp_path):
    folder = tmp_path / "pack"
    folder.mkdir()
    (folder / "wall.png").write_bytes(b"png")
    source = t.parse(MINIMAL + '[wallpaper]\npath = "wall.png"\n', "pack", folder=folder)
    saved = t.Library(ctx).create("Mine", source)
    assert saved.wallpaper().read_bytes() == b"png"
    assert saved.wallpaper().is_relative_to(ctx.user_themes)


def test_with_values_checks(theme):
    with pytest.raises(ThemeError):
        theme.with_values({"terminal.opacity": 3})
    with pytest.raises(ThemeError):
        theme.with_values({"colors.accent": None})
    assert theme.with_values({"terminal.opacity": 0.5}).with_values({"terminal.opacity": None}).get("terminal.opacity") is None


def test_field_lookup():
    assert schema.field("accent").key == "colors.accent"
    with pytest.raises(ThemeError) as error:
        schema.field("colours.accent")
    assert "colors.accent" in error.value.hint
    assert schema.field("terminal.cursor_blink").parse("yes") is True


def test_every_picture_moves_along(ctx, tmp_path):
    folder = tmp_path / "pack"
    (folder / "sub").mkdir(parents=True)
    for name, data in {"a.png": b"one", "sub/a.png": b"two"}.items():
        (folder / name).write_bytes(data)
    source = t.parse(MINIMAL + '[wallpaper]\npath = "a.png"\n[boot]\nwallpaper = "sub/a.png"\n[fastfetch]\nlogo_image = "a.png"\n',
                     "pack", folder=folder)
    saved = t.Library(ctx).create("Copy", source)
    found = {key: saved.path(key) for key in ("wallpaper.path", "boot.wallpaper", "fastfetch.logo_image")}
    assert [path.read_bytes() for path in found.values()] == [b"one", b"two", b"one"]
    assert all(path.is_relative_to(ctx.user_themes) for path in found.values())
    assert t.Library(ctx).save(saved).values == saved.values  # saving again in the same place moves nothing


def test_a_theme_does_not_collect_private_files(ctx, tmp_path):
    folder = tmp_path / "pack"
    folder.mkdir()
    (tmp_path / "hosts.yml").write_text("oauth_token: x")
    (tmp_path / "real.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(40))
    (folder / "link.png").symlink_to(tmp_path / "hosts.yml")
    source = t.parse(MINIMAL + '[wallpaper]\npath = "../hosts.yml"\n[boot]\nwallpaper = "link.png"\n'
                     '[fastfetch]\nlogo_image = "../real.png"\n', "pack", folder=folder)
    t.Library(ctx).create("Copy", source)
    assert sorted(p.name for p in (ctx.user_themes / "copy").iterdir()) == ["real.png", "theme.toml"]


@pytest.mark.parametrize("line", ["gaps = inf", "gaps = nan", "gaps = " + "9" * 5000, "inactive_opacity = " + "9" * 400,
                                  "gaps = " + "[" * 90 + "]" * 90])
def test_impossible_numbers(line):
    with pytest.raises(ThemeError) as error:
        t.parse(MINIMAL + "[niri]\n" + line + "\n", "x")
    assert len(error.value.message) < 200


def test_a_theme_that_cannot_be_read_hides_no_other(ctx):
    for name, text in (("huge", MINIMAL + "#" * t.MAX_THEME), ("locked", MINIMAL)):
        (ctx.user_themes / name).mkdir(parents=True)
        (ctx.user_themes / name / "theme.toml").write_text(text)
    (ctx.user_themes / "locked/theme.toml").chmod(0)
    found = list(t.Library(ctx).all())
    broken = [theme.message for theme in found if isinstance(theme, ThemeError)]
    assert len(found) == len(t.Library(ctx).slugs()) and any("huge is larger" in message for message in broken)
    assert os.geteuid() == 0 or len(broken) == 2


def test_nothing_is_saved_that_could_not_be_loaded(ctx):
    library, path = t.Library(ctx), ctx.user_themes / "mine/theme.toml"
    path.parent.mkdir(parents=True)
    path.write_text(text := MINIMAL + "#" * (t.MAX_THEME - len(MINIMAL)))
    with pytest.raises(ThemeError):
        library.save(library.load("mine").with_values({"niri.gaps": 3}))
    assert path.read_text() == text


def test_impossible_entries_of_a_list():
    for entry in (int("f" * 5000, 16), "'" * 5000, None):
        with pytest.raises(ThemeError) as error:
            schema.field("claude.spinner_verbs").check([entry])
        assert len(error.value.message) < 200


@pytest.mark.parametrize("path", ["~nobody-of-that-name/x.png", "~root/x.png"])
def test_other_home_folders_are_no_paths(path):
    with pytest.raises(ThemeError):
        schema.field("wallpaper.path").check(path)


# ---- saving into a file that somebody edits by hand
BY_HAND = """# My theme, do not touch the red!
name = 'Mine'

[terminal]   # first, because I like it
opacity=0.9# see-through
font = "Meslo"

[colors]
accent = "#E46767"      # the red
text = '#e8e6e3'
background = "#111"  # night

[future]
thing = [1, 2, # two
  3]
"""


@pytest.fixture
def by_hand(ctx):
    path = ctx.user_themes / "mine/theme.toml"
    path.parent.mkdir(parents=True)
    path.write_text(BY_HAND)
    return path


def test_saving_changes_only_what_changed(ctx, by_hand):
    library = t.Library(ctx)
    changed = library.load("mine").with_values({
        "terminal.opacity": 0.8, "terminal.font": None, "colors.accent": "#77aadd", "colors.error": "#ff5555", "niri.gaps": 8,
        "keys.binds": {"Mod+T": 'spawn "kitty"'}})
    saved = library.save(changed)
    assert saved.values == changed.values == library.load("mine").values
    assert by_hand.read_text() == BY_HAND.replace("opacity=0.9#", "opacity=0.8#").replace('font = "Meslo"\n', "").replace(
        '"#E46767"', '"#77aadd"').replace("# night\n", '# night\nerror = "#ff5555"\n') + (
        "\n[niri]\ngaps = 8\n\n[keys]\n\"Mod+T\" = 'spawn \"kitty\"'\n")
    assert [p.name for p in by_hand.parent.iterdir()] == ["theme.toml"]
    library.save(saved)
    assert library.save(saved.with_values({"keys.binds": None})).get("keys.binds") is None


def test_notes_inside_a_list_stay(ctx, by_hand):
    by_hand.write_text(BY_HAND.replace("[terminal]", 'skip = [  # too slow\n  "btop",  # and this\n]\n[terminal]'))
    library = t.Library(ctx)
    library.save(t.replace(library.load("mine"), skip=("btop", "cava")))
    assert '# too slow\n# and this\nskip = ["btop", "cava"]\n[terminal]' in by_hand.read_text()


def test_saving_the_same_changes_nothing(ctx, by_hand):
    t.Library(ctx).save(t.Library(ctx).load("mine"))
    assert by_hand.read_text() == BY_HAND


@pytest.mark.parametrize("text", [
    'colors = { background = "#111", text = "#eee", accent = "#e46767" } # short\n',
    '[colors\nbackground = "#111"\n'])
def test_a_file_that_cannot_be_edited_is_kept_as_a_copy(ctx, by_hand, theme, text):
    """Written in a way that is too clever, or broken while it was open in the window."""
    by_hand.write_text(text)
    mine = t.replace(theme, slug="mine", folder=by_hand.parent)
    assert t.Library(ctx).save(mine).values == theme.values
    assert by_hand.with_name("theme.toml.bak").read_text() == text


def test_files_of_our_own_stay_tidy(ctx, theme):
    library = t.Library(ctx)
    saved = library.create("Mine", theme)
    saved = library.save(saved.with_values({"terminal.opacity": 0.9, "colors.surface": "#222222", "niri.gaps": 3}))
    assert (saved.folder / "theme.toml").read_text() == t.dump(saved)


# ---- colours that belong together
def bundled(slug):
    return t.parse((t.BUILTIN_DIR / f"{slug}.toml").read_text(), slug)


@pytest.mark.parametrize("slug", ["shio", "sakura", "tamago", "ume"])
def test_text_on_the_accent_follows_a_new_accent(slug):
    changed = bundled(slug).with_values({"colors.accent": "#e46767"})
    assert c.contrast(changed["colors.accent_text"], "#e46767") >= 4.5
    assert not changed.hard_to_read()


def test_a_terminal_of_the_other_brightness():
    for slug, ground in (("shio", "#101010"), ("ume", "#fbf7ef"), ("sakura", "#1e1e2e")):
        changed = bundled(slug).with_values({"terminal.background": ground})
        assert not changed.hard_to_read()
        assert c.contrast(changed["terminal.foreground"], ground) >= 7
        assert all(c.contrast(color, ground) >= 3 for color in changed.ansi[1:]), slug
        assert c.contrast(changed.ansi[0], ground) < 2, "black is still a quiet background"
        assert c.contrast(changed["terminal.cursor"], ground) >= 3


def test_colours_chosen_on_purpose_stay(theme):
    chosen = theme.with_values({"colors.accent_text": "#ffffff", "colors.accent": "#e46767", "terminal.color8": "#303030"})
    assert chosen["colors.accent_text"] == "#ffffff" and chosen["terminal.color8"] == "#303030"
    assert chosen.hard_to_read() == [("colors.accent_text", "colors.accent"), ("terminal.color8", "terminal.background")]
    again = chosen.with_values({"colors.background": "#121216", "terminal.opacity": 0.9})
    assert again["terminal.color8"] == "#303030", "it was as faint as that before"
    assert again.readable("terminal.color8", "#101014") == "#303030"


@pytest.mark.parametrize("change", [
    {"terminal.color1": "#200000"}, {"terminal.foreground": "#202030"}, {"terminal.cursor_text": "#ffcc11"},
    {"terminal.selection_fg": "#ccccff"}])
def test_a_faint_text_does_not_cost_you_its_background(theme, change):
    """You set one colour. If it cannot be read, that is worth a warning, but nothing else may change."""
    grounds = {"terminal.background": "#000022", "terminal.cursor": "#ffcc00", "terminal.selection_bg": "#ddddff"}
    before = theme.with_values(grounds)
    after = before.with_values(change)
    assert after.values == {**before.values, **change} and after.hard_to_read()


@pytest.mark.parametrize("background, text", [
    ("#fdf6e3", "#657b83"), ("#fdf6e3", "#586e75"), ("#002b36", "#839496"), ("#ffffff", "#4c6ee2"), ("#1a1b26", "#787c99")])
def test_panels_of_a_pale_theme(background, text):
    """Solarized and friends: a step that can be seen, and never one that makes the text much weaker."""
    pale = t.Theme("x", "x", {"colors.background": background, "colors.text": text, "colors.accent": "#268bd2"})
    for name, least in (("surface", 1.04), ("overlay", 1.1)):
        panel = pale[f"colors.{name}"]
        assert least < c.contrast(panel, background) < 1.3
        assert c.contrast(panel, text) > 0.84 * c.contrast(background, text)
        assert c.contrast(panel, pale.readable("colors.text", panel)) >= 4.5


def test_every_derived_colour_can_be_read():
    import random

    dice = random.Random(7)
    for _ in range(60):
        background, accent, terminal = (f"#{dice.randrange(1 << 24):06x}" for _ in range(3))
        text = c.ensure_contrast(f"#{dice.randrange(1 << 24):06x}", background, 7)
        if c.contrast(text, background) < 7:
            continue
        for extra in ({}, {"terminal.background": terminal}):
            made = t.Theme("x", "x", {"colors.background": background, "colors.text": text, "colors.accent": accent, **extra})
            assert all(c.contrast(made[key], made[ground]) >= 4.5 for key, ground, _ in t.READ_ON), made.values


def test_the_documentation_is_up_to_date():
    import subprocess
    import sys
    from pathlib import Path

    done = subprocess.run([sys.executable, Path(__file__).parent.parent / "dev/docs", "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
