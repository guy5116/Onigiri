"""Terminal apps: what the shared tests in test_targets.py do not cover."""

import json
import os
import re
import shutil
import signal
import subprocess
import tomllib
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri.errors import TargetError
from onigiri.stage import Stage
from onigiri.targets import apps
from onigiri.targets.apps import Before, json_get, json_members, json_set, palette, running, tint
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
LIGHT = '[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n'
TARGETS = {t.id: t for t in apps.TARGETS}


@pytest.fixture
def light():
    return parse(LIGHT, "light")


@pytest.fixture
def person(home):
    """Put the test config of a target into the home folder."""

    def install(target: str) -> Path:
        shutil.copytree(CONFIGS / target, home, dirs_exist_ok=True)
        return home

    return install


def save(stage):
    for change in stage.file_changes():
        if change.after is None:
            change.path.unlink()
        else:
            change.path.parent.mkdir(parents=True, exist_ok=True)
            change.path.write_bytes(change.after)


def apply(target, theme, ctx):
    stage = Stage(ctx)
    TARGETS[target].render(theme, stage)
    save(stage)


def eject(target, ctx):
    stage = Stage(ctx)
    TARGETS[target].eject(stage)
    save(stage)
    return stage


# ---- colours
def test_palette_is_readable_on_the_terminal_background(light):
    odd = parse(LIGHT + '[terminal]\nbackground = "#1c1a18"\nforeground = "#eeeeee"\n', "odd")  # light desktop, dark terminal
    for theme in (light, odd):
        p = palette(theme)
        for name in ("subtext", "accent", "secondary", "success", "warning", "error", "info", "red", "green", "yellow", "blue",
                     "magenta", "cyan"):
            assert c.contrast(getattr(p, name), p.bg) >= 4, (theme.slug, name)
        for name in ("surface", "overlay"):
            assert c.contrast(p.fg, getattr(p, name)) >= 4.5, (theme.slug, name)
        assert c.contrast(p.on_accent, p.accent) >= 4.5


def test_tint_keeps_text_readable_and_shows_on_black():
    assert c.contrast("#777777", tint("#ffffff", "#000000", 0.9, "#777777")) >= 0.8 * c.contrast("#777777", "#ffffff") - 0.01
    assert c.oklch(tint("#000000", "#00ff00", 0.16, "#ffffff"))[0] > 0.2
    assert tint("#202020", "#202020", 0.5, "#202020")  # a hopeless theme is no reason to hang


@pytest.mark.parametrize("text", [
    '{"theme": "x", "a": 1}', '{\n  "a": 1,\n  "theme": "x"\n}\n',
    '{\r\n\t"a": {"theme": [1, {"b": "}"}]},\r\n\t"theme" : "x"\r\n}',
    '{"a": "\\"theme\\": 1", "theme":"x"}', '{ "theme": "old", "theme": "x" }',
])
def test_json_set_replaces_only_the_outer_value(text):
    new = json_set(text, "theme", '"new"')
    assert json.loads(new)["theme"] == "new" and json_get(new, "theme") == '"new"'
    assert json_set(new, "theme", '"x"') == text


@pytest.mark.parametrize("text", ['{"a":1}', '{ "a": 1 }', '{\n    "a": 1,\n    "b": [\n1]\n}\n', '{\r\n\t"a": 1\r\n}\r\n',
                                  "{}"])
def test_json_set_adds_and_removes_without_a_trace(text):
    new = json_set(text, "theme", '"new"')
    assert json.loads(new) == {"theme": "new", **json.loads(text)}
    assert json_set(new, "theme", None).rstrip() == text.rstrip()


def test_json_set_removes_a_last_entry():
    assert json_set('{\n  "a": 1,\n  "theme": "x"\n}', "theme", None) == '{\n  "a": 1\n}'
    assert json_set('{"b": 2, "theme": "x"}', "gone", None) == '{"b": 2, "theme": "x"}'


def test_json_members_understands_comments_and_bare_names():
    text = '// "theme": 1\n{ /* { */ theme: "x", // }\n  \'b\': [1, 2,], }'
    assert [m.key for m in json_members(text)] == ["theme", "b"]


@pytest.mark.parametrize("text", ["", "[]", '"x"', "{", '{"a"', '{"a": ', '{"a": 1', '{"a" 1}', '{"a": 1 "b": 2}', '{"a": {}',
                                  "{,}", '{"a": "unfinished}', "{" * 5000])
def test_json_members_refuses_damaged_text(text):
    with pytest.raises(ValueError):
        json_members(text)


