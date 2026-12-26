"""fastfetch and fetch. fastfetch itself reads the results back where it is installed."""

import json
import re
import shutil
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri.errors import TargetError
from onigiri.stage import Stage
from onigiri.targets import fetchers as f
from onigiri.targets import get_targets
from onigiri.targets.base import HEADER
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
PALETTES = {
    "dark": 'background="#101014"\ntext="#e8e6e3"\naccent="#7aa2f7"',
    "red": 'background="#0a0a0a"\ntext="#e8e6e3"\naccent="#e46767"',
    "light": 'background="#faf6ef"\ntext="#2a2622"\naccent="#a83a3a"',
}
needs_fastfetch = pytest.mark.skipif(not shutil.which("fastfetch"), reason="fastfetch is not installed")


def make(name="dark", extra="", section="fastfetch"):
    return parse(f"[colors]\n{PALETTES[name]}\n[{section}]\n{extra}\n", name)


def write(stage):
    for change in stage.file_changes():
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()


def apply(ctx, theme, target="fastfetch"):
    stage = Stage(ctx)
    get_targets([target])[0].render(theme, stage)
    write(stage)
    return stage


def eject(ctx, target="fastfetch"):
    stage = Stage(ctx)
    get_targets([target])[0].eject(stage)
    write(stage)


def load(path):
    """Read JSONC the slow, simple way: drop comments outside of texts, and commas before a closing bracket."""
    text = re.sub(r'("(?:[^"\\]|\\.)*")|//[^\n]*|/\*.*?\*/', lambda m: m[1] or "", path.read_text(), flags=re.S)
    return json.loads(re.sub(r'("(?:[^"\\]|\\.)*")|,(\s*[}\]])', lambda m: m[1] or m[2], text))


@pytest.fixture
def config(home):
    shutil.copytree(CONFIGS / "fastfetch", home, dirs_exist_ok=True)
    return home / ".config/fastfetch/config.jsonc"


# ---- reading JSON with comments
@pytest.mark.parametrize("text", ['{}', ' // x\n{"a": [1, {"b": "}"}, null,], /* } */ "c": -1.5e3}\n// end',
                                  '{"a":"\\"//", "b":[]}', '\r\n{\r\n\t"a" : true\r\n}\r\n'])
def test_parse_jsonc(text):
    root = f.parse_jsonc(text)
    assert text[root.start] == "{" and text[root.end - 1] == "}"


@pytest.mark.parametrize("text, line", [("", 1), ("{", 1), ('{"a": 1', 1), ('{\n"a" 1}', 2), ('{"a":\n}', 2), ("[]", 1),
                                        ('{} x', 1), ('{"a": "x\n"}', 1), ('{"a": 1 "b": 2}', 1), ("{,}", 1),
                                        ("/* {}", 1), ('{"a": [1}', 1)])
def test_parse_jsonc_says_where_the_mistake_is(text, line):
    with pytest.raises(ValueError, match=f"line {line}:"):
        f.parse_jsonc(text)


def test_deeply_nested_file():
    with pytest.raises(ValueError, match="nested"):
        f.parse_jsonc('{"a":' + "[" * 100000 + "]" * 100000 + "}")


def test_find_colors(config):
    text = config.read_text()
    found = [text[s.start:s.end] for s in f.find_colors(text, f.parse_jsonc(text))]
    assert found[:4] == ["38;2;235;188;186", "#c4a7e7", "38;2;224;222;244", "38;2;144;140;170"]
    assert {"@220", "38;5;217", "#e0def4", "38;2;156;207;216", "#31748f"} <= set(found)
    assert "#123456" not in found and "38;2;1;2;3" not in found and len(found) == 15


@pytest.mark.parametrize("code, color", [("38;2;1;2;3", "#010203"), ("48;2;255;0;0", "#ff0000"), ("#abc", "#aabbcc"),
                                         ("@196", "#ff0000"), ("38;5;232", "#080808"), ("38;5;255", "#eeeeee"),
                                         ("38;5;7", None), ("@999", None), ("38;2;1;2;999", None)])
