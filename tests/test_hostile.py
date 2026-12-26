"""Hostile text in every setting that takes text, for all targets at once.

A value is refused, or it ends up in the configs as exactly that text: the files are the ones of a harmless value with only
the value exchanged. Then the programs that read those files are asked what they understood, as far as they are installed.
"""

import configparser
import json
import re
import shutil
import subprocess
import tomllib
import unicodedata

import pytest
from test_targets import CONFIGS

from onigiri import kdl, keys, schema
from onigiri.errors import OnigiriError, ThemeError
from onigiri.stage import Stage
from onigiri.targets import all_targets, gtk
from onigiri.theme import dump, parse

TEXT = [f for f in schema.fields().values() if f.kind in ("name", "line", "list")]
PLAIN = "Zq plain qZ"
ATTACKS = {
    "a new line": 'Zq\ninclude /tmp/evil\nqZ', "a carriage return": "Zq\rshell evil\rqZ", "other line ends": "Zq\u2028\u2029\x85\x0b\x0cqZ",
    "the end of a text": 'Zq" ; } evil { "qZ', "the other quote": "Zq') os.execute('evil') --qZ", "a command": "Zq$(evil)`evil`${HOME}qZ",
    "a comment": "Zq # // /* */ -- ; qZ", "CSS": "Zq}*{background:url(file:///etc/passwd)}@import qZ", "backslashes": 'Zq\\" \\n \\u0022 \\qZ',
    "escape sequences": "Zq\x1b]52;c;ZXZpbA==\x07\x9b2JqZ", "nothing": "Zq\0qZ", "markup": "Zq<b>&amp;</b>&#10;qZ",
    "a font of two": "Zq:size=99,Other:file=/etc/passwdqZ", "a way out": "Zq/../../../../etc/passwdqZ", "a format": "Zq%s%n%{}{0}qZ",
    "brackets": "Zq]] ]=] [[section]] [x]qZ", "backwards": "Zq\u202e\u2066evil\u2069\u202cqZ", "a tag nobody sees": "Zq\u200b\ufeff\u2060qZ",
    "half a letter": "Zq\ud800qZ", "far too long": "Zq" + "x" * 100_000 + "qZ", "as long as it gets": "Zq" + "x" * 115 + "qZ",
    "accents": "Zq é 梅 💥 qZ", "all that a name may have": "Zq .,+-()&@:/_ qZ"}


@pytest.fixture
def everywhere(home, ctx, monkeypatch):
    """render(value) -> every file and setting, with the configs of all tests in place and every program installed."""
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")
    for folder in CONFIGS.iterdir():
        shutil.copytree(folder, home, dirs_exist_ok=True)

    class Anything(list):
        def __contains__(self, name):
            return True

    for name in ("installed_fonts", "installed_cursor_themes", "installed_icon_themes"):
        monkeypatch.setattr(gtk, name, lambda *_, **__: Anything())
    base = parse('[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="#e46767"\n', "x")

    def render(values):
        theme = base.with_values(values)
        assert parse(dump(theme), "x").values == theme.values, "a stored theme says something else"
        found = {}
        for target in all_targets():
            stage = Stage(ctx)
            target.render(theme, stage)
            found |= {str(c.path.relative_to(home)): (c.after or b"").decode() for c in stage.file_changes()}
            found |= {f"{s.provider} {s.key}": s.after or "" for s in stage.setting_changes()}
        return found

    return render


def ways_to_write(value):
    """As it is, and inside of the quotes of JSON, in JSON and in JSON in JSON."""
    once = json.dumps(value, ensure_ascii=False)[1:-1]
    return dict.fromkeys((json.dumps(once, ensure_ascii=False)[1:-1], once, json.dumps(value)[1:-1], value))


def without(text, value):
    for written in ways_to_write(value):
        text = text.replace(written, "\1")
    return re.sub(r"\[[0-9a-f]{12}\]", "[mark]", text)  # Onigiri's own marks for values that it has set aside


def accepted(value):
    found = {}
    for field in TEXT:
        try:
            wanted = [value, "two"] if field.kind == "list" else value
            assert field.check(wanted) == wanted
            found[field.key] = wanted
        except ThemeError as error:
            assert len(str(error)) < 300 and str(error).isprintable()
    return found


@pytest.mark.parametrize("attack", ATTACKS)
def test_text_stays_text(everywhere, attack):
    values = accepted(ATTACKS[attack])
    if not values:
        return
    ours, plain = everywhere(values), everywhere({key: [PLAIN, "two"] if isinstance(v, list) else PLAIN for key, v in values.items()})
    assert ours.keys() == plain.keys()
    for name in ours:
        assert without(ours[name], ATTACKS[attack]) == without(plain[name], PLAIN), name


def test_no_text_can_hold_what_ends_a_text():
    """Whatever character Unicode has to offer."""
    for code in (*range(0x3000), 0xD800, 0xFEFF, 0xE0001, 0xE0041):
        sign = chr(code)
        ends = unicodedata.category(sign) in ("Cc", "Cs", "Zl", "Zp") or sign in "\"'`\\{}$<>" or keys._HIDDEN.search(sign)
        for field in TEXT:
            if ends:
                with pytest.raises(ThemeError):
                    field.check([f"a{sign}b"] if field.kind == "list" else f"a{sign}b")


