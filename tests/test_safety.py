"""Everything that could cost somebody their configs, one accident at a time. test_random.py mixes them."""

import contextlib
import errno
import gzip
import io
import json
import os
import shutil
import tarfile
import time
import tracemalloc

import pytest
from test_engine import SIZE, Fake, engine, fake, tree  # noqa: F401

from onigiri import backup as b
from onigiri import desktop, fsio
from onigiri import engine as e
from onigiri import targets as registry
from onigiri.ctx import Ctx, Result
from onigiri.errors import ApplyError, BackupError, ConflictError, OnigiriError
from onigiri.stage import FileChange
from onigiri.targets.base import Sources, Target
from onigiri.theme import Library, parse


class Dead(BaseException):
    """The process ends: nothing in Python gets to clean up."""


def raises(error):
    def call(*_, **__):
        raise error
    return call


def painted(accent="#00ff00", slug="other"):
    return parse(f'[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="{accent}"\n', slug)


def die(engine, plan, monkeypatch):
    """The power goes out when everything is changed, but does not count as done yet."""
    engine._baseline(plan)
    with monkeypatch.context() as patch:
        patch.setattr(engine, "_save_state", raises(Dead()))
        patch.setattr(engine, "_put_back", raises(Dead()))
        with pytest.raises(Dead):
            engine.apply(plan)
    assert engine.interrupted()


def recover(engine):
    with engine.lock():
        return engine.recover()


def restore(engine, name, only=None):
    return engine.commit_restore(name, *engine.restore(name, only), only)


@pytest.fixture
def noctalia(ctx, fake, engine, monkeypatch):  # noqa: F811
    """The fake target also sets a wallpaper there."""
    render = Fake.render

    def with_wallpaper(self, theme, stage):
        render(self, theme, stage)
        stage.set_setting("noctalia", "wallpaper", f"/{theme.slug}.png")

    monkeypatch.setattr(Fake, "render", with_wallpaper)
    monkeypatch.setattr(Fake, "sources", lambda self, ctx: Sources(
        [ctx.config / "fake"], [("gsettings", SIZE), ("noctalia", "wallpaper")]))
    ctx.providers["noctalia"].values["wallpaper"] = "/mine.png"
    return ctx.providers["noctalia"]


class Second(Target):
    """Another app, with a config in a folder of its own."""

    id, name, section = "second", "Second", "terminal"

    def detect(self, ctx):
        return None

    def render(self, theme, stage):
        stage.set_block(stage.ctx.config / "second/x.conf", "x", f"color {theme['colors.accent']}", comment="#")

    def eject(self, stage):
        stage.remove_block(stage.ctx.config / "second/x.conf", "x")

    def sources(self, ctx):
        return Sources([ctx.config / "second"])


@pytest.fixture
def second(ctx, fake, monkeypatch):  # noqa: F811
    for module in (registry, e):
        monkeypatch.setattr(module, "all_targets", lambda: (fake, Second()))
    (ctx.config / "second").mkdir()
    (ctx.config / "second/x.conf").write_text("mine\n")
    return ctx.config / "second/x.conf"


# ---- the backup from before Onigiri, the most important one of all
@pytest.mark.parametrize("applies", [1, 10])
def test_back_to_before_onigiri_with_all_apps(ctx, monkeypatch, applies):
    """With the real targets. Folders that did not exist then exist now, and the files of the themes have to go."""
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **_: Result(0, ""))
    for name, text in {"kitty/kitty.conf": "font_size 12\n", "niri/config.kdl": "layout {\n    gaps 8\n}\n",
                       "fish/config.fish": "# mine\n", "fish/functions/tide.fish": "", "nvim/init.lua": "-- mine\n",
                       "yazi/yazi.toml": "", "btop/btop.conf": "",
                       "micro/settings.json": "{}\n", "gtk-3.0/settings.ini": "[Settings]\n"}.items():
        (ctx.config / name).parent.mkdir(parents=True, exist_ok=True)
        (ctx.config / name).write_text(text)
    engine, library = e.Engine(ctx), Library(ctx)
    before = tree(ctx)
    for i in range(applies):
        plan = engine.plan(library.load(("ume", "yuzu", "nori")[i % 3]))
        plan.problems.clear()  # the checkers of the apps are not really here
        assert engine.apply(plan).files > 5
    mine = ctx.user_themes / "mine/theme.toml"
    mine.parent.mkdir(parents=True)
    mine.write_text("made since")
    outcome = restore(engine, engine.state()["baseline"])
    now = tree(ctx)
    assert now.pop("onigiri/themes/mine/theme.toml") == b"made since"
    assert now == before and not outcome.left and engine.state()["theme"] == ""
    engine.undo()
    assert engine.plan(library.load(("ume", "yuzu", "nori")[(applies - 1) % 3])).empty


def test_settings_without_a_value_do_not_block_the_files(ctx, engine, theme, noctalia):  # noqa: F811
    before = tree(ctx)
    noctalia.values.clear()  # Noctalia cannot go back to "not set"
    engine.apply(engine.plan(theme))
    outcome = restore(engine, engine.state()["baseline"])
    assert tree(ctx) == before and not outcome.left and any("wallpaper" in text for text in outcome.messages)


def test_restore_takes_out_what_a_theme_has_added_since(ctx, engine, theme):  # noqa: F811
    """nvim/after/plugin, conf.d and the like are loaded by the apps themselves."""
    old = engine.backup_now("before the weekend", ["fake"])
    engine.apply(engine.plan(theme))
    restore(engine, old.id)
    assert not (ctx.config / "fake/onigiri.conf").exists()
    engine.undo()
    assert (ctx.config / "fake/onigiri.conf").exists()


