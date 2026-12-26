"""The boot menu and splash as far as they need no root: artwork, previews, and the conversation with the helper.

Whatever is drawn here has to pass the checks of the real helper, so most tests end by asking it.
"""

import contextlib
import io
import json
import os
import pty
import random
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageChops

from onigiri import color as c
from onigiri import schema
from onigiri.boot import client, fields, helper, menu, splash, vm
from onigiri.boot.client import Boot
from onigiri.errors import BootError, OnigiriError
from onigiri.theme import BUILTIN_DIR, parse

BUNDLED = sorted(path.stem for path in BUILTIN_DIR.glob("*.toml"))
HARD = {  # background, text, accent
    "dark": ("#101014", "#e8e6e3", "#e46767"),
    "light": ("#fbfaf7", "#26241f", "#c33a5e"),
    "mid grey": ("#777777", "#808080", "#707070"),
    "text like the background": ("#1a1a1a", "#1b1b1b", "#1a1a1a"),
    "loud": ("#0000ff", "#ff0000", "#00ff00"),
    "black": ("#000000", "#ffffff", "#ffff00"),
}


@pytest.fixture(autouse=True)
def boot_fields(monkeypatch):
    """The settings may or may not be registered by a target already."""
    for field in fields.BOOT_FIELDS:
        monkeypatch.setitem(schema.fields(), field.key, field)


def make(colors="dark", folder=None, **settings):
    background, text, accent = HARD[colors]
    theme = parse(f'[colors]\nbackground = "{background}"\ntext = "{text}"\naccent = "{accent}"\n', "test", folder=folder)
    return theme.with_values({f"boot.{name}": value for name, value in settings.items()})


def picture(data):
    return Image.open(io.BytesIO(data))


def ask_helper(menu_look=None, splash_look=None):
    """The checks that decide in the end. Raises Refused if anything is not to the helper's liking."""
    if menu_look:
        look = helper.menu_look({"settings": menu_look["settings"], "files": client._pack(menu_look["files"])})
        assert look.options == menu_look["settings"]
    if splash_look:
        return helper.splash_theme({"params": splash_look["params"], "files": client._pack(splash_look["files"])})


# ---- settings
def test_settings_have_usable_defaults(theme):
    assert all(field.section == "boot" for field in fields.BOOT_FIELDS)
    for field in fields.BOOT_FIELDS:
        value = theme.get(field.key)
        assert value is None or field.check(value) == value
    assert set(fields.SPLASH_STYLES) == set(splash.STYLES) and set(fields.MENU_STYLES) == {*menu.ART, "wallpaper"}


# ---- the menu
@pytest.mark.parametrize("name", BUNDLED)
def test_bundled_themes_pass_the_helper(name):
    theme = parse((BUILTIN_DIR / f"{name}.toml").read_text(), name, builtin=True)
    ask_helper(menu.build(theme, (1280, 800)), splash.build(theme))


@pytest.mark.parametrize("style", ["hills", "mark", "plain"])
@pytest.mark.parametrize("colors", HARD)
def test_menu_text_is_readable_everywhere(colors, style):
    look = menu.build(make(colors, menu_style=style), (1280, 720))
    ask_helper(look)
    assert_readable(look, make(colors))


def assert_readable(look, theme):
    settings, paper = look["settings"], theme.get("terminal.background")
    names = ("term_foreground", "term_foreground_bright", "interface_branding_colour", "interface_help_colour",
             "interface_help_colour_bright")
    texts = {"#" + settings[name] for name in names} | {
        "#" + color for name in ("term_palette", "term_palette_bright") for color in settings[name].split(";")[1:]}
    # no colour can do better on this background than black or white
    possible = max(c.contrast("#000000", paper), c.contrast("#ffffff", paper))
    with picture(look["files"]["wallpaper.png"]) as wallpaper:
        assert menu.worst_contrast(wallpaper.convert("RGB"), texts) >= min(4.5, possible) - 0.02
    assert all(c.contrast(text, paper) >= min(4.5, possible) - 0.02 for text in texts)  # if the picture cannot be loaded


