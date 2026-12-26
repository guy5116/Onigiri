"""The niri target, checked with the real `niri validate` where it is installed."""

import shutil
import subprocess
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri import kdl
from onigiri.errors import OnigiriError
from onigiri.keys import KeyStore
from onigiri.stage import Stage
from onigiri.targets import niri as module
from onigiri.targets.niri import explain
from onigiri.theme import parse
from test_targets import everything_set, write

CONFIG = Path(__file__).parent / "configs/niri"
needs_niri = pytest.mark.skipif(not shutil.which("niri"), reason="niri is not installed")
[target] = module.TARGETS


def themed(extra="", accent="#e46767"):
    return parse(f'[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="{accent}"\n{extra}', "t")


@pytest.fixture
def folder(home):
    path = home / ".config/niri"
    path.mkdir(parents=True)
    return path


@pytest.fixture
def realistic(home):
    shutil.copytree(CONFIG, home, dirs_exist_ok=True)
    return home / ".config/niri"


def render(ctx, theme):
    stage = Stage(ctx)
    target.render(theme, stage)
    return stage


def apply(ctx, theme):
    stage = render(ctx, theme)
    write(stage)
    return stage


def own(stage):
    """onigiri.kdl as {section: node}; window rules as a list under their name."""
    found = {"window-rule": []}
    for node in kdl.parse(stage.read(stage.ctx.config / "niri/onigiri.kdl")):
        if node.name == "window-rule":
            found[node.name].append(node)
        else:
            assert node.name not in found, "niri allows each section once per file"
            found[node.name] = node
    return found


def lines(node):
    return [kdl.inline(child) for child in node.children]


# ---- what is written
def test_colours_only(ctx, realistic):
    """Three colours change colours, and nothing else."""
    found = own(render(ctx, themed()))
    assert set(found) == {"layout", "overview", "recent-windows", "window-rule"} and not found["window-rule"]
    border = found["layout"].child("border")
    assert lines(border)[0] == 'active-color "#e46767"' and [c.name for c in border.children] == ["active-color",
        "inactive-color", "urgent-color"]
    assert found["layout"].child("gaps") is None and found["layout"].child("background-color") is None


def test_switches(ctx, realistic):
    on = own(render(ctx, themed("[niri]\nborder=true\nring=false\nshadow=true\nblur=true\nanimations=true\nanimation_speed=2\n")))
    assert lines(on["layout"].child("border"))[0] == "on"
    assert lines(on["layout"].child("focus-ring"))[0] == "off"
    assert lines(on["layout"].child("shadow")) == ["on"] and lines(on["blur"]) == ["on"]
    assert lines(on["animations"]) == ["on", "slowdown 0.5"]
    off = own(render(ctx, themed("[niri]\nshadow=false\nblur=false\nanimations=false\n")))
    assert lines(off["layout"].child("shadow")) == lines(off["blur"]) == lines(off["animations"]) == ["off"]
    assert not off["window-rule"]


def test_gradient(ctx, realistic):
    layout = own(render(ctx, themed('[niri]\nborder_active2="#00f"\n')))["layout"]
    for name in ("border", "focus-ring"):
        assert 'active-gradient from="#e46767" to="#0000ff" angle=45' in lines(layout.child(name))


@pytest.mark.parametrize("accent", ["#e46767", "#ffe100", "#ffffff", "#000000"])
def test_titles_can_be_read_when_switching_windows(ctx, realistic, accent):
    """niri writes them in white on the highlight."""
    for line in lines(own(render(ctx, themed(accent=accent)))["recent-windows"].child("highlight")):
        assert c.contrast(line.split('"')[1], "#ffffff") >= 4.5, line


