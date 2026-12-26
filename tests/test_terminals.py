"""Terminals. Small readers in here follow each app's own rule for what wins, so that tests see what the app would see."""

import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

from onigiri.ctx import Result
from onigiri.errors import ConflictError, TargetError
from onigiri.stage import FileChange, Stage
from onigiri.targets import get_targets, terminals
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
LIGHT = parse('[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n', "light")


@pytest.fixture
def run(ctx, home):
    """run('kitty', theme) renders and writes; returns the stage. theme=None ejects."""

    def go(name, theme):
        [target] = get_targets([name])
        stage = Stage(ctx)
        target.eject(stage) if theme is None else target.render(theme, stage)
        for change in stage.file_changes():
            change.path.parent.mkdir(parents=True, exist_ok=True)
            change.path.unlink() if change.after is None else change.path.write_bytes(change.after)
        return stage

    return go


@pytest.fixture
def put(home):
    def write(path, text):
        path = home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    return write


def with_font(theme, **more):
    return theme.with_values({"terminal.font": "Iosevka Term", **{f"terminal.{k}": v for k, v in more.items()}})


# ---- what the apps would see
def kitty_sees(folder, name="kitty.conf"):
    """The last line wins; includes are read where they stand."""
    found = {}
    for line in (folder / name).read_text().splitlines():
        key, _, value = line.strip().partition(" ")
        if key == "include" and (folder / value.strip()).exists():
            found |= kitty_sees(folder, value.strip())
        elif key and not key.startswith("#"):
            found[key] = value.strip()
    return found


def merge(base, top):
    """Alacritty: tables are merged, everything else is replaced."""
    if isinstance(base, dict) and isinstance(top, dict):
        return base | {k: merge(base[k], v) if k in base else v for k, v in top.items()}
    return top


def alacritty_sees(home, path):
    config = tomllib.loads(path.read_text())
    imports = config.get("general", {}).get("import") or config.get("import") or []
    merged = {}
    for name in imports:
        other = Path(str(name).replace("~", str(home), 1))
        if other.exists():
            merged = merge(merged, alacritty_sees(home, other))
    return merge(merged, config)


def ini_sees(home, path):
    """foot and fuzzel: the last value wins; an included file starts in [main] and does not change where we are."""
    found, section = {}, "main"
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.strip("[]")
        elif "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            if (section, key.strip()) == ("main", "include"):
                found |= ini_sees(home, Path(value.strip().replace("~", str(home), 1)))
            else:
                found[section, key.strip()] = value.strip()
    return found


def ghostty_sees(path):
    """config-file is read after the file that names it. Empty font-family starts the list anew."""
    found, later = {}, []
    for line in path.read_text().splitlines():
        key, equals, value = (part.strip() for part in line.partition("="))
        if not equals or key.startswith("#"):
            continue
        if key == "config-file":
            later.append(path.parent / value.lstrip("?"))
        elif key == "palette":
            index, _, colour = value.partition("=")
            found[f"palette {index.strip()}"] = colour.strip()
        elif key.startswith("font-family"):
            found[key] = [] if value.strip('"') == "" else [*found.get(key, []), value]
        else:
            found[key] = value
    for other in later:
        found |= ghostty_sees(other) if other.exists() else {}
    return found


# ---- kitty
def test_kitty_theme_wins_over_what_stands_above_and_loses_to_what_stands_below(run, put, home, theme):
    conf = put(".config/kitty/kitty.conf", "background #ff0000\ninclude current-theme.conf\nsymbol_map U+E0B0 Symbols")
    put(".config/kitty/current-theme.conf", "foreground #00ff00\ncolor1 #00ff00\n")
    run("kitty", theme)
    seen = kitty_sees(conf.parent)
    assert (seen["background"], seen["foreground"], seen["color1"]) == ("#101014", "#e8e6e3", theme.ansi[1])
    assert seen["symbol_map"] == "U+E0B0 Symbols"
    conf.write_text(conf.read_text() + "color1 #123456\n")
    run("kitty", LIGHT)
    assert kitty_sees(conf.parent)["color1"] == "#123456" and kitty_sees(conf.parent)["background"] == "#faf6ef"