def test_menu_picture_is_plain_and_small():
    for size in ((1920, 1080), (3840, 2160), (1366, 768), (1080, 1920)):
        data = menu.build(make(), size)["files"]["wallpaper.png"]
        with picture(data) as image:
            assert (image.format, image.mode, image.info.get("interlace")) == ("PNG", "RGB", None)
            assert image.width * image.height <= 2560 * 1600 and image.width / image.height == pytest.approx(size[0] / size[1], 0.01)
        assert len(data) < 200_000


@pytest.mark.parametrize("size", [(0, 0), (100, 100), (99999, 99999), (640, 480)])
def test_menu_survives_strange_screens(size):
    ask_helper(menu.build(make(menu_style="plain"), size))


def test_text_is_never_too_large_for_the_menu():
    """Limine needs room for 40 x 16 letters, or it shows its plain text screen."""
    sizes = [(800, 600), (1024, 768), (1280, 800), (1920, 1080), (2560, 1440), (3840, 2160)]
    scales = [menu.build(make(menu_style="plain", text_scale=3), size)["settings"]["term_font_scale"] for size in sizes]
    assert scales == ["2x2", "2x2", "2x2", "3x3", "3x3", "3x3"]
    automatic = [menu.build(make(menu_style="plain"), size)["settings"]["term_font_scale"] for size in sizes]
    assert automatic == ["1x1", "1x1", "1x1", "2x2", "3x3", "3x3"]


def test_the_same_theme_gives_the_same_bytes():
    assert menu.build(make(), (1280, 720)) == menu.build(make(), (1280, 720))
    assert splash.build(make(splash_style="grains")) == splash.build(make(splash_style="grains"))


@pytest.fixture
def photo(tmp_path):
    """A loud one: coloured noise at full contrast with a white sun, the worst thing to write on."""
    small = Image.frombytes("RGB", (300, 200), random.Random(1).randbytes(300 * 200 * 3))
    image = small.resize((1500, 1000), Image.Resampling.NEAREST)
    image.paste("#ffffff", (500, 300, 1000, 700))
    path = tmp_path / "loud.png"
    image.save(path)
    return path


@pytest.mark.parametrize("colors", HARD)
def test_text_stays_readable_on_any_photo(photo, colors):
    look = menu.build(make(colors, wallpaper=str(photo), wallpaper_dim=0.0), (1280, 720))
    ask_helper(look)
    assert_readable(look, make(colors))


def test_large_noisy_photos_still_fit(tmp_path):
    path = tmp_path / "noise.png"
    Image.frombytes("RGB", (1280, 800), random.Random(2).randbytes(1280 * 800 * 3)).save(path)
    assert len(menu.build(make(wallpaper=str(path)), (1280, 800))["files"]["wallpaper.png"]) < 2_000_000


def test_photo_paths_and_transparency(tmp_path):
    Image.new("RGBA", (64, 64), (255, 0, 0, 0)).save(tmp_path / "clear.png")
    theme = make(folder=tmp_path, wallpaper="clear.png", wallpaper_dim=0.0)
    assert theme.get("boot.menu_style") == "wallpaper"  # setting a photo is enough
    with picture(menu.build(theme, (640, 480))["files"]["wallpaper.png"]) as image:
        assert image.getpixel((300, 200)) == c.rgb(theme.get("terminal.background"))


def test_bad_photos_are_explained(tmp_path):
    (tmp_path / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"nonsense" * 20)
    (tmp_path / "text.png").write_text("not a picture")
    whole = io.BytesIO()
    Image.effect_noise((200, 200), 50).save(whole, "PNG")
    (tmp_path / "half.png").write_bytes(whole.getvalue()[:-9000])
    os.mkfifo(tmp_path / "pipe.png")
    for name in ("broken.png", "text.png", "half.png", "missing.png", "pipe.png", "."):
        with pytest.raises(OnigiriError):
            menu.build(make(folder=tmp_path, wallpaper=name), (640, 480))
    with pytest.raises(BootError, match="wallpaper"):
        menu.build(make(menu_style="wallpaper"), (640, 480))


