"""install.sh in a throwaway home with an awkward name: install, update, uninstall."""

import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["ho me", "h$o\"m`e%u", "o'connor"])
def test_install_update_uninstall(tmp_path, name):
    home = tmp_path / name
    (home / ".config").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "ONIGIRI_SANDBOX": "1", "LANG": "C.UTF-8"}

    def run(*argv):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    program = home / ".local/bin/onigiri"
    for _ in range(2):
        run(HERE / "install.sh")
        assert "ume" in run(program, "list")
    (tmp_path / "json.py").write_text("raise SystemExit('a stranger in the current folder')")
    (tmp_path / "onigiri").mkdir()
    assert "ume" in subprocess.run([program, "list"], env=env, capture_output=True, text=True, cwd=tmp_path).stdout
    assert not (home / ".local/share/onigiri/app.old").exists() and not (home / ".local/share/onigiri/app.new").exists()
    entry = home / ".local/share/applications/io.github.guy5116.onigiri.desktop"
    gi = pytest.importorskip("gi")
    gi.require_version("Gio", "2.0")
    from gi.repository import GLib

    key_file = GLib.KeyFile()
    key_file.load_from_file(str(entry), GLib.KeyFileFlags.NONE)
    words = GLib.shell_parse_argv(key_file.get_string("Desktop Entry", "Exec"))[1]
    assert [word.replace("%%", "%") for word in words] == [str(program), "gui"]

    run(program, "new", "mine", "--from", "ume")
    run(HERE / "install.sh", "--uninstall")
    left = [str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() and "/fish/" not in str(p)]
    assert left == [".config/onigiri/themes/mine/theme.toml"], os.linesep.join(left)