# ---- what the programs themselves make of it
def ask(*argv, text=""):
    if not shutil.which(argv[0]):
        pytest.skip(f"{argv[0]} is not installed")
    return subprocess.run(argv, input=text, capture_output=True, text=True, timeout=30)


NAMES = [text for text in ATTACKS.values() if "terminal.font" in accepted(text)]


@pytest.mark.parametrize("name", NAMES)
def test_programs_read_the_same_name(everywhere, tmp_path, name):
    files = everywhere({"terminal.font": name, "launcher.font": name, "cursor.theme": name, "icons.theme": name, "fonts.ui": name,
                        "fonts.mono": name})
    alacritty = tomllib.loads(files[".config/alacritty/onigiri.toml"])
    assert {part["family"] for part in alacritty["font"].values() if isinstance(part, dict)} == {name}
    cursor, = [node for node in kdl.parse(files[".config/niri/onigiri.kdl"]) if node.name == "cursor"]
    assert cursor.child("xcursor-theme").value == name
    ini = configparser.RawConfigParser(strict=False, inline_comment_prefixes=None, allow_no_value=True)
    ini.read_string(files[".config/fuzzel/onigiri.ini"])
    assert ini["main"]["icon-theme"] == name
    first = next(line for line in files[".local/share/icons/default/index.theme"].splitlines() if line.startswith("Inherits"))
    assert first == f"Inherits={name}", "libXcursor takes the first one"


@pytest.mark.parametrize("name", NAMES)
def test_wezterm_reads_the_same_name(everywhere, tmp_path, name):
    lua = """package.preload.wezterm = function() return setmetatable({font = function(n) io.write('[', n, ']') return n end},
             {__index = function() return function(...) return ... end end}) end
             os.execute = function() io.write('EVIL') end
             local made = dofile(arg[1]); if type(made) == 'table' and made.apply_to_config then made.apply_to_config({}) end"""
    (tmp_path / "ask.lua").write_text(lua)
    (tmp_path / "onigiri.lua").write_text(everywhere({"terminal.font": name})[".config/wezterm/onigiri.lua"])
    said = ask("lua", str(tmp_path / "ask.lua"), str(tmp_path / "onigiri.lua"))
    assert f"[{name}]" in said.stdout and "EVIL" not in said.stdout, said.stderr


def test_kitty_reads_the_same_names(everywhere, tmp_path):
    code = "import sys; from kitty.config import load_config\nfor f in sys.argv[1:]: print(repr(load_config(f).font_family))"
    paths = []
    for number, name in enumerate(NAMES):
        paths.append(tmp_path / f"{number}.conf")
        paths[-1].write_text(everywhere({"terminal.font": name})[".config/kitty/onigiri.conf"])
    said = ask("kitty", "+runpy", code, *map(str, paths))
    lines = said.stdout.splitlines()
    assert len(lines) == len(NAMES) and all(name in line for name, line in zip(NAMES, lines)), said.stdout + said.stderr


def test_json_holds_the_same_lines(everywhere):
    for text in ATTACKS.values():
        if "fastfetch.separator" not in accepted(text):
            continue
        files = everywhere({"fastfetch.separator": text, "claude.spinner_verbs": [text]})
        assert json.loads(files[".claude/settings.json"])["spinnerVerbs"]["verbs"] == [text]
        line, = [line for line in files[".config/fastfetch/config.jsonc"].splitlines() if line.strip().startswith('"separator"')]
        assert json.loads("{" + line.strip().rstrip(",") + "}") == {"separator": text}


@pytest.mark.parametrize("values", [{"terminal.font_size": number} for number in
                                    (float("nan"), float("inf"), float("-inf"), 1e999, -1, 10**400, True, "12")])
def test_numbers_that_are_none(values):
    text = f'terminal.font_size = {values["terminal.font_size"]!r}'.replace("True", "true").replace("'", '"')
    with pytest.raises(ThemeError):
        parse(f'colors = {{background="#101014", text="#e8e6e3", accent="#e46767"}}\n{text}\n', "x")


# ---- hotkeys
WORDS = ('kitty "; } spawn-at-startup "evil"', "a\\", "a\nb", "// x", "/* x", '"#', "é 梅 💥", "r#\"x\"#", "{ } ; /-", "")


def test_niri_reads_the_same_commands(everywhere, tmp_path):
    binds = {f"Mod+F{i}": keys.check_action(kdl.inline(kdl.make("spawn", "x", word))) for i, word in enumerate(WORDS, 1)}
    text = everywhere({"keys.binds": binds})[".config/niri/onigiri.kdl"]
    section, = [node for node in kdl.parse(text) if node.name == "binds"]
    assert {node.name: node.children[0].values for node in section.children} == {
        f"Mod+F{i}": ["x", word] for i, word in enumerate(WORDS, 1)}
    (tmp_path / "config.kdl").write_text(text)
    said = ask("niri", "validate", "-c", str(tmp_path / "config.kdl"))
    assert said.returncode == 0, said.stderr