def test_color_codes(code, color):
    assert f._to_hex(code) == color


# ---- repainting
def test_comments_layout_and_names_stay(ctx, config):
    before = config.read_text()
    apply(ctx, make())
    after = config.read_text()
    blank = lambda text: re.sub(r"[34]8;[25][\d;]+|#[0-9a-f]{6}\b|@\d+", "C", text)  # noqa: E731
    assert blank(after).startswith(blank(before))
    new = load(config)
    assert new["display"]["color"]["title"] == "blue" and new["modules"][4]["outputColor"] == "31"
    assert new["logo"]["color"]["1"] == c.sgr("#7aa2f7"), "the most used colour becomes the accent"
    assert new["display"]["color"]["keys"].startswith("1;38;2;")


@pytest.mark.parametrize("name", PALETTES)
def test_repainted_text_is_readable(ctx, config, name):
    theme = make(name)
    apply(ctx, theme)
    new = load(config)["display"]
    for code in (new["color"]["keys"], new["color"]["output"], new["percent"]["color"]["red"]):
        assert c.contrast(f._to_hex(code.removeprefix("1;")), theme["terminal.background"]) >= 3.9


def test_no_drift(ctx, config):
    apply(ctx, make("dark"))
    first = config.read_bytes()
    for name in ("light", "red", "light", "dark", "red", "dark"):
        apply(ctx, make(name))
    assert config.read_bytes() == first
    apply(ctx, make("light", 'layout="boxes"\nlogo="none"'))
    apply(ctx, make("dark"))
    assert config.read_bytes() == first


def test_eject_gives_the_file_back(ctx, config, home):
    files = {p: p.read_bytes() for p in (home / ".config/fastfetch").iterdir()}
    apply(ctx, make("light", 'layout="full"\nlogo="small"\nseparator=" - "'))
    eject(ctx)
    assert {p: p.read_bytes() for p in (home / ".config/fastfetch").iterdir()} == files


def test_your_edits_survive(ctx, config):
    apply(ctx, make("dark"))
    text = config.read_text()
    added = '"os",\n    { "type": "cpu", "keyColor": "38;2;255;0;0" }, // new\n    "kernel",'
    text = text.replace('"os", "kernel",', added)
    config.write_text(text.replace('"padding": { "top": 1', '"padding": { "top": 3'))
    apply(ctx, make("light"))
    eject(ctx)
    expected = (CONFIGS / "fastfetch/.config/fastfetch/config.jsonc").read_text().replace('"os", "kernel",', added)
    assert config.read_text() == expected.replace('"padding": { "top": 1', '"padding": { "top": 3')


def test_your_own_logo_after_a_themes_logo(ctx, config):
    apply(ctx, make("dark", 'logo="small"'))
    node = f.parse_jsonc(config.read_text()).get("logo")
    text = config.read_text()
    config.write_text(text[:node.start] + '"debian"' + text[node.end:])
    apply(ctx, make("dark"))
    assert load(config)["logo"] == "debian"


def test_config_without_colours_gets_the_accent(ctx, home):
    config = home / ".config/fastfetch/config.jsonc"
    config.parent.mkdir(parents=True)
    for text in ('{"modules": ["title", "os"]}', '{\r\n  "display": { "separator": " " },\r\n  "modules": ["os"]\r\n}\r\n', "{}",
                 '{ "display": {}, "logo": null }', '{"display": null}'):
        config.write_bytes(text.encode())
        apply(ctx, make())
        assert load(config)["display"]["color"]["keys"] == c.sgr("#7aa2f7"), text
        eject(ctx)
        assert config.read_bytes().rstrip(b"\n") == text.encode().rstrip(b"\n")


