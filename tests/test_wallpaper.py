"""The wallpaper: which files are accepted as one, and what awww is told."""

import os

import pytest

from onigiri.errors import ThemeError
from onigiri.stage import Stage
from onigiri.targets.wallpaper import Wallpaper, check_picture, chosen, picture_kind, problems
from onigiri.theme import parse

COLORS = '[colors]\nbackground = "#101014"\ntext = "#e8e6e3"\naccent = "#e46767"\n'
TARGET = Wallpaper()
QUERY = ("eDP-1: 2560x1600, scale: 2, currently displaying: image: /pics/a b: c.png\n"
         "side: DP-1: 1920x1080, scale: 1.5, currently displaying: image: /pics/two.jpg\n"
         "DP-2: 1920x1080, scale: 1, currently displaying: color: 1A2B3C\n")


@pytest.fixture
def picture(home):
    image = pytest.importorskip("PIL.Image")
    path = home / "a picture.png"
    image.new("RGB", (64, 40), "#336699").save(path)
    return path


def themed(path, extra=""):
    return parse(f'{COLORS}[wallpaper]\npath = "{path}"\n{extra}', "t")


def awww(ctx, monkeypatch, showing=QUERY, daemon=True, img=0):
    """Pretend awww is there. Returns the list of what it was told."""
    from onigiri.ctx import Result

    told = []

    def run(argv, **options):
        if argv[1] == "query":
            assert options.get("effect") is False
            return Result(0 if daemon else 1, showing if daemon else "", "")
        assert options.get("effect", True), "showing a picture is an effect"
        told.append(argv)
        return Result(img, "", "no such output" if img else "")

    monkeypatch.setattr(ctx.runner, "which", lambda name: "/usr/bin/awww" if name == "awww" else None)
    monkeypatch.setattr(ctx.runner, "run", run)
    return told


def changes(ctx, theme):
    stage = Stage(ctx)
    TARGET.render(theme, stage) if theme else TARGET.eject(stage)
    found = stage.file_changes()
    for change in found:
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()
    return found


@pytest.mark.parametrize("head, kind", [
    (b"\x89PNG\r\n\x1a\n" + bytes(24), "PNG"), (b"\xff\xd8\xff\xe0" + bytes(28), "JPEG"),
    (b"RIFF\0\0\0\0WEBPVP8 " + bytes(16), "WEBP"), (b"RIFF\0\0\0\0WAVEfmt " + bytes(16), None),
    (b"\0\0\0\x20ftypavif" + bytes(20), "AVIF"), (b"\0\0\0\x20ftypisom" + bytes(20), None),
    (b"BM", None), (b"#!/bin/sh\n", None), (b"<svg xmlns=", None), (b"", None)])
def test_pictures_are_told_by_their_content(head, kind):
    assert picture_kind(head) == kind


def test_not_a_picture(home):
    text, folder, pipe = home / "notes.png", home / "folder.png", home / "pipe.png"
    text.write_text("not a picture")
    folder.mkdir()
    os.mkfifo(pipe)
    for path, words in ((text, "not a picture"), (folder, "not a file"), (pipe, "not a file"), (home / "no.png", "no picture")):
        with pytest.raises(ThemeError, match=words):
            check_picture(path)


def test_damaged_picture(home, picture):
    picture.write_bytes(picture.read_bytes()[:20])
    with pytest.raises(ThemeError):
        check_picture(picture)


def test_a_missing_picture_is_no_reason_to_stop(home, ctx):
    theme = themed(home / "gone.png")
    found = problems("wallpaper", theme)
    assert len(found) == 1 and not found[0].fatal and "stays as it is" in found[0].message
    stage = Stage(ctx)
    TARGET.render(theme, stage)
    assert not stage.file_changes()
    assert chosen(parse(COLORS, "t")) == (None, None)


def test_awww_shows_it_and_gets_the_old_ones_back(ctx, monkeypatch, picture):
    told = awww(ctx, monkeypatch)
    assert TARGET.detect(ctx) is None
    files = changes(ctx, themed(picture, 'fit = "fit"\n'))
    assert TARGET.reload(ctx, files, []) == []
    assert told == [["awww", "img", "--resize", "fit", str(picture)]]

    told.clear()
    monkeypatch.setattr(TARGET, "_showing", lambda ctx: pytest.fail("asked again, and would take our own for the old one"))
    second = picture.with_name("second.png")
    second.write_bytes(picture.read_bytes())
    TARGET.reload(ctx, changes(ctx, themed(second)), [])
    assert told == [["awww", "img", "--resize", "crop", str(second)]]

    told.clear()
    TARGET.reload(ctx, changes(ctx, None), [])
    assert told == [["awww", "img", "--outputs", "DP-1", "/pics/two.jpg"],
                    ["awww", "img", "--outputs", "eDP-1", "/pics/a b: c.png"]]


def test_odd_file_names(ctx, monkeypatch, picture):
    told = awww(ctx, monkeypatch, showing="")
    odd = picture.with_name("--resize \u00fc (x) ; #1 & [2] {3}.png")
    picture.rename(odd)
    TARGET.reload(ctx, changes(ctx, themed(odd)), [])
    assert told[0][-1] == str(odd)


def test_a_broken_note_is_survived(ctx, monkeypatch, picture):
    told = awww(ctx, monkeypatch)
    note = ctx.own_config / "wallpaper.toml"
    note.parent.mkdir(parents=True, exist_ok=True)
    for text in ("", "before = 3", "[before]\nx = 1", "= nonsense"):
        note.write_text(text)
        assert TARGET.reload(ctx, changes(ctx, themed(picture)), []) == []
        note.write_text(text)
        told.clear()
        TARGET.reload(ctx, changes(ctx, None), [])
        assert not told


def test_failure_is_told(ctx, monkeypatch, picture):
    awww(ctx, monkeypatch, img=1)
    assert "no such output" in TARGET.reload(ctx, changes(ctx, themed(picture)), [])[0]


def test_who_is_responsible(ctx, monkeypatch, installed):
    awww(ctx, monkeypatch, daemon=False)
    assert "awww-daemon is not running" in TARGET.detect(ctx)
    installed("swaybg")
    assert "swaybg" in TARGET.detect(ctx)
    installed("noctalia")
    assert "Noctalia" in TARGET.detect(ctx)
    installed()
    assert "not installed" in TARGET.detect(ctx)