def test_menu_title():
    title = lambda value: menu.build(make(menu_style="plain", title=value), (640, 480))["settings"]["interface_branding"]  # noqa: E731
    assert title("My box: 100% (new), #1") == "My box: 100% (new), #1"
    assert title("") == ""  # shows no title at all
    assert title("  a   b ") == "a b"
    for bad in ("東京", "über", "x" * 41):
        with pytest.raises(BootError, match="title"):
            title(bad)


@pytest.mark.parametrize("name", ['PRETTY_NAME="Some Very Long System Name 42 (Preview)"', "PRETTY_NAME=Arch", "", "PRETTY_NAME='; rm'"])
def test_system_name_always_works_as_a_title(monkeypatch, name):
    monkeypatch.setattr(Path, "read_text", lambda self, *a: name)
    title = menu.system_name()
    assert title and len(title) <= menu.MAX_TITLE and helper.re.fullmatch(helper.MENU_OPTIONS["interface_branding"], title)


# ---- the splash
@pytest.mark.parametrize("colors", ["dark", "light", "mid grey", "text like the background"])
@pytest.mark.parametrize("style", fields.SPLASH_STYLES)
def test_splash_styles(style, colors):
    look = splash.build(make(colors, splash_style=style))
    params, files = look["params"], look["files"]
    ask_helper(splash_look=look)
    frames = [picture(files[f"frame-{i:03}.png"]) for i in range(params["frames"])]
    assert len(frames) <= 60 and sum(map(len, files.values())) < 1_500_000
    assert {(f.size, f.mode) for f in frames} == {(frames[0].size, "RGBA")}
    assert c.contrast(params["text"], params["background"]) >= 4.4
    assert max(f.getchannel("A").getextrema()[1] for f in frames) > 200  # something is to be seen

    # Going back to the start of the loop must not be a larger jump than the movement itself
    loop = frames[params["loop_from"]:]
    jumps = [sum(ImageChops.difference(a.getchannel("A"), b.getchannel("A")).histogram()[64:])
             for a, b in zip(loop, loop[1:] + loop[:1])]
    assert jumps[-1] <= max(jumps[:-1])


def test_bullets_do_not_touch_each_other():
    with picture(splash.build(make(splash_style="ring"))["files"]["bullet.png"]) as bullet:
        left, _, right, _ = bullet.getchannel("A").getbbox()
        assert right - left < 16  # the script puts one every 16 pixels


def test_splash_speed_title_and_progress():
    params = splash.build(make(splash_style="dots", splash_speed=2.0, splash_title="Café  time", splash_progress=True))["params"]
    assert (params["fps"], params["title"], params["progress"]) == (50, "Cafe time", True)
    assert splash.build(make(splash_style="dots", splash_speed=0.25))["params"]["fps"] >= 1
    for bad in ("東京", "Straße", "a;b", "x" * 41, "50%"):
        with pytest.raises(BootError, match="splash_title"):
            splash.build(make(splash_style="dots", splash_title=bad))


def test_minimal_with_progress_bar_shows_only_the_bar():
    look = splash.build(make(splash_style="minimal", splash_progress=True))
    assert look["params"]["frames"] == 1
    script = ask_helper(splash_look=look)["onigiri.script"].decode()
    assert "PROGRESS = 1;" in script


@pytest.mark.parametrize("size", [(1280, 720), (720, 1280), (64, 36), (3840, 2160)])
def test_compose_draws_whole_screens(size):
    look = splash.build(make(splash_style="ring", splash_title="hello", splash_progress=True))
    pictures = list(splash.compose(look, size, "/no/such/font.ttf"))
    assert len(pictures) == look["params"]["frames"] and {(p.size, p.mode) for p in pictures} == {(size, "RGB")}
    assert pictures[0].getpixel((0, 0)) == c.rgb(look["params"]["background"])
    bar_row = pictures[-1].crop((0, int(size[1] * 0.82), size[0], int(size[1] * 0.82) + 1))
    assert c.rgb(look["params"]["accent"]) in {color for _, color in bar_row.getcolors(size[0])}  # full at the end


