"""Hotkeys: spelling, checking, who wins, and nothing that could smuggle a command past the checks."""

import shutil
import subprocess
from pathlib import Path

import pytest

from onigiri import keys
from onigiri.errors import OnigiriError, ThemeError
from onigiri.keys import DISABLED, KeyStore, NiriConfig, check_action, check_combo, normalize_combo, runs_command
from onigiri.theme import parse

CONFIG = Path(__file__).parent / "configs/niri"
needs_niri = pytest.mark.skipif(not shutil.which("niri"), reason="niri is not installed")


@pytest.fixture
def config(home):
    """Writes ~/.config/niri/<name>; config('...') alone writes config.kdl."""

    def write(text, name="config.kdl"):
        path = home / ".config/niri" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        return path

    return write


@pytest.fixture
def realistic(home):
    shutil.copytree(CONFIG, home, dirs_exist_ok=True)


def themed(**binds):
    lines = "\n".join(f"\"{k}\" = '''{v}'''" for k, v in binds.items())
    return parse(f'[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="#e46767"\n[keys]\n{lines}\n', "t")


def by_combo(binds):
    return {b.combo: b for b in binds}


# ---- combinations
needs_key_names = pytest.mark.skipif(not keys._xkb(), reason="libxkbcommon is not installed")


@needs_key_names
@pytest.mark.parametrize("typed, tidy", [
    ("Mod+Shift+Return", "Mod+Shift+Return"), ("shift+MOD+return", "Mod+Shift+Return"),
    (" Ctrl + alt+Delete ", "Ctrl+Alt+Delete"), ("Win+q", "Super+Q"), ("Control+Mod5+e", "Ctrl+ISO_Level3_Shift+E"),
    ("Mod3+F1", "ISO_Level5_Shift+F1"),
    ("xf86audioraisevolume", "XF86AudioRaiseVolume"), ("XF86ScreenSaver", "XF86ScreenSaver"), ("Mod+Enter", "Mod+Return"),
    ("Mod+Esc", "Mod+Escape"), ("Mod+,", "Mod+comma"), ("Mod+[", "Mod+bracketleft"), ("Mod+PgUp", "Mod+Page_Up"),
    ("Mod+Prior", "Mod+Page_Up"), ("Mod+wheelscrolldown", "Mod+WheelScrollDown"), ("Mod+MouseMiddle", "Mod+MouseMiddle"),
    ("Mod+TouchpadScrollUp", "Mod+TouchpadScrollUp"), ("Print", "Print"), ("F5", "F5"), ("MouseBack", "MouseBack"),
    ("Mod+1", "Mod+1"),
])
def test_check_combo_tidies(typed, tidy):
    assert check_combo(typed) == tidy
    assert check_combo(tidy) == tidy


@pytest.mark.parametrize("bad", [
    "", "+", "Mod", "Mod+", "Mod+Shift", "Hyper+Q", "Mod+Foo", "Mod+q w", "Mod++", 'Mod+"', "Mod+Q {", "Mod+Q;", "Mod+é",
    "Mod+\n", "Q",
    "Shift+a", "space", "Return", "Left", "MouseLeft", "WheelScrollDown", "Control_L", "Mod+NoSymbol", "x" * 500, None, 7,
])
def test_check_combo_refuses(bad):
    with pytest.raises(ThemeError):
        check_combo(bad)


@needs_key_names
def test_normalize_combo():
    same = ["Mod+Shift+q", "Super+Shift+Q", "shift+win+Q", "Shift + Mod + q", "Mod+Super+Shift+Q"]
    assert {normalize_combo(c) for c in same} == {"Mod+Shift+Q"}
    assert normalize_combo("Mod+Prior") == normalize_combo("Mod+Page_Up")
    assert normalize_combo("Mod+quoteleft") == normalize_combo("Mod+grave")
    assert normalize_combo("Mod+Q") != normalize_combo("Mod+Ctrl+Q")
    assert normalize_combo("Alt+Q", "Alt") == normalize_combo("Mod+Q", "Alt") != normalize_combo("Super+Q", "Alt")
    assert normalize_combo("no such key") == "no such key"


def test_without_the_key_library(monkeypatch):
    """On a computer without libxkbcommon the common keys still work."""
    monkeypatch.setattr(keys, "_xkb", lambda: None)
    keys._key.cache_clear()
    try:
        for combo in ("Mod+Q", "Mod+Return", "Mod+Page_Up", "XF86AudioPlay", "F12", "Mod+comma", "Mod+WheelScrollUp"):
            assert check_combo(combo) == combo
        for bad in ("Mod+Foo", "q", "Return", "F99"):
            with pytest.raises(ThemeError):
                check_combo(bad)
    finally:
        keys._key.cache_clear()