def test_your_own_window_rules_stay_special(ctx, realistic):
    found = own(render(ctx, themed('[niri]\ncorner_radius=8\ninactive_opacity=0.8\nblur=true\n[terminal]\nopacity=0.9\n')))
    radius, clip, blur, inactive, terminals = found["window-rule"]
    assert lines(radius) == ['exclude app-id="^org\\\\.example\\\\.Player$" title="^Picture-in-picture$"',
                             'exclude app-id="steam"',
                             "geometry-corner-radius 8"]
    assert lines(clip) == ["clip-to-geometry true"]
    assert lines(blur) == ['exclude app-id="^kitty$"', "background-effect { blur true; }"]
    assert lines(inactive) == ["match is-active=false", 'exclude app-id="^mpv$"', "opacity 0.8",
                               "draw-border-with-background false"]
    assert terminals.child("match") and lines(terminals)[-1] == "draw-border-with-background false"


def test_rules_before_a_general_one_do_not_count(ctx, folder):
    (folder / "config.kdl").write_text("""
window-rule { match app-id="a"; geometry-corner-radius 1; }
window-rule { exclude app-id="b"; geometry-corner-radius 2; }
window-rule { match is-focused=true; match app-id="c"; geometry-corner-radius 3; }
window-rule { match app-id="d" is-active=true; geometry-corner-radius 4; }
window-rule { match app-id="e"; opacity 0.5; }
""")
    [rule] = own(render(ctx, themed("[niri]\ncorner_radius=8\n")))["window-rule"][:1]
    assert lines(rule)[:-1] == ['exclude app-id="d" is-active=true']


def test_hotkeys(ctx, realistic):
    KeyStore(ctx).disable("Super+Right")
    stage = render(ctx, themed("[keys]\n\"Mod+Return\" = 'spawn \"foot\"'\n\"Super+Q\" = 'close-window'\n\"Mod+H\" = 'off'\n"))
    text = stage.read(realistic / "onigiri.kdl")
    assert text.endswith('''binds {
    // from the theme
    Mod+Return { spawn "foot"; }
    Mod+q { close-window; }
    Mod+H hotkey-overlay-title=null { spawn; } // off

    // yours, from `onigiri keys`
    Super+Right hotkey-overlay-title=null { spawn; } // off
}
''')
    assert stage.notes == []


def test_lost_hotkeys_are_mentioned(ctx, realistic):
    stage = render(ctx, themed("[keys]\n\"Mod+Return\" = 'close-window'\n"))
    assert stage.notes == ["No hotkey opens a terminal any more; it was Mod+Return."]


# ---- the include
def test_the_include_comes_last_and_survives_a_lost_file(ctx, realistic):
    apply(ctx, themed())
    text = (realistic / "config.kdl").read_text()
    assert text.startswith((CONFIG / ".config/niri/config.kdl").read_text())
    [hook] = [n for n in kdl.parse(text) if n.value == "onigiri.kdl"]
    assert hook.prop("optional") is True and kdl.parse(text)[-1].start == hook.start


@pytest.mark.parametrize("version, expected", [
    ("niri 25.11 (abc)", 'include "onigiri.kdl"'), ("niri 26.04 (x)", 'include optional=true "onigiri.kdl"'),
    ("what", 'include optional=true "onigiri.kdl"'),
])
def test_versions(ctx, realistic, monkeypatch, version, expected):
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **kwargs: type("R", (), {"out": version, "ok": True})())
    stage = render(ctx, themed("[niri]\nblur=true\n"))
    assert expected in stage.read(realistic / "config.kdl")
    old = "25" in version
    assert ("blur" in own(stage)) != old and bool(stage.notes) == old


def test_never_makes_a_config_without_hotkeys(ctx, home, installed):
    """niri writes its default config if there is none. A new one with nothing but our include would lock you out."""
    stage = render(ctx, themed())
    assert [c.path.name for c in stage.file_changes()] == ["onigiri.kdl"] and stage.notes
    installed("niri")
    assert "start niri once" in target.detect(ctx) or "/etc/niri" in target.detect(ctx)