def test_new_config(ctx, home):
    config = home / ".config/fastfetch/config.jsonc"
    apply(ctx, make())
    assert HEADER in config.read_text() and load(config)["modules"] and load(config)["logo"]["type"] == "auto"
    apply(ctx, make("light", 'layout="compact"\nlogo="none"'))
    assert load(config)["logo"] == {"type": "none"} and load(config)["display"]["key"]["type"] == "icon"
    eject(ctx)
    assert not config.exists()


@pytest.mark.parametrize("text", ["", "  \n"])
def test_empty_config(ctx, home, text):
    config = home / ".config/fastfetch/config.jsonc"
    config.parent.mkdir(parents=True)
    config.write_text(text)
    apply(ctx, make())
    assert load(config)["modules"]


def test_broken_config_is_reported(ctx, config):
    config.write_text('{\n  "modules": [ "os"\n}\n')
    with pytest.raises(TargetError, match=r"config.jsonc has a mistake in line 3"):
        get_targets(["fastfetch"])[0].render(make(), Stage(ctx))


# ---- configs that only the shell knows about
def test_config_used_by_the_shell_function(ctx, config, home):
    old = home / ".config/fastfetch/old.jsonc"
    before = old.read_bytes()
    stage = apply(ctx, make("dark", 'layout="compact"'))
    kitty = load(home / ".config/fastfetch/inside-kitty.jsonc")
    assert kitty["logo"]["type"] == "kitty-direct", "the picture stays, unless the theme has a logo of its own"
    assert kitty["display"]["key"]["type"] == "icon"
    assert old.read_bytes() == before, "only mentioned in a comment"
    assert not stage.notes


def test_configs_elsewhere_are_left_alone(ctx, config, home):
    outside = home / "fast.jsonc"
    outside.write_text("{}")
    for command in ("fastfetch -c ~/fast.jsonc", "fastfetch --config=neofetch", "fastfetch -c ../fetch/config.jsonc"):
        (home / ".bashrc").write_text(command + "\n")
        stage = apply(ctx, make())
        assert outside.read_text() == "{}" and "keeps its look" in stage.notes[0]
    for command in ("fastfetch -c none", "# fastfetch -c other", "fastfetch",
                    "fastfetch -c \"$HOME/.config/fastfetch/old.jsonc\""):
        (home / ".bashrc").write_text(command + "\n")
        assert not apply(ctx, make()).notes, command
    assert "onigiri" in (home / ".config/fastfetch/old.jsonc").read_text()


def test_a_broken_second_config_is_no_reason_to_stop(ctx, config, home):
    kitty = home / ".config/fastfetch/inside-kitty.jsonc"
    kitty.write_text("{ nonsense")
    stage = apply(ctx, make())
    assert kitty.read_text() == "{ nonsense" and "inside-kitty.jsonc has a mistake" in stage.notes[0]


def test_a_config_is_still_ours_when_the_shell_no_longer_uses_it(ctx, config, home):
    kitty = home / ".config/fastfetch/inside-kitty.jsonc"
    before = kitty.read_bytes()
    apply(ctx, make("dark"))
    (home / ".config/fish/functions/fastfetch.fish").unlink()
    apply(ctx, make("red"))
    assert c.sgr("#e46767") in kitty.read_text()
    eject(ctx)
    assert kitty.read_bytes() == before


def test_damaged_lines_in_a_second_config(ctx, config, home):
    apply(ctx, make("dark"))
    kitty = home / ".config/fastfetch/inside-kitty.jsonc"
    kitty.write_text(kitty.read_text().replace("// <<< onigiri fastfetch", ""))
    damaged = kitty.read_bytes()
    stage = apply(ctx, make("light"))
    assert kitty.read_bytes() == damaged and "damaged" in stage.notes[0]
    assert c.sgr(f.Look(make("light")).accent) in config.read_text()


def test_eject_does_not_fail_on_a_file_with_a_mistake(ctx, config):
    """All apps are ejected together, so one broken file would keep Onigiri in all of them."""
    apply(ctx, make())
    config.write_text(config.read_text().replace('"modules": [', '"modules": [ [', 1))
    eject(ctx)
    assert "onigiri" not in config.read_text() and '"modules": [ [' in config.read_text()