# ---- previews
def test_previews_land_in_the_cache(ctx):
    boot = Boot(ctx)
    path = boot.preview_menu(make(), (800, 600))
    assert path.is_relative_to(ctx.own_cache)
    with Image.open(path) as image:
        assert image.size == (800, 600)
    frames, fps = boot.preview_splash(make(splash_style="dots"), (320, 180))
    assert fps == 25 and all(p.is_file() and p.is_relative_to(ctx.own_cache) for p in frames)
    with Image.open(frames[0].parent / "animation.png") as moving:
        assert moving.n_frames > 10
    before = frames[0].stat().st_mtime_ns
    assert boot.preview_splash(make(splash_style="dots"), (320, 180))[0][0].stat().st_mtime_ns == before  # not drawn twice
    for i in range(client.KEEP_PREVIEWS + 2):
        last, _ = boot.preview_splash(make(splash_style="dots", splash_title=str(i)), (160, 90))
    assert last[0].is_file() and len(list(frames[0].parent.parent.glob("splash-*"))) <= client.KEEP_PREVIEWS


# ---- the helper
def test_sandbox_never_starts_anything(ctx, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("started a program")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(Boot, "helper_problem", lambda self: None)
    boot = Boot(ctx)
    request = boot.build(make(splash_style="dots"), ["splash"])
    assert set(request) == {"version", "splash"}
    for answer in (boot.status(), boot.check(request), boot.install(request), boot.undo(["menu"]), boot.backup("x"), boot.restore("x")):
        assert answer["ok"] and "message" in answer
    assert boot.backups() == []


def test_the_whole_request_is_understood(ctx):
    raw = json.dumps(Boot(ctx).build(make(splash_style="dots"))).encode()
    request = helper.parse_request(raw)
    ask = (helper.menu_look(request["menu"]), helper.splash_theme(request["splash"]))
    assert ask[0].files and "onigiri.script" in ask[1]


@pytest.fixture
def root_file():
    """Something that really belongs to root, in a folder that does."""
    path = Path(shutil.which("env")).resolve()
    if any(p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in (path, path.parent)):
        pytest.skip("env does not belong to root here")
    return path


def test_helper_problem(ctx, tmp_path, monkeypatch, root_file):
    boot = Boot(ctx)
    monkeypatch.setattr(client, "HELPER", tmp_path / "missing/boot-helper")
    assert "not installed" in boot.helper_problem()

    mine = tmp_path / "boot-helper"  # the right content, but anyone with your account could change it
    shutil.copy(client.SOURCE, mine)
    monkeypatch.setattr(client, "HELPER", mine)
    if os.geteuid():
        assert "others than root" in boot.helper_problem()

    monkeypatch.setattr(client, "HELPER", root_file)
    assert "another version" in boot.helper_problem()
    monkeypatch.setattr(client, "SOURCE", root_file)
    assert boot.helper_problem() is None
    monkeypatch.setattr(client, "SOURCE", tmp_path / "gone")
    assert "incomplete" in boot.helper_problem()


def test_a_helper_with_a_problem_is_never_started(ctx, monkeypatch):
    monkeypatch.setattr(ctx, "sandbox", False)
    monkeypatch.setattr(Boot, "helper_problem", lambda self: "Install it.")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    with pytest.raises(BootError) as caught:
        Boot(ctx).status()
    assert caught.value.hint == "Install it."


def test_calls_are_plain_arguments(ctx, monkeypatch):
    monkeypatch.setattr(ctx, "sandbox", False)
    monkeypatch.setattr(Boot, "helper_problem", lambda self: None)
    monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}")
    calls = []

    def talk(self, argv, action, payload):
        calls.append((argv, json.loads(payload)))
        return {"ok": True, "id": "20260101-120000", "backups": [{"id": "20260101-120000"}, {"id": "../x"}, "junk"]}

    monkeypatch.setattr(Boot, "_talk", talk)
    boot = Boot(ctx)
    assert boot.backup("before\nthe party")["id"] == "20260101-120000"
    assert boot.backups() == [{"id": "20260101-120000"}]
    boot.restore("20260101-120000")
    boot.undo(("splash",))
    with pytest.raises(BootError):
        boot.restore("--help")
    with pytest.raises(BootError):
        boot.undo([])
    start = ["/usr/bin/pkexec", str(client.HELPER)]
    assert calls == [([*start, "backup"], {"version": 1, "note": "before the party"}), ([*start, "list"], {"version": 1}),
                     ([*start, "restore", "20260101-120000"], {"version": 1}), ([*start, "undo"], {"version": 1, "parts": ["splash"]})]
    for _, request in calls:
        helper.parse_request(json.dumps(request).encode())


