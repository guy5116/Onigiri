"""Launchers. None of them needs to be installed: each format is read here by the app's own rule for what wins."""

import re
from pathlib import Path

import pytest

from onigiri.color import contrast
from onigiri.stage import Stage
from onigiri.targets import get_targets
from onigiri.targets.launchers import LAUNCHER_FIELDS
from onigiri.theme import parse
from test_terminals import ini_sees, put, run  # noqa: F401  (put and run are fixtures)

LIGHT = parse('[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n', "light")
FULL = {"launcher.font": "Iosevka", "launcher.width": 640, "launcher.radius": 14, "launcher.border_width": 2,
        "launcher.opacity": 0.9, "launcher.icons": True, "launcher.position": "top", "launcher.lines": 9,
        "launcher.layout": "list"}
NAMES = ("fuzzel", "rofi", "wofi", "tofi")


def rules(text):
    """CSS and rasi: selector -> properties, later ones replacing earlier ones. Fails on anything that is not a rule."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"^\s*//.*$|^\s*@\S+ [^\n]*;?$", "", text, flags=re.M)
    found = {}
    rest = text
    while rest.strip():
        match = re.match(r"\s*([^{}]+?)\s*\{([^{}]*)\}", rest)
        assert match, f"not a rule: {rest[:80]!r}"
        for selector in match[1].split(","):
            into = found.setdefault(" ".join(selector.split()), {})
            for line in filter(str.strip, match[2].split(";")):
                key, colon, value = line.partition(":")
                assert colon, line
                into[key.strip()] = value.strip()
        rest = rest[match.end():]
    return found


def tofi_sees(path):
    """Later options win; includes are read where they stand, from the folder of the file; [ and ; start comments."""
    found = {}
    for line in path.read_text().splitlines():
        if line.strip() and line.strip()[0] not in "#;[":
            key, equals, value = (part.strip() for part in line.partition("="))
            assert equals, line
            if key == "include":
                found |= tofi_sees(path.parent / value)
            else:
                found[key] = value.strip('"')
    return found


def wofi_sees(path):
    """Everything after # is a comment. The last value wins."""
    lines = (line.partition("#")[0].partition("=") for line in path.read_text().splitlines())
    return {key.strip(): value.strip() for key, equals, value in lines if equals}


def test_fields_are_the_shared_ones():
    """Noctalia's launcher reads the same keys."""
    assert {f.key: f.kind for f in LAUNCHER_FIELDS} == {
        "launcher.font": "name", "launcher.width": "int", "launcher.radius": "int", "launcher.border_width": "int",
        "launcher.opacity": "float", "launcher.icons": "bool", "launcher.position": "enum", "launcher.lines": "int",
        "launcher.layout": "enum"}
    assert all(f.optional for f in LAUNCHER_FIELDS)


# ---- fuzzel
def test_fuzzel_colours_only_unless_asked(run, put, home, theme):
    path = put(".config/fuzzel/fuzzel.ini", "font=Old:size=13\nlines=12\n[colors]\nbackground=ff0000ff\n[border]\nradius=3\n")
    run("fuzzel", theme)
    seen = ini_sees(home, path)
    assert seen["colors", "background"] == "101014ff" and seen["colors", "border"] == "e46767ff"
    assert seen["main", "font"] == "Old:size=13" and seen["main", "lines"] == "12" and seen["border", "radius"] == "3"
    assert ("main", "width") not in seen


def test_fuzzel_everything(run, put, home, theme):
    path = put(".config/fuzzel/fuzzel.ini", "font=Old:size=13\n[colors]\nbackground=ff0000ff\n[key-bindings]\ncancel=Escape")
    run("fuzzel", theme.with_values({**FULL, "icons.theme": "Papirus"}))
    seen = ini_sees(home, path)
    assert seen["colors", "background"] == "101014e6" and seen["main", "font"] == "Iosevka:size=13"
    assert {k[1]: v for k, v in seen.items() if k[0] == "border"} == {"width": "2", "radius": "14", "selection-radius": "10"}
    assert (seen["main", "anchor"], seen["main", "lines"], seen["main", "icons-enabled"]) == ("top", "9", "yes")
    assert seen["main", "icon-theme"] == "Papirus" and seen["key-bindings", "cancel"] == "Escape"


@pytest.mark.parametrize("yours, characters", [("", 58), ("font=X:size=24\n", 29), ("horizontal-pad=0\n", 67),
                                               ("horizontal-pad=lots\nfont=X:size=0\n", None)])
def test_fuzzel_width_in_characters(run, put, home, theme, yours, characters):
    path = put(".config/fuzzel/fuzzel.ini", yours)
    run("fuzzel", theme.with_values({"launcher.width": 640}))
    width = int(ini_sees(home, path)["main", "width"])
    assert width == characters or characters is None and width >= 10


# ---- rofi
def test_rofi_replaces_colours_but_not_the_layout_of_a_theme(run, home, theme, put):
    path = put(".config/rofi/config.rasi", 'configuration { show-icons: false; }\n@theme "mine"\n')
    run("rofi", theme)
    assert path.read_text().rstrip().split("\n")[-2:] == ['@import "onigiri"', "// <<< onigiri rofi"]
    ours = rules((path.parent / "onigiri.rasi").read_text())
    assert ours["window"] == {"background-color": "#101014ff", "border-color": "#e46767"}
    assert ours["element selected.normal"] == {"background-color": "#e46767", "text-color": "#101014"}
    keys = {key for properties in ours.values() for key in properties}
    assert keys <= {"background-color", "text-color", "border-color", "handle-color", "placeholder-color", "separatorcolor"}
    assert ours["*"]["separatorcolor"] == ours["*"]["border-color"], "or the lines keep the dark teal of rofi's own theme"


def test_rofi_everything(run, home, theme, put):
    path = put(".config/rofi/config.rasi", '* { font: "Old Sans 3 10.5"; }\n')
    run("rofi", theme.with_values({**FULL, "launcher.layout": "grid", "icons.theme": "Papirus"}))
    ours = rules((path.parent / "onigiri.rasi").read_text())
    assert ours["configuration"] == {"show-icons": "true", "icon-theme": '"Papirus"'}
    assert ours["*"]["font"] == '"Iosevka 10.5"'
    window = ours["window"]
    assert (window["width"], window["location"], window["border"], window["border-radius"]) == ("640px", "north", "2px", "14px")
    assert ours["listview"]["columns"] == "4" and ours["listview"]["lines"] == "3", "9 results fit in 3 rows"
    assert ours["element"]["orientation"] == "vertical"


def test_rofi_theme_selector_does_not_hide_the_theme(run, home, theme, put):
    path = put(".config/rofi/config.rasi", "configuration {}\n")
    run("rofi", theme)
    path.write_text(path.read_text() + '@theme "/usr/share/rofi/themes/Arc.rasi"\n')
    run("rofi", theme)
    text = path.read_text()
    assert text.index("@theme") < text.index('@import "onigiri"') and text.count(">>> onigiri") == 1


# ---- wofi
def test_wofi_your_rules_stay_and_the_theme_comes_last(run, home, theme, put):
    config = put(".config/wofi/config", "width=42%\nprompt=Find\\#\n")
    style = put(".config/wofi/style.css", "/* mine */\n#entry:selected { background-color: #ff0000; padding: 3px }")
    run("wofi", theme)
    assert wofi_sees(config)["width"] == "42%" and wofi_sees(config)["gtk_dark"] == "true"
    seen = rules(style.read_text())
    assert seen["#entry:selected"]["background-color"] == "#e46767" and seen["#entry:selected"]["padding"] == "3px"
    assert "border-radius" not in seen["#window"] and "padding" not in seen.get("#entry", {})
    run("wofi", LIGHT.with_values({**FULL, "launcher.layout": "grid"}))
    seen, options = rules(style.read_text()), wofi_sees(config)
    assert seen["#window"]["background-color"] == "rgba(250, 246, 239, 0.9)" and seen["*"]["font-family"] == '"Iosevka"'
    assert options == {"width": "640", "prompt": "Find\\", "gtk_dark": "false", "lines": "5", "location": "top",
                       "allow_images": "true", "columns": "2"}


@pytest.mark.parametrize("line, themed", [
    ("stylesheet=dark.css", True), ("stylesheet = dark.css  # at night", True),
    ("#stylesheet=/elsewhere/x.css\nstylesheet=dark.css", True),
    ("style={home}/.config/wofi/dark.css", True), ("style = dark.css", False),
    ("style=/elsewhere/dark.css", False), ("stylesheet=../dark.css", False)])
def test_wofi_other_stylesheets(run, home, theme, put, line, themed):
    config = put(".config/wofi/config", line.format(home=home) + "\n")
    other = put(".config/wofi/dark.css", "#text { color: #ff0000; }\n")
    stage = run("wofi", theme)
    assert ("onigiri" in other.read_text()) == themed and bool(stage.notes) != themed
    assert not (home / ".config/wofi/style.css").exists()
    run("wofi", None)
    assert "onigiri" not in config.read_text() + other.read_text()


# ---- tofi
def test_tofi(run, home, theme, put):
    path = put(".config/tofi/config", "; mine\n[style]\nfont = Old\nwidth = 40%\n"
               "background-color = #ff0000\nselection-background = #f00")
    run("tofi", theme)
    seen = tofi_sees(path)
    assert (seen["font"], seen["width"]) == ("Old", "40%")
    assert (seen["background-color"], seen["selection-background"]) == ("#101014ff", "#00000000")
    run("tofi", theme.with_values(FULL))
    seen = tofi_sees(path)
    assert (seen["font"], seen["width"], seen["anchor"], seen["num-results"]) == ("Iosevka", "640", "top", "9")
    assert (seen["corner-radius"], seen["border-width"], seen["outline-width"]) == ("14", "2", "0")


# ---- all of them
@pytest.mark.parametrize("name", NAMES)
def test_text_stays_readable(run, home, name):
    """An accent close to the background must not make the prompt or the selected result vanish."""
    dim = parse('[colors]\nbackground = "#1e1e2e"\ntext = "#cdd6f4"\naccent = "#313244"\n', "dim")
    for theme in (LIGHT, dim):
        run(name, theme)
        background, folder = theme["colors.background"], home / f".config/{name}"
        if name == "fuzzel":
            seen = {k[1]: "#" + v[:6] for k, v in ini_sees(home, folder / "fuzzel.ini").items() if k[0] == "colors"}
            pairs = [(seen[k], background) for k in ("prompt", "match", "input", "text")]
            pairs += [(seen["selection-text"], seen["selection"]), (seen["selection-match"], seen["selection"])]
        elif name == "tofi":
            seen = tofi_sees(folder / "config")
            pairs = [(seen[k], background) for k in ("prompt-color", "selection-color", "default-result-color")]
        else:
            seen = rules((folder / {"rofi": "onigiri.rasi", "wofi": "style.css"}[name]).read_text())
            if name == "rofi":
                chosen = seen["element selected.normal"]
                pairs = [(seen["prompt"]["text-color"], background), (chosen["text-color"], chosen["background-color"])]
            else:
                pairs = [(seen["#text"]["color"], background),
                         (seen["#text:selected"]["color"], seen["#entry:selected"]["background-color"])]
        for text, behind in pairs:
            assert contrast(text, behind) >= 3.5, (theme.slug, text, behind)


@pytest.mark.parametrize("name", NAMES)
def test_linked_config_folder(ctx, home, theme, name):
    """Dotfiles that live elsewhere: paths are not resolved, so the links stay links."""
    (home / "dots" / name).mkdir(parents=True)
    (home / ".config" / name).symlink_to(home / "dots" / name)
    stage = Stage(ctx)
    get_targets([name])[0].render(theme, stage)
    changes = stage.file_changes()
    assert changes and all(change.path.is_relative_to(Path(home / ".config" / name)) for change in changes)


@pytest.mark.parametrize("app, name, added, ours", [
    ("tmux", ".config/tmux/tmux.conf", 'source-file -q "$XDG_CONFIG_HOME/tmux/themes/noctalia.conf"', "source-file -q"),
    ("fuzzel", ".config/fuzzel/fuzzel.ini", "include=~/.config/fuzzel/themes/noctalia", "include="),
])
def test_what_noctalia_adds_at_the_end_does_not_win(run, put, theme, app, name, added, ours):  # noqa: F811
    path = put(name, "# yours\n")
    run(app, theme)
    path.write_text(path.read_text() + added + "\n")
    run(app, theme)
    lines = [line for line in path.read_text().splitlines() if line.startswith(ours)]
    assert lines[0] == added and "onigiri" in lines[-1] and len(lines) == 2
    run(app, None)
    assert added in path.read_text() and "onigiri" not in path.read_text()
