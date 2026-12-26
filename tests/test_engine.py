"""The promises that matter most: all or nothing, exact undo, nobody else's edits lost."""

import json
from dataclasses import replace

import pytest

from onigiri import engine as e
from onigiri import fsio
from onigiri import targets as registry
from onigiri.errors import ApplyError, BackupError, ConflictError, OnigiriError, TargetError
from onigiri.targets.base import Problem, Sources, Target


class Fake(Target):
    id, name, section = "fake", "Fake", "terminal"

    def __init__(self):
        self.problem = None
        self.reloaded = 0

    def detect(self, ctx):
        return None

    def render(self, theme, stage):
        base = stage.ctx.config / "fake"
        stage.set_block(base / "main.conf", "colors", "include onigiri.conf", comment="#")
        stage.write(base / "onigiri.conf", f"accent {theme['colors.accent']}\n")
        stage.set_setting("gsettings", "org.gnome.desktop.interface cursor-size", "30")

    def check(self, theme, stage):
        return [self.problem] if self.problem else []

    def reload(self, ctx, files, settings):
        self.reloaded += 1
        return []

    def eject(self, stage):
        stage.remove_block(stage.ctx.config / "fake/main.conf", "colors")
        stage.delete(stage.ctx.config / "fake/onigiri.conf")

    def sources(self, ctx):
        return Sources([ctx.config / "fake"], [("gsettings", "org.gnome.desktop.interface cursor-size")])


@pytest.fixture
def fake(monkeypatch):
    target = Fake()
    monkeypatch.setattr(registry, "all_targets", lambda: (target,))
    monkeypatch.setattr(e, "all_targets", lambda: (target,))
    return target


@pytest.fixture
def engine(ctx, fake):
    (ctx.config / "fake").mkdir()
    (ctx.config / "fake/main.conf").write_text("font 12\n# my comment")
    ctx.providers["gsettings"].values["org.gnome.desktop.interface cursor-size"] = "48"
    return e.Engine(ctx)


def tree(ctx):
    return {str(p.relative_to(ctx.config)): p.read_bytes() for p in ctx.config.rglob("*") if p.is_file()}


def test_apply_then_undo_is_exact(ctx, engine, fake, theme):
    before = tree(ctx)
    outcome = engine.apply(engine.plan(theme))
    assert (outcome.files, outcome.settings) == (2, 1) and fake.reloaded == 1
    text = (ctx.config / "fake/main.conf").read_text()
    assert text.startswith("font 12\n# my comment\n") and "include onigiri.conf" in text
    assert engine.state()["theme"] == "test"
    assert engine.plan(theme).empty  # a second apply has nothing to do
    engine.undo()
    assert tree(ctx) == before
    assert ctx.providers["gsettings"].values["org.gnome.desktop.interface cursor-size"] == "48"
    assert engine.state()["theme"] == ""
    with pytest.raises(OnigiriError):
        engine.undo()


def test_planning_changes_nothing(ctx, engine, theme):
    before = tree(ctx)
    engine.plan(theme)
    assert tree(ctx) == before


def test_first_apply_keeps_a_baseline(ctx, engine, theme):
    engine.apply(engine.plan(theme))
    baseline = engine.backups.load(engine.state()["baseline"])
    assert baseline.kind == "manual" and any(x.path == "fake/main.conf" for x in baseline.entries)


def test_a_failed_check_stops_everything(ctx, engine, fake, theme):
    before = tree(ctx)
    fake.problem = Problem("fake", "nonsense in line 1")
    with pytest.raises(ApplyError):
        engine.apply(engine.plan(theme))
    assert tree(ctx) == before


def test_a_render_error_is_a_problem_not_a_crash(engine, fake, theme, monkeypatch):
    monkeypatch.setattr(fake, "render", lambda *a: (_ for _ in ()).throw(TargetError("cannot")))
    assert engine.plan(theme).fatal


@pytest.mark.parametrize("nth", [1, 2])
def test_write_failure_puts_everything_back(ctx, engine, theme, monkeypatch, nth):
    before, plan = tree(ctx), engine.plan(theme)
    engine._baseline(plan)
    real, count = fsio.atomic_write, 0

    def flaky(path, data, mode=None, **more):
        nonlocal count
        if path.is_relative_to(ctx.config):
            count += 1
            if count == nth:
                raise OSError(28, "No space left on device")
        return real(path, data, mode, **more)

    monkeypatch.setattr(fsio, "atomic_write", flaky)
    with pytest.raises(ApplyError, match="put back"):
        engine.apply(plan)
    assert tree(ctx) == before and not engine.interrupted()


