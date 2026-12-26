"""Claude Code: its settings file also holds permissions and hooks, so nothing else in it may change."""

import json
import re
import shutil
from pathlib import Path

import pytest

from onigiri import color as c
from onigiri.errors import TargetError
from onigiri.stage import FileChange, Stage
from onigiri.targets.claude import TARGETS, theme_file
from onigiri.theme import parse

CLAUDE = TARGETS[0]
FIXTURE = Path(__file__).parent / "configs/claude"
DARK = '[colors]\nbackground = "#101014"\ntext = "#e8e6e3"\naccent = "#e46767"\n'
LIGHT = '[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n'
FAINT = '[colors]\nbackground = "#333333"\ntext = "#8a8a8a"\naccent = "#707070"\n'
TOKENS = """claude text inverseText inactive subtle suggestion permission remember success error warning merged promptBorder
planMode autoAccept bashBorder ide fastMode effortUltra diffAdded diffRemoved diffAddedDimmed diffRemovedDimmed diffAddedWord
diffRemovedWord
userMessageBackground userMessageBackgroundHover bashMessageBackgroundColor memoryBackgroundColor selectionBg
composerSidebarBackground rate_limit_fill rate_limit_empty briefLabelYou briefLabelClaude claudeShimmer warningShimmer
permissionShimmer promptBorderShimmer inactiveShimmer fastModeShimmer""".split()


@pytest.fixture
def settings(home) -> Path:
    shutil.copytree(FIXTURE, home, dirs_exist_ok=True)
    return home / ".claude/settings.json"


def run(ctx, step, *args) -> Stage:
    stage = Stage(ctx)
    step(*args, stage)
    for change in stage.file_changes():
        if change.after is None:
            change.path.unlink()
        else:
            change.path.parent.mkdir(parents=True, exist_ok=True)
            change.path.write_bytes(change.after)
    return stage


def test_only_the_theme_changes(ctx, settings, theme):
    before = settings.read_text()
    run(ctx, CLAUDE.render, theme)
    assert settings.read_text() == before.replace('"theme": "custom:dusk"', '"theme": "custom:onigiri"')
    run(ctx, CLAUDE.eject)
    assert settings.read_text() == before


def test_spinner_words_come_and_go(ctx, settings, theme):
    before = settings.read_text()
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["Folding", "Rice: 100%"]}))
    new = json.loads(settings.read_text())
    assert new["spinnerVerbs"] == {"mode": "replace", "verbs": ["Folding", "Rice: 100%"]}
    assert list(new) == list(json.loads(before)) and new["hooks"] == json.loads(before)["hooks"]
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["Steaming"]}))
    run(ctx, CLAUDE.render, theme)
    assert settings.read_text() == before.replace("custom:dusk", "custom:onigiri"), "your own words are back"


def test_spinner_words_survive_a_rewrite_by_claude_code(ctx, settings, theme):
    before = json.loads(settings.read_text())
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["Folding"]}))
    settings.write_text(json.dumps(json.loads(settings.read_text()), indent=2))
    run(ctx, CLAUDE.eject)
    assert json.loads(settings.read_text()) == before


def test_words_you_changed_since_are_yours(ctx, settings, theme):
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["Folding"]}))
    settings.write_text(settings.read_text().replace("Folding", "Humming"))
    run(ctx, CLAUDE.render, theme)
    assert json.loads(settings.read_text())["spinnerVerbs"]["verbs"] == ["Humming"]
    run(ctx, CLAUDE.eject)
    assert json.loads(settings.read_text())["spinnerVerbs"]["verbs"] == ["Humming"]


def test_empty_words_mean_none(ctx, settings, theme):
    before = settings.read_text()
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["", " "]}))
    assert json.loads(settings.read_text())["spinnerVerbs"] == json.loads(before)["spinnerVerbs"]


