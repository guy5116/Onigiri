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


def test_the_documentation_is_up_to_date():
    import subprocess
    import sys
    from pathlib import Path

    done = subprocess.run([sys.executable, Path(__file__).parent.parent / "dev/docs", "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