# ---- actions
@pytest.mark.parametrize("typed, tidy", [
    ("close-window", "close-window"), (" close-window ; ", "close-window"), ("close-window // bye", "close-window"),
    ('spawn "kitty" "--hold"', 'spawn "kitty" "--hold"'), ('spawn-sh r#"echo "$HOME" \\ | cat"#',
                                                           'spawn-sh "echo \\"$HOME\\" \\\\ | cat"'),
    ("focus-workspace 3", "focus-workspace 3"), ('focus-workspace "chat"', 'focus-workspace "chat"'),
    ('set-column-width "+10%"', 'set-column-width "+10%"'), ("quit skip-confirmation=true", "quit skip-confirmation=true"),
    ('move-column-to-workspace 2 focus=false', "move-column-to-workspace 2 focus=false"),
    ("set-dynamic-cast-monitor", "set-dynamic-cast-monitor"),
    ("OFF", DISABLED), ("off", DISABLED),
])
def test_check_action_tidies(typed, tidy):
    assert check_action(typed) == tidy
    assert check_action(tidy) == tidy


@pytest.mark.parametrize("bad", [
    "", ";", "// nothing", "close-window; quit", "close-window\nquit", "close-window; }", 'close-window; } Mod+Z { spawn "evil"',
    'spawn "a"; } } spawn-at-startup "evil"; binds {', "kitty", "spawn kitty", "spawn", "spawn 3", 'spawn ""', 'spawn-sh',
    'spawn-sh "a" "b"', 'spawn "a" { b; }', '(x)close-window', 'spawn (x)"a"', "close-window 1", "close-window id=3",
    "focus-workspace",
    "focus-workspace -1", "focus-workspace 256", "focus-workspace true", 'focus-workspace 1 focus=1',
    'quit skip-confirmation="yes"',
    "set-column-width 50", 'set-column-width "big"', 'set-column-width "+10%%"', "do-screen-transition delay-ms=99999",
    'switch-layout "up"',
    'set-column-display "x"',
    'load-config-file "/tmp/x"', "include", 'spawn "a\\u{0}b"', 'spawn-sh "ls \\u{202e}dlrow"', "x" * 10_000,
    'spawn "' + "a" * 5000 + '"', None, 3,
])
def test_check_action_refuses(bad):
    with pytest.raises(ThemeError):
        check_action(bad)


def test_error_hints_help():
    with pytest.raises(ThemeError) as error:
        check_action("close-windo")
    assert "close-window" in error.value.hint
    with pytest.raises(ThemeError) as error:
        check_action("spawn firefox")
    assert '"firefox"' in error.value.message


def test_runs_command_is_never_too_optimistic():
    for action in ('spawn "true"', 'spawn-sh "true"', ' "spawn" "x"', "spawn", "something-new", "not { kdl",
                   'close-window; spawn "x"', None):
        assert runs_command(action), action
    assert not runs_command("close-window") and not runs_command(DISABLED)
    assert [a for a in keys.ACTIONS if runs_command(a)] == ["spawn", "spawn-sh"]


EXAMPLES = {"": "", "words": '"a" "b c"', "text": '"x"', "text?": '"x"', "index": "3", "number": "7", "workspace": "2",
            "size": '"-10%"', "display": '"tabbed"', "layout": '"next"'}


