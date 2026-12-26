"""Rules that every target has to follow, checked for all of them.

Put realistic configs for a target into tests/configs/<target id>/ (laid out like a home folder, .config/kitty/kitty.conf
and so on). Each target is tested with an empty home and with that one. Run one target with: pytest -k kitty
"""

import shutil
from pathlib import Path

import pytest

from onigiri import schema
from onigiri.backup import Backups
from onigiri.stage import Stage
from onigiri.targets import all_targets
from onigiri.theme import parse

CONFIGS = Path(__file__).parent / "configs"
CASES = [(t, with_config) for t in all_targets() for with_config in ((False, True) if (CONFIGS / t.id).is_dir() else (False,))]
LIGHT = '[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n'


def everything_set():
    """A theme that sets every single setting."""
    theme = parse('name="Full"\n[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="#e46767"\n', "full")
    values = {}
    for key, f in schema.fields().items():
        if key in theme.values:
            continue
        if f.kind == "color":
            values[key] = "#12ab9f"
        elif f.kind in ("int", "float"):
            values[key] = f.max if f.max is not None else 3
        elif f.kind == "bool":
            values[key] = True
        elif f.kind == "enum":
            values[key] = f.choices[-1]
        elif f.kind == "name":
            values[key] = "Some Name-2"
        elif f.kind == "line":
            values[key] = "Some text: 100% (yes), #1 = ok; [x]"
        elif f.kind == "list":
            values[key] = list(f.choices[:3]) or ["one", "two words"]
        elif f.kind == "map":
            values[key] = {"Mod+F12": "close-window"}
    return theme.with_values(values)


@pytest.fixture(params=CASES, ids=[f"{t.id}{'-config' if c else ''}" for t, c in CASES])
def case(request, home, ctx, monkeypatch):
    target, with_config = request.param
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")
    if with_config:
        shutil.copytree(CONFIGS / target.id, home, dirs_exist_ok=True)
    return target, with_config


def snapshot(home):
    return {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()}


def write(stage):
    for change in stage.file_changes():
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()
    for setting in stage.setting_changes():
        stage.ctx.providers[setting.provider].set({setting.key: setting.after})


def test_describes_itself():
    for target in all_targets():
        assert target.id and target.name and target.summary, target
        assert target.section in schema.SECTIONS, target.id
        for f in target.fields:
            assert f.section in schema.SECTIONS, f.key


@pytest.mark.parametrize("which", ["dark", "light", "full"])
def test_render(case, ctx, home, theme, which):
    target, _ = case
    theme = {"dark": theme, "light": parse(LIGHT, "light"), "full": everything_set()}[which]
    before = snapshot(home)
    stage = Stage(ctx)
    target.render(theme, stage)
    assert snapshot(home) == before, "render must not write to disk"

    sources = target.sources(ctx)
    backups = Backups(ctx)
    for change in stage.file_changes():
        assert change.path.is_relative_to(home), "writes only in the home folder"
        assert any(change.path == p or change.path.is_relative_to(p) for p in sources.paths), f"{change.path} is not in sources()"
        assert backups.may_write(change.path, sources.paths), f"{change.path} could not be restored (backup.EXCLUDE)"
        if change.after:
            change.after.decode("utf-8")
    for setting in stage.setting_changes():
        assert (setting.provider, setting.key) in sources.settings, f"{setting.key} is not in sources()"

    write(stage)
    again = Stage(ctx)
    target.render(theme, again)
    assert not again.file_changes() and not again.setting_changes(), "applying twice must change nothing the second time"


def test_switching_themes_leaves_nothing_behind(case, ctx, home, theme):
    """full, then plain, must give the same as plain alone: optional settings of the old theme are gone."""
    target, _ = case
    stage = Stage(ctx)
    target.render(theme, stage)
    write(stage)
    plain = snapshot(home)
    for t in (everything_set(), theme):
        stage = Stage(ctx)
        target.render(t, stage)
        write(stage)
    assert snapshot(home) == plain


def test_eject_removes_every_trace(case, ctx, home, theme):
    target, _ = case
    before = snapshot(home)
    stage = Stage(ctx)
    target.eject(stage)
    assert not stage.file_changes(), "nothing to eject yet"
    stage = Stage(ctx)
    target.render(everything_set(), stage)
    write(stage)
    stage = Stage(ctx)
    target.eject(stage)
    write(stage)
    after = snapshot(home)
    assert not [name for name in after if "onigiri" in name.lower()]
    assert not [name for name, data in after.items() if b"onigiri" in data.lower()]
    for name, data in before.items():
        assert after[name].rstrip(b"\n") == data.rstrip(b"\n") or target.id in EDITS_IN_PLACE, name


# Apps without includes, where single values are changed in place. Eject leaves the last values there; undo and backups
# bring back the original. Keep this list short, and say why.
EDITS_IN_PLACE: dict[str, str] = {}


def test_missing_programs_are_reported(ctx, monkeypatch):
    monkeypatch.setattr(ctx.runner, "which", lambda name: None)
    for target in all_targets():
        reason = target.detect(ctx)
        assert reason is None or (isinstance(reason, str) and reason and "\n" not in reason), target.id
