"""install.sh in a throwaway home with an awkward name: install, update, uninstall."""

import os
import shutil
import subprocess
import sys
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
    others = "/fish/", "/.cache/fontconfig/"  # what fish and fc-list note for themselves
    left = [str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() and not any(o in str(p) for o in others)]
    assert left == [".config/onigiri/themes/mine/theme.toml"], os.linesep.join(left)


def test_uninstall_asks_if_in_doubt_and_leaves_strangers_alone(tmp_path):
    (tmp_path / ".config").mkdir()
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "ONIGIRI_SANDBOX": "1", "LANG": "C.UTF-8"}

    def run(*argv):
        return subprocess.run(argv, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)

    program, app = tmp_path / ".local/bin/onigiri", tmp_path / ".local/share/onigiri/app"
    assert run(HERE / "install.sh").returncode == 0
    run(program, "new", "mine", "--from", "ume")
    run(program, "apply", "mine")
    shutil.rmtree(tmp_path / ".config/onigiri/themes/mine")  # still in use, but gone
    done = run(HERE / "install.sh", "--uninstall")
    assert done.returncode == 1 and "still part of your configs" in done.stdout and program.exists() and app.exists()
    program.write_text('#!/bin/sh\nexec python3 -m onigiri "$@"\n')  # a starter of your own
    assert run(HERE / "install.sh").returncode == 1 and "-m onigiri" in program.read_text()
    assert run(HERE / "install.sh", "--uninstall").returncode == 0
    assert program.exists() and not app.exists()


def test_roundtrip_also_if_a_theme_is_in_use(tmp_path):
    """It copies your real configs, and whoever tries it most likely uses a theme already."""
    for name, text in (("kitty/kitty.conf", "font_size 11\n"), ("niri/config.kdl", "binds {\n    Mod+Q { close-window; }\n}\n")):
        (tmp_path / ".config" / name).parent.mkdir(parents=True)
        (tmp_path / ".config" / name).write_text(text)
    niri = tmp_path / "programs/niri"  # for a computer without it, the real one comes first
    niri.parent.mkdir()
    niri.write_text("#!/bin/sh\n")
    niri.chmod(0o755)
    path = f"{Path(sys.executable).parent}:/usr/bin:/bin:{niri.parent}"
    env = {"HOME": str(tmp_path), "PATH": path, "ONIGIRI_SANDBOX": "1", "LANG": "C.UTF-8", "PYTHONPATH": str(HERE),
           "PYTHONDONTWRITEBYTECODE": "1"}
    run = lambda *argv: subprocess.run(argv, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)  # noqa: E731
    run(sys.executable, "-m", "onigiri", "apply", "ume")
    assert "onigiri" in (tmp_path / ".config/niri/config.kdl").read_text()
    done = run(HERE / "dev/roundtrip", "nori")
    assert done.returncode == 0 and "ok" in done.stdout, done.stdout + done.stderr