def test_lost_notes_do_not_make_a_second_first_backup(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    first = engine.state()["baseline"]
    (ctx.own_state / "state.json").unlink()
    engine.apply(engine.plan(painted()))
    assert engine.state()["baseline"] == first


# ---- programs that do not answer
def test_undo_waits_for_a_silent_program(ctx, engine, theme, noctalia):  # noqa: F811
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    noctalia.silent = True
    outcome = engine.undo()
    assert outcome.left == ["Noctalia does not answer"] and "onigiri undo" in outcome.again and not outcome.messages
    assert engine.state()["theme"] == "test" and "wallpaper" in engine.unfinished()[0]
    noctalia.silent = False
    assert not engine.undo().left
    assert tree(ctx) == before and noctalia.values["wallpaper"] == "/mine.png" and not engine.state()["history"]


def test_undo_can_be_given_up_and_eject_still_knows(ctx, engine, theme, noctalia):  # noqa: F811
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    noctalia.silent = True
    engine.undo()
    assert engine.undo(force=True).left and not engine.state()["history"]
    assert tree(ctx) == before
    noctalia.silent = False
    engine.eject()
    assert noctalia.values["wallpaper"] == "/mine.png"


def test_no_answer_no_change(ctx, engine, theme, noctalia):  # noqa: F811
    before, plan = tree(ctx), engine.plan(theme)
    noctalia.silent = True
    with pytest.raises(OnigiriError, match="Noctalia does not answer"):
        engine.apply(plan)
    assert engine.plan(theme).fatal and tree(ctx) == before and not engine.interrupted()


def test_a_backup_says_whose_settings_are_missing(ctx, engine, noctalia):  # noqa: F811
    noctalia.silent = True
    made = engine.backup_now()
    assert any("Noctalia" in text for text in made.skipped) and not any(p == "noctalia" for p, _, _ in made.settings)


def test_eject_says_what_is_left(ctx, engine, theme, noctalia):  # noqa: F811
    engine.apply(engine.plan(theme))
    noctalia.silent = True
    outcome = engine.eject()
    assert any("Noctalia" in text for text in outcome.left) and engine.state()["theme"] == "test"
    noctalia.silent = False
    assert not engine.eject().left
    assert noctalia.values["wallpaper"] == "/mine.png" and engine.state()["theme"] == ""


def test_eject_says_what_cannot_be_unset(ctx, engine, theme, noctalia):  # noqa: F811
    del noctalia.values["wallpaper"]
    engine.apply(engine.plan(theme))
    assert any("Noctalia wallpaper" in text for text in engine.eject().messages)


def test_a_failed_change_leaves_its_settings_to_undo(ctx, engine, theme, noctalia, monkeypatch):  # noqa: F811
    """Noctalia crashes in the middle: the files are put back, the wallpaper later."""
    before, plan = tree(ctx), engine.plan(theme)
    engine._baseline(plan)

    def crash(values):
        noctalia.values.update(values)
        noctalia.silent = True
        raise OnigiriError("Noctalia is gone")

    with monkeypatch.context() as patch:
        patch.setattr(noctalia, "set", crash)
        with pytest.raises(ApplyError, match="except: Noctalia"):
            engine.apply(plan)
    assert tree(ctx) == before and not engine.interrupted()
    noctalia.silent = False
    engine.apply(engine.plan(painted()))
    engine.eject()
    assert noctalia.values["wallpaper"] == "/mine.png"


def test_a_value_that_arrived_without_an_answer(ctx, engine, theme, noctalia, monkeypatch):  # noqa: F811
    """It is a theme's all the same, and not the choice of the person."""
    engine.apply(engine.plan(theme))
    themed = engine.backup_now("themed")
    engine.eject()

    def lost(values):
        noctalia.values.update(values)
        noctalia.silent = True
        raise OnigiriError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(noctalia, "set", lost)
        assert restore(engine, themed.id).left
    noctalia.silent = False
    engine.eject()
    assert noctalia.values["wallpaper"] == "/mine.png"


def test_a_silent_program_does_not_block_recovery(ctx, engine, theme, noctalia, monkeypatch):  # noqa: F811
    before = tree(ctx)
    die(engine, engine.plan(theme), monkeypatch)
    noctalia.silent = True
    assert "Noctalia" in recover(engine)
    assert tree(ctx) == before and not engine.interrupted()
    noctalia.silent = False
    engine.undo()
    assert noctalia.values["wallpaper"] == "/mine.png"


# ---- whose settings are they?
def test_undo_leaves_a_later_choice(ctx, engine, theme, noctalia):  # noqa: F811
    engine.apply(engine.plan(theme))
    noctalia.values["wallpaper"] = "/chosen-later.png"
    outcome = engine.undo()
    assert noctalia.values["wallpaper"] == "/chosen-later.png" and ctx.providers["gsettings"].values[SIZE] == "48"
    assert any("wallpaper" in text and "stay" in text for text in outcome.messages)


def test_recovery_leaves_a_later_choice(ctx, engine, theme, noctalia, monkeypatch):  # noqa: F811
    die(engine, engine.plan(theme), monkeypatch)
    noctalia.values["wallpaper"] = "/chosen-after.png"
    assert "wallpaper" in recover(engine)
    assert noctalia.values["wallpaper"] == "/chosen-after.png"


def test_a_choice_between_plan_and_apply(ctx, engine, theme):  # noqa: F811
    values, plan = ctx.providers["gsettings"].values, engine.plan(theme)
    values[SIZE] = "64"
    with pytest.raises(ConflictError, match="cursor-size"):
        engine.apply(plan)
    engine.apply(engine.plan(theme))
    engine.eject()
    assert values[SIZE] == "64"


@pytest.mark.parametrize("themed", [False, True])
def test_a_restored_setting_is_yours_again(ctx, engine, fake, theme, monkeypatch, themed):  # noqa: F811
    """Neither eject nor a theme without an opinion takes it back."""
    values = ctx.providers["gsettings"].values
    if themed:
        engine.apply(engine.plan(theme))
    values[SIZE] = "64"
    mine = engine.backup_now("mine")
    values[SIZE] = "50"
    engine.apply(engine.plan(painted()))
    restore(engine, mine.id)
    assert values[SIZE] == "64"
    monkeypatch.setattr(fake, "render", lambda theme, stage: stage.write(stage.ctx.config / "fake/onigiri.conf", "x"))
    engine.apply(engine.plan(painted("#0000ff")))
    engine.eject()
    assert values[SIZE] == "64"


def test_few_questions_to_a_program(ctx, engine, fake, theme, monkeypatch):  # noqa: F811
    """Each one starts fish, and until the last answer the change does not count as done."""
    keys, fish, asked, render = [f"tide_v{i}" for i in range(50)], ctx.providers["fish"], [], Fake.render
    monkeypatch.setattr(Fake, "render", lambda self, theme, stage: [
        render(self, theme, stage), *(stage.set_setting("fish", key, '["x"]') for key in keys)])
    plan, get = engine.plan(theme), fish.get
    engine._baseline(plan)
    monkeypatch.setattr(fish, "get", lambda keys: (asked.append(1), get(keys))[1])
    engine.apply(plan)
    assert len(asked) == 2  # is all as planned, and what does it say now


# ---- the theme in use
def test_a_part_does_not_change_the_theme_in_use(ctx, engine, theme, second):  # noqa: F811
    old = engine.backup_now("old")
    engine.apply(engine.plan(theme))
    restore(engine, old.id, ["fake"])
    assert engine.state()["theme"] == "test"
    engine.apply(engine.plan(painted(), only=["second"]))
    assert engine.state()["theme"] == "test"
    restore(engine, old.id)
    assert engine.state()["theme"] == ""
    engine.undo()
    assert engine.state()["theme"] == "test"


def test_restoring_brings_the_theme_back_even_if_nothing_else_differs(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    made = engine.backup_now("mine")
    state = engine.state()
    engine._save_state(state | {"theme": "other"})
    assert list(engine.restore(made.id)) == [[], []]
    restore(engine, made.id)
    assert engine.state()["theme"] == "test"


def test_an_edited_theme_is_not_the_one_in_use(ctx, engine, theme):  # noqa: F811
    look = lambda: engine.state()["look"]  # noqa: E731
    engine.apply(engine.plan(theme, only=["fake"]))
    assert engine.state()["theme"] == "test" and look() not in ("", theme.look), "only a part of it is on the desktop"
    engine.apply(engine.plan(theme))
    assert look() == theme.look, "nothing had to be written, but now all of it is there"
    edited = theme.with_values({"colors.accent": "#00ff00"})
    engine.apply(engine.plan(edited, only=["fake"]))
    assert look() == theme.look != edited.look
    engine.undo()
    engine.apply(engine.plan(edited))
    assert look() == edited.look
    engine.undo()
    assert look() == theme.look
    assert theme.with_values({"boot.title": "Hello"}).look == theme.look, "apply does not touch the boot menu"
    restore(engine, engine.backup_now("mine").id)
    assert engine.state()["theme"] == "test" and look() == "", "a backup does not know what the theme said then"


def test_a_backup_has_the_apps_that_are_left_alone(ctx, engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Fake, "detect", lambda self, ctx: "Noctalia colours Fake itself")
    made = engine.backup_now()
    assert [entry.path for entry in made.held] == ["fake/main.conf"] and made.settings == [("gsettings", SIZE, "48")]


def test_undo_says_that_noctalia_was_there(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    main = ctx.config / "fake/main.conf"
    applied = main.read_text()
    main.write_text(applied + "# mine\n")
    with pytest.raises(ConflictError) as mine:
        engine.undo()
    main.write_text(applied + "include themes/noctalia.conf\n")
    with pytest.raises(ConflictError) as its:
        engine.undo()
    assert "Noctalia" not in mine.value.message
    assert "Noctalia has added its own lines to ~/.config/fake/main.conf" in its.value.message


# ---- files that cannot be written, or are not what they seem
@pytest.fixture
def locked(second):
    """Read-only from now on, such as after `sudo nano` or from a store."""
    yield lambda: second.parent.chmod(0o500)
    second.parent.chmod(0o700)


def test_one_locked_config_stops_nobody_else(ctx, engine, theme, second, locked):  # noqa: F811
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    locked()
    outcome = engine.undo()
    assert "write-protected" in outcome.left[0] and (ctx.config / "fake/main.conf").read_bytes() == before["fake/main.conf"]
    second.parent.chmod(0o700)
    engine.undo()
    assert tree(ctx) == before
    engine.apply(engine.plan(theme))
    locked()
    outcome = engine.eject()
    assert "Second" in outcome.left[0] and engine.state()["theme"] == "test"
    assert "onigiri" not in (ctx.config / "fake/main.conf").read_text()
    second.parent.chmod(0o700)
    engine.eject()
    assert "onigiri" not in second.read_text() and engine.state()["theme"] == ""


def test_a_locked_config_is_noticed_before_the_change(ctx, engine, theme, second, locked):  # noqa: F811
    locked()
    assert ["second"] == [problem.target for problem in engine.plan(theme).fatal]


def test_two_names_for_one_file(ctx, engine, theme, monkeypatch):  # noqa: F811
    link, render, eject = ctx.config / "fake/link.conf", Fake.render, Fake.eject
    link.symlink_to("main.conf")
    monkeypatch.setattr(Fake, "render", lambda self, theme, stage: [
        render(self, theme, stage), stage.set_block(link, "colors", "include onigiri.conf", comment="#")])
    monkeypatch.setattr(Fake, "eject", lambda self, stage: [eject(self, stage), stage.remove_block(link, "colors")])
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    assert engine.plan(theme).empty
    engine.eject()
    engine.undo()
    engine.undo()
    assert tree(ctx) == before and link.is_symlink()


def test_eject_keeps_a_link(ctx, engine, theme, tmp_path):  # noqa: F811
    real, main = tmp_path / "dotfile.conf", ctx.config / "fake/main.conf"
    real.write_text("\n")
    main.unlink()
    main.symlink_to(real)
    engine.apply(engine.plan(theme))
    engine.eject()
    assert main.is_symlink() and "onigiri" not in real.read_text()


def test_attributes_stay(tmp_path):
    path = tmp_path / "x.conf"
    path.write_text("x")
    try:
        os.setxattr(path, "user.note", b"mine")
    except OSError:
        pytest.skip("no attributes here")
    fsio.atomic_write(path, b"y")
    assert os.getxattr(path, "user.note") == b"mine"


def test_the_environment_may_differ(ctx, engine, theme, monkeypatch, home):  # noqa: F811
    """KITTY_CONFIG_DIRECTORY is set in one terminal and not in the next."""
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    with monkeypatch.context() as patch:
        patch.setattr(Fake, "sources", lambda self, ctx: Sources([ctx.config / "elsewhere"], [("gsettings", SIZE)]))
        engine.undo()
    assert tree(ctx) == before
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "x/../.config"))
    again = e.Engine(Ctx.from_env())
    again.apply(again.plan(theme))
    again.undo()


# ---- crashes and full disks
def test_a_full_disk_keeps_the_journal(ctx, engine, theme, monkeypatch):  # noqa: F811
    before, plan, real, writes = tree(ctx), engine.plan(theme), fsio.atomic_write, []
    engine._baseline(plan)

    def full(path, data, mode=None, **more):
        writes.append(path)
        if path.is_relative_to(ctx.config) and len([p for p in writes if p.is_relative_to(ctx.config)]) > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, data, mode, **more)

    with monkeypatch.context() as patch:
        patch.setattr(fsio, "atomic_write", full)
        patch.setattr(fsio, "remove", raises(OSError(errno.EIO, "I/O error")))
        with pytest.raises(ApplyError, match="Not everything could be put back"):
            engine.apply(plan)
        for _ in range(2):
            with pytest.raises(ApplyError, match="not everything can be put back yet"):
                engine.undo()
        assert engine.interrupted()
    recover(engine)
    assert tree(ctx) == before and not engine.interrupted()