def test_before_survives_a_damaged_file(ctx):
    path = Before.file(ctx, "x")
    path.parent.mkdir(parents=True)
    for text in ("", "nonsense", "[1]", '{"a": 1, "b": "kept"}'):
        path.write_text(text)
        assert Before(Stage(ctx), "x").values in ({}, {"b": "kept"})


# ---- processes
def test_running_is_blind_in_the_sandbox_and_careful_outside(ctx):
    name = Path(os.readlink("/proc/self/exe")).name
    assert running(ctx, name) == []
    ctx.sandbox = False
    assert os.getpid() in running(ctx, name)
    before = signal.signal(signal.SIGINT, signal.default_int_handler)  # a shell turns Ctrl+C off for what runs in the background
    try:
        assert os.getpid() in running(ctx, name, signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, before)
    assert os.getpid() not in running(ctx, name, signal.SIGUSR2)  # and would be ended by this one
    assert running(ctx, "no-such-program") == []


# ---- one line picks the theme: btop, Zellij
def test_btop_changes_one_line_and_puts_it_back(ctx, person, theme, light):
    conf = person("btop") / ".config/btop/btop.conf"
    before = conf.read_text()
    apply("btop", theme, ctx)
    apply("btop", light, ctx)
    assert conf.read_text() == before.replace('"dusk"', '"onigiri"')
    eject("btop", ctx)
    assert conf.read_text() == before


@pytest.mark.parametrize("text", ["", "vim_keys = true\n", "vim_keys = true", "  color_theme=gotham\nvim_keys = true\n",
                                  '#color_theme = "a"\r\ncolor_theme = "/usr/share/btop/themes/nord.theme"\r\n'])
def test_btop_with_unusual_configs(ctx, theme, text):
    conf = ctx.config / "btop/btop.conf"
    conf.parent.mkdir(parents=True)
    conf.write_bytes(text.encode())
    apply("btop", theme, ctx)
    assert re.findall(r'^\s*color_theme ?= ?"onigiri"\r?$', conf.read_bytes().decode(), re.M)
    eject("btop", ctx)
    assert (conf.read_bytes().decode() if conf.exists() else "").rstrip("\n") == text.rstrip("\n")


def test_btop_remembers_the_theme_you_picked_last(ctx, person, theme):
    conf = person("btop") / ".config/btop/btop.conf"
    apply("btop", theme, ctx)
    conf.write_text(conf.read_text().replace('"onigiri"', '"nord"'))  # picked in btop's own menu
    apply("btop", theme, ctx)
    assert '"onigiri"' in conf.read_text()
    eject("btop", ctx)
    assert 'color_theme = "nord"' in conf.read_text()


@pytest.mark.parametrize("target, key, file, line", [
    ("btop", "theme", "btop/btop.conf", '"x"\nshown_boxes = "evil"'), ("zellij", "theme", "zellij/config.kdl", '"x"\ndefault_shell "evil"'),
    ("yazi", "dark", "yazi/theme.toml", '"x"\n[evil]\nrun = "evil"'), ("micro", "colorscheme", "micro/settings.json", '"x", "evil": true')])
def test_eject_puts_back_a_value_and_nothing_else(ctx, person, theme, target, key, file, line):
    """What was there before is kept in a file, and that may come from the backup of a stranger."""
    person(target)
    apply(target, theme, ctx)
    memory = Before.file(ctx, target)
    assert key in memory.read_text()
    memory.write_text(json.dumps({key: line}))
    eject(target, ctx)
    assert "evil" not in (ctx.config / file).read_text()


def test_eject_leaves_a_theme_you_picked_since(ctx, person, theme):
    conf = person("btop") / ".config/btop/btop.conf"
    apply("btop", theme, ctx)
    conf.write_text(conf.read_text().replace('"onigiri"', '"nord"'))
    eject("btop", ctx)
    assert 'color_theme = "nord"' in conf.read_text()


def test_btop_theme_sets_every_colour_once(ctx, theme):
    apply("btop", theme, ctx)
    names = re.findall(r"^theme\[(\w+)\]=", (ctx.config / "btop/themes/onigiri.theme").read_text(), re.M)
    assert len(names) == len(set(names)) == 48


def test_zellij_says_when_it_will_not_listen(ctx, theme):
    conf = ctx.config / "zellij/config.kdl"
    conf.parent.mkdir(parents=True)
    for text, notes in (('theme_dark "a"\n', 0), ('theme_dark "a"\ntheme_light "b"\n', 1)):
        conf.write_text(text)
        stage = Stage(ctx)
        TARGETS["zellij"].render(theme, stage)
        assert len(stage.notes) == notes