@pytest.fixture
def talk(ctx, tmp_path):
    """talk(code) has a conversation with a helper that runs this Python code."""

    def run(code, action="install", payload=b"{}"):
        script = tmp_path / "fake.py"
        start = "import json, os, signal, sys, time\nsay = lambda **m: print(json.dumps(m), flush=True)\n"
        script.write_text(start + textwrap.dedent(code))
        run.heard = []
        return Boot(ctx, run.heard.append)._talk([sys.executable, "-I", str(script)], action, payload)

    return run


def test_progress_and_answer(talk):
    answer = talk("""
        request = json.load(sys.stdin)
        say(progress="one")
        print("a warning from some library")
        print('{"progress": 5}'); print("[1, 2]"); print("{" * 5000); print("null")
        say(progress="two\\x1b[31m\\nthree")
        say(ok=True, message=request["hello"], warnings=["old\\x07 files", 7])
    """, payload=b'{"hello": "you"}')
    assert answer["message"] == "you" and answer["warnings"] == ["old  files"]
    assert talk.heard == ["one", "two [31m three"]


def test_a_large_request_nobody_reads_does_not_block(talk):
    assert talk("""
        for i in range(3000): say(progress="x" * 100)
        say(ok=True)
    """, payload=b"x" * 30_000_000)["ok"]
    assert len(talk.heard) == 3000


@pytest.mark.parametrize("code, safe, words", [
    ("sys.exit(126)", True, "password was not given"),
    ("sys.exit(127)", True, "did not allow it"),
    ("print('Error: No authentication agent found.', file=sys.stderr); sys.exit(127)", True, "nobody could ask"),
    ("print('Error: Not authorized\\n\\nThis incident has been reported.', file=sys.stderr); sys.exit(127)", True, "was not accepted"),
    ("print('GDBus.Error: Could not activate org.freedesktop.PolicyKit1', file=sys.stderr); sys.exit(127)", True, "is not running"),
    ("print('Error getting authority: no connection', file=sys.stderr); sys.exit(127)", True, "is not running"),
    ("sys.exit(2)", True, "another version"),
    ("signal.signal(2, signal.SIG_DFL); os.kill(os.getpid(), 2)", True, "before anything was changed"),
    ("sys.exit(1)", None, "BEFORE YOU RESTART"),
    ("say(progress='x'); os.kill(os.getpid(), 9)", None, "BEFORE YOU RESTART"),
    ("say(ok=False, error='no room', hint='Delete something.', safe_to_restart=True)", True, "no room"),
    ("say(ok=False, error='broken', hint='Run undo.', safe_to_restart=False)", False, "DO NOT RESTART YET: broken"),
    ("say(ok=False, error='no menu', hint='Do not restart yet. Run: x', safe_to_restart=True)", False, "DO NOT RESTART YET"),
    ("say(ok=False, error='odd')", None, "BEFORE YOU RESTART"),
    ("say(ok=True, safe_to_restart=False)", False, "DO NOT RESTART YET"),
    ("say(ok='yes')", None, "BEFORE YOU RESTART"),
    ("say(ok=False, error=['x'], hint=3, safe_to_restart='yes')", None, "BEFORE YOU RESTART"),
])
def test_failures_say_whether_a_restart_is_safe(talk, code, safe, words):
    with pytest.raises(BootError) as caught:
        talk(code)
    error = caught.value
    assert error.safe_to_restart is safe and words in error.message and words in str(error)
    assert ("safe to restart" in error.hint) is (safe is True)
    if not safe:
        assert "RECOVERY.md" in error.hint


