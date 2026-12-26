"""The providers, against a stand-in for the programs. The real ones are never called."""

import json

import pytest

from onigiri.ctx import Result
from onigiri.desktop import FishVars, GSettings, Noctalia, alike
from onigiri.errors import OnigiriError


@pytest.fixture
def answers_with(ctx, installed, monkeypatch):
    """Every program gives this answer."""
    installed("gsettings", "fish", "noctalia", "niri")
    (ctx.config / "fish/functions").mkdir(parents=True)
    (ctx.config / "fish/functions/tide.fish").touch()

    def pretend(*answer):
        monkeypatch.setattr(ctx.runner, "run", lambda argv, **_: Result(*answer))

    return pretend


@pytest.fixture
def shell(ctx, installed, monkeypatch):
    """A Noctalia with two monitors that remembers what it is told."""
    installed("noctalia", "niri")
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
            return Result(0, answers.get(words, "ok"))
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
    with pytest.raises(OnigiriError, match="something new"):  # it could not be put back
        shell.get(["scheme"])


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
    assert shell.told == ["wallpaper-set /p/a.png", "wallpaper-set DP-1 /p/b.png", "wallpaper-set eDP-1 /p/a.png"]


def test_the_order_of_the_screens_does_not_matter(ctx, shell, monkeypatch):
    """niri lists them in another order every time."""
    shell.answers["wallpaper-get DP-1"] = "/p/b.png"
    before, run = shell.get(["wallpaper"]), ctx.runner.run
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **how:
                        Result(0, '{"DP-1": {}, "eDP-1": {}}') if argv[0] == "niri" else run(argv, **how))
    assert shell.get(["wallpaper"]) == before


def test_long_paths_on_several_screens_come_back(shell):
    for screen in ("DP-1", "eDP-1"):
        shell.answers[f"wallpaper-get {screen}"] = f"/home/somebody/{'mountains ' * 30}{screen}.png"
    saved = shell.get(["wallpaper"])
    shell.set(saved)
    assert len(saved["wallpaper"]) > 400 and len(shell.told) == 3


def test_a_screen_that_was_taken_away_does_not_block(shell):
    shell.answers["wallpaper-get DP-1"] = "/p/b.png"
    saved = shell.get(["wallpaper"])
    shell.answers["wallpaper-set DP-1 /p/b.png"] = 'error: unknown output "DP-1"; known: eDP-1'
    assert "DP-1 is not connected" in shell.set(saved)[0]
    assert "wallpaper-set eDP-1 /p/a.png" in shell.told


def test_a_screen_that_is_switched_off(shell):
    """niri lists it, Noctalia does not know it. That is not the same as a missing wallpaper."""
    shell.answers["wallpaper-get DP-1"] = 'error: unknown output "DP-1"; known: eDP-1'
    assert shell.get(["wallpaper"]) == {"wallpaper": "/p/a.png"}


def test_only_single_screens_have_a_picture(shell):
    shell.answers.update({"wallpaper-get": "", "wallpaper-get DP-1": "/p/b.png"})
    shell.set(shell.get(["wallpaper"]))
    assert shell.told == ["wallpaper-set DP-1 /p/b.png", "wallpaper-set eDP-1 /p/a.png"]


# ---- no answer is not the same as "not set"
@pytest.mark.parametrize("provider, key", [
    (GSettings, "org.gnome.desktop.interface cursor-size"), (FishVars, "tide_pwd_icon"), (Noctalia, "wallpaper"),
    (Noctalia, "scheme"), (Noctalia, "config:shell.launcher.width")])
@pytest.mark.parametrize("answer", [
    (124, "", "did not answer within 5 seconds"), (1, "", "error: noctalia is not running"), (1, "", "")])
def test_no_answer_is_an_error(ctx, answers_with, provider, key, answer):
    answers_with(*answer)
    with pytest.raises(OnigiriError):
        provider(ctx).get([key])


def test_not_set(ctx, answers_with, installed):
    answers_with(1, "", "No such key “cursor-size”")
    assert GSettings(ctx).get(["org.gnome.desktop.interface cursor-size"]) == {"org.gnome.desktop.interface cursor-size": None}
    answers_with(0, "error: path not found: shell.launcher.width")
    assert Noctalia(ctx).get(["config:shell.launcher.width"]) == {"config:shell.launcher.width": None}
    answers_with(1, "", "error: noctalia is not running")  # only a hint for the look of the bar, never stored
    assert Noctalia(ctx).get(["config:bar.order"]) == {"config:bar.order": None}
    installed()
    answers_with(127, "", "not found")
    assert Noctalia(ctx).get(["wallpaper"]) == {"wallpaper": None}


def test_a_setting_that_did_not_stick(ctx, answers_with):
    """Without a session bus gsettings only warns, and ends as if all were well."""
    answers_with(0, "", "GLib-GIO-WARNING: failed to commit changes to dconf")
    with pytest.raises(OnigiriError, match="cursor-size"):
        GSettings(ctx).set({"org.gnome.desktop.interface cursor-size": "30"})


def test_a_greeting_of_fish_is_no_variable(ctx, answers_with):
    answers_with(0, "Welcome!\n\0onigiri\0tide_a\x001\0x y\0tide_b\x002\0one\0two\nlines\0tide_c\x000\0")
    assert FishVars(ctx).get(["tide_a", "tide_b", "tide_c", "tide_d"]) == {
        "tide_a": '["x y"]', "tide_b": '["one", "two\\nlines"]', "tide_c": "[]", "tide_d": None}
    answers_with(0, "Welcome!\n")
    with pytest.raises(OnigiriError):
        FishVars(ctx).get(["tide_a"])


def test_numbers_that_were_rounded():
    assert alike("0.88", "0.8799999952316284") and alike(None, None) and alike("'a'", "'a'")
    assert not alike("0.88", "0.9") and not alike(None, "") and not alike("'a'", None)


def test_gsettings_only_the_look(ctx):
    provider = GSettings(ctx)
    assert provider.valid_key("org.gnome.desktop.interface cursor-theme")
    assert not provider.valid_key("org.gnome.desktop.lockdown disable-lock-screen")
    assert not provider.valid_key("org.gnome.desktop.interface toolkit-accessibility")
