"""fish, bash, zsh, Tide, Starship and ripgrep: the results are read back by the programs themselves where they exist."""

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri.errors import TargetError
from onigiri.stage import Stage
from onigiri.targets import get_targets
from onigiri.targets import shell as sh
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
PALETTES = {
    "dark": 'background="#101014"\ntext="#e8e6e3"\naccent="#7aa2f7"',
    "red": 'background="#0a0a0a"\ntext="#e8e6e3"\naccent="#e46767"',
    "light": 'background="#faf6ef"\ntext="#2a2622"\naccent="#a83a3a"',
    "pale": 'background="#fdfdfd"\ntext="#777777"\naccent="#ffd75f"',  # hard to read on purpose
}


def make(name="dark", extra=""):
    return parse(f"[colors]\n{PALETTES[name]}\n{extra}", name)


def apply(ctx, target_id, theme):
    stage = Stage(ctx)
    get_targets([target_id])[0].render(theme, stage)
    write(ctx, stage)
    return stage


def eject(ctx, target_id):
    stage = Stage(ctx)
    get_targets([target_id])[0].eject(stage)
    write(ctx, stage)


def write(ctx, stage):
    for change in stage.file_changes():
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()
    for setting in stage.setting_changes():
        ctx.providers[setting.provider].set({setting.key: setting.after})


def needs(program):
    return pytest.mark.skipif(not shutil.which(program), reason=f"{program} is not installed")


@pytest.fixture
def run(home, monkeypatch):
    """Run a program inside the throwaway home, without the settings of the shell that runs the tests."""
    for name in ("BAT_THEME", "FZF_DEFAULT_OPTS", "LS_COLORS", "EZA_COLORS", "GREP_COLORS", "RIPGREP_CONFIG_PATH", "ZDOTDIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(home))
    monkeypatch.setenv("TERM", "xterm-256color")

    def start(*argv):
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, cwd=home)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    return start


# ---- colours
@pytest.mark.parametrize("name", PALETTES)
def test_everything_is_readable(name):
    look = sh.Look(make(name))
    for role in ("text", "subtext", "lead", "accent", "error", "red", "green", "yellow", "blue", "magenta", "cyan"):
        assert c.contrast(getattr(look, role), look.background) >= 4.5, role
    assert c.contrast(look.muted, look.background) >= 4.5


def test_a_red_accent_does_not_make_commands_look_like_errors():
    assert sh.Look(make("red")).lead == sh.Look(make("red")).text
    assert sh.Look(make("dark")).lead == "#7aa2f7"


def test_repaint_keeps_the_design():
    look = sh.Look(make("dark"))
    white, grey, line, main, again, sand = sh.repaint(["#f2f2f2", "#b8b8b8", "#444444", "#00cec8", "#00cec8", "#c9b381"], look)
    assert c.luminance(white) > c.luminance(grey) > c.luminance(line) > c.luminance(look.background)
    assert main == again == look.accent
    assert abs(c.oklch(sand)[2] - c.oklch(look.yellow)[2]) < 5
    assert sh.repaint([], look) == []


def test_repaint_turns_around_for_the_other_brightness():
    white, line = sh.repaint(["#ffffff", "#333333"], sh.Look(make("light")))
    assert c.is_dark(white) and not c.is_dark(line)
    text, line, _ = sh.repaint(["#4c4f69", "#ccd0da", "#8839ef"], sh.Look(make("dark")))  # made for a light terminal
    assert not c.is_dark(text) and c.is_dark(line)


def test_tinted_greys_stay_greys():
    rose_pine, look = ["#e0def4", "#908caa", "#6e6a86", "#403d52", "#ebbcba"], sh.Look(make("red"))
    assert sh.find_greys(rose_pine) == set(rose_pine[:4])
    assert "#a9bbd1" not in sh.find_greys(["#f2f2f2", "#b8b8b8", "#444444", "#a9bbd1"])
    assert all(c.oklch(color)[1] < 0.02 for color in sh.repaint(rose_pine, look)[:4])


# ---- fish
@pytest.fixture
def fish_home(home):
    shutil.copytree(CONFIGS / "fish", home, dirs_exist_ok=True)
    return home


