"""Palettes, thumbnails and copies, with pictures drawn here."""

import os
import struct
import time
import zlib

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw

from onigiri import color as c
from onigiri import images
from onigiri.errors import OnigiriError, ThemeError
from onigiri.theme import REQUIRED, parse

HUES = {1: 24, 2: 145, 3: 84, 4: 254, 5: 328, 6: 200}


def gradient(*stops, size=(320, 180)):
    column = Image.new("RGB", (1, len(stops)))
    column.putdata(stops)
    return column.resize(size, Image.Resampling.BILINEAR)


def spot(base, fill, box=(150, 80, 162, 92)):
    ImageDraw.Draw(base).ellipse(box, fill=fill)
    return base


def flat():
    image = Image.new("RGB", (320, 180), (247, 205, 170))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 120, 320, 180), fill=(36, 92, 110))
    draw.ellipse((200, 30, 250, 80), fill=(233, 86, 64))
    return image


PICTURES = {
    "sunset": lambda: gradient((38, 30, 72), (120, 60, 110), (240, 130, 90), (255, 200, 120), (60, 40, 60), (20, 14, 30)),
    "forest": lambda: spot(gradient((70, 95, 60), (24, 44, 26), (12, 22, 14)), (240, 190, 40)),
    "sea": lambda: gradient((180, 215, 225), (60, 120, 150), (10, 40, 60)),
    "flat": flat,
    "spot": lambda: spot(gradient((200, 200, 200), (30, 30, 30)), (230, 60, 30)),
    "paper": lambda: Image.new("RGB", (320, 180), (255, 253, 248)),
    "night": lambda: gradient((2, 3, 8), (8, 10, 22)),
    "white": lambda: Image.new("RGB", (320, 180), "white"),
    "black": lambda: Image.new("RGB", (320, 180), "black"),
    "middle grey": lambda: Image.new("RGB", (320, 180), (119, 119, 119)),
    "red": lambda: Image.new("RGB", (320, 180), (255, 0, 0)),
    "yellow": lambda: Image.new("RGB", (320, 180), (255, 255, 0)),
    "blue": lambda: Image.new("RGB", (320, 180), (0, 0, 255)),
    "one pixel": lambda: Image.new("RGB", (1, 1), (90, 120, 40)),
    "line": lambda: Image.new("RGB", (3000, 1), (90, 120, 40)),
}


@pytest.fixture
def save(tmp_path):
    def write(image, name="picture.png", **options):
        path = tmp_path / name
        image.save(path, **options)
        return path

    return write


def turn(a, b):
    return abs((a - b + 180) % 360 - 180)


@pytest.mark.parametrize("mode", [None, "dark", "light"])
@pytest.mark.parametrize("name", PICTURES)
def test_every_picture_gives_a_readable_theme(save, name, mode):
    values = images.palette(save(PICTURES[name]()), mode)
    assert set(REQUIRED) <= set(values)
    assert all(c.is_color(v) for v in values.values())
    theme = parse('[colors]\nbackground="#000"\ntext="#fff"\naccent="#f00"\n', "x").with_values(values)
    if mode:
        assert theme.mode == mode
    background = theme["colors.background"]
    limits = {"text": 7, "subtext": 4.5, "muted": 3, "accent": 4.4, "secondary": 4.4}
    for role, least in limits.items():
        assert c.contrast(theme[f"colors.{role}"], background) >= least, role
    for role in ("text", "subtext"):
        assert c.contrast(theme[f"colors.{role}"], theme["colors.overlay"]) >= 4, role
    assert c.contrast(theme["colors.accent_text"], theme["colors.accent"]) >= 4.4
    for i in range(1, 16):
        assert c.contrast(theme.ansi[i], background) >= 3.5, i
    for i, hue in HUES.items():
        assert turn(c.oklch(theme.ansi[i])[2], hue) <= 16, f"colour {i} should still be recognisable"
        assert turn(c.oklch(theme.ansi[i + 8])[2], hue) <= 18, i + 8


def test_the_same_picture_gives_the_same_colours(save):
    path = save(PICTURES["sunset"]())
    assert images.palette(path) == images.palette(path)


def test_mode_follows_the_picture(save):
    is_dark = {name: c.is_dark(images.palette(save(PICTURES[name]()))["colors.background"]) for name in PICTURES}
    assert is_dark["night"] and is_dark["forest"] and is_dark["sunset"]
    assert not is_dark["paper"] and not is_dark["white"]
    with pytest.raises(ThemeError):
        images.palette(save(PICTURES["sea"]()), "purple")