def test_setting_failure_puts_files_back(ctx, engine, theme):
    before = tree(ctx)
    ctx.providers["gsettings"].fail_on.add("org.gnome.desktop.interface cursor-size")
    plan = engine.plan(theme)
    with pytest.raises(ApplyError):
        engine.apply(plan)
    assert tree(ctx) == before


@pytest.mark.parametrize("after_writes", [0, 1, 2])
def test_power_cut(ctx, engine, theme, monkeypatch, after_writes):
    """The process dies between two writes: nothing in Python gets to clean up."""
    before, plan = tree(ctx), engine.plan(theme)
    real, count = fsio.atomic_write, 0

    class Dead(BaseException):
        pass

    def dying(path, data, mode=None, **more):
        nonlocal count
        if path.is_relative_to(ctx.config):
            if count == after_writes:
                raise Dead
            count += 1
        return real(path, data, mode, **more)

    with monkeypatch.context() as patch:  # undo() would also take away the private home
        patch.setattr(fsio, "atomic_write", dying)
        patch.setattr(engine, "_put_back", lambda *a: (_ for _ in ()).throw(Dead()))
        if after_writes == 2:
            patch.setattr(ctx.providers["gsettings"], "set", lambda v: (_ for _ in ()).throw(Dead()))
        with pytest.raises(Dead):
            engine.apply(plan)
    fresh = e.Engine(ctx)
    assert fresh.interrupted()
    with fresh.lock():
        assert "cut off" in fresh.recover()
    assert tree(ctx) == before and not fresh.interrupted()


def test_edit_between_plan_and_apply(ctx, engine, theme):
    plan = engine.plan(theme)
    (ctx.config / "fake/main.conf").write_text("edited meanwhile\n")
    with pytest.raises(ConflictError):
        engine.apply(plan)
    assert (ctx.config / "fake/main.conf").read_text() == "edited meanwhile\n"
    assert not (ctx.config / "fake/onigiri.conf").exists()


def test_undo_refuses_to_lose_edits(ctx, engine, theme):
    engine.apply(engine.plan(theme))
    path = ctx.config / "fake/main.conf"
    path.write_text(path.read_text() + "added later\n")
    with pytest.raises(ConflictError, match="edited since"):
        engine.undo()
    engine.undo(force=True)
    assert path.read_text() == "font 12\n# my comment"
    kept = [x for backup in engine.backups.list() for x in backup.entries if x.path == "fake/main.conf"]
    assert any(b"added later" in (engine.backups.content(x) or b"") for x in kept)


def test_symlinked_config_stays_a_link(ctx, engine, theme, tmp_path):
    repo = tmp_path / "home/dotfiles"
    repo.mkdir()
    path = ctx.config / "fake/main.conf"
    path.rename(repo / "main.conf")
    path.symlink_to(repo / "main.conf")
    engine.apply(engine.plan(theme))
    assert path.is_symlink() and "onigiri" in (repo / "main.conf").read_text()
    engine.undo()
    assert path.is_symlink() and (repo / "main.conf").read_text() == "font 12\n# my comment"


def test_damaged_marks_are_not_guessed_at(ctx, engine, theme):
    engine.apply(engine.plan(theme))
    path = ctx.config / "fake/main.conf"
    path.write_text(path.read_text().replace("# <<< onigiri colors\n", ""))
    assert "damaged" in engine.plan(theme).fatal[0].message


def test_eject(ctx, engine, theme):
    engine.apply(engine.plan(theme))
    engine.eject()
    assert tree(ctx) == {"fake/main.conf": b"font 12\n# my comment"}, "without a line break at the end, as it was"


def test_backup_and_restore(ctx, engine, theme):
    made = engine.backup_now("before playing")
    before = tree(ctx)
    engine.apply(engine.plan(theme))
    files, settings = engine.restore(made.id)
    engine.commit_restore(made.id, files, settings)
    assert (ctx.config / "fake/main.conf").read_bytes() == before["fake/main.conf"]
    engine.undo()  # a restore can be undone too
    assert "include onigiri.conf" in (ctx.config / "fake/main.conf").read_text()


def test_nobody_else_can_look_into_backups(engine):
    engine.backup_now()
    assert (engine.backups.dir.stat().st_mode & 0o777) == 0o700


def test_export_import(ctx, engine, tmp_path):
    made = engine.backup_now("x")
    archive = engine.backups.export(made.id, tmp_path)
    assert archive.stat().st_mode & 0o077 == 0
    again = engine.backups.import_(archive)
    assert again.id != made.id and again.entries == made.entries and again.kind == "imported"