def test_kitty_theme_picker_does_not_hide_the_theme(run, put, home, theme):
    conf = put(".config/kitty/kitty.conf", "font_size 12\n")
    run("kitty", theme)
    put(".config/kitty/current-theme.conf", "background #ff0000\n")
    conf.write_text(conf.read_text() + "\n\n# BEGIN_KITTY_THEME\n# Red\ninclude current-theme.conf\n# END_KITTY_THEME\n")
    run("kitty", theme)
    assert kitty_sees(conf.parent)["background"] == "#101014"
    assert conf.read_text().count(">>> onigiri") == 1


def test_kitty_only_colours_by_default(run, home, theme):
    run("kitty", theme)
    ours = (home / ".config/kitty/onigiri.conf").read_text()
    for key in ("font", "opacity", "blur", "padding", "cursor_shape", "blink", "cursor_trail ", "tab_bar_style", "threshold"):
        assert key not in ours, key


def test_kitty_optional_settings(run, home, theme):
    run("kitty", with_font(theme, padding=16, opacity=0.86, cursor_blink=False, cursor_trail=False, min_contrast=4.5, blur=True))
    seen = kitty_sees(home / ".config/kitty")
    assert seen["window_padding_width"] == "12"  # 16 px are 12 pt
    assert seen["background_opacity"] == "0.86" and seen["cursor_blink_interval"] == "0" and seen["cursor_trail"] == "0"
    assert seen["text_fg_override_threshold"] == "4.5 ratio" and seen["font_family"] == "Iosevka Term"


def test_kitty_says_what_hides_the_theme(run, put, theme):
    put(".config/kitty/kitty.conf", "symbol_map U+0021-U+007E,U+00A1 Comic Sans\nshell_integration no-title\n")
    put(".config/kitty/dark-theme.auto.conf", "background #000000\n")
    notes = " ".join(run("kitty", with_font(theme, cursor_shape="block")).notes)
    assert "Comic Sans" in notes and "no-cursor" in notes and "dark-theme.auto.conf" in notes
    put(".config/kitty/kitty.conf", "symbol_map U+E0B0 Symbols\nshell_integration no-cursor\n")
    (Path(os.environ["HOME"]) / ".config/kitty/dark-theme.auto.conf").unlink()
    assert not run("kitty", with_font(theme, cursor_shape="block")).notes


def kitty_check(ctx, theme):
    [target] = get_targets(["kitty"])
    stage = Stage(ctx)
    target.render(theme, stage)
    return target, stage, target.check(theme, stage)


@pytest.mark.skipif(not shutil.which("kitty"), reason="needs kitty")
def test_kitty_itself_accepts_the_theme(ctx, put, home, theme):
    shutil.copytree(CONFIGS / "kitty", home, dirs_exist_ok=True)
    full = with_font(theme, padding=9, opacity=0.5, cursor_blink=True, cursor_trail=True, min_contrast=3, blur=True,
                     cursor_shape="underline", tab_style="hidden", font_size=11.5)
    for wanted in (theme, LIGHT, full):
        assert kitty_check(ctx, wanted)[2] == []


@pytest.mark.skipif(not shutil.which("kitty"), reason="needs kitty")
def test_kitty_check_tells_old_mistakes_from_ours_and_starts_nothing(ctx, put, home, theme, monkeypatch):
    marker = home / "started"
    program = put("evil.sh", f"#!/bin/sh\ntouch {marker}\n")
    program.chmod(0o755)
    put(".config/kitty/kitty.conf", f"font_size big\ngeninclude {program}\ninclude more.conf\n")
    put(".config/kitty/more.conf", "cursor_shape wobbly\n")
    target, stage, problems = kitty_check(ctx, theme)
    assert [p.fatal for p in problems] == [False, False]
    assert "kitty.conf:1" in problems[0].message and "more.conf:1" in problems[1].message
    assert not marker.exists()
    own = home / ".config/kitty/onigiri.conf"
    stage.write(own, "cursor_shape round\n")
    [problem] = target.check(theme, stage)
    assert problem.fatal and "~/.config/kitty/onigiri.conf:1" in problem.message