@pytest.mark.parametrize("text", ["", "\r\n", "// only a comment", "cursor {\r\n  xcursor-size 24\r\n}\r\n", "\ufeffgaps\n"])
def test_unusual_files_come_back_exactly(ctx, folder, text):
    config = folder / "config.kdl"
    config.write_bytes(text.encode())
    apply(ctx, themed())
    assert config.read_bytes().startswith(text.encode())
    stage = Stage(ctx)
    target.eject(stage)
    write(stage)
    assert not (folder / "onigiri.kdl").exists()
    left = config.read_bytes() if config.exists() else b""
    assert left.rstrip(b"\r\n") == text.encode().rstrip(b"\r\n")


def complaints(theme, stage):
    """What the target finds wrong, apart from niri itself not being here."""
    return [p for p in target.check(theme, stage) if "niri is not installed" not in p.message]


def test_symlinked_config(ctx, folder, home):
    """Dotfiles in a repository: the real file gets the include, onigiri.kdl lands where niri looks for it."""
    real = home / "dotfiles/niri.kdl"
    real.parent.mkdir()
    real.write_text("prefer-no-csd\n")
    (folder / "config.kdl").symlink_to(real)
    stage = render(ctx, themed())
    assert {c.path for c in stage.file_changes()} == {folder / "config.kdl", folder / "onigiri.kdl"}
    assert complaints(themed(), stage) == []


def test_windows_that_your_rule_leaves_out_get_the_setting(ctx, folder):
    """A rule for all but one window of an app: neither that rule nor a plain exclude would reach the one."""
    (folder / "config.kdl").write_text("""
window-rule { match app-id="firefox"; exclude title="Picture"; geometry-corner-radius 0; opacity 0.9; }
window-rule { match app-id="mpv"; geometry-corner-radius 3; }
""")
    found = own(render(ctx, themed("[niri]\ncorner_radius=8\ninactive_opacity=0.8\n")))["window-rule"]
    radius = [lines(rule)[:-1] for rule in found if rule.child("geometry-corner-radius")]
    assert radius == [['exclude app-id="firefox"', 'exclude app-id="mpv"'],
                      ['match app-id="firefox" title="Picture"', 'exclude app-id="mpv"']]
    faded = [lines(rule)[:-2] for rule in found if rule.child("opacity")]
    assert faded == [["match is-active=false", 'exclude app-id="firefox"'],
                     ['match app-id="firefox" title="Picture" is-active=false']]


def test_the_include_of_noctalia_stays_above(ctx, folder):
    """Noctalia adds its own at the end, and the last one wins."""
    config = folder / "config.kdl"
    config.write_text("prefer-no-csd\n")
    apply(ctx, themed())
    config.write_text(config.read_text() + '\ninclude "noctalia.kdl"\n')
    apply(ctx, themed())
    text = config.read_text()
    assert 0 < text.index('include "noctalia.kdl"') < text.index("onigiri.kdl")
    stage = Stage(ctx)
    target.eject(stage)
    write(stage)
    assert config.read_text().split() == ["prefer-no-csd", "include", '"noctalia.kdl"']


def test_an_include_you_wrote_yourself_is_respected(ctx, folder):
    config = folder / "config.kdl"
    config.write_text('include optional=true "./onigiri.kdl"; prefer-no-csd\ncursor {\n    xcursor-size 24\n}\n')
    stage = apply(ctx, themed())
    assert ">>>" not in config.read_text()
    assert stage.notes == []
    assert complaints(themed(), stage) == []
    stage = render(ctx, themed("[cursor]\nsize=32\n"))
    assert any("sets cursor after the Onigiri include (line 2)" in n for n in stage.notes)
    stage = Stage(ctx)
    target.eject(stage)
    write(stage)
    assert config.read_text() == "prefer-no-csd\ncursor {\n    xcursor-size 24\n}\n"


def test_settings_after_the_include_are_mentioned(ctx, realistic):
    apply(ctx, themed())
    with (realistic / "config.kdl").open("a") as handle:
        handle.write('\nlayout {\n    gaps 3\n}\n')
    [note] = render(ctx, themed()).notes
    assert "config.kdl sets layout after the Onigiri include" in note