def _tamper(engine, made, change):
    path = engine.backups.dir / made.id / "manifest.json"
    raw = json.loads(path.read_text())
    change(raw)
    path.write_text(json.dumps(raw))


@pytest.mark.parametrize("root, where", [("home", ".ssh/authorized_keys"), ("home", "../../etc/passwd"), ("config", "/etc/passwd"),
                                         ("home", ".bashrc"), ("config", "autostart/evil.desktop"),
                                         ("nowhere", "x"), ("config", "fake/../autostart/evil.desktop")])
def test_a_backup_cannot_write_elsewhere(engine, root, where):
    made = engine.backup_now()
    _tamper(engine, made, lambda raw: raw.update(kind="imported", files=[[root, where, *raw["files"][0][2:]]]))
    with pytest.raises(BackupError):
        engine.restore(made.id)


def test_a_damaged_backup_is_noticed(engine):
    made = engine.backup_now()
    entry = next(x for x in made.entries if x.sha256)
    engine.backups._object(entry.sha256).write_bytes(b"flipped")
    with pytest.raises(BackupError, match="damaged"):
        engine.restore(made.id)
    assert engine.backups.damaged()


@pytest.mark.parametrize("kind", ["manual", "imported"])
@pytest.mark.parametrize("provider", ["gsettings", "nobody"])
def test_a_backup_cannot_set_foreign_settings(ctx, engine, kind, provider):
    """Nor do they block the files: another version of Onigiri may know other settings."""
    made = engine.backup_now()
    key = "org.gnome.desktop.lockdown disable-lock-screen"
    _tamper(engine, made, lambda raw: raw.update(kind=kind, settings=[[provider, key, "true"]]))
    (ctx.config / "fake/main.conf").write_text("changed")
    back = engine.restore(made.id)
    assert len(back.files) == 1 and not back.settings and key in back.notes[0]


def test_pruning_keeps_manual_backups_and_shared_contents(ctx, engine):
    manual = engine.backup_now("mine")
    for i in range(5):
        (ctx.config / "fake/main.conf").write_text(f"version {i}")
        engine.backups.create([ctx.config / "fake/main.conf"], kind="auto")
    assert engine.backups.prune(2) == 3
    assert engine.backups.load(manual.id) and not engine.backups.damaged()


def test_only_one_at_a_time(ctx, engine):
    with engine.lock():
        with pytest.raises(ConflictError):
            with fsio.lock(ctx.own_state / "lock", wait=0.1):
                pass


def test_the_sandbox_does_not_run_commands_with_effects(ctx, tmp_path):
    assert ctx.runner.run(["touch", str(tmp_path / "x")]).ok
    assert not (tmp_path / "x").exists()


# ---- settings: they carry no marks, so the engine remembers whose they are
SIZE = "org.gnome.desktop.interface cursor-size"


@pytest.fixture
def quiet(fake, monkeypatch):
    """The next theme has no opinion about the cursor."""
    def render(theme, stage):
        stage.write(stage.ctx.config / "fake/onigiri.conf", f"accent {theme['colors.accent']}\n")

    return lambda: monkeypatch.setattr(fake, "render", render)


def test_a_setting_nobody_asks_for_goes_back(ctx, engine, fake, theme, quiet):
    values = ctx.providers["gsettings"].values
    engine.apply(engine.plan(theme))
    assert values[SIZE] == "30"
    quiet()
    plan = engine.plan(theme)
    assert [s.after for s in plan.settings] == ["48"] and plan.of(fake)[1]
    engine.apply(plan)
    assert values[SIZE] == "48" and not engine.state()["originals"]
    engine.undo()
    assert values[SIZE] == "30" and engine.state()["originals"]
    engine.eject()
    assert values[SIZE] == "48"
    engine.undo()
    engine.undo()
    assert values[SIZE] == "48" and not engine.state()["originals"] and engine.state()["theme"] == ""


def test_what_the_person_chose_since_stays(ctx, engine, theme, quiet):
    values = ctx.providers["gsettings"].values
    engine.apply(engine.plan(theme))
    values[SIZE] = "64"
    quiet()
    assert not engine.plan(theme).settings
    engine.eject()
    assert values[SIZE] == "64"


def test_their_later_choice_becomes_the_original(ctx, engine, fake, theme):
    values = ctx.providers["gsettings"].values
    engine.apply(engine.plan(theme))
    values[SIZE] = "64"
    engine.apply(engine.plan(theme))
    assert values[SIZE] == "30"
    engine.eject()
    assert values[SIZE] == "64"