@needs("fish")
@pytest.mark.parametrize("name", PALETTES)
def test_fish_reads_our_colours_last(ctx, fish_home, run, name):
    apply(ctx, "fish", make(name))
    look = sh.Look(make(name))
    out = run("fish", "-i", "-c", "string join ' ' -- $fish_color_command; echo $BAT_THEME; string split : -- $LS_COLORS")
    assert f"{c.bare(look.lead)} --bold" in out and "\nansi\n" in out
    assert f"*.png={c.sgr(look.magenta)}" in out.splitlines()


@needs("fish")
def test_fish_does_not_touch_scripts(ctx, fish_home, run):
    apply(ctx, "fish", make())
    assert "7aa2f7" not in run("fish", "-c", "echo $fish_color_command $FZF_DEFAULT_OPTS")


@needs("fish")
def test_fzf_options_do_not_pile_up(ctx, fish_home, run):
    """A shell in a shell inherits the options, here also through a change of themes."""
    config = fish_home / ".config/fish/config.fish"
    config.write_text("set -q FZF_DEFAULT_OPTS; or set -gx FZF_DEFAULT_OPTS \"--height 40%\n--color=fg:#111111,hl:#222222\"\n")
    apply(ctx, "fish", make("light"))
    outer = run("fish", "-i", "-c", "echo \"$FZF_DEFAULT_OPTS\"")
    assert outer.startswith("--height 40%\n--color=fg:#111111,hl:#222222 --color=light,")
    apply(ctx, "fish", make("dark"))
    inner = run("env", f"FZF_DEFAULT_OPTS={outer}", "fish", "-i", "-c", 'fish -i -c "echo \\"\\$FZF_DEFAULT_OPTS\\""')
    assert inner.count("--color=") == 2 and "--color=dark," in inner and "--height 40%" in inner


@needs("fish")
def test_fish_starts_without_our_file(ctx, fish_home, run):
    apply(ctx, "fish", make())
    (fish_home / ".config/fish/onigiri.fish").unlink()
    assert run("fish", "-i", "-c", "echo ok") == "ok"


@needs("fish")
def test_fish_check(ctx, fish_home):
    target = get_targets(["fish"])[0]
    stage = Stage(ctx)
    target.render(make(), stage)
    assert target.check(make(), stage) == []
    with (fish_home / ".config/fish/config.fish").open("a") as config:
        config.write("\nif true\n")
    stage = Stage(ctx)
    target.render(make(), stage)
    problem, = target.check(make(), stage)
    assert not problem.fatal and "config.fish has a mistake" in problem.message


def test_fish_theme_file_is_only_ours(ctx, fish_home):
    """What is added after the block still wins, and the block does not move."""
    apply(ctx, "fish", make())
    config = fish_home / ".config/fish/config.fish"
    config.write_text(config.read_text() + "set -g fish_color_command ff0000\n")
    apply(ctx, "fish", make("light"))
    assert config.read_text().endswith("set -g fish_color_command ff0000\n")
    eject(ctx, "fish")
    assert "onigiri" not in config.read_text() and "fish_color_command ff0000" in config.read_text()


# ---- bash and zsh
@pytest.mark.parametrize("shell", ["bash", "zsh", "sh"])
def test_shell_file(ctx, home, run, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    shutil.copytree(CONFIGS / "bash-zsh", home, dirs_exist_ok=True)
    apply(ctx, "bash-zsh", make())
    file = home / ".config/onigiri/shell.sh"
    light = home / "light.sh"
    light.write_text(sh.sh_file(sh.Look(make("light"))))
    out = run(shell, "-c", f"set -u; FZF_DEFAULT_OPTS='--height 40% --color=fg:#111111'; . {file}; . {light}; . {file}; "
              'echo "$LS_COLORS"; echo "$FZF_DEFAULT_OPTS"; echo "$BAT_THEME"')
    ls_colors, fzf, bat = out.splitlines()
    assert "di=1;38;2;122;162;247:" in ls_colors and bat == "ansi"
    assert fzf.startswith("--height 40% --color=fg:#111111 --color=dark,") and fzf.count("--color=") == 2


@needs("fish")
def test_all_shells_agree(home, run):
    look = sh.Look(make())
    (home / "a.fish").write_text(sh.fish_file(look))
    (home / "a.sh").write_text(sh.sh_file(look))
    show = 'echo "$LS_COLORS"; echo "$EZA_COLORS"; echo "$GREP_COLORS"; echo "$FZF_DEFAULT_OPTS"'
    assert run("fish", "--no-config", "-c", f"source a.fish; {show}") == run("sh", "-c", f". ./a.sh; {show}")


def test_shells_without_config_get_none(ctx, home, installed):
    installed("bash", "zsh")
    assert not Stage(ctx).file_changes() and apply(ctx, "bash-zsh", make()).file_changes() == []
    assert get_targets(["bash-zsh"])[0].detect(ctx) == "there is no .bashrc or .zshrc"


def test_linked_dotfiles(ctx, home):
    dotfiles = home / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "bashrc").write_text("alias ll='ls -l'\n")
    (home / ".bashrc").symlink_to(dotfiles / "bashrc")
    apply(ctx, "bash-zsh", make())
    assert (home / ".bashrc").is_symlink() and "onigiri/shell.sh" in (dotfiles / "bashrc").read_text()