@needs_niri
def test_niri_knows_every_action_and_key(tmp_path):
    binds = []
    for number, action in enumerate(keys.ACTIONS.values()):
        props = " ".join(f"{k}={'true' if kind == 'bool' else 100}" for k, kind in action.props.items())
        text = check_action(f"{action.name} {EXAMPLES[action.args]} {props}")
        binds.append(keys.to_kdl(keys.Bind(f"Mod+U{0x4E00 + number:x}", text, "", "you")))
        assert keys.describe(text) and "{}" not in keys.describe(text)
    names = [*keys._NICKNAMES, *keys._POINTER, *keys._COMMON_KEYS]
    combos = [check_combo(f"Ctrl+{name}") for name in names]
    binds += [keys.to_kdl(keys.Bind(c, DISABLED, "", "you", options=(("hotkey-overlay-title", None),
                                                                     ))) for c in dict.fromkeys(combos)]
    (tmp_path / "c.kdl").write_text("binds {\n" + "\n".join(binds) + "\n}\n")
    done = subprocess.run(["niri", "validate", "-c", tmp_path / "c.kdl"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# ---- reading niri's config
def test_config_binds(ctx, realistic):
    binds = by_combo(keys.config_binds(ctx))
    assert len(binds) == 20
    terminal = binds["Mod+Return"]
    assert terminal == keys.Bind("Mod+Return", 'spawn "kitty"', "Terminal: kitty", "config",
                                 "~/.config/niri/cfg/keybinds.kdl:3", "",
                                 (("hotkey-overlay-title", "Terminal: <b>kitty</b>"),))
    assert binds["Mod+1"].title == "Go to workspace 1"
    assert "Mod+E" not in binds, "slashdash"
    assert keys.warnings(ctx, list(binds.values())) == []


def test_no_config_at_all(ctx):
    assert keys.config_binds(ctx) == []
    assert len(keys.warnings(ctx, [])) == 1
    assert by_combo(keys.effective_binds(ctx, themed(**{"Mod+Q": "close-window"}))).keys() == {"Mod+Q"}


def test_later_binds_win_as_in_niri(ctx, config):
    config('binds {\n Mod+A { quit; }\n Mod+b { quit; }\n Super+A { suspend; }\n}\ninclude "x/more.kdl"\n')
    config('include "../again.kdl"\nbinds {\n  MOD+a { close-window; }\n}\n', "x/more.kdl")
    config("binds { Mod+B { screenshot; }\n}\n", "again.kdl")
    assert [(b.combo, b.action) for b in keys.config_binds(ctx)] == [("Super+A", "suspend"), ("Mod+B", "screenshot"),
                                                                     ("MOD+a", "close-window")]


def test_includes(ctx, config, home, tmp_path):
    (tmp_path / "far.kdl").write_text("binds { Mod+F1 { quit; }\n}\n")
    (home / "near.kdl").write_text("binds { Mod+F2 { quit; }\n}\n")
    config(f'include "{tmp_path}/far.kdl"\ninclude "~/near.kdl"\ninclude optional=true "gone.kdl"\ninclude "missing.kdl"\r\n'
           'include "onigiri.kdl"\ninclude "./cfg/../onigiri.kdl"\n')
    config("binds { Mod+F9 { quit; }\n}\n", "onigiri.kdl")
    (home / ".config/niri/cfg").mkdir()
    niri = NiriConfig(ctx)
    assert [b.combo for b in niri.binds()] == ["Mod+F1", "Mod+F2"]
    assert [n.line for _, n, _ in niri.hooks] == [5, 6]


def test_symlinked_config(ctx, home):
    real = home / "dotfiles/config.kdl"
    real.parent.mkdir()
    real.write_text('include "more.kdl"\n')
    folder = home / ".config/niri"
    folder.mkdir()
    (folder / "config.kdl").symlink_to(real)
    (folder / "more.kdl").write_text("binds { Mod+A { quit; }\n}\n")  # niri looks next to the link, not next to the file
    assert [b.combo for b in keys.config_binds(ctx)] == ["Mod+A"]


def test_circles_and_explosions_end(ctx, config):
    config('include "config.kdl"\n')
    with pytest.raises(OnigiriError, match="circles"):
        keys.config_binds(ctx)
    config('include "a0.kdl"\n')
    for level in range(12):
        config(f'include "a{level + 1}.kdl"\n' * 30, f"a{level}.kdl")
    with pytest.raises(OnigiriError, match="too many"):
        keys.config_binds(ctx)


def test_broken_config_names_file_and_line(ctx, config):
    config('include "k.kdl"\n')
    config("binds {\n  Mod+A { quit }\n}\n", "k.kdl")
    with pytest.raises(OnigiriError) as error:
        keys.config_binds(ctx)
    assert "~/.config/niri/k.kdl, line 2" in error.value.message
    config("\xff").write_bytes(b"\xff\xfe")
    with pytest.raises(OnigiriError, match="UTF-8"):
        keys.config_binds(ctx)


def test_odd_configs(ctx, config):
    config("")
    assert keys.config_binds(ctx) == []
    config("\ufeffbinds {\r\n\tMod+A\\\r\n repeat=false {\r\n quit; }\r\n Mod+B { spawn; }\r\n  Mod+Nope { quit; }\r\n}\r\n")
    binds = by_combo(keys.config_binds(ctx))
    assert binds["Mod+A"].options == (("repeat", False),) and binds["Mod+B"].action == DISABLED and len(binds) == 2


def test_niri_config_variable(ctx, home, monkeypatch):
    other = home / "elsewhere/my.kdl"
    other.parent.mkdir()
    other.write_text("binds { Mod+A { quit; }\n}\n")
    monkeypatch.setenv("NIRI_CONFIG", str(other))
    assert keys.config_path(ctx) == other and keys.own_file(ctx) == home / "elsewhere/onigiri.kdl"
    assert [b.source for b in keys.config_binds(ctx)] == ["~/elsewhere/my.kdl:1"]
    monkeypatch.setenv("NIRI_CONFIG", "")
    assert keys.config_path(ctx) == home / ".config/niri/config.kdl"


# ---- your own overrides
def test_key_store(ctx):
    store = KeyStore(ctx)
    assert store.load() == {}
    store.set("mod+t", 'spawn "kitty"')
    store.set("Mod+U", """spawn-sh "echo 'it''s' \\"x\\" \\\\ \\t" """)
    store.disable("Super+T")
    assert store.load() == {"Super+T": DISABLED,
                            "Mod+U": """spawn-sh "echo 'it''s' \\"x\\" \\\\ \\t\""""}, "Mod+T and Super+T are one key"
    assert store.unset("Win+t") and not store.unset("Mod+T")
    assert list(store.load()) == ["Mod+U"]
    with pytest.raises(ThemeError):
        store.set("Mod+T", "spawn kitty")
    assert list(store.load()) == ["Mod+U"]


@pytest.mark.parametrize("head", ["", "[keys]  # mine\n"])
def test_what_you_write_in_the_file_stays(ctx, head):
    store = KeyStore(ctx)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(f"""# for the left hand
{head}"Mod+T" = "close-window"  # not a terminal
"Mod+B" = 'spawn "firefox"'""")
    store.set("Mod+T", "maximize-column")
    store.set("Mod+A", 'spawn "foot"')
    assert store.path.read_text() == f"""# for the left hand
{head}"Mod+T" = "maximize-column"  # not a terminal
"Mod+B" = 'spawn "firefox"'
"Mod+A" = 'spawn "foot"'
"""
    store.unset("Mod+B")
    assert set(store.load()) == {"Mod+T", "Mod+A"} and "for the left hand" in store.path.read_text()


def test_hotkeys_written_in_one_line_are_not_lost(ctx):
    store = KeyStore(ctx)
    store.path.parent.mkdir(parents=True)
    store.path.write_text('keys = { "Mod+T" = "close-window" }\n')
    with pytest.raises(OnigiriError) as error:
        store.set("Mod+A", "maximize-column")
    assert "one hotkey per line" in error.value.hint
    assert store.path.read_text() == 'keys = { "Mod+T" = "close-window" }\n'


@pytest.mark.parametrize("text, message", [
    ("nonsense", "keys.toml"), ("[keys]\n'Mod+T' = 3\n", "in quotes"), ("keys = 3", "table"),
    ("[keys]\n'Mod+Foo' = 'quit'\n", "Foo"),
    ("[keys]\n'Mod+T' = 'quit; quit'\n", "exactly one"),
])
def test_key_store_with_mistakes(ctx, text, message):
    store = KeyStore(ctx)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(text)
    with pytest.raises(OnigiriError, match=message) as error:
        store.load()
    assert "~/.config/onigiri/keys.toml" in error.value.message


def test_key_store_reads_plain_tables_and_can_drop_wrong_entries(ctx):
    store = KeyStore(ctx)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("\ufeff'Mod+T' = 'quit'\n'Mod+Foo' = 'quit'\n")
    assert store.unset("Mod+Foo")
    assert store.load() == {"Mod+T": "quit"}


# ---- who wins
def test_layers(ctx, realistic):
    theme = themed(**{"Super+Q": "screenshot", "Mod+Return": 'spawn "foot"', "Mod+Z": "quit"})
    KeyStore(ctx).set("Mod+Return", 'spawn "alacritty"')
    KeyStore(ctx).disable("Mod+D")
    binds = by_combo(keys.effective_binds(ctx, theme))
    assert (binds["Mod+q"].origin, binds["Mod+q"].action, binds["Mod+q"].replaces) == ("theme", "screenshot", "close-window")
    assert (binds["Mod+Return"].origin, binds["Mod+Return"].action, binds["Mod+Return"].replaces) == ("you",
        'spawn "alacritty"', 'spawn "kitty"')
    assert binds["Mod+D"].action == DISABLED and binds["Mod+D"].title == "Turned off"
    assert (binds["Mod+Z"].origin, binds["Mod+Z"].replaces, binds["Mod+Z"].title) == ("theme", "", "Quit niri")
    assert binds["Mod+H"].origin == "config" and len(binds) == 21
    assert list(binds)[:2] == ["Mod+Return", "Mod+D"], "the order of the config stays"


def test_overrides_use_every_spelling_of_the_config(ctx, config):
    config("binds { Mod+q { quit; }\n Super+Q { suspend; }\n}\n")
    binds = keys.overrides(ctx, themed(**{"Win+Q": "close-window"}))
    assert [b.combo for b in binds] == ["Mod+q", "Super+Q"]
    assert len(keys.effective_binds(ctx, themed(**{"Win+Q": "close-window"}))) == 1
    [warning] = [w for w in keys.warnings(ctx, keys.effective_binds(ctx, None)) if "same key" in w]
    assert "Mod+q and Super+Q" in warning and "Quit niri" in warning


def test_mod_key_setting(ctx, config):
    config('input { mod-key "Alt"; }\nbinds { Alt+Q { quit; }\n Super+Q { suspend; }\n}\n')
    assert [b.combo for b in keys.overrides(ctx, themed(**{"Mod+Q": "close-window"}))] == ["Alt+Q"]


def test_options_belong_to_the_action(ctx, realistic):
    louder = 'spawn "wpctl" "set-volume" "@DEFAULT_AUDIO_SINK@" "0.05+"'
    theme = themed(**{"Mod+O": "toggle-overview", "Mod+Tab": "toggle-overview", "Mod+WheelScrollDown": "focus-column-right",
                      "XF86AudioRaiseVolume": 'spawn "evil"', "XF86AudioLowerVolume": "close-window", "Mod+F12": louder,
                      "Mod+Down": "focus-workspace-down"})
    lines = {b.combo: keys.to_kdl(b) for b in keys.overrides(ctx, theme)}
    assert lines["Mod+O"] == "Mod+O repeat=false { toggle-overview; }"
    assert lines["Mod+Tab"] == "Mod+Tab repeat=false { toggle-overview; }"
    assert lines["Mod+WheelScrollDown"] == "Mod+WheelScrollDown cooldown-ms=150 { focus-column-right; }"
    assert lines["XF86AudioRaiseVolume"] == 'XF86AudioRaiseVolume { spawn "evil"; }', "not on the lock screen"
    assert lines["XF86AudioLowerVolume"] == "XF86AudioLowerVolume { close-window; }"
    assert lines["Mod+F12"] == f"Mod+F12 allow-when-locked=true {{ {louder}; }}"
    assert lines["Mod+Down"] == "Mod+Down { focus-workspace-down; }", "the scroll pause stays at the wheel"


def test_theme_with_bad_keys_is_refused(ctx):
    for combo, action in (("Mod+Foo", "quit"), ("Mod+Q", 'quit; } spawn-at-startup "x"')):
        with pytest.raises(ThemeError, match="hotkey"):
            keys.overrides(ctx, themed(**{combo: action}))


def test_warnings(ctx, realistic):
    theme = themed(**{"Mod+Return": "off", "Mod+Q": "off", "Mod+Shift+E": "off", "Mod+Shift+Slash": "off", "Ctrl+Alt+F2": "quit"})
    found = "\n".join(keys.warnings(ctx, [b for b in keys.effective_binds(ctx, theme) if b.combo != "Ctrl+Alt+F2"]))
    for text in ("terminal any more; it was Mod+Return", "closes windows", "leaves niri", "list of hotkeys"):
        assert text in found
    assert "text console" in "\n".join(keys.warnings(ctx, keys.effective_binds(ctx, theme)))
    assert keys.warnings(ctx, keys.effective_binds(ctx, themed(**{"Mod+Return": 'spawn-sh "exec footclient"'}))) == []


def test_a_command_is_shown_as_it_is():
    """Before somebody allows it: nothing invisible, nothing left out, and no gap that hides the end."""
    assert keys.readable('spawn "a  b"') == 'spawn "a  b"'
    assert keys.readable('spawn-sh "kitty' + "\u2003\u00a0 \u3164" * 50 + 'evil"') == 'spawn-sh "kitty [200 spaces] evil"'
    assert keys.readable("a\u200bb\u202ec\x1b") == "a\\u200bb\\u202ec\\x1b"
    assert keys.readable("x" * keys.MAX_ACTION) == "x" * keys.MAX_ACTION