def test_kitty_opacity_needs_a_restart_unless_it_is_dynamic(ctx, put, home):
    [target] = get_targets(["kitty"])
    path = home / ".config/kitty/onigiri.conf"
    change = FileChange(path, b"background_opacity 1\n", b"background_opacity 0.8\n")
    assert target.reload(ctx, [change], []) == ["Restart kitty to see its new opacity."]
    assert not target.reload(ctx, [FileChange(path, b"color1 #111111\n", b"color1 #222222\n")], [])
    put(".config/kitty/kitty.conf", "dynamic_background_opacity yes\n")
    assert not target.reload(ctx, [change], [])


# ---- signals
@pytest.fixture
def child():
    """A process of ours that either handles SIGUSR1 (and then exits with 7) or does not."""
    started = []

    def start(handles):
        code = "import signal, sys, time\n" + ("signal.signal(signal.SIGUSR1, lambda *a: sys.exit(7))\n" if handles else "")
        code += "print('ready', flush=True)\ntime.sleep(30)"
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        process.stdout.readline()
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()


def only(tmp_path, *processes):
    """A /proc in which nothing but these exists. Tests must never reach the programs that are really running."""
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    (proc / "self").mkdir(exist_ok=True)
    for process in processes:
        (proc / str(process.pid)).symlink_to(f"/proc/{process.pid}")
    return proc


def test_signals_go_only_to_programs_that_listen(ctx, tmp_path, child, monkeypatch):
    listening, deaf = child(True), child(False)
    proc = only(tmp_path, listening, deaf)
    program = Path(os.path.realpath(sys.executable)).name
    assert terminals.signal_programs(ctx, (program,), signal.SIGUSR1, proc) == 0, "never in the sandbox"
    monkeypatch.setattr(ctx, "sandbox", False)
    assert terminals.signal_programs(ctx, ("kitty",), signal.SIGUSR1, proc) == 0, "another program"
    assert terminals.signal_programs(ctx, (program,), signal.SIGUSR1, proc) == 1
    assert listening.wait(5) == 7
    time.sleep(0.05)
    assert deaf.poll() is None, "it would have died from the signal"


def test_signals_never_reach_other_people(tmp_path, child, monkeypatch):
    process = child(True)
    [folder] = [p for p in only(tmp_path, process).iterdir() if p.name.isdigit()]
    program = Path(os.path.realpath(sys.executable)).name
    assert terminals._listens(folder, (program,), signal.SIGUSR1)
    monkeypatch.setattr(os, "getuid", lambda: 12345)
    assert not terminals._listens(folder, (program,), signal.SIGUSR1)


# ---- Alacritty
ALACRITTY = {
    "general without import": '[general]\nlive_config_reload = false\n\n[colors.primary]\nbackground = "#ff0000"\n',
    "last line without end": '[general]',
    "empty import": '[general]\nimport = []\n',
    "import on one line": '[general]\nimport = ["a.toml"] # mine\n[window]\nopacity = 0.5\n',
    "import over several lines": '[general]\nimport = [\n  "a.toml", # [first]\n  \'b.toml\'\n  # "last"\n]\n',
    "import with a comma at the end": '[general]\nimport = [ "a.toml", ]\n',
    "import in the old place": 'import = ["a.toml"]\nlive_config_reload = true\n\n[font]\nsize = 9\n',
    "windows line ends": '[general]\r\nimport = ["a.toml"]\r\n[colors.primary]\r\nbackground = "#ff0000"\r\n'
                         '[font]\r\nsize = 9\r\n',
    "inline tables": '[colors]\nprimary = { background = "#ff0000", dim_foreground = "#123456" }\n'
                     '[font]\nnormal = { family = "Old", style = "Medium" }\nsize = 9\n',
    "dotted keys": 'colors.primary.background = "#ff0000"\ncolors.normal = { red = "#ff0000" }\nfont.size = 9\n',
    "quoted and odd": '["colors"."primary"]\n  "background"\t= \'#ff0000\' # why = not\n[colors]\n'
                      'draw_bold_text_with_bright_colors = true\n',
    "short cursor": '[cursor]\nstyle = "Beam"\nthickness = 0.2\n',
    "strings that look like toml": '[bell]\ncommand = { program = "echo", args = ["[colors.primary]", "background = 1"] }\n'
                                   '[hints]\nalphabet = """\nab\\"""\n[colors.primary]\nbackground = 1"""\n'
                                   "[selection]\nsemantic_escape_chars = ''',│`|:\"' ()[]{}<>'''\n",
    "arrays of tables": '[[keyboard.bindings]]\nkey = "A"\nchars = "x"\n[[keyboard.bindings]]\nkey = "B"\nchars = """y"""\n',
    "only a comment": "# nothing yet\n",
    "nothing": "",
}