def test_looking_is_always_safe(talk):
    with pytest.raises(BootError) as caught:
        talk("sys.exit(1)", action="check")
    assert caught.value.safe_to_restart and "RESTART" not in caught.value.message


def test_ctrl_c_waits_for_the_helper(talk):
    before = signal.getsignal(signal.SIGINT)
    threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGINT)).start()
    assert talk("say(progress='writing'); time.sleep(1.2); say(ok=True, message='done')")["message"] == "done"
    assert talk.heard[0] == "writing" and "Not stopping" in talk.heard[1]
    assert signal.getsignal(signal.SIGINT) is before


def test_ctrl_c_at_the_password_is_silent(talk):
    """The helper has not started yet, so there is nothing to wait for."""
    threading.Timer(0.4, os.kill, (os.getpid(), signal.SIGINT)).start()
    with pytest.raises(BootError, match="password was not given"):
        talk("time.sleep(0.9); sys.exit(126)")
    assert talk.heard == []


def test_undo_names_the_way_without_polkit(talk):
    """polkit refuses the right password on a text screen in some versions, and that is where people need undo."""
    with pytest.raises(BootError) as caught:
        talk("sys.exit(127)", action="undo")
    assert "sudo /usr/lib/onigiri/boot-helper undo" in caught.value.hint


AGENT = """#!{python}
import os, sys, time
with open({log!r}, "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
if {quits}:
    sys.exit(1)
os.close(int(sys.argv[sys.argv.index("--notify-fd") + 1]))
time.sleep(60)
"""


@pytest.mark.parametrize("quits", [False, True])
def test_a_terminal_gets_somebody_who_asks_for_the_password(ctx, tmp_path, monkeypatch, quits):
    """On a terminal of its own, because the test itself may have none."""
    log, program = tmp_path / "log", tmp_path / "pkttyagent"
    program.write_text(AGENT.format(python=sys.executable, log=str(log), quits=quits))
    program.chmod(0o755)
    code = f"""if True:
        import os, sys, termios
        from onigiri.boot.client import Boot
        from onigiri.ctx import Ctx
        ctx = Ctx.from_env()
        ctx.runner.which = lambda name: {{"pkttyagent": {str(program)!r}}}.get(name)
        before = termios.tcgetattr(0)
        answer = Boot(ctx)._talk([sys.executable, "-c", "print('{{\\"ok\\": true}}')"], "undo", b"")
        assert answer["ok"] and termios.tcgetattr(0) == before
        os.write(1, b"fine %d" % os.getpid())
    """
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    said = b""
    with contextlib.suppress(OSError):  # the end of a terminal
        while piece := os.read(terminal, 4096):
            said += piece
    os.close(terminal)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0, said.decode()
    assert f"fine {pid}" in said.decode()
    assert log.read_text().startswith(f"--process {pid} --fallback --notify-fd ")