def test_a_config_we_cannot_read(ctx, folder):
    (folder / "config.kdl").write_text("binds {\n  Mod+A { quit }\n}\n")
    stage = render(ctx, themed())  # colours do not need your config
    [problem] = target.check(themed(), stage)
    assert problem.fatal and "config.kdl, line 2" in problem.message and "your niri config" in problem.message
    for needs_it in ("[niri]\ncorner_radius=3\n", '[keys]\n"Mod+B"="quit"\n'):
        with pytest.raises(OnigiriError, match="line 2"):
            render(ctx, themed(needs_it))


def test_detect(ctx, home, installed, realistic, monkeypatch):
    installed()
    assert "not installed" in target.detect(ctx)
    installed("niri")
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **kwargs: type("R", (), {"out": "niri 25.08 (x)"})())
    assert "25.11" in target.detect(ctx)
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **kwargs: type("R", (), {"out": "niri 25.11 (x)"})())
    assert target.detect(ctx) is None
    monkeypatch.setenv("NIRI_CONFIG", "/etc/hostname")
    assert "outside your home" in target.detect(ctx)


def test_sources(ctx, home, realistic, monkeypatch):
    (home / "shared.kdl").write_text("")
    (home / "secret.txt").write_text("")
    with (realistic / "config.kdl").open("a") as handle:
        handle.write('include "~/shared.kdl"\ninclude "../../secret.txt"\ninclude "/etc/hostname"\n')
    assert target.sources(ctx).paths == [realistic, home / "shared.kdl"]
    (realistic / "config.kdl").write_text("}")
    assert target.sources(ctx).paths == [realistic]
    monkeypatch.setenv("NIRI_CONFIG", str(home / "my.kdl"))
    assert target.sources(ctx).paths == [home / "my.kdl", home / "onigiri.kdl"], "not the whole home folder"


def test_reload_only_speaks_up_without_niri(ctx, monkeypatch, tmp_path):
    monkeypatch.delenv("NIRI_SOCKET", raising=False)
    assert len(target.reload(ctx, [], [])) == 1
    (tmp_path / "socket").touch()
    monkeypatch.setenv("NIRI_SOCKET", str(tmp_path / "socket"))
    assert target.reload(ctx, [], []) == []