@pytest.fixture
def screens(ctx, fake, monkeypatch):
    """The wallpaper: one picture before, the theme sets another. Afterwards the person changes something per screen."""
    render, values = fake.render, ctx.providers["noctalia"].values
    values["wallpaper"] = "/p/mine.png"

    def with_wallpaper(theme, stage):
        render(theme, stage)
        stage.set_setting("noctalia", "wallpaper", f"/p/{theme.slug}.png")

    monkeypatch.setattr(fake, "render", with_wallpaper)
    monkeypatch.setattr(fake, "sources", lambda ctx: Sources([ctx.config / "fake"], [("noctalia", "wallpaper")]))
    return values


@pytest.mark.parametrize("back", ["undo", "eject"])
def test_a_screen_that_was_plugged_in_since(ctx, engine, theme, screens, back):
    """Its own picture is no reason to leave the theme's on all the others."""
    engine.apply(engine.plan(theme))
    if back == "eject":  # also after a second theme
        engine.apply(engine.plan(replace(theme, slug="second", _cache={})))
    ours = screens["wallpaper"]
    screens["wallpaper"] = json.dumps({"": ours, "DP-1": ours, "DP-2": "/p/new.png"})
    outcome = getattr(engine, back)()
    assert json.loads(screens["wallpaper"]) == {"": "/p/mine.png", "DP-1": "/p/mine.png", "DP-2": "/p/new.png"}
    assert not outcome.left and not engine.unfinished()


def test_another_wallpaper_since_then_stays(ctx, engine, theme, screens):
    engine.apply(engine.plan(theme))
    screens["wallpaper"] = "/p/chosen later.png"
    engine.undo()
    assert screens["wallpaper"] == "/p/chosen later.png"


def test_an_app_that_was_left_out_because_it_does_not_run(ctx, engine, fake, theme, monkeypatch):
    monkeypatch.setattr(fake, "detect", lambda ctx: "Fake is not running")
    assert not engine.plan(theme).notes
    monkeypatch.setattr(fake, "missed", lambda ctx: "Start it, then apply again")
    assert engine.plan(theme).notes == ["Start it, then apply again"]
    assert not engine.plan(theme, only=["fake"]).notes and not engine.plan(theme, skip=["fake"]).notes


def test_no_answer_before_the_first_change(ctx, engine, theme):
    before, plan = tree(ctx), engine.plan(theme)
    ctx.providers["gsettings"].silent = True
    with pytest.raises(ApplyError, match="does not answer. Nothing was changed"):
        engine.apply(plan)
    ctx.providers["gsettings"].silent = False
    assert tree(ctx) == before and not engine.interrupted() and not engine.state()["history"]


def test_only_the_chosen_targets_give_back(ctx, engine, fake, theme, quiet, monkeypatch):
    engine.apply(engine.plan(theme))
    quiet()
    monkeypatch.setattr(e, "get_targets", lambda ids=None: [fake] if ids is None else [])
    assert not engine.plan(theme, only=[]).settings


def test_power_loss_after_the_last_step_is_no_failure(ctx, engine, theme, monkeypatch):
    """The state is saved, only the journal is still there: that change is complete and must not be put back."""
    real = fsio.remove

    class Dead(BaseException):
        pass

    with monkeypatch.context() as patch:
        patch.setattr(fsio, "remove", lambda path: (_ for _ in ()).throw(Dead()) if path.name == "journal.json" else real(path))
        with pytest.raises(Dead):
            engine.apply(engine.plan(theme))
    after, fresh = tree(ctx), e.Engine(ctx)
    assert fresh.interrupted()
    with fresh.lock():
        assert fresh.recover() == ""
    assert tree(ctx) == after and not fresh.interrupted() and fresh.state()["theme"] == "test"


def test_one_damaged_config_does_not_stop_eject(ctx, engine, fake, theme, monkeypatch):
    engine.apply(engine.plan(theme))

    class Other(Fake):
        id, name = "other", "Other"

        def eject(self, stage):
            raise ConflictError("the Onigiri lines in ~/x are damaged", "Delete them.")

    monkeypatch.setattr(e, "all_targets", lambda: (Other(), fake))
    outcome = engine.eject()
    assert not (ctx.config / "fake/onigiri.conf").exists()
    assert any("Other still has" in m and "Delete them" in m for m in outcome.left)


def test_a_folder_in_place_of_a_file(ctx):
    (ctx.config / "folder").mkdir()
    with pytest.raises(OnigiriError, match="not a regular file"):
        fsio.read_bytes(ctx.config / "folder")