@pytest.mark.parametrize("fill", [(230, 60, 30), (40, 90, 230), (30, 170, 70), (235, 190, 20)])
@pytest.mark.parametrize("base", [((200, 200, 200), (30, 30, 30)), ((255, 255, 255), (255, 255, 255)), ((0, 0, 0), (0, 0, 0))])
def test_a_vivid_spot_in_a_grey_picture_is_the_accent(save, base, fill):
    accent = images.palette(save(spot(gradient(*base), fill)))["colors.accent"]
    assert turn(c.oklch(accent)[2], c.oklch(c.from_rgb(*fill))[2]) < 14
    assert c.oklch(accent)[1] > 0.08


def test_grey_pictures_stay_grey(save):
    values = images.palette(save(gradient((230, 230, 230), (20, 20, 20))))
    for role in ("background", "surface", "text", "accent"):
        assert c.oklch(values[f"colors.{role}"])[1] < 0.004, role


def test_the_background_is_tinted_by_the_picture(save):
    lightness, chroma, hue = c.oklch(images.palette(save(PICTURES["sea"]()))["colors.background"])
    assert 0.12 < lightness < 0.24 and 0.008 < chroma < 0.035
    assert turn(hue, c.oklch("#0a283c")[2]) < 25


def test_the_second_accent_has_another_hue(save):
    values = images.palette(save(flat()))
    assert turn(c.oklch(values["colors.accent"])[2], c.oklch(values["colors.secondary"])[2]) >= 40


@pytest.mark.parametrize("name", ["a.jpg", "a.png", "a.webp", "a.bmp", "a.gif", "a.avif"])
def test_formats(save, name):
    from PIL import features

    if name.endswith("avif") and not features.check("avif"):
        pytest.skip("this Pillow has no AVIF")
    path = save(flat(), name)
    assert images.check_image(path) == (320, 180)
    assert turn(c.oklch(images.palette(path)["colors.accent"])[2], 32) < 15


@pytest.mark.parametrize("mode", ["L", "LA", "RGBA", "P", "CMYK", "1", "I;16"])
def test_unusual_pixels(save, mode):
    image = flat()
    if mode == "I;16":
        image = Image.new("I;16", (64, 64), 65535)
        assert images.palette(save(image))["colors.background"] > "#f0", "a white picture, not a black one"
        return
    path = save(image.convert(mode), "x.jpg" if mode == "CMYK" else "x.png")
    assert c.is_color(images.palette(path)["colors.accent"])


def test_a_4k_photo_is_quick(save):
    noise = Image.merge("RGB", [Image.effect_noise((960, 540), sigma) for sigma in (30, 60, 90)])
    path = save(noise.resize((3840, 2160), Image.Resampling.BICUBIC), "big.jpg", quality=92)
    images.palette(path)
    start = time.perf_counter()
    images.palette(path)
    assert time.perf_counter() - start < 1.5, "should be well under 0.3 s; this allows for a very busy machine"