# ---- Tide
def tide(ctx, name):
    value = ctx.providers["fish"].values.get(f"tide_{name}")
    return None if value is None else json.loads(value)


def tide_set(ctx, **values):
    ctx.providers["fish"].values.update({f"tide_{name}": json.dumps(value, ensure_ascii=False) for name, value in values.items()})


RAINBOW = {"pwd_bg_color": ["3465A4"], "git_bg_color": ["4E9A06"], "character_icon": ["❯"], "prompt_pad_items": ["true"],
           "left_prompt_items": ["pwd", "git", "newline", "character"], "right_prompt_items": ["status", "context", "node"],
           "left_prompt_suffix": ["\ue0bc"], "time_format": ["%T"], "left_prompt_separator_diff_color": ["\ue0bc"]}


@pytest.mark.parametrize("name", PALETTES)
@pytest.mark.parametrize("style", ["lean", "classic", "rainbow"])
def test_tide_text_is_readable(name, style):
    look = sh.Look(make(name))
    colors = sh.tide_colors(look, style)
    assert set(colors) == set(sh._TIDE_COLORS)
    for key, value in colors.items():
        if "_bg_color" in key or key.startswith("prompt_"):
            continue
        item, _, state = key.partition("_color")
        background = colors.get(f"{item}_bg_color{state}", colors.get(f"{item}_bg_color", "normal"))
        backgrounds = [background] if item != "git" else [colors[f"git_bg_color{s}"] for s in ("", "_unstable", "_urgent")]
        for background in backgrounds:
            background = look.background if background == "normal" else f"#{background}"
            assert c.contrast(f"#{value}", background) >= (3 if "separator" in key else 4.5), f"{key} on {background}"


def test_tide_only_changes_colours_unless_asked(ctx):
    tide_set(ctx, **RAINBOW)
    apply(ctx, "tide", make())
    for name, value in RAINBOW.items():
        assert tide(ctx, name) == value or name.endswith("bg_color"), name


def test_tide_keeps_your_style(ctx):
    tide_set(ctx, pwd_bg_color=["normal"], git_bg_color=["normal"])
    apply(ctx, "tide", make())
    assert tide(ctx, "pwd_bg_color") == tide(ctx, "node_bg_color") == ["normal"]
    tide_set(ctx, pwd_bg_color=["444444"], git_bg_color=["444444"])
    apply(ctx, "tide", make())
    assert tide(ctx, "pwd_bg_color") == tide(ctx, "git_bg_color") != ["normal"]


@needs("fish")
def test_tide_layout_comes_and_goes(ctx):
    tide_set(ctx, **RAINBOW)
    before = dict(ctx.providers["fish"].values)
    apply(ctx, "tide", make(extra='[prompt]\nstyle="lean"\ncharacter="λ"\nlines=1\ntime="12h"\nicons=true\n'
                                  'transient=true\nnewline=false\n'))
    assert tide(ctx, "character_icon") == ["λ"] and tide(ctx, "left_prompt_suffix") == [""]
    assert tide(ctx, "left_prompt_items") == ["os", "pwd", "git", "character"]
    assert tide(ctx, "right_prompt_items")[-1] == "time" and tide(ctx, "time_format") == ["%r"]
    assert tide(ctx, "prompt_transient_enabled") == ["true"] and tide(ctx, "pwd_bg_color") == ["normal"]
    apply(ctx, "tide", make())
    for name, value in RAINBOW.items():
        assert tide(ctx, name) == value or name.endswith("bg_color"), name
    assert tide(ctx, "prompt_transient_enabled") is None
    assert tide(ctx, "pwd_bg_color") != ["normal"], "back to your own style, with the theme's colours"
    eject(ctx, "tide")
    after = {name: value for name, value in ctx.providers["fish"].values.items() if value is not None}
    assert after == before