@pytest.mark.parametrize("text", ["{}", '{"model":"x"}', '{\r\n\t"model": "x",\r\n\t"env": {}\r\n}\r\n', None, "", "\n"])
def test_a_missing_theme_is_added_and_removed_again(ctx, home, theme, text):
    path = home / ".claude/settings.json"
    path.parent.mkdir()
    if text is not None:
        path.write_bytes(text.encode())
    run(ctx, CLAUDE.render, theme.with_values({"claude.spinner_verbs": ["Folding", "Wrapping"]}))
    old = json.loads(text) if text and text.strip() else {}
    new = json.loads(path.read_bytes())
    assert new.pop("theme") == "custom:onigiri" and new.pop("spinnerVerbs") and new == old
    assert not re.search(rb"(?<!\r)\n", path.read_bytes()) if "\r\n" in (text or "") else True
    run(ctx, CLAUDE.eject)
    assert (path.read_bytes().decode() == text) if old else not path.exists()


@pytest.mark.parametrize("text", ['{"theme": "dark",}', '// mine\n{"theme": "dark"}', "[]", '{"theme": "da', "\ufeff{}",
                                  "[" * 100000])
def test_a_damaged_file_is_not_touched(ctx, home, theme, text):
    path = home / ".claude/settings.json"
    path.parent.mkdir()
    path.write_text(text)
    with pytest.raises(TargetError, match="settings.json"):
        CLAUDE.render(theme, Stage(ctx))
    stage = run(ctx, CLAUDE.eject)
    assert path.read_text() == text and stage.notes


def test_eject_leaves_a_theme_picked_since(ctx, settings, theme):
    run(ctx, CLAUDE.render, theme)
    settings.write_text(settings.read_text().replace("custom:onigiri", "light"))
    run(ctx, CLAUDE.eject)
    assert json.loads(settings.read_text())["theme"] == "light"


@pytest.mark.parametrize("text, expected", [(DARK, "dark"), (LIGHT, "light")])
def test_eject_without_memory_uses_a_built_in_theme(ctx, settings, text, expected):
    run(ctx, CLAUDE.render, parse(text, "t"))
    (ctx.own_config / "before/claude.json").write_text("damaged")
    run(ctx, CLAUDE.eject)
    assert json.loads(settings.read_text())["theme"] == expected


def test_nothing_is_created_without_claude_code(ctx, theme):
    assert CLAUDE.detect(ctx)
    stage = Stage(ctx)
    CLAUDE.render(theme, stage)
    assert not stage.file_changes()


def test_backups_cover_only_the_look(ctx, home):
    paths = [p.relative_to(home).as_posix() for p in CLAUDE.sources(ctx).paths]
    assert paths == [".claude/settings.json", ".claude/themes", ".config/onigiri/before/claude.json"]


def test_every_documented_token_is_set(theme):
    tokens = json.loads(theme_file(theme))["overrides"]
    names = {f"{name}_FOR_SUBAGENTS_ONLY" for name in "red blue green yellow purple orange pink cyan".split()}
    for name in "red orange yellow green blue indigo violet".split():
        names |= {f"rainbow_{name}", f"rainbow_{name}_shimmer"}
    assert set(tokens) == names | set(TOKENS)
    assert all(c.is_color(value) for value in tokens.values())


@pytest.mark.parametrize("text", [DARK, LIGHT, FAINT, DARK.replace("#101014", "#000000")])
def test_text_stays_readable_on_every_background(text):
    theme = parse(text, "t")
    tokens = json.loads(theme_file(theme))["overrides"]
    plain = c.contrast(tokens["text"], theme["colors.background"])
    for name, value in tokens.items():
        if name.startswith("diff") or "Background" in name or name == "selectionBg":
            assert c.contrast(tokens["text"], value) >= min(4.4, 0.75 * plain), name
    if plain > 7:  # otherwise there is no room for it
        for name in ("diffAdded", "diffRemoved"):
            assert abs(c.oklch(tokens[name])[0] - c.oklch(theme["colors.background"])[0]) > 0.05, f"{name} cannot be seen"


@pytest.mark.parametrize("text, ansi, base", [(DARK, True, "dark-ansi"), (DARK, False, "dark"), (LIGHT, True, "light-ansi"),
                                              (LIGHT, False, "light")])
def test_base(text, ansi, base):
    assert json.loads(theme_file(parse(text, "t").with_values({"claude.ansi": ansi})))["base"] == base


def test_a_first_theme_may_need_a_restart(ctx, home):
    own = home / ".claude/themes/onigiri.json"
    assert "restart" in CLAUDE.reload(ctx, [FileChange(own, None, b"{}")], [])[0]
    assert CLAUDE.reload(ctx, [FileChange(own, b"{}", b"{ }")], []) == []
