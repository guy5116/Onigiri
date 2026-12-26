import json
import subprocess

import pytest

from onigiri import cli


def run(capsys, *argv):
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_help_without_a_display(home, capsys, monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    code, out, _ = run(capsys)
    assert code == 0 and "start here" in out


@pytest.fixture
def mine(ctx, theme):
    from onigiri.theme import Library

    return Library(ctx).create("mine", theme)


def test_set_get_and_unset(home, capsys, mine):
    assert run(capsys, "set", "--theme", "mine", "accent=#ABC", "terminal.opacity=0.9")[0] == 0
    assert run(capsys, "get", "--theme", "mine", "accent")[1].strip() == "#aabbcc"
    assert run(capsys, "set", "--theme", "mine", "--unset", "terminal.opacity")[0] == 0
    assert run(capsys, "get", "--theme", "mine", "terminal.opacity")[0] == 1


@pytest.mark.parametrize("argv, words", [
    (["set", "--theme", "mine", "accent=reddish"], "colour"),
    (["set", "--theme", "mine", "acent=#fff"], "Did you mean"),
    (["set", "--theme", "mine", "accent"], "setting=value"),
    (["set", "accent=#fff"], "no theme is in use"),
    (["show", "nope"], "no theme called"),
    (["apply", "mine", "--only", "nope"], "no target called"),
    (["undo"], "nothing to undo"),
    (["backup", "restore", "latest"], "no backups"),
])
def test_mistakes_get_a_useful_answer(home, capsys, mine, argv, words):
    code, _, err = run(capsys, *argv)
    assert code == 1 and words in err and "Traceback" not in err


def test_list_is_json_for_scripts(home, capsys, mine):
    rows = json.loads(run(capsys, "list", "--json")[1])
    assert {"slug": "mine", "name": "mine", "mode": "dark", "builtin": False, "current": False, "description": ""} in rows


def test_apply_dry_run_writes_nothing(home, capsys, mine):
    before = {p for p in home.rglob("*") if p.is_file()}
    assert run(capsys, "apply", "mine", "--dry-run")[0] == 0
    assert {p for p in home.rglob("*") if p.is_file()} == before


def test_backup_round_trip(home, capsys, mine):
    assert run(capsys, "backup", "create", "my", "note")[0] == 0
    code, out, _ = run(capsys, "backup", "list")
    assert code == 0 and "my note" in out
    run(capsys, "set", "--theme", "mine", "accent=#123456")
    code, out, _ = run(capsys, "backup", "diff", "latest")
    assert "-accent = \"#123456\"" in out
    assert run(capsys, "backup", "restore", "latest", "--yes")[0] == 0
    assert run(capsys, "get", "--theme", "mine", "accent")[1].strip() == "#e46767"


def test_restore_needs_a_yes(home, capsys, mine):
    run(capsys, "backup", "create")
    run(capsys, "set", "--theme", "mine", "accent=#123456")
    code, _, err = run(capsys, "backup", "restore", "latest")
    assert code == 1 and "--yes" in err


def test_control_characters_do_not_reach_the_terminal():
    assert cli.clean("a\x1b]0;evil\x07b\u202e") == "a]0;evilb"


@pytest.mark.parametrize("shell", ["fish", "bash", "zsh"])
def test_completions_parse(home, capsys, shell, tmp_path):
    import shutil

    code, out, _ = run(capsys, "completions", shell)
    assert code == 0 and "backup" in out
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    file = tmp_path / "completion"
    file.write_text(out)
    check = subprocess.run([shell, "--no-execute" if shell == "fish" else "-n", str(file)], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