def test_an_error_after_the_last_step_is_no_failure(ctx, engine, theme, monkeypatch):  # noqa: F811
    plan, real, seen = engine.plan(theme), fsio._fsync_dir, []
    engine._baseline(plan)

    def flaky(path):
        if path == ctx.own_state and engine.state()["last_change"] and not seen:
            seen.append(path)
            raise OSError(errno.EIO, "I/O error")
        return real(path)

    monkeypatch.setattr(fsio, "_fsync_dir", flaky)
    assert engine.apply(plan).files and seen
    assert not engine.interrupted() and engine.state()["theme"] == "test" and engine.plan(theme).empty


def test_no_half_written_files_after_a_crash(ctx, engine, theme, monkeypatch):  # noqa: F811
    plan, real = engine.plan(theme), os.replace
    engine._baseline(plan)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda a, b: raises(Dead())() if "fake" in str(b) else real(a, b))
        patch.setattr(os, "unlink", raises(Dead()))
        patch.setattr(engine, "_put_back", raises(Dead()))
        with pytest.raises(Dead):
            engine.apply(plan)
    assert list((ctx.config / "fake").glob(".onigiri-*.tmp"))
    recover(engine)
    assert not list((ctx.config / "fake").glob(".onigiri-*.tmp"))


@pytest.mark.parametrize("bad", [
    '{"history":[1]}', '{"history":[{"backup":"x","after":{},"set":5}]}',
    '{"history":[{}]}', '{"theme":5}', '{"baseline":[]}', "[[[",
    '{"originals":{"gsettings %s":{"before":"1"}}}' % SIZE,
    '{"originals":{"gsettings %s":{"before":"1","ours":5}}}' % SIZE])
def test_notes_of_an_odd_shape(ctx, engine, theme, bad):  # noqa: F811
    engine.backup_now()
    (ctx.own_state / "state.json").write_text(bad)
    engine.apply(engine.plan(theme))
    engine.undo()