# ---- niri's own opinion
@needs_niri
@pytest.mark.parametrize("extra", [
    "", "[niri]\nborder=true\n", "[niri]\nring=false\ngaps=0\ncorner_radius=0\n",
    '[niri]\nshadow=true\nshadow_color="#000"\nshadow_offset=-3\nshadow_spread=-2\n',
    "[niri]\ninactive_opacity=1\nblur_noise=1\nblur_saturation=0\n",
    "[niri]\nblur_noise=0.03\nblur_saturation=1.25\nanimation_speed=0.2\ninactive_opacity=0.95\n",
    '[cursor]\ntheme="A (b) & c"\n',
    "[terminal]\nopacity=0.5\n", "[keys]\n\"Mod+X\"='spawn-sh \"echo \\\"}\\\" # $HOME\"'\n\"Super+Q\"='off'\n",
])
@pytest.mark.parametrize("realistic_config", [True, False])
def test_niri_accepts_small_themes(ctx, home, extra, realistic_config):
    if realistic_config:
        shutil.copytree(CONFIG, home, dirs_exist_ok=True)
    else:
        (home / ".config/niri").mkdir()
        (home / ".config/niri/config.kdl").write_text("")
    stage = render(ctx, themed(extra))
    assert target.check(themed(extra), stage) == []
    write(stage)
    done = subprocess.run(["niri", "validate", "-c", home / ".config/niri/config.kdl"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@needs_niri
def test_niri_accepts_every_setting(ctx, realistic):
    stage = render(ctx, everything_set())
    assert target.check(everything_set(), stage) == []
    alone = realistic / "alone.kdl"
    alone.write_text(stage.read(realistic / "onigiri.kdl"))
    done = subprocess.run(["niri", "validate", "-c", alone], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def problem_for(ctx, breaking):
    stage = render(ctx, themed())
    breaking(stage)
    before = {p: p.read_bytes() for p in ctx.home.rglob("*") if p.is_file()}
    [problem] = target.check(themed(), stage)
    assert before == {p: p.read_bytes() for p in ctx.home.rglob("*") if p.is_file()}, "checking changes nothing"
    assert problem.fatal and "\n" not in problem.message and "onigiri-niri-" not in problem.message
    return problem.message


@needs_niri
def test_whose_fault_is_it(ctx, realistic):
    ours = problem_for(ctx, lambda stage: stage.write(realistic / "onigiri.kdl", "layout {\n    gaps -3\n}\n"))
    assert "does not accept the result: onigiri.kdl line 2: value must be between 0 and 65535" in ours
    (realistic / "cfg/input.kdl").write_text("input {\n}\nbinds {\n    Mod+Foo { quit; }\n}\n")
    yours = problem_for(ctx, lambda stage: None)
    assert "not the theme's fault: cfg/input.kdl line 4: invalid key: Foo" in yours
    (realistic / "cfg/input.kdl").unlink()
    assert 'config.kdl line 2: failed to read included config from "~/.config/niri/cfg/input.kdl"' in problem_for(ctx,
        lambda stage: None)


@needs_niri
def test_includes_from_everywhere_are_checked(ctx, home, realistic, tmp_path):
    far = tmp_path / "far"
    far.mkdir()
    (far / "a.kdl").write_text('include "b.kdl"\n')
    (far / "b.kdl").write_text("prefer-no-csd\n")
    (home / ".config/shared").mkdir()
    (home / ".config/shared/colours.kdl").write_text('include "../niri/cfg/deep/x.kdl"\n')
    (home / "dotfiles").mkdir()
    (home / "dotfiles/x.kdl").write_text('include "../beside-the-real-one.kdl"\n')
    (home / "beside-the-real-one.kdl").write_text("cursor {\n    xcursor-size 20\n}\n")
    (realistic / "cfg/deep").symlink_to(home / "dotfiles")
    (home / "in-home.kdl").write_text("debug {\n}\n")
    with (realistic / "config.kdl").open("a") as handle:
        handle.write(f'include "{far}/a.kdl"\ninclude "../shared/colours.kdl"\ninclude "~/in-home.kdl"\n'
                     'include "../../../../../../../../../../../../../../etc/none.kdl" optional=true\n')
    assert target.check(themed(), render(ctx, themed())) == []
    assert home / "beside-the-real-one.kdl" in target.sources(ctx).paths
    (far / "b.kdl").write_text("nonsense\n")
    assert "not the theme's fault" in problem_for(ctx, lambda stage: None)


@needs_niri
def test_absolute_include_of_our_file(ctx, folder):
    """Before the first apply there is no onigiri.kdl on disk; the check must use the staged one."""
    (folder / "config.kdl").write_text(f'include "{folder}/onigiri.kdl"\n')
    assert target.check(themed(), render(ctx, themed())) == []


def test_a_check_that_cannot_run_is_no_reason_to_stop(ctx, realistic, monkeypatch):
    from onigiri.ctx import Result

    monkeypatch.setattr(ctx.runner, "run", lambda argv, **kwargs: Result(127, "", "niri is not installed"))
    [problem] = target.check(themed(), render(ctx, themed()))
    assert not problem.fatal and "not checked" in problem.message


def test_no_room_for_the_copy(ctx, realistic, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module.tempfile, "TemporaryDirectory", full)
    [problem] = target.check(themed(), render(ctx, themed()))
    assert not problem.fatal and "No space left" in problem.message


def test_explain_survives_anything():
    assert explain("") == "no reason given"
    assert explain("boom\nbang") == "boom bang"
    assert explain("Error:   × error loading config\n") != ""