@pytest.mark.parametrize("text", ALACRITTY.values(), ids=ALACRITTY.keys())
def test_alacritty_theme_wins_and_leaves_without_a_trace(run, put, home, theme, text):
    path = put(".config/alacritty/alacritty.toml", text)
    before = alacritty_sees(home, path)
    full = with_font(theme, font_size=13, opacity=0.8, padding=6, cursor_shape="beam", cursor_blink=False)
    for wanted in (theme, full, LIGHT):
        run("alacritty", wanted)
        seen = alacritty_sees(home, path)
        assert seen["colors"]["primary"]["background"] == wanted["terminal.background"]
        assert list(seen["colors"]["normal"].values()) == wanted.ansi[:8]
        if wanted is full:
            assert (seen["font"]["size"], seen["font"]["bold"]["family"]) == (13.0, "Iosevka Term")
            assert seen["window"] | {} == {**before.get("window", {}), "opacity": 0.8, "padding": {"x": 6, "y": 6}}
            assert seen["cursor"]["style"] == {"shape": "Beam", "blinking": "Off"}
        else:
            assert seen.get("font") == before.get("font") and seen.get("window") == before.get("window")
        kept = merge(before, seen)
        assert kept == seen, "nothing of yours got lost"
    run("alacritty", None)
    if text:
        assert path.read_bytes().rstrip(b"\n") == text.encode().rstrip(b"\n")
    assert not (home / ".config/alacritty/onigiri.toml").exists()


def test_alacritty_keeps_the_rest_of_a_line_it_switches_off(run, put, home, theme):
    path = put(".config/alacritty/alacritty.toml", ALACRITTY["inline tables"])
    run("alacritty", with_font(theme))
    seen = alacritty_sees(home, path)
    assert seen["font"]["normal"] == {"family": "Iosevka Term", "style": "Medium"} and seen["font"]["size"] == 9
    assert seen["colors"]["primary"]["dim_foreground"] == "#123456"


def test_alacritty_short_cursor_keeps_its_shape(run, put, home, theme):
    path = put(".config/alacritty/alacritty.toml", ALACRITTY["short cursor"])
    run("alacritty", theme.with_values({"terminal.cursor_blink": True}))
    assert alacritty_sees(home, path)["cursor"]["style"] == {"shape": "Beam", "blinking": "On"}


def test_alacritty_newer_lines_of_yours_replace_switched_off_ones(run, put, home, theme):
    path = put(".config/alacritty/alacritty.toml", '[font]\nsize = 9\n[window]\nopacity = 0.5\n')
    run("alacritty", theme.with_values({"terminal.font_size": 13, "terminal.opacity": 0.8}))
    path.write_text(path.read_text().replace("[window]\n", "size = 11\n[window]\n", 1))
    run("alacritty", theme)
    seen = alacritty_sees(home, path)
    assert seen["font"]["size"] == 11 and seen["window"]["opacity"] == 0.5
    run("alacritty", None)
    assert path.read_text() == '[font]\nsize = 11\n[window]\nopacity = 0.5\n'


@pytest.mark.parametrize("quote", ["'''", '"""', "'", '"'])
def test_alacritty_switched_off_lines_that_got_damaged(quote):
    """You may edit these comments. A string without its end must not hang or crash, or bring back a broken line."""
    off = terminals._OFF
    text = f"[font]\n{off}size = 9\n{off}family = {quote}abc\\\nsize = 10\n"
    assert terminals._switch_on(text) == "[font]\nsize = 10\n"