@pytest.mark.skipif(not shutil.which("setpriv"), reason="needs setpriv")
def test_in_the_background_the_terminal_is_left_alone(tmp_path):
    """onigiri & : asking there, or only touching the settings of the terminal, would stop the whole program, window included.
    And whoever asks for the password ends with Onigiri, however that ends."""
    log, program = tmp_path / "log", tmp_path / "pkttyagent"
    program.write_text(AGENT.format(python=sys.executable, log=str(log), quits=False).replace("time.sleep(60)", textwrap.dedent("""
        with open(sys.argv[0] + ".pid", "w") as file:
            file.write(str(os.getpid()))
        time.sleep(60)""")))
    program.chmod(0o755)
    code = f"""if True:
        import os, signal, sys, time
        from onigiri.boot import client
        from onigiri.ctx import Ctx
        ctx = Ctx.from_env()
        ctx.runner.which = lambda name: {{"pkttyagent": {str(program)!r}, "setpriv": {shutil.which("setpriv")!r}}}.get(name)
        talk = lambda code: client.Boot(ctx)._talk([sys.executable, "-c", code], "undo", b"")
        child = os.fork()
        if child == 0:
            os.setpgid(0, 0)
            os._exit(0 if client._in_background() and talk("print('{{\\"ok\\": true}}')")["ok"] else 1)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            found, status = os.waitpid(child, os.WNOHANG | os.WUNTRACED)
            if found:
                break
            time.sleep(0.05)
        assert found and os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
        assert not os.path.exists({str(log)!r}) and not client._in_background()
        talk("import os, signal; os.kill({{}}, signal.SIGKILL)".format(os.getpid()))
    """
    pid, terminal = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    said = b""
    with contextlib.suppress(OSError):
        while piece := os.read(terminal, 4096):
            said += piece
    os.close(terminal)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL, said.decode()
    agent = Path(f"{program}.pid")
    deadline = time.monotonic() + 10
    while agent.exists() and Path(f"/proc/{agent.read_text()}").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not agent.exists() or not Path(f"/proc/{agent.read_text()}").exists(), "it went on asking"


def test_a_broken_listener_does_not_stop_the_conversation(ctx, talk, monkeypatch):
    monkeypatch.setattr(Boot, "progress", property(lambda self: 1 / 0, lambda self, value: None), raising=False)
    assert talk("say(progress='x'); say(ok=True)")["ok"]


def test_the_real_helper_refuses_to_run_without_root(ctx):
    if os.geteuid() == 0:
        pytest.skip("runs as root")
    with pytest.raises(BootError, match="root") as caught:
        Boot(ctx)._talk([sys.executable, "-I", str(client.SOURCE), "install"], "install", b"{}")
    assert caught.value.safe_to_restart


# ---- the real thing
@pytest.fixture
def machine(ctx):
    reason = vm.missing(ctx) or (None if os.access("/dev/kvm", os.R_OK | os.W_OK) else "no /dev/kvm, this would take minutes")
    if reason:
        pytest.skip(reason)
    return ctx


@pytest.mark.parametrize("colors, size", [("dark", (1920, 1080)), ("light", (1280, 800))])
def test_the_drawing_is_what_limine_shows(machine, tmp_path, colors, size):
    look = menu.build(make(colors), size)
    with Image.open(vm.shoot(machine, look, tmp_path / "menu.png", resolution=size)) as shot:
        shot = shot.convert("RGB")
    different = [ImageChops.difference(shot, menu.draw(look, size, countdown=second)).getbbox() for second in "54321"]
    assert None in different


def test_limine_checks_the_picture(machine, tmp_path):
    """A damaged picture is skipped, and the menu can still be read."""
    look = menu.build(make(), (1280, 800))
    broken = lambda text: text.replace("boot():/onigiri-", "boot():/onigiri-", 1).replace("#", "#0", 1)  # noqa: E731
    with Image.open(vm.shoot(machine, look, tmp_path / "menu.png", resolution=(1280, 800), config=broken)) as shot:
        assert shot.convert("RGB").getpixel((5, 5)) == c.rgb("#" + look["settings"]["term_background"][-6:])


def test_without_qemu_the_preview_says_what_to_install(ctx, installed, tmp_path):
    installed("timeout")
    if vm.platform.machine() != "x86_64":
        pytest.skip("other message")
    with pytest.raises(BootError, match="QEMU"):
        vm.shoot(ctx, {"settings": {}, "files": {}}, tmp_path / "x.png")