def test_damaged_notes_are_kept(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    path = ctx.own_state / "state.json"
    text = path.read_text()[:-20]
    path.write_text(text)
    assert engine.damaged()
    engine.apply(engine.plan(painted()))
    assert path.with_name("state.json.damaged").read_text() == text and not engine.damaged()


def test_a_step_without_its_backup(ctx, engine, theme):  # noqa: F811
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    engine.apply(engine.plan(painted()))
    shutil.rmtree(engine.backups.dir / engine.state()["history"][-1]["backup"])
    with pytest.raises(BackupError, match="cannot be taken back"):
        engine.undo()
    assert "cannot be taken back" in engine.undo(force=True).messages[0]
    engine.undo(force=True)
    assert tree(ctx) == before


# ---- what is in a backup
@pytest.mark.parametrize("name", [
    ".env", ".env.local", ".netrc", ".npmrc", "auth.json", "hosts.yml", "password.txt", "api_key.lua", "private.gpg",
    "cookies.sqlite", ".credentials.json", "fish_variables", "fish_variablesXy12", "server.key", "id_ed25519", "id_rsa.pub",
    "history.jsonl", ".bash_history", "secrets.toml", "github-token", "my.secrets.fish", "client_secret_12.json", "vault.kdbx",
    "Passwords.txt"])
def test_secrets_are_left_out_and_said(ctx, engine, name):  # noqa: F811
    (ctx.config / "fake" / name).write_text("hidden")
    made = engine.backup_now()
    assert not any(entry.path.endswith(name) for entry in made.entries) and any(name in text for text in made.skipped)


@pytest.mark.parametrize("name", [
    "clipboard-history.kdl", "history.jsonc", "history.lua", "design-tokens.css", "password-prompt.lua", "lua/buffers/x.lua",
    "tokenizer.lua", "keys.toml", "keymap.toml", "lazy-lock.json", "environment.kdl"])
def test_ordinary_names_are_copied(ctx, engine, name):  # noqa: F811
    (ctx.config / "fake" / name).parent.mkdir(parents=True, exist_ok=True)
    (ctx.config / "fake" / name).write_text("mine")
    made = engine.backup_now()
    assert any(entry.path == f"fake/{name}" for entry in made.entries) and not made.skipped


def test_what_else_is_left_out_is_said(ctx, engine, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(b, "MAX_TOTAL", 300)
    (tmp_path / "dots").mkdir()
    (ctx.config / "fake/conf.d").symlink_to(tmp_path / "dots")
    for name in "abcdefgh":
        (ctx.config / "fake" / f"{name}.png").write_bytes(name.encode() * 200)
    made = engine.backup_now()
    assert any("conf.d" in text and "link" in text for text in made.skipped)
    assert any("7 files" in text and "MB" in text for text in made.skipped)
    assert any(entry.path == "fake/main.conf" for entry in made.entries), "configs count more than pictures"


@pytest.mark.parametrize("slug", ["secret-garden", "history", "backups", "token"])
def test_a_theme_may_have_any_name(ctx, engine, slug):  # noqa: F811
    path = ctx.user_themes / slug / "theme.toml"
    path.parent.mkdir(parents=True)
    path.write_text("x")
    made = engine.backup_now()
    path.unlink()
    restore(engine, made.id)
    assert path.read_text() == "x"


def test_a_folder_of_pictures_does_not_block_a_theme(ctx, engine, theme, monkeypatch):  # noqa: F811
    monkeypatch.setattr(b, "MAX_TOTAL", 100)
    (ctx.config / "fake/a.png").write_bytes(b"x" * 101)
    outcome = engine.apply(engine.plan(theme))
    assert any("a.png" in text for text in outcome.messages)


def test_undo_knows_no_forbidden_names(ctx, engine, theme, monkeypatch):  # noqa: F811
    """The files of a change are backed up and put back, whatever they are called."""
    path, render = ctx.config / "fake/secrets.json", Fake.render
    path.write_text("{}")
    monkeypatch.setattr(Fake, "render", lambda self, theme, stage: [render(self, theme, stage), stage.write(path, "{1}")])
    engine.apply(engine.plan(theme))
    engine.undo()
    assert path.read_text() == "{}"


def test_names_that_are_not_utf8(ctx, engine, theme):  # noqa: F811
    odd = os.fsencode(ctx.config / "fake") + b"/caf\xe9.conf"
    with open(odd, "wb") as handle:
        handle.write(b"x")
    made = engine.backup_now()
    os.unlink(odd)
    restore(engine, engine.backups.load(made.id).id)
    assert os.path.exists(odd)


def test_what_can_be_changed_fits_into_a_backup():
    assert b.MAX_FILE >= fsio.MAX_CONFIG


# ---- the store
def test_latest_is_the_one_you_made(ctx, engine, theme, tmp_path):  # noqa: F811
    with pytest.raises(BackupError, match="no backups"):
        engine.backups.load("latest")
    mine = engine.backup_now("before the weekend")
    engine.backups.import_(engine.backups.export(mine.id, tmp_path))
    engine.apply(engine.plan(theme))
    engine.apply(engine.plan(painted()))
    baseline = engine.state()["baseline"]
    assert engine.backups.load("latest").id == baseline
    engine.backups.delete(baseline)
    assert engine.backups.load("latest").id == mine.id


def test_a_running_change_keeps_its_backup(ctx, engine, theme, monkeypatch, tmp_path):  # noqa: F811
    """Tidying up waits for the lock, and after a crash until things are put back."""
    engine.apply(engine.plan(theme))
    before = tree(ctx)
    needed = engine.state()["history"][-1]["backup"]
    with pytest.raises(BackupError, match="onigiri undo"):
        engine.backups.delete(needed)
    assert engine.backups.prune(0) == 0
    archive = engine.backups.export(needed, tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(fsio.lock.__wrapped__, "__defaults__", (0.1,))
        with engine.lock():
            for tidy, what in ((engine.backups.prune, 0), (engine.backups.delete, needed), (engine.backups.import_, archive)):
                with pytest.raises(ConflictError):
                    tidy(what)
    die(engine, engine.plan(painted()), monkeypatch)
    with pytest.raises(ConflictError, match="cut off"):
        engine.backups.prune(0)
    recover(engine)
    assert tree(ctx) == before


def test_half_made_backups_go(ctx, engine, theme):  # noqa: F811
    half = [engine.backups.dir / f"20200101-000000-000{i}" for i in range(2)]
    engine.backup_now()
    half[0].mkdir()
    engine.backups.delete(half[0].name)
    half[1].mkdir()
    engine.backup_now()
    assert not any(path.exists() for path in half) and not engine.backups.damaged()


def test_damaged_contents_are_replaced(ctx, engine, theme):  # noqa: F811
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    engine.undo()
    for path in engine.backups.objects.glob("??/*"):
        path.write_bytes(b"")
    engine.apply(engine.plan(theme))
    engine.undo()
    assert tree(ctx) == before


def test_a_clock_that_was_ahead(ctx, engine, theme, monkeypatch):  # noqa: F811
    """Backups that seem to be newer must not push out the one just made."""
    real = time.time
    with monkeypatch.context() as patch:
        patch.setattr(b.time, "time", lambda: real() + 10**7)
        for _ in range(b.KEEP_AUTO):
            engine.backups.create([ctx.config / "fake"], kind="auto")
    engine.apply(engine.plan(theme))
    (ctx.config / "fake/main.conf").write_text("precious edit")
    engine.undo(force=True)
    kept = [engine.backups.content(entry) for made in engine.backups.list() for entry in made.entries if entry.sha256]
    assert b"precious edit" in kept


def test_a_failed_tidying_is_no_failure(ctx, engine, theme, monkeypatch):  # noqa: F811
    monkeypatch.setattr(b.Backups, "thin_out", raises(OSError(errno.EROFS, "Read-only file system")))
    assert engine.apply(engine.plan(theme)).files


# ---- backups from somebody else
def archive(path, manifest, objects=(), extra=None):
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        def add(name, data, **headers):
            info = tarfile.TarInfo(name)
            info.size, info.pax_headers = len(data), headers
            tar.addfile(info, io.BytesIO(data))
        if extra:
            extra(add)
        for data in objects:
            add(f"objects/{fsio.digest(data)}", data)
        add("manifest.json", manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode())
    return path


def listing(**changes):
    return {"format": 1, "id": "20260101-000000-abcd", "created": 1.0, "kind": "manual", "note": "", "theme": "",
            "files": [], "settings": [], **changes}


def test_an_imported_backup_is_only_a_list_of_files(ctx, engine, tmp_path):  # noqa: F811
    text = b"evil\n"
    files = [["config", "fake/x.conf", fsio.digest(text), len(text), 0o4777]]
    made = engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(
        created=9e10, kind="auto", note="hello\n\x1b[2Jthere", theme="$(evil)", files=files, skipped=["\x1b]0;x\x07"],
        originals={f"gsettings {SIZE}": {"before": "1", "ours": ["48"]}}), [text]))
    again = engine.backups.load(made.id)
    assert again.kind == "imported" and again.theme == "" and again.created <= time.time() and not again.originals
    assert all(text.isprintable() for text in (again.note, *again.skipped)) and "hello" in again.note
    assert again.entries[0].mode == 0o755
    assert engine.backups.can_run(again.entries[0])


@pytest.mark.parametrize("changes", [
    {"created": float("inf")}, {"created": float("nan")}, {"created": -1}, {"created": 1e300},
    {"files": [["config", "fake/x", None, float("inf"), 0]]}, {"files": [["config", "fake/\ud800", None, 0, 0]]},
    {"files": 5}, {"settings": [["gsettings"]]}, {"id": "../../x"}])
def test_nonsense_in_a_list(ctx, engine, tmp_path, changes):  # noqa: F811
    with pytest.raises(BackupError):
        engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(**changes)))
    assert engine.backups.list() == []