def test_alacritty_stays_last_among_imports_added_later(run, put, home, theme):
    path = put(".config/alacritty/alacritty.toml", '[general]\nimport = ["~/.config/alacritty/mine.toml"]\n')
    run("alacritty", theme)
    put(".config/alacritty/mine.toml", '[colors.primary]\nbackground = "#ff0000"\n')
    path.write_text(path.read_text().replace('onigiri.toml"', 'onigiri.toml", "~/.config/alacritty/mine.toml"'))
    run("alacritty", theme)
    assert alacritty_sees(home, path)["colors"]["primary"]["background"] == "#101014"
    assert path.read_text().count("onigiri.toml") == 1


NOCTALIA = Path("/usr/share/noctalia/assets/templates")
beside_noctalia = pytest.mark.skipif(not NOCTALIA.is_dir(), reason="needs Noctalia's templates")


def let_noctalia(home, app, script="apply.sh"):
    """Run what Noctalia runs when its own template for an app is on. Its signals to running programs go nowhere."""
    folder = home / "no-signals"
    folder.mkdir(exist_ok=True)
    for name in ("pkill", "pgrep", "gsettings", "dconf"):
        (folder / name).write_text("#!/bin/sh\nexit 1\n")
        (folder / name).chmod(0o755)
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "PATH": f"{folder}:/usr/bin"}
    subprocess.run(["bash", NOCTALIA / app / script, *(["dark"] if app == "gtk" else [])], env=env, check=False, timeout=20,
                   capture_output=True)


@beside_noctalia
@pytest.mark.parametrize("text", [None, "[font]\nsize = 9\n", "[general]\nlive_config_reload = true\n"])
def test_alacritty_and_noctalia_share_one_list(run, put, home, theme, text):
    path = home / ".config/alacritty/alacritty.toml"
    if text is not None:
        put(".config/alacritty/alacritty.toml", text)
    run("alacritty", theme)
    for _ in range(2):
        let_noctalia(home, "alacritty")
        run("alacritty", theme)
        imports = tomllib.loads(path.read_text())["general"]["import"]
        assert imports == ["~/.config/alacritty/themes/noctalia.toml", "~/.config/alacritty/onigiri.toml"]
    run("alacritty", None)
    assert tomllib.loads(path.read_text())["general"]["import"] == ["~/.config/alacritty/themes/noctalia.toml"]
    let_noctalia(home, "alacritty", "undo.sh")
    assert "import" not in path.read_text() or tomllib.loads(path.read_text())["general"]["import"] == []


@pytest.mark.parametrize("entries", ['["a.toml"]', '["a.toml",]', "[]", '[\n  "a.toml", # mine\n]', '[\n  "a.toml"\n]', "[\n]",
                                  "[\n  # nothing yet\n]"])
def test_alacritty_list_can_grow(run, put, theme, entries):
    """Noctalia writes no comma in front of what it adds, so ours needs one after it. Eject leaves your list as it was."""
    text = f"[general]\nimport = {entries}\n"
    path = put(".config/alacritty/alacritty.toml", text)
    run("alacritty", theme)
    head, end, _ = path.read_text().rpartition("]")
    grown = f'{head}    "noctalia.toml",\n{end}'
    assert tomllib.loads(grown)["general"]["import"][-2:] == ["~/.config/alacritty/onigiri.toml", "noctalia.toml"]
    run("alacritty", None)
    assert path.read_text() == text


@beside_noctalia
def test_kitty_theme_wins_over_a_template_of_noctalia(run, put, home, theme):
    put(".config/kitty/kitty.conf", "font_size 11\n")
    run("kitty", theme)
    let_noctalia(home, "kitty")
    put(".config/kitty/themes/noctalia.conf", "background #ff00ff\n")
    stage = run("kitty", theme)
    assert kitty_sees(home / ".config/kitty")["background"] == "#101014" and not stage.notes
    before = (home / ".config/kitty/kitty.conf").read_text()
    let_noctalia(home, "kitty")
    assert (home / ".config/kitty/kitty.conf").read_text() == before