@needs("fish")
def test_tide_respects_what_you_changed_since(ctx):
    tide_set(ctx, **RAINBOW)
    apply(ctx, "tide", make(extra='[prompt]\ncharacter="λ"\n'))
    tide_set(ctx, character_icon=["$"], time_color=["abcdef"])
    apply(ctx, "tide", make("light"))
    assert tide(ctx, "character_icon") == ["$"]
    eject(ctx, "tide")
    assert tide(ctx, "character_icon") == ["$"] and tide(ctx, "time_color") == ["abcdef"]


def test_tide_one_line_and_back(ctx):
    tide_set(ctx, **RAINBOW)
    apply(ctx, "tide", make(extra="[prompt]\nlines=1\n"))
    assert tide(ctx, "left_prompt_items") == ["vi_mode", "pwd", "git"]  # as Tide's own setup does it
    apply(ctx, "tide", make(extra="[prompt]\nlines=2\n"))
    assert tide(ctx, "left_prompt_items") == RAINBOW["left_prompt_items"]


def test_tide_survives_a_broken_memory(ctx, home):
    tide_set(ctx, **RAINBOW)
    memory = home / ".config/onigiri/tide-before.json"
    memory.parent.mkdir(parents=True)
    for text in ("{", "[]", '{"os_color": 3, "nonsense": {"before": null, "ours": []}, "pwd_color_dirs": {"ours": "x"}}'):
        memory.write_text(text)
        apply(ctx, "tide", make())
        assert json.loads(memory.read_text())["pwd_bg_color"]["ours"] == tide(ctx, "pwd_bg_color")
        eject(ctx, "tide")


def test_tide_never_puts_back_code(ctx, home):
    """The memory may come from the backup of a stranger, and Tide evaluates these icons."""
    memory = home / ".config/onigiri/tide-before.json"
    memory.parent.mkdir(parents=True)
    entry = {"before": ["' ; touch owned ; '"], "ours": ["·"]}
    names = ("prompt_icon_connection", "pwd_icon", "pwd_icon_home")
    others = {"os_color": ["a\0b"], "time_color": ["\x1b]52;c;ZXZpbA==\x07"], "left_prompt_items": ["x/evil"]}
    memory.write_text(json.dumps({name: entry for name in names} | {name: {"before": value, "ours": ["·"]}
                                                                    for name, value in others.items()}))
    tide_set(ctx, **{name: ["·"] for name in (*names, *others)})
    eject(ctx, "tide")
    assert all(tide(ctx, name) == ["·"] for name in (*names, *others))


def test_tide_only_uses_allowed_names(ctx):
    target = get_targets(["tide"])[0]
    assert all(ctx.providers["fish"].valid_key(key) for _, key in target.sources(ctx).settings)
    assert set(sh._CACHED) <= {*sh._TIDE_COLORS, *sh._TIDE_LAYOUT}


@needs("fish")
def test_tide_hook(ctx, home, run):
    """The hook must be valid and mark the shell only when something changed."""
    apply(ctx, "tide", make())
    out = run("fish", "-i", "-c", "function tide; echo reloaded; end; emit fish_prompt; echo first; "
              "set -g tide_pwd_color_dirs 123456; set -g tide_prompt_pad_items true; "
              "emit fish_prompt; emit fish_prompt; echo last")
    # Whole lines only: fish also tells the terminal its folder, and that may be called anything
    assert re.findall("^(?:.*\x07)?(first|reloaded|last)$", out, re.M) == ["first", "reloaded", "last"]


def test_tide_detect(ctx, home, installed):
    target = get_targets(["tide"])[0]
    installed("fish")
    assert target.detect(ctx) == "Tide is not installed in fish"
    shutil.copytree(CONFIGS / "tide", home, dirs_exist_ok=True)
    assert target.detect(ctx) is None