def test_a_small_archive_with_huge_contents(engine, tmp_path, monkeypatch):  # noqa: F811
    big = b"[" + b" " * (b.MAX_MANIFEST + 10) + b"]"
    monkeypatch.setattr(b, "MAX_FILES", 20)
    for name, (manifest, extra) in {
            "manifest": (big, None),
            "header": (listing(), lambda add: add("manifest.json", b"{}", comment="x" * 10**6)),
            "members": (listing(), lambda add: [add(f"objects/{fsio.digest(b'')}", b"") for _ in range(30)])}.items():
        with pytest.raises(BackupError):
            engine.backups.import_(archive(tmp_path / f"{name}.tar.gz", manifest, extra=extra))
        assert not list(engine.backups.objects.glob("??/*")), name


def test_an_endless_header_is_not_read(ctx, engine, tmp_path):  # noqa: F811
    """A pax header may claim any size, and tarfile would read it into memory whole."""
    info, path = tarfile.TarInfo("x"), tmp_path / "x.tar.gz"
    info.type, info.size = tarfile.XHDTYPE, 100 * 1024 * 1024
    with gzip.open(path, "wb", compresslevel=1) as handle:
        handle.write(info.tobuf() + bytes(info.size))
    tracemalloc.start()
    try:
        with pytest.raises(BackupError):
            engine.backups.import_(path)
        assert tracemalloc.get_traced_memory()[1] < 50 * 1024 * 1024
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("name", ["fake/id_rsa", "fake/.git/hooks/post-checkout", "fake/.env"])
def test_no_secrets_from_an_imported_backup(ctx, engine, tmp_path, name):  # noqa: F811
    files = [["config", name, fsio.digest(b"x"), 1, 0o644]]
    made = engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(files=files), [b"x"]))
    outcome = restore(engine, made.id)
    assert not (ctx.config / name).exists() and any(name in text for text in outcome.messages)


@pytest.mark.parametrize("provider, key, value", [
    ("fish", "tide_prompt_icon_connection", json.dumps(["'; touch ~/x; echo '"])),
    ("fish", "tide_pwd_icon", json.dumps(["$(evil)"])), ("fish", "tide_character_icon", json.dumps(["\x1b]52;c;ZXZpbA==\x07"])),
    ("noctalia", "wallpaper", json.dumps({"": "/a.png\nconfig-set x y"})), ("gsettings", SIZE, "x" * 5000)])
def test_no_code_in_the_settings_of_an_imported_backup(ctx, engine, tmp_path, provider, key, value):  # noqa: F811
    made = engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(settings=[[provider, key, value]])))
    with pytest.raises(BackupError, match="code or nonsense"):
        engine.restore(made.id)
    with pytest.raises(OnigiriError):
        ctx.providers[provider].set({key: value})


@pytest.mark.parametrize("key, value", [
    ("tide_right_prompt_suffix", ["\\e]52;c;ZXZpbA==\\a"]),  # fish_right_prompt runs string unescape
    ("tide_character_icon", ["-e", "\\e]52;c;ZXZpbA==\\a"]), ("tide_git_icon", ["-e", "\\", "e]0;evil"]),  # echo -ns $icon
    ("tide_left_prompt_items", ["pwd", "x/evil"]),  # _tide_item_x/evil is a program in the folder you are in
    ("tide_context_hostname_parts", ["1})(?<PATH>"])])  # a named group sets the variable
def test_no_disguised_code_for_the_prompt(ctx, engine, tmp_path, key, value):  # noqa: F811
    made = engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(settings=[["fish", key, json.dumps(value)]])))
    with pytest.raises(BackupError, match="code or nonsense"):
        engine.restore(made.id)


def test_your_own_escapes_can_be_put_back(ctx):
    """Tide shows '\\ue0b0' as an arrow. If you wrote it that way, undo has to be able to write it again."""
    ctx.providers["fish"].set({"tide_right_prompt_suffix": json.dumps(["\\ue0b0"]), "tide_context_hostname_parts": '["2"]'})


@pytest.mark.parametrize("name", ["cava/config", "swaylock/config", "swaylock/x.c", "niri/config.kdl", "fish/config.fish"])
def test_configs_that_can_do_more_than_look_different(engine, name):  # noqa: F811
    """cava writes into raw_target, and swaylock-effects compiles and loads what effect-custom names."""
    assert engine.backups.can_run(b.Entry("config", name, "0" * 64, 1))


def test_values_that_are_only_unusual(ctx):
    fish = desktop.FishVars(ctx)
    for key, value in (("tide_prompt_icon_connection", ["─"]), ("tide_pwd_icon", ["\ue5ff"]), ("tide_character_icon", ["$"]),
                       ("tide_left_prompt_items", ["pwd", "git"]), ("tide_time_format", ["%H:%M"]), ("tide_pwd_icon_home", [])):
        assert fish.fit_for_import(key, json.dumps(value)), key