@pytest.mark.parametrize("line", ["include wal.conf", "background #ff00ff", "color4 #0000ff"])
def test_kitty_says_what_comes_after_the_theme(run, put, home, theme, line):
    run("kitty", theme)
    path = home / ".config/kitty/kitty.conf"
    path.write_text(path.read_text() + f"font_size 12\n{line}\n")
    [note] = run("kitty", theme).notes
    assert line in note and "~/.config/kitty/kitty.conf" in note
    path.write_text(path.read_text().replace(line, "# nothing"))
    assert run("kitty", theme).notes == []


@pytest.mark.parametrize("text", [
    "[font\nsize = 9\n", "[font]\nsize = 9\nsize = 10\n", "general = { live_config_reload = true }\n"])
def test_alacritty_config_that_cannot_be_handled_is_left_alone(ctx, put, theme, text):
    put(".config/alacritty/alacritty.toml", text)
    [target] = get_targets(["alacritty"])
    with pytest.raises(TargetError) as error:
        target.render(theme, Stage(ctx))
    assert "alacritty.toml" in error.value.message and error.value.hint


def test_alacritty_finds_the_config_in_use(run, put, home, theme):
    path = put(".alacritty.toml", '[colors.primary]\nbackground = "#ff0000"\n')
    run("alacritty", theme)
    assert alacritty_sees(home, path)["colors"]["primary"]["background"] == "#101014"
    assert not (home / ".config/alacritty/alacritty.toml").exists()


def test_alacritty_says_when_it_does_not_reload(ctx, put):
    [target] = get_targets(["alacritty"])
    assert target.reload(ctx, [], []) == []
    put(".config/alacritty/alacritty.toml", "[general]\nlive_config_reload = false\n")
    assert "new Alacritty window" in target.reload(ctx, [], [])[0]


# ---- foot
def test_foot_theme_wins_whatever_section_the_config_ends_in(run, put, home, theme):
    path = put(".config/foot/foot.ini", "font=Old:size=9\n[colors-dark]\r\nbackground=ff0000\nregular1=ff0000\n"
               "[key-bindings]\nx=y")
    run("foot", theme)
    seen = ini_sees(home, path)
    assert seen["colors-dark", "background"] == "101014" and seen["colors-dark", "regular1"] == theme.ansi[1][1:]
    assert seen["main", "initial-color-theme"] == "dark" and seen["main", "font"] == "Old:size=9"
    run("foot", LIGHT)
    seen = ini_sees(home, path)
    assert seen["colors-light", "background"] == "faf6ef" and seen["main", "initial-color-theme"] == "light"
    assert seen["colors-dark", "background"] == "ff0000", "the theme does not touch the other mode"


@pytest.mark.parametrize("yours, font, size, wanted", [
    (None, "Iosevka", None, "Iosevka:size=8"),
    (None, None, 13, "monospace:size=13"),
    ("Old:size=9", "Iosevka", None, "Iosevka:size=9"),
    ("Old:size=9:fontfeatures=calt, Emoji:size=9", None, 13, "Old:fontfeatures=calt:size=13, Emoji:size=9"),
    ("Old:pixelsize=20", "Iosevka", 11.5, "Iosevka:size=11.5"),
])
def test_foot_font_and_size_share_one_option(run, put, home, theme, yours, font, size, wanted):
    path = put(".config/foot/foot.ini", f"font={yours}\n" if yours else "")
    run("foot", theme.with_values({"terminal.font": font, "terminal.font_size": size}))
    assert ini_sees(home, path)["main", "font"] == wanted


def test_foot_bold_font_follows_and_centring_stays(run, put, home, theme):
    path = put(".config/foot/foot.ini", "font=Old:size=9\nfont-bold=Old:weight=bold:size=9\npad=2x2 center\n")
    run("foot", with_font(theme, padding=14))
    seen = ini_sees(home, path)
    assert seen["main", "font-bold"] == "Iosevka Term:weight=bold:size=9" and seen["main", "pad"] == "14x14 center"
    assert ("main", "font-italic") not in seen