# ---- hostile files
def png_header(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" * 1000)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("size", [(50_000, 50_000), (9_000, 9_000), (40_000, 10), (2**31 - 1, 2**31 - 1)])
def test_bombs_are_refused_before_decoding(tmp_path, size):
    path = tmp_path / "bomb.png"
    path.write_bytes(png_header(*size))
    for look in (images.check_image, images.palette, images.clean_copy):
        with pytest.raises(ThemeError, match="too large"):
            look(path)


@pytest.mark.parametrize("data", [b"", b"hello", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xe0", b"GIF89a", b"BM",
                                  b"RIFF\0\0\0\0WEBPVP8 ", b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                                  b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 9 9\n"])
def test_rubbish_is_refused(tmp_path, data):
    path = tmp_path / "x.png"
    path.write_bytes(data)
    for look in (images.check_image, images.palette, images.clean_copy):
        with pytest.raises(ThemeError):
            look(path)


def test_cut_off_files_are_refused(save, tmp_path):
    whole = save(PICTURES["sunset"](), "a.jpg").read_bytes()
    path = tmp_path / "cut.jpg"
    path.write_bytes(whole[:len(whole) // 2])
    assert images.check_image(path) == (320, 180)
    with pytest.raises(ThemeError, match="damaged"):
        images.palette(path)


def test_other_formats_are_refused_whatever_their_name(save):
    with pytest.raises(ThemeError):
        images.check_image(save(flat(), "a.png", format="TIFF"))


def test_things_that_are_not_files(tmp_path):
    os.mkfifo(tmp_path / "pipe.png")  # must not hang
    for path in (tmp_path, tmp_path / "pipe.png", tmp_path / "missing.png", tmp_path / "a\0b"):
        with pytest.raises(ThemeError):
            images.check_image(path)


def test_file_size_is_limited(tmp_path):
    path = tmp_path / "x.png"
    with path.open("wb") as handle:
        handle.write(png_header(10, 10))
        handle.truncate(images.MAX_FILE + 1)  # a sparse file
    with pytest.raises(ThemeError, match="larger than"):
        images.check_image(path)


def test_without_pillow(save, monkeypatch):
    path = save(flat())
    monkeypatch.setitem(__import__("sys").modules, "PIL", None)
    with pytest.raises(OnigiriError, match="Pillow"):
        images.palette(path)


# ---- copies
def exif(orientation=1):
    data = Image.Exif()
    data[0x0112] = orientation
    data[0x010F] = "SECRET-CAMERA"
    return data


@pytest.mark.parametrize("name", ["a.jpg", "a.png", "a.webp"])
def test_clean_copies_hold_nothing_but_the_picture(save, tmp_path, name):
    path = save(flat(), name, exif=exif(), **({"comment": b"SECRET-NOTE"} if name.endswith("jpg") else {}))
    path.write_bytes(path.read_bytes() + b"<?php SECRET-TAIL ?>")
    assert b"SECRET" in path.read_bytes()
    data, ending = images.clean_copy(path)
    assert b"SECRET" not in data
    assert ending == ("png" if name == "a.png" else "jpg")
    (tmp_path / "copy").write_bytes(data)
    assert images.check_image(tmp_path / "copy") == (320, 180)
    assert images.clean_copy(data)[1] == ending


def test_png_copies_drop_text_and_profiles(save):
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Comment", "SECRET")
    data, _ = images.clean_copy(save(flat(), pnginfo=info, icc_profile=b"SECRET" * 40))
    copy = Image.open(__import__("io").BytesIO(data))
    assert not copy.info
    assert copy.tobytes() == flat().tobytes(), "PNG copies are exact"


def test_turned_photos_come_out_upright(save, tmp_path, ctx):
    path = save(flat(), "turned.jpg", exif=exif(6))
    (tmp_path / "copy.jpg").write_bytes(images.clean_copy(path)[0])
    assert images.check_image(tmp_path / "copy.jpg") == (180, 320)
    assert images.check_image(images.thumbnail(ctx, path, 90)) == (90, 160)


def test_huge_png_copies_become_jpegs(save, monkeypatch):
    monkeypatch.setattr(images, "MAX_PNG", 100)
    assert images.clean_copy(save(flat()))[1] == "jpg"


# ---- thumbnails
def test_thumbnails_are_cached(ctx, save, monkeypatch):
    path = save(flat())
    small = images.thumbnail(ctx, path, 160)
    assert small.is_relative_to(ctx.own_cache) and images.check_image(small) == (160, 90)
    with monkeypatch.context() as patch:
        patch.setattr(images, "_opened", lambda source: pytest.fail("should come from the cache"))
        assert images.thumbnail(ctx, path, 160) == small
    assert images.thumbnail(ctx, path, 80) != small
    save(PICTURES["sea"]())
    os.utime(path, (1, 1))
    assert images.thumbnail(ctx, path, 160) != small, "the picture changed"


def test_thumbnails_never_grow_and_never_fail(ctx, save, tmp_path):
    assert images.check_image(images.thumbnail(ctx, save(Image.new("RGB", (10, 10))), 400)) == (10, 10)
    (tmp_path / "bad.png").write_bytes(b"nope")
    assert images.thumbnail(ctx, tmp_path / "bad.png", 100) is None
    assert images.thumbnail(ctx, tmp_path / "missing.png", 100) is None
    assert images.thumbnail(ctx, tmp_path, 100) is None


def test_old_thumbnails_go(ctx, save, monkeypatch):
    monkeypatch.setattr(images, "MAX_THUMBNAILS", 3)
    path = save(flat())
    first = images.thumbnail(ctx, path, 20)
    for age, width in enumerate(range(21, 26)):
        made = images.thumbnail(ctx, path, width)
        os.utime(first, (2e9, 2e9))  # still in use
        os.utime(made, (1e9 + age, 1e9 + age))
    left = list(first.parent.iterdir())
    assert len(left) == 3 and first in left and made in left