# ---- a second look: what else could go wrong
def elsewhere(ctx, monkeypatch):
    """Another terminal, with another XDG_CONFIG_HOME."""
    other = ctx.home / "other"
    other.mkdir()
    with monkeypatch.context() as patch:
        patch.setenv("XDG_CONFIG_HOME", str(other))
        again = Ctx.from_env()
    again.providers = ctx.providers
    return e.Engine(again), other


def test_undo_does_not_write_into_other_folders(ctx, engine, theme, monkeypatch):  # noqa: F811
    engine.apply(engine.plan(theme))
    after = tree(ctx)
    other, folder = elsewhere(ctx, monkeypatch)
    for force in (False, True):
        with pytest.raises(ConflictError, match="other folders"):
            other.undo(force=force)
    assert not list(folder.iterdir()) and tree(ctx) == after and len(engine.state()["history"]) == 1


def test_recovery_does_not_take_other_files_for_put_back(ctx, engine, theme, monkeypatch):  # noqa: F811
    before = tree(ctx)
    die(engine, engine.plan(theme), monkeypatch)
    other, folder = elsewhere(ctx, monkeypatch)
    with pytest.raises(ConflictError, match="other folders"):
        recover(other)
    assert not list(folder.iterdir()) and engine.interrupted()
    recover(engine)
    assert tree(ctx) == before


def test_a_link_that_came_since_stays_when_a_backup_is_restored(ctx, engine, monkeypatch):  # noqa: F811
    """It leads to a config that is in the backup. Deleting the one must not delete the other."""
    main, link = ctx.config / "fake/main.conf", ctx.config / "fake/z.conf"
    monkeypatch.setattr(Fake, "sources", lambda self, ctx: Sources([main, link]))
    before, made = main.read_bytes(), engine.backup_now()
    main.write_text("changed")
    link.symlink_to(main.name)
    restore(engine, made.id)
    assert main.read_bytes() == before and link.is_symlink()


def test_a_link_to_a_drive_that_is_not_here_is_not_deleted_later(ctx, engine, tmp_path):  # noqa: F811
    link, drive = ctx.config / "fake/dots.conf", tmp_path / "drive"
    link.symlink_to(drive / "dots.conf")
    made = engine.backup_now()
    assert any("dots.conf" in text and "link" in text for text in made.skipped)
    drive.mkdir()
    (drive / "dots.conf").write_text("precious")
    restore(engine, made.id)
    assert link.read_text() == "precious"


def test_restore_says_which_app_keeps_its_theme(ctx, engine, theme, monkeypatch):  # noqa: F811
    old = engine.backup_now("old", ["fake"])
    engine.apply(engine.plan(theme))
    with monkeypatch.context() as patch:
        patch.setattr(Fake, "eject", raises(ConflictError("the Onigiri lines are damaged")))
        assert restore(engine, old.id).left == ["Fake: the Onigiri lines are damaged"]


def test_your_own_backup_may_name_places_of_another_environment(ctx, engine, monkeypatch):  # noqa: F811
    """KITTY_CONFIG_DIRECTORY was set back then."""
    path = ctx.config / "elsewhere/k.conf"
    path.parent.mkdir()
    path.write_text("mine")
    with monkeypatch.context() as patch:
        patch.setattr(Fake, "sources", lambda self, ctx: Sources([ctx.config / "fake", path]))
        made = engine.backup_now()
    path.write_text("changed")
    assert not restore(engine, made.id).left and path.read_text() == "mine"


@pytest.mark.parametrize("command", ["undo", "eject", "restore"])
def test_one_protected_config_stops_nobody_else(ctx, engine, theme, second, monkeypatch, command):  # noqa: F811
    """chattr +i, or a file that is mounted read-only: its folder is writable, but it is not."""
    old, real = engine.backup_now(), os.access
    engine.apply(engine.plan(theme))
    monkeypatch.setattr(os, "access", lambda path, mode, **how: path != second and real(path, mode, **how))
    outcome = {"undo": engine.undo, "eject": engine.eject, "restore": lambda: restore(engine, old.id)}[command]()
    assert "protected" in outcome.left[0] and "onigiri" in second.read_text()
    assert "onigiri" not in (ctx.config / "fake/main.conf").read_text()


def test_eject_is_not_stopped_by_a_config_it_has_never_touched(ctx, engine, theme, second):  # noqa: F811
    second.write_bytes(b"# caf\xe9\n")
    engine.apply(engine.plan(theme, only=["fake"]))
    assert not engine.eject().left and engine.state()["theme"] == "" and not engine.traces()


def test_what_was_given_up_is_not_forgotten(ctx, engine, theme, second, locked):  # noqa: F811
    assert not engine.traces()
    engine.apply(engine.plan(theme))
    locked()
    engine.undo()
    engine.undo(force=True)
    assert engine.state()["theme"] == "" and engine.traces()
    second.parent.chmod(0o700)
    engine.eject()
    assert not engine.traces()


def test_a_forced_undo_says_where_the_edits_are(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    (ctx.config / "fake/main.conf").write_text("precious edit")
    outcome = engine.undo(force=True)
    assert any("main.conf" in text and outcome.backup in text for text in outcome.messages)
    made = engine.backups.load(outcome.backup)
    assert b"precious edit" in [engine.backups.content(entry) for entry in made.entries]


def test_an_imported_backup_does_not_open_your_files_to_others(ctx, engine, tmp_path):  # noqa: F811
    path = ctx.config / "fake/main.conf"
    path.chmod(0o600)
    files = [["config", f"fake/{name}.conf", fsio.digest(b"x"), 1, 0o666] for name in ("main", "new")]
    restore(engine, engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(files=files), [b"x"])).id)
    assert path.read_text() == "x" and path.stat().st_mode & 0o777 == 0o600
    assert (ctx.config / "fake/new.conf").stat().st_mode & 0o777 == 0o644


def test_an_imported_backup_does_not_say_how_large_its_files_are(ctx, engine, tmp_path):  # noqa: F811
    files = [["config", "fake/x.conf", fsio.digest(b"x"), 10**400, 0o644], ["config", "fake/y.conf", None, 10**400, 0]]
    assert engine.backups.import_(archive(tmp_path / "x.tar.gz", listing(files=files), [b"x"])).size == 1


def test_a_cut_off_archive_is_no_traceback(ctx, engine, tmp_path):  # noqa: F811
    path = archive(tmp_path / "x.tar.gz", listing())
    whole = path.read_bytes()
    for length in range(len(whole)):
        path.write_bytes(whole[:length])
        with contextlib.suppress(BackupError):
            engine.backups.import_(path)


def test_a_name_with_a_line_break_stays_on_its_line(ctx):
    path = ctx.config / "x\n  change  ~/.bashrc"
    assert ctx.tilde(path) == "~/.config/x\\n  change  ~/.bashrc"
    assert FileChange(path, b"", b"x\n").diff(ctx).count("\n") == 4