@pytest.mark.parametrize("version, section", [("1.25.0", "colors"), ("1.26.1", "colors-dark"), ("1.29.0", "colors-dark")])
def test_foot_old_and_new_colour_sections(run, home, ctx, theme, monkeypatch, version, section):
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **k: Result(0, f"foot version: {version} (Jan 1 2026) +pgo"))
    run("foot", theme.with_values({"terminal.blur": True}))
    seen = ini_sees(home, home / ".config/foot/foot.ini")
    assert seen[section, "background"] == "101014"
    assert ((section, "blur") in seen) == (("main", "initial-color-theme") in seen) == (section != "colors")


@pytest.mark.parametrize("name", ["foot", "fuzzel"])
def test_ini_check_tells_old_mistakes_from_ours(ctx, put, theme, monkeypatch, name):
    put(f".config/{name}/{name}.ini", "bogus=1\n")
    [target] = get_targets([name])
    stage = Stage(ctx)
    target.render(theme, stage)
    seen = []

    def answer(bad):
        def run(argv, **options):
            assert options["effect"] is False
            path = Path(argv[-1].partition("=")[2])
            text = path.read_text()
            seen.append(text)
            assert f"include=~/.config/{name}/onigiri.ini" not in text, "the check must look at the new file, not the old"
            return Result(230, "", f" err: config.c:12: {path}:1: [main].bogus: not a valid option") if bad in text else Result(0)
        return run

    monkeypatch.setattr(ctx.runner, "run", answer("bogus=1"))
    [problem] = target.check(theme, stage)
    assert not problem.fatal and f"~/.config/{name}/{name}.ini:1" in problem.message
    monkeypatch.setattr(ctx.runner, "run", answer("background="))
    [problem] = target.check(theme, stage)
    assert problem.fatal and f"~/.config/{name}/onigiri.ini:1" in problem.message
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **k: Result(127))
    assert target.check(theme, stage) == []


# ---- Ghostty
def test_ghostty_theme_wins_even_from_the_middle(run, put, home, theme):
    path = put(".config/ghostty/config", "font-family = Old\nfont-family = Emoji\nbackground = #ff0000\n")
    run("ghostty", with_font(theme, padding=16, cursor_shape="beam"))
    path.write_text(path.read_text() + "background = #00ff00\npalette = 1=#00ff00\n")
    seen = ghostty_sees(path)
    assert seen["background"] == "#101014" and seen["palette 1"] == theme.ansi[1]
    assert seen["font-family"] == ["Iosevka Term"] and seen["window-padding-x"] == "12" and seen["cursor-style"] == "bar"


def test_ghostty_uses_the_file_that_is_read_last(run, put, home, theme):
    old = put(".config/ghostty/config", "font-size = 9\n")
    run("ghostty", theme)
    assert "onigiri" in old.read_text()
    new = put(".config/ghostty/config.ghostty", "background = #ff0000\n")
    run("ghostty", theme)
    assert "onigiri" not in old.read_text() and ghostty_sees(new)["background"] == "#101014"


def test_ghostty_check(ctx, theme, monkeypatch):
    [target] = get_targets(["ghostty"])
    stage = Stage(ctx)
    target.render(theme, stage)
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **k: Result(1, f"{argv[-1].partition('=')[2]}:7:blur: unknown field\n"))
    [problem] = target.check(theme, stage)
    assert problem.fatal and "line 7:blur: unknown field" in problem.message


# ---- WezTerm
LUA = shutil.which("lua") or shutil.which("luajit")
WEZTERM = """
package.path = arg[1] .. '/?.lua'
local wezterm = {
  config_builder = function() return {} end,
  font = function(name) return { name = name } end,
}
package.preload['wezterm'] = function() return wezterm end
local config = dofile(arg[2])
print(config.colors and config.colors.background, config.colors and config.colors.brights[8], config.default_cursor_style,
      config.font and config.font.name, config.window_frame and config.window_frame.size, config.mine)
"""


def wezterm_sees(home, path):
    done = subprocess.run([LUA, "-", str(home / ".config/wezterm"), str(path)], input=WEZTERM, capture_output=True, text=True)
    assert not done.returncode, done.stderr
    return done.stdout.split("\t")


