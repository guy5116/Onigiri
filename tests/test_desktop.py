"""The providers, against a stand-in for the programs. The real ones are never called."""

import json

import pytest

from onigiri.ctx import Result
from onigiri.desktop import GSettings, Noctalia
from onigiri.errors import OnigiriError


@pytest.fixture
def shell(ctx, monkeypatch):
    """A Noctalia with two monitors that remembers what it is told."""
    answers = {
        "config-get theme.source": "'wallpaper'", "config-get theme.wallpaper_scheme": "'dysfunctional'",
        "config-get theme.mode": "'auto'", "wallpaper-get": "/p/a.png", "wallpaper-get DP-1": "/p/a.png",
        "wallpaper-get eDP-1": "/p/a.png", "color-scheme-get": "custom Favourite", "theme-mode-get": "dark"}
    told = []

    def run(argv, *, effect=True, **_):
        if argv[:2] == ["niri", "msg"]:
            return Result(0, json.dumps({"eDP-1": {}, "DP-1": {}, "bad name; rm": {}}))
        words = " ".join(argv[2:])
        if effect:
            told.append(words)
            return Result(0, "ok")
        return Result(0, answers[words]) if words in answers else Result(0, "error: path not found")

    monkeypatch.setattr(ctx.runner, "run", run)
    provider = Noctalia(ctx)
    provider.answers, provider.told = answers, told
    return provider


@pytest.mark.parametrize("key", [
    "config:shell.screenshot.pipe_command", "config:shell.launch_apps_custom_command", "config:shell.clipboard_image_action_command",
    "config:shell.launcher.dmenu.entry.x", "config:bar.default.actions", "config:bar.default.start", "config:shell.panel",
    "config:bar.a.b.position", "config:bar.default.position\n", "config:hooks.started", "config:theme.templates.user", "session"])
def test_settings_that_hold_commands_are_out_of_reach(shell, key):
    assert not shell.valid_key(key)
    with pytest.raises(OnigiriError):
        shell.set({key: "'x'"})
    assert not shell.told


def test_everything_the_target_uses_is_allowed(ctx, installed):
    from onigiri.targets.noctalia import BAR_LOOK, BAR_PLACE, SHELL

    provider = Noctalia(ctx)
    keys = [f"config:bar.My-Bar.{name}" for name in (*BAR_LOOK.values(), *BAR_PLACE.values())]
    keys += [f"config:{path}" for path in SHELL.values()] + ["wallpaper", "scheme", "mode"]
    assert all(map(provider.valid_key, keys))


@pytest.mark.parametrize("key, value", [
    ("config:shell.font_family", "'x'\nshell.launch_apps_custom_command = 'evil'"), ("config:bar.order", "['a']"),
    ("mode", "dark; x"), ("scheme", "custom x\ny"), ("wallpaper", "relative.png"), ("wallpaper", "color:red"),
    ("wallpaper", '{"DP-1; x": "/a"}'), ("wallpaper", '{"DP-1": 3}'), ("wallpaper", "{broken")])
def test_values_that_are_refused(shell, key, value):
    with pytest.raises(OnigiriError):
        shell.set({key: value})
    assert not shell.told


def test_undo_gets_the_stored_choice_and_not_what_shows_right_now(shell):
    assert shell.get(["scheme", "mode"]) == {"scheme": "wallpaper dysfunctional", "mode": "auto"}
    shell.answers["config-get theme.source"] = "'something new'"
    assert shell.get(["scheme"]) == {"scheme": None}


@pytest.mark.parametrize("path", ["/p/with spaces.png", "color:#102030", "color:#10203040"])
def test_one_wallpaper(shell, path):
    shell.answers.update({"wallpaper-get": path, "wallpaper-get DP-1": path, "wallpaper-get eDP-1": path})
    assert shell.get(["wallpaper"]) == {"wallpaper": path}
    shell.set({"wallpaper": path})
    assert shell.told == [f"wallpaper-set {path}"]


def test_a_wallpaper_per_monitor_survives(shell):
    shell.answers["wallpaper-get DP-1"] = "/p/b.png"
    saved = shell.get(["wallpaper"])
    shell.set(saved)
    assert shell.told == ["wallpaper-set /p/a.png", "wallpaper-set eDP-1 /p/a.png", "wallpaper-set DP-1 /p/b.png"]


def test_gsettings_only_the_look(ctx):
    provider = GSettings(ctx)
    assert provider.valid_key("org.gnome.desktop.interface cursor-theme")
    assert not provider.valid_key("org.gnome.desktop.lockdown disable-lock-screen")
    assert not provider.valid_key("org.gnome.desktop.interface toolkit-accessibility")