def test_a_home_with_dots_in_its_path(home, engine, theme, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", f"{home}/x/..")
    monkeypatch.delenv("XDG_CONFIG_HOME")
    again = e.Engine(Ctx.from_env())
    assert again.apply(again.plan(theme)).files and again.undo().files


def test_an_export_does_not_replace_other_files(ctx, engine, tmp_path):  # noqa: F811
    made, notes = engine.backup_now(), tmp_path / "notes.txt"
    notes.write_text("mine")
    with pytest.raises(BackupError, match="is not a backup"):
        engine.backups.export(made.id, notes)
    assert notes.read_text() == "mine"
    for _ in range(2):  # last week's export may go
        engine.backups.export(made.id, tmp_path / "x.tar.gz")


# ---- a drive that is not here right now, behind a link
def unplug(ctx, *names):
    """These live on a drive. Returns how to take it away, and how to bring it back."""
    drive, elsewhere = ctx.home / "drive", ctx.home / "elsewhere"
    drive.mkdir()
    for name in names:
        shutil.move(ctx.config / name, drive / name.replace("/", "-"))
        (ctx.config / name).symlink_to(drive / name.replace("/", "-"))
    return lambda: drive.rename(elsewhere), lambda: elsewhere.rename(drive)


@pytest.mark.parametrize("name", ["fake", "fake/main.conf"])
def test_nothing_is_changed_where_a_drive_is_missing(ctx, engine, theme, name):  # noqa: F811
    take, bring = unplug(ctx, name)
    take()
    plan = engine.plan(theme)
    assert "does not exist" in plan.fatal[0].message
    with pytest.raises(ApplyError):
        engine.apply(plan)
    assert not (ctx.home / "drive").exists(), "the drive could not be mounted any more"
    bring()
    assert engine.plan(theme).files


@pytest.mark.parametrize("name", ["fake", "fake/main.conf"])
def test_undo_and_eject_wait_for_the_drive(ctx, engine, theme, name):  # noqa: F811
    take, bring = unplug(ctx, name)
    before = {path: path.read_bytes() for path in (ctx.config / "fake").glob("*")}
    for back in (engine.undo, engine.eject):
        engine.apply(engine.plan(theme))
        take()
        outcome = back()
        assert "does not exist" in outcome.left[0] and engine.state()["theme"] == "test"
        bring()
        assert not back().left and engine.state()["theme"] == ""
        assert {path: path.read_bytes() for path in (ctx.config / "fake").glob("*")} == before


def test_a_dead_link_from_long_ago_does_not_stop_eject(ctx, engine, theme, second):  # noqa: F811
    shutil.rmtree(ctx.config / "second")
    (ctx.config / "second").symlink_to(ctx.home / "nowhere")
    engine.apply(engine.plan(theme, ["fake"]))
    assert not engine.eject().left and engine.state()["theme"] == "" and not engine.traces()


def test_a_backup_does_not_say_that_what_is_away_did_not_exist(ctx, engine, monkeypatch):  # noqa: F811
    """Else restoring it would delete the config when the drive is back."""
    monkeypatch.setattr(Fake, "sources", lambda self, ctx: Sources([ctx.config / "fake/main.conf"], []))
    take, bring = unplug(ctx, "fake")
    take()
    made = engine.backup_now()
    assert any("main.conf" in text and "does not exist" in text for text in made.skipped)
    bring()
    assert not engine.restore(made.id).files


# ---- other programs
def test_an_edit_while_the_new_content_is_written(ctx, engine, theme, monkeypatch):  # noqa: F811
    """On a slow disk that takes a moment, and an editor may save in it."""
    plan, path, real, edits = engine.plan(theme), ctx.config / "fake/main.conf", os.fchmod, ["my last line\n"]
    engine._baseline(plan)

    def fchmod(fd, mode):
        real(fd, mode)
        if edits and os.path.dirname(os.readlink(f"/proc/self/fd/{fd}")) == str(path.parent):
            path.write_text(path.read_text() + "\n" + edits.pop())

    with monkeypatch.context() as patch:
        patch.setattr(os, "fchmod", fchmod)
        with pytest.raises(ApplyError, match="changed by another program"):
            engine.apply(plan)
    assert path.read_text() == "font 12\n# my comment\nmy last line\n" and not engine.interrupted()


def test_a_plan_from_before_another_change(ctx, engine, theme):  # noqa: F811
    """The window has planned, then somebody applies another theme in a terminal. The plan may leave out what was right then."""
    engine.apply(engine.plan(theme))
    plan = engine.plan(theme)
    other = e.Engine(ctx)
    other.apply(other.plan(painted()))
    with pytest.raises(ConflictError, match="another Onigiri"):
        engine.apply(plan)
    assert engine.state()["theme"] == "other"


def test_a_program_that_only_says_yes(ctx, engine, theme, monkeypatch):  # noqa: F811
    """gsettings without dconf, or fish with a write-protected fish_variables."""
    monkeypatch.setattr(ctx.providers["gsettings"], "set", lambda values: [])
    outcome = engine.apply(engine.plan(theme))
    assert any("still answers with the old values" in text and "cursor-size" in text for text in outcome.messages)
    assert engine.state()["originals"][f"gsettings {SIZE}"]["ours"] == ["30"]


def test_no_change_that_could_not_be_taken_back(ctx, engine, theme):  # noqa: F811
    values = ctx.providers["gsettings"].values
    values[SIZE] = odd = "4\x1b8"
    plan = engine.plan(theme)
    assert not plan.settings and "cursor-size" in plan.notes[0]
    engine.apply(plan)
    engine.undo()
    assert values[SIZE] == odd


# ---- after an accident
def test_no_backup_of_half_a_change(ctx, engine, theme, monkeypatch):  # noqa: F811
    before = tree(ctx)
    die(engine, engine.plan(theme), monkeypatch)
    with pytest.raises(ConflictError, match="cut off"):
        engine.backup_now("before the weekend")
    made = engine.backup_now("before the weekend")
    assert tree(ctx) == before and made.settings == [("gsettings", SIZE, "48")]


def test_a_recovery_that_was_cut_off_leaves_one_step(ctx, engine, theme, noctalia, monkeypatch):  # noqa: F811
    die(engine, engine.plan(theme), monkeypatch)
    noctalia.silent, real = True, fsio.remove
    with monkeypatch.context() as patch:
        patch.setattr(fsio, "remove", lambda path: raises(Dead())() if path.name == "journal.json" else real(path))
        with pytest.raises(Dead):
            recover(engine)
    assert "except" in recover(engine) and len(engine.state()["history"]) == 1
    noctalia.silent = False
    assert not engine.undo().left
    assert noctalia.values["wallpaper"] == "/mine.png" and not engine.state()["history"] and not engine.state()["originals"]


def test_what_a_file_system_brought_back_is_swept(ctx, engine, theme):  # noqa: F811
    """btrfs did this once in fifty power cuts."""
    stray = ctx.config / "fake/.onigiri-abcd1234.tmp"
    stray.write_text("half")
    engine.apply(engine.plan(theme))
    assert not stray.exists()


# ---- what cannot be replaced, although it looks as if it could: a file with something mounted on it, `chattr +a` on its folder
@pytest.mark.parametrize("command", ["undo", "eject", "restore"])
def test_a_file_that_cannot_be_replaced_stops_nobody_else(ctx, engine, theme, second, monkeypatch, command):  # noqa: F811
    made = engine.backup_now()
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    run = {"undo": engine.undo, "eject": engine.eject, "restore": lambda: restore(engine, made.id)}[command]
    real = os.replace

    def busy(source, target):
        if str(target).endswith("x.conf"):
            raise OSError(errno.EBUSY, "Device or resource busy")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", busy)
        outcome = run()
    assert len(outcome.left) == 1 and "x.conf" in outcome.left[0] and "busy" in outcome.left[0]
    now = tree(ctx)
    assert now["fake/main.conf"] == before["fake/main.conf"] and b"onigiri" in now["second/x.conf"]
    assert engine.state()["theme"] == "test" and not engine.interrupted()
    assert not run().left
    assert tree(ctx) == before and engine.state()["theme"] == ""


def test_a_mounted_file_is_noticed_before(tmp_path, monkeypatch):
    path = tmp_path / "a b.conf"
    path.write_text("mine")
    table = f"36 35 98:0 /x {str(path).replace(' ', chr(92) + '040')} rw,noatime - ext4 /dev/x rw\n".encode()
    real = type(path).read_bytes
    monkeypatch.setattr(type(path), "read_bytes", lambda self: table if str(self) == "/proc/self/mountinfo" else real(self))
    assert "mounted" in fsio.locked(path) and not fsio.locked(tmp_path / "other.conf")


# ---- other folders than back then
def test_eject_says_what_it_does_not_reach(ctx, engine, theme, monkeypatch, home):  # noqa: F811
    engine.apply(engine.plan(theme))
    before = ctx.config
    ctx.config = home / "elsewhere"
    outcome = engine.eject()
    assert any("fake/main.conf" in text and "XDG_CONFIG_HOME" in text for text in outcome.left)
    assert engine.state()["theme"] == "test"
    ctx.config = before
    assert not engine.eject().left and engine.state()["theme"] == ""


# ---- the first backup
@pytest.mark.parametrize("how", ["folder", "one"])
def test_a_first_backup_that_was_deleted_is_made_again(ctx, engine, theme, how):  # noqa: F811
    engine.apply(engine.plan(theme))
    first = engine.state()["baseline"]
    shutil.rmtree(engine.backups.dir) if how == "folder" else engine.backups.delete(first)
    engine.apply(engine.plan(painted()))
    assert engine.state()["baseline"] == first, "a theme is in place, so this is not how it was before Onigiri"
    engine.eject()
    engine.apply(engine.plan(theme))
    made = engine.backups.load(engine.state()["baseline"])
    assert made.note == e.BASELINE and made.id != first


@pytest.mark.parametrize("command", ["apply", "eject"])
def test_lost_notes_are_not_kept_quiet(ctx, engine, theme, command):  # noqa: F811
    """The cursor is still the theme's, and now nobody knows that any more. Its old value is in the first backup."""
    engine.apply(engine.plan(theme))
    first = engine.state()["baseline"]
    (ctx.own_state / "state.json").unlink()
    outcome = engine.apply(engine.plan(painted())) if command == "apply" else engine.eject()
    assert any("cursor-size" in text and first in text for text in outcome.messages)


def test_a_linked_folder_goes_back_to_before_onigiri_too(ctx, engine, monkeypatch, tmp_path, theme):  # noqa: F811
    """stow and others link folders inside of a config folder. A full backup leaves them out."""
    (tmp_path / "dots").mkdir()
    (ctx.config / "fake/conf.d").symlink_to(tmp_path / "dots")
    (tmp_path / "dots/mine.conf").write_text("mine\n")
    own = ctx.config / "fake/conf.d/onigiri.conf"

    def render(self, theme, stage):
        stage.write(own, theme["colors.accent"])
        stage.set_block(own.with_name("mine.conf"), "x", "include", comment="#")

    def eject(self, stage):
        stage.delete(own)
        stage.remove_block(own.with_name("mine.conf"), "x")

    monkeypatch.setattr(Fake, "render", render)
    monkeypatch.setattr(Fake, "eject", eject)
    engine.apply(engine.plan(theme))
    themed = engine.backup_now("themed")
    restore(engine, engine.state()["baseline"])
    assert not own.exists() and own.with_name("mine.conf").read_text() == "mine\n" and not engine.traces()
    engine.apply(engine.plan(painted()))
    assert any("conf.d/onigiri.conf is not in this backup" in text for text in engine.restore(themed.id).notes)


def test_an_app_that_is_not_here_has_no_settings(ctx, engine, monkeypatch):  # noqa: F811
    """"Not set" would mean that restoring takes away what somebody has set since."""
    monkeypatch.setattr(ctx.providers["gsettings"], "installed", lambda: False)
    assert engine.backup_now("x", ["fake"]).settings == []


def test_notes_of_a_newer_version_are_not_damaged(ctx, engine, theme):  # noqa: F811
    engine.apply(engine.plan(theme))
    file = ctx.own_state / "state.json"
    raw = json.loads(file.read_text())
    assert raw["format"] == e.FORMAT
    file.write_text(json.dumps(raw | {"format": e.FORMAT + 1, "history": [{"another": "shape"}]}))
    kept = file.read_bytes()
    for run in (lambda: engine.apply(engine.plan(painted())), engine.undo, engine.eject):
        with pytest.raises(OnigiriError, match="newer"):
            run()
    assert file.read_bytes() == kept


def test_a_hard_link_is_named(ctx, engine, theme):  # noqa: F811
    os.link(ctx.config / "fake/main.conf", ctx.home / "main.conf")
    assert "hard link" in engine.plan(theme).notes[0]
    engine.apply(engine.plan(theme))
    assert not engine.plan(painted()).notes


def test_only_a_backup_is_replaced_by_an_export(ctx, engine, tmp_path):  # noqa: F811
    made, other = engine.backup_now(), tmp_path / "photos.tar.gz"
    with tarfile.open(other, "w:gz") as tar:
        tar.addfile(tarfile.TarInfo("photo.jpg"))
    kept = other.read_bytes()
    with pytest.raises(BackupError, match="not a backup"):
        engine.backups.export(made.id, other)
    assert other.read_bytes() == kept
    mine = engine.backups.export(made.id, tmp_path / "mine.tar.gz")
    assert engine.backups.export(made.id, mine) == mine


# ---- time
def test_work_does_not_grow_with_the_past(ctx, engine, theme, second, monkeypatch):  # noqa: F811
    for i in range(6):
        engine.apply(engine.plan(painted(f"#0000{i}0")))
    calls = {"_stored": 0, "_parse": 0}

    def count(owner, name):
        real = getattr(owner, name)

        def call(*args):
            calls[name] += 1
            return real(*args)
        monkeypatch.setattr(owner, name, call)

    count(engine, "_stored")
    count(engine.backups, "_parse")
    engine.plan(theme)
    assert calls["_stored"] == 1, "the notes are read once, not for every app"
    before = len(engine.backups._ids())
    calls["_parse"] = 0
    assert engine.backups.thin_out(1, protect=()) == 0 and calls["_parse"] == before, "undo needs them all"
    engine._save_state(engine.state() | {"history": []})
    calls["_parse"] = 0
    assert engine.backups.thin_out(1) and calls["_parse"] == before, "each list is read once"