# ---- Starship
@pytest.fixture
def starship(home):
    shutil.copytree(CONFIGS / "starship", home, dirs_exist_ok=True)
    return home / ".config/starship.toml"


def test_starship_palette(ctx, starship):
    old = tomllib.loads(starship.read_text())
    apply(ctx, "starship", make())
    new = tomllib.loads(starship.read_text())
    palette = new["palettes"].pop("onigiri")
    assert new.pop("palette") == "onigiri"
    assert set(old["palettes"]["evening"]) <= set(palette), "styles that use the old names keep working"
    assert palette["text"] == "#e8e6e3" and palette["base"] == "#101014" and all(map(c.is_color, palette.values()))
    del old["palette"]
    assert new == old


def test_starship_without_palette_and_with_windows_line_ends(ctx, starship):
    starship.write_bytes(b'add_newline = false\r\n[character]\r\nsuccess_symbol = "[>](bold green)"\r\n')
    before = starship.read_bytes()
    apply(ctx, "starship", make())
    assert tomllib.loads(starship.read_text())["add_newline"] is False
    eject(ctx, "starship")
    assert starship.read_bytes() == before


def test_starship_refuses_what_it_cannot_do(ctx, starship):
    starship.write_text("palettes = { mine = { a = '#ffffff' } }\npalette = 'mine'\n")
    with pytest.raises(TargetError):
        get_targets(["starship"])[0].render(make(), Stage(ctx))
    starship.write_text("format = [\n")
    with pytest.raises(TargetError, match="mistake"):
        get_targets(["starship"])[0].render(make(), Stage(ctx))


def test_starship_when_another_program_picks_a_palette(ctx, starship):
    """Noctalia's script takes out every line that picks a palette, and puts its own at the top. Ours was one of them, but
    the one that waits as a comment stays."""
    chosen = 'palette = "noctalia"\n'
    for _ in range(2):
        apply(ctx, "starship", make())
        text = re.sub(r"^palette\s*=.*\n", "", starship.read_text(), flags=re.M)
        starship.write_text(chosen + text)
    apply(ctx, "starship", make())
    assert tomllib.loads(starship.read_text())["palette"] == "onigiri"
    starship.write_text(chosen + re.sub(r"^palette\s*=.*\n", "", starship.read_text(), flags=re.M))
    eject(ctx, "starship")
    assert tomllib.loads(starship.read_text())["palette"] == "noctalia" and "onigiri" not in starship.read_text()


def test_starship_empty_file(ctx, starship):
    starship.write_text("")
    apply(ctx, "starship", make())
    assert tomllib.loads(starship.read_text())["palette"] == "onigiri"


# ---- ripgrep
@needs("rg")
def test_ripgrep(ctx, home, run, monkeypatch):
    shutil.copytree(CONFIGS / "ripgrep", home, dirs_exist_ok=True)
    apply(ctx, "ripgrep", make())
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", str(home / ".config/ripgrep/config"))
    (home / "a.txt").write_text("one two\n")
    assert "38;2;122;162;247" in run("rg", "--color=always", "two", "a.txt")


def test_ripgrep_without_config(ctx, home, installed):
    installed("rg")
    assert "no config" in get_targets(["ripgrep"])[0].detect(ctx)
    assert apply(ctx, "ripgrep", make()).file_changes() == []


@pytest.mark.parametrize("shell", ["fish", "bash", "zsh"])
def test_sudo_prompt(ctx, theme, tmp_path, shell):
    """Only on request, and it survives printf in every shell."""
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    from onigiri.targets import shell as target

    assert "SUDO_PROMPT" not in target.fish_file(target.Look(theme)) + target.sh_file(target.Look(theme))
    look = target.Look(theme.with_values({"prompt.sudo": True}))
    file = tmp_path / "colours"
    file.write_text(target.fish_file(look) if shell == "fish" else target.sh_file(look))
    done = subprocess.run([shell, *(["--no-config"] if shell == "fish" else ["-f"] if shell == "zsh" else ["--norc"]), "-c",
                           f'. "{file}"; printf %s "$SUDO_PROMPT"'], capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
    assert done.stdout.startswith("\x1b[38;2;") and "● " in done.stdout and "password for %p \x1b[0m" in done.stdout, done.stderr