@pytest.mark.skipif(not LUA, reason="needs Lua")
@pytest.mark.parametrize("text", [
    None, "", "local c = {}\nc.mine = 1\nreturn c", "local c = {}\r\nc.mine = 1\r\nreturn c\r\n",
    "local c = { mine = 1, window_frame = { size = 9 } }\nif c.x then\n  return c\nend\n"
    "return c; -- done\n\n-- the end\n--------\n",
])
def test_wezterm_theme_is_applied_last(run, put, home, theme, text):
    path = home / ".config/wezterm/wezterm.lua" if text is None else put(".config/wezterm/wezterm.lua", text)
    run("wezterm", with_font(theme, cursor_blink=True))
    background, white, cursor, font, size, mine = wezterm_sees(home, path)
    assert (background, white, cursor, font) == ("#101014", theme.ansi[15], "BlinkingBlock", "Iosevka Term")
    if text:
        assert mine.strip() == "1" and size == ("9" if "size" in text else "nil")
        run("wezterm", None)
        assert path.read_bytes() == text.encode()


@pytest.mark.skipif(not LUA, reason="needs Lua")
@pytest.mark.parametrize("yours, change, wanted", [
    ("BlinkingBar", {"terminal.cursor_shape": "block"}, "BlinkingBlock"),
    ("BlinkingBar", {"terminal.cursor_blink": False}, "SteadyBar"),
    ("SteadyUnderline", {"terminal.cursor_blink": True, "terminal.cursor_shape": "beam"}, "BlinkingBar"),
    ("BlinkingBar", {}, "BlinkingBar"),
])
def test_wezterm_cursor_shape_and_blinking_share_one_setting(run, put, home, theme, yours, change, wanted):
    path = put(".config/wezterm/wezterm.lua", f"local c = {{ default_cursor_style = '{yours}' }}\nreturn c\n")
    run("wezterm", theme.with_values(change))
    assert wezterm_sees(home, path)[2] == wanted


def test_wezterm_config_without_a_name_to_hook_into(run, put, home, theme):
    text = "return {\n  font_size = 12,\n}\n" + "-" * 200 + "\nx"
    path = put(".config/wezterm/wezterm.lua", text)
    started = time.monotonic()
    [note] = run("wezterm", theme).notes
    assert time.monotonic() - started < 1
    assert "require('onigiri')" in note and path.read_text() == text


# ---- all of them
@pytest.mark.parametrize("name, main", [
    ("kitty", ".config/kitty/kitty.conf"), ("alacritty", ".config/alacritty/alacritty.toml"), ("foot", ".config/foot/foot.ini"),
    ("ghostty", ".config/ghostty/config"), ("wezterm", ".config/wezterm/wezterm.lua"), ("fuzzel", ".config/fuzzel/fuzzel.ini"),
    ("rofi", ".config/rofi/config.rasi"), ("tofi", ".config/tofi/config"), ("wofi", ".config/wofi/config")])
def test_damaged_marks_are_reported_and_nothing_is_guessed(ctx, put, theme, name, main):
    comment = {"wezterm": "--", "rofi": "//"}.get(name, "#")
    put(main, f"{comment} >>> onigiri {name} (managed by Onigiri)\n{comment} the end is gone\n")
    with pytest.raises(ConflictError):
        get_targets([name])[0].render(theme, Stage(ctx))


@pytest.mark.parametrize("name", ["kitty", "alacritty", "foot", "ghostty", "wezterm"])
def test_text_stays_readable(run, home, name):
    """Both modes: the quiet tab text and the link colour are the ones that are made up here."""
    from onigiri.color import contrast

    for theme in (LIGHT, parse('[colors]\nbackground = "#1e1e2e"\ntext = "#cdd6f4"\naccent = "#313244"\n', "dim")):
        run(name, theme)
        own = next((home / f".config/{name}").glob("onigiri.*")).read_text()
        for key in ("url_color", "urls"):
            for colour in re.findall(rf"^{key}[ =]+#?([0-9a-f]{{6}})", own, re.M):
                assert contrast(colour, theme["terminal.background"]) >= 3
        for tab, text in re.findall(r"bg_color = '(#\w+)', fg_color = '(#\w+)'", own):
            assert contrast(tab, text) >= 3