def test_windows_line_ends(ctx, config):
    before = config.read_bytes().replace(b"\n", b"\r\n")
    config.write_bytes(before)
    apply(ctx, make("light", 'layout="boxes"\nlogo="small"\nseparator=" - "'))
    assert load(config)["logo"]["type"] == "small"
    apply(ctx, make("dark"))
    eject(ctx)
    assert config.read_bytes() == before


# ---- logo
def test_logo_picture(ctx, config, home, installed):
    installed("kitty")
    picture = home / "my logo.png"
    stage = apply(ctx, make("dark", f'logo="image"\nlogo_image="{picture}"'))
    assert "cannot use" in stage.notes[0] and load(config)["logo"]["source"] == "arch"
    picture.write_bytes(b"\x89PNG")
    apply(ctx, make("dark", f'logo="image"\nlogo_image="{picture}"\nlogo_width=20'))
    logo = load(config)["logo"]
    assert (logo["type"], logo["source"], logo["width"]) == ("kitty-direct", str(picture), 20)
    assert "names none" in apply(ctx, make("dark", 'logo="image"')).notes[0]


# ---- fastfetch agrees
@needs_fastfetch
@pytest.mark.parametrize("extra", ["", 'layout="compact"\nlogo="auto"', 'layout="full"\nseparator=" · "',
                                   'layout="boxes"\nlogo="small"', 'logo="none"'])
@pytest.mark.parametrize("own", [True, False])
def test_fastfetch_accepts_it(ctx, home, extra, own):
    if own:
        shutil.copytree(CONFIGS / "fastfetch", home, dirs_exist_ok=True)
    target, stage, theme = get_targets(["fastfetch"])[0], Stage(ctx), make("light", extra)
    target.render(theme, stage)
    assert target.check(theme, stage) == []


@needs_fastfetch
def test_check_tells_old_mistakes_from_new_ones(ctx, config):
    config.write_text('{"display": {"nosuch": 1}, "modules": [{"type": "command", "text": "touch ran"}]}')
    target, stage = get_targets(["fastfetch"])[0], Stage(ctx)
    target.render(make(), stage)
    problem, = target.check(make(), stage)
    assert not problem.fatal and "nosuch" in problem.message


# ---- fetch
def test_fetch_settings(ctx, home):
    shutil.copytree(CONFIGS / "fetch", home, dirs_exist_ok=True)
    config = home / ".config/fetch/config"
    before = config.read_text()
    apply(ctx, make("light", 'speed=2.5\nspin="y"\nshading="blocks"\nbox=true\nsize=1', "fetch"), "fetch")
    text = config.read_text()
    assert text.startswith(before)
    assert text.splitlines()[-6:-1] == ["shading_mode=blocks", "spin=y", "speed=2.5", "size=1", "box=1"]
    apply(ctx, make("light", "", "fetch"), "fetch")
    assert "blocks" not in config.read_text()
    eject(ctx, "fetch")
    assert config.read_text() == before


def test_fetch_without_config_still_lists_everything(ctx, home):
    config = home / ".config/fetch/config"
    apply(ctx, make("dark", "", "fetch"), "fetch")
    assert config.read_text().startswith("os\nhost\n") and "\ncolors\n" in config.read_text()
    eject(ctx, "fetch")
    assert not config.exists()


@pytest.mark.parametrize("color", ["#ffffff", "#e8e6e3", "#e46767", "#7aa2f7", "#010203", "#c8c8c8", "#64c8ff"])
def test_fetch_label_is_never_cut_off(color):
    theme = parse(f'[colors]\nbackground="#101014"\ntext="#dddddd"\naccent="#e46767"\n', "t")
    code = f.Fetch()._label(f.Look(theme), color)
    assert len(code) <= 15
    near = f._to_hex(code) or theme.ansi[int(code.split(";")[-1])]
    assert sum((a - b) ** 2 for a, b in zip(c.oklab(near), c.oklab(color))) ** 0.5 < 0.06
