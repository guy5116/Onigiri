import pytest

from onigiri import color as c


@pytest.mark.parametrize("text, want", [("#ABC", "#aabbcc"), ("abc", "#aabbcc"), (" #A1b2C3 ", "#a1b2c3")])
def test_normalize(text, want):
    assert c.normalize(text) == want


@pytest.mark.parametrize("text", ["", "#12", "#12345g", "red", "#1234567", None, 5, "#fff\n#000"])
def test_normalize_rejects(text):
    with pytest.raises(ValueError):
        c.normalize(text)


@pytest.mark.parametrize("color", ["#000000", "#ffffff", "#e46767", "#0000ff", "#00ff00", "#123456"])
def test_round_trips(color):
    assert c.from_oklab(*c.oklab(color)) == color
    assert c.from_oklch(*c.oklch(color)) == color


def test_mix_ends_and_middle():
    assert c.mix("#000000", "#ffffff", 0) == "#000000"
    assert c.mix("#000000", "#ffffff", 1) == "#ffffff"
    assert c.mix("#000000", "#ffffff", 0.5) == "#636363"  # perceptual middle, darker than #808080


def test_out_of_gamut_keeps_hue():
    vivid = c.from_oklch(0.7, 0.4, 150)
    assert abs(c.oklch(vivid)[2] - 150) < 3


def test_contrast():
    assert round(c.contrast("#000", "#fff"), 1) == 21
    assert c.contrast("#777", "#777") == 1


@pytest.mark.parametrize("background", ["#0a0a0a", "#ffffff", "#808080", "#1e1e2e", "#fdf6e3"])
@pytest.mark.parametrize("color", ["#e46767", "#0000ff", "#ffff00", "#101010", "#f0f0f0"])
def test_ensure_contrast(color, background):
    assert c.contrast(c.ensure_contrast(color, background, 4.5), background) >= 4.45


def test_escapes():
    assert c.sgr("#e46767") == "38;2;228;103;103"
    assert c.sgr("#000000", background=True) == "48;2;0;0;0"
    assert c.with_alpha("#ffffff", 0.5) == "#ffffff80"


def test_text_on():
    assert c.text_on("#e46767", "#101014") == "#101014"
    assert c.text_on("#e46767", "#101014", "#ffffff") == "#101014"
    nearly = c.text_on("#e46767", "#d06060", "#3a2a35")  # a little darker, but not black
    assert c.contrast(nearly, "#e46767") >= 4.5 and c.contrast(nearly, "#3a2a35") < 1.6


def test_there_always_is_a_readable_colour():
    for grey in range(256):
        ground = c.from_rgb(grey, grey, grey)
        assert c.contrast(c.readable_on(ground), ground) >= 4.5
        assert c.contrast(c.ensure_contrast("#6b929a", ground), ground) >= 4.5


def test_ensure_contrast_takes_the_shorter_way():
    """On a colour in the middle, light text that is nearly readable becomes a little lighter, not black."""
    assert c.oklch(c.ensure_contrast("#f0e0e0", "#8a6a6a"))[0] > 0.9


def test_fit_looks_on_until_a_colour_suits_all_grounds():
    grounds = "#7786d7", "#0eb1cd", "#6370b5"  # the nearest one for each of them is not readable on the last
    assert all(c.contrast(c.fit("#27972b", *grounds), ground) >= 4.5 for ground in grounds)
    assert c.fit("#777777", "#000000", "#ffffff") == c.ensure_contrast("#777777", "#000000")  # nothing can be read on both