def test_zellij_ignores_comments(ctx, person, theme):
    conf = person("zellij") / ".config/zellij/config.kdl"
    apply("zellij", theme, ctx)
    assert 'theme "onigiri"  // looks fine at night\n// theme "default"\n' in conf.read_text()
    own = (ctx.config / "zellij/themes/onigiri.kdl").read_text()
    assert own.count("{") == own.count("}")


# ---- cava
def cava_colors(text):
    """What cava sees: later values win, also across repeated sections."""
    section, found = "", {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.strip("[]")
        elif section == "color" and "=" in line and line[0] not in "#;":
            key, value = line.split("=", 1)
            found[key.strip()] = value.strip().strip("'")
    return found


def test_cava_wins_over_your_colours_without_touching_them(ctx, person, theme):
    conf = person("cava") / ".config/cava/config"
    before = conf.read_text()
    apply("cava", theme, ctx)
    assert conf.read_text().startswith(before)
    colors = cava_colors(conf.read_text())
    assert colors["gradient"] == "1" and colors["gradient_color_7"] == theme["colors.accent"]
    # cava refuses to start with a colour it cannot read
    assert all(re.fullmatch(r"#[0-9a-f]{6}", colors[f"gradient_color_{i}"]) for i in range(1, 9))
    assert not any(key.startswith("horizontal") or key == "background" for key in colors)


def test_cava_follows_a_sideways_gradient_and_a_background(ctx, theme):
    conf = ctx.config / "cava/config"
    conf.parent.mkdir(parents=True)
    conf.write_text("[color]\nbackground = '#002b36'\nhorizontal_gradient = 1\ntheme = 'tricolor'\n")
    for _ in range(2):
        apply("cava", theme, ctx)
        colors = cava_colors(conf.read_text())
        assert colors["background"] == theme["terminal.background"] and "horizontal_gradient_color_8" in colors
        assert colors["theme"] == "none"


# ---- yazi
@pytest.mark.parametrize("text", [
    "", "[flavor]", "[flavor]\n", '[flavor]\ndark = "ink"\n', '[flavor]\nlight = "a"', "[mgr]\nborder_symbol = '|'\n",
    '# [flavor]\n[ flavor ] # mine\r\nlight="a"\r\ndark="b" # night\r\n\r\n[mgr]\r\ncwd = { fg = "red" }\r\n',
    '[flavor]\ndark = "a"\n[[icon.prepend_dirs]]\nname = "dark"\n',
])
def test_yazi_picks_the_flavor_and_puts_yours_back(ctx, theme, text):
    path = ctx.config / "yazi/theme.toml"
    path.parent.mkdir(parents=True)
    path.write_bytes(text.encode())
    apply("yazi", theme, ctx)
    data = tomllib.loads(path.read_bytes().decode())
    assert data["flavor"] == {"dark": "onigiri", "light": "onigiri"}
    assert {k: v for k, v in data.items() if k != "flavor"} == {k: v for k, v in tomllib.loads(text).items() if k != "flavor"}
    eject("yazi", ctx)
    assert (path.read_bytes().decode() if path.exists() else "").rstrip("\r\n") == text.rstrip("\r\n")


@pytest.mark.parametrize("text", ['flavor = { dark = "a" }\n', 'flavor.dark = "a"\n', "[flavor\n", "dark = \n"])
def test_yazi_refuses_what_it_cannot_change(ctx, theme, text):
    path = ctx.config / "yazi/theme.toml"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    with pytest.raises(TargetError):
        TARGETS["yazi"].render(theme, Stage(ctx))


def test_yazi_flavor_is_valid(ctx, theme, light):
    for t in (theme, light):
        apply("yazi", t, ctx)
        flavor = tomllib.loads((ctx.config / "yazi/flavors/onigiri.yazi/flavor.toml").read_text())
        assert flavor["mgr"]["cwd"]["fg"] == palette(t).accent and len(flavor["filetype"]["rules"]) == 11
        for style in (flavor["mode"]["normal_main"], flavor["mode"]["select_alt"], flavor["indicator"]["current"]):
            assert c.contrast(style["fg"], style["bg"]) >= 3


# ---- micro
def test_micro_changes_only_the_outer_colorscheme(ctx, person, theme):
    path = person("micro") / ".config/micro/settings.json"
    before = path.read_text()
    apply("micro", theme, ctx)
    assert path.read_text() == before.replace('"dusk"', '"onigiri"')
    # micro sorts and rewrites the file when a setting changes
    path.write_text(json.dumps(json.loads(path.read_text()), indent=4, sort_keys=True) + "\n")
    eject("micro", ctx)
    assert json.loads(path.read_text()) == json.loads(before)


def test_micro_refuses_a_damaged_file_but_eject_goes_on(ctx, person, theme):
    path = person("micro") / ".config/micro/settings.json"
    apply("micro", theme, ctx)
    path.write_text('{"colorscheme": "oni')
    with pytest.raises(TargetError, match="settings.json"):
        TARGETS["micro"].render(theme, Stage(ctx))
    stage = eject("micro", ctx)
    assert stage.notes and path.read_text() == '{"colorscheme": "oni'
    assert not (ctx.config / "micro/colorschemes/onigiri.micro").exists()


def test_micro_through_a_link(ctx, home, theme):
    real = home / "dotfiles/settings.json"
    real.parent.mkdir()
    real.write_text('{ "tabsize": 2 }')
    (ctx.config / "micro").mkdir()
    (ctx.config / "micro/settings.json").symlink_to(real)
    apply("micro", theme, ctx)
    assert json.loads(real.read_text()) == {"colorscheme": "onigiri", "tabsize": 2}
    eject("micro", ctx)
    assert real.read_text() == '{ "tabsize": 2 }'


# ---- Neovim
def test_neovim_leaves_your_files_alone(ctx, person, theme):
    person("neovim")
    stage = Stage(ctx)
    TARGETS["neovim"].render(theme, stage)
    assert sorted(change.path.name for change in stage.file_changes()) == ["onigiri.lua", "onigiri.lua"]
    assert all(change.kind == "create" for change in stage.file_changes())


@pytest.mark.skipif(not shutil.which("nvim"), reason="nvim is not installed")
@pytest.mark.parametrize("text, mode", [("", "dark"), (LIGHT, "light")])
def test_neovim_accepts_the_colorscheme(ctx, home, theme, text, mode):
    def ask(*args):
        done = subprocess.run(["nvim", "-n", "-i", "NONE", "--headless", *args, "-c",
                               'lua io.write(tostring(vim.g.colors_name), " ", vim.o.background, " ", vim.v.errmsg)', "-c", "qa"],
                              capture_output=True, text=True, timeout=20, cwd=home, stdin=subprocess.DEVNULL)
        return done.stdout + done.stderr

    (ctx.config / "nvim").mkdir()
    (ctx.config / "nvim/init.lua").write_text('vim.cmd.colorscheme("habamax")\n')
    apply("neovim", parse(text, "light") if text else theme, ctx)
    assert ask().strip() == f"onigiri {mode}"
    assert ask("--cmd", "lua vim.g.onigiri = false").startswith("habamax")


# ---- tmux, bat, zathura
def test_tmux_uses_the_config_that_is_read(ctx, person, theme):
    conf = person("tmux") / ".tmux.conf"
    apply("tmux", theme, ctx)
    assert conf.read_text().rstrip().endswith('source-file -q "~/.config/tmux/onigiri.conf"\n# <<< onigiri colors')
    assert not (ctx.config / "tmux/tmux.conf").exists()


def test_tmux_without_a_config(ctx, theme):
    apply("tmux", theme, ctx)
    assert "source-file" in (ctx.config / "tmux/tmux.conf").read_text()
    eject("tmux", ctx)
    assert not list((ctx.config / "tmux").iterdir())


@pytest.mark.skipif(not shutil.which("bat"), reason="bat is not installed")
def test_bat_accepts_the_config(ctx, person, theme, monkeypatch):
    monkeypatch.delenv("BAT_THEME", raising=False)
    conf = person("bat") / ".config/bat/config"
    apply("bat", theme, ctx)
    done = subprocess.run(["bat", "--color=always", "--paging=never", "-l", "py", "-"], input="x = 1\n", text=True,
                          capture_output=True, env={**os.environ, "BAT_CONFIG_PATH": str(conf)}, timeout=20)
    assert done.returncode == 0 and "38;2;" not in done.stdout, "the later --theme counts, and it uses terminal colours"


def test_zathura_includes_our_colours_last(ctx, person, theme):
    conf = person("zathura") / ".config/zathura/zathurarc"
    apply("zathura", theme, ctx)
    assert conf.read_text().index('default-bg "#222222"') < conf.read_text().index("\ninclude onigiri\n")
    own = (ctx.config / "zathura/onigiri").read_text()
    assert not re.search(r"^set recolor ", own, re.M), "whether pages are recoloured is your choice"
    assert "#" not in re.sub(r'"#[0-9a-f]{6}"', "", own.split("\n", 1)[1].replace("# Pages keep", "")), "colours are quoted"


def test_nothing_is_signalled_in_the_sandbox(ctx, theme):
    for target in apps.TARGETS:
        assert target.reload(ctx, [], []) == []
    assert ctx.runner.log == []
