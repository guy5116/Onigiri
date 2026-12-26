"""The KDL reader agrees with niri's, survives hostile input, and what it writes means what was meant."""

import random
import shutil
import subprocess
import time

import pytest

from onigiri import kdl
from onigiri.kdl import KdlError, inline, make, parse


def shape(node):
    """A node without its place in the text."""
    return (node.name, node.type, [(v.data, v.type) for v in node.args], {k: (v.data, v.type) for k, v in node.props.items()},
            [shape(c) for c in node.children])


def only(text):
    [node] = parse(text)
    return node


def test_a_whole_node():
    node = only('match (re)r#"^a"b$"# 2 at-startup=true name="x" {\n  child 0.5; other null\n}')
    assert node.name == "match"
    assert node.values == ['^a"b$', 2]
    assert node.args[0].type == "re"
    assert node.prop("at-startup") is True and node.prop("name") == "x" and node.prop("nope", 7) == 7
    assert [c.name for c in node.children] == ["child", "other"]
    assert node.child("child").value == 0.5 and node.child("other").values == [None] and node.child("nope") is None


@pytest.mark.parametrize("text, value", [
    ("0xff", 255), ("0b101", 5), ("0o17", 15), ("1_000", 1000), ("-12", -12), ("+3", 3), ("1.5", 1.5), ("-2e3", -2000.0),
    ("true", True), ("false", False), ("null", None), (r'"a\"\\\/\n\t\u{e9}"', 'a"\\/\n\té'), ('r"\\d"', "\\d"),
    ('r##"a"#b"##', 'a"#b'), ('""', ""), ('"two\nlines"', "two\nlines"),
])
def test_values(text, value):
    found = only(f"x {text}").value
    assert found == value and type(found) is type(value)


def test_comments():
    text = """
    // line
    a 1 /* in /* nested */ side */ 2 // end
    /- gone 1 { deeper; }
    b /- "gone" "stays" /-key=1 other=2 /- { gone; }
    c \\   // goes on
      3 \\
      4
    /-/* x */ gone
    """
    a, b, c = parse(text)
    assert a.values == [1, 2]
    assert b.values == ["stays"] and list(b.props) == ["other"] and not b.children
    assert c.values == [3, 4]


def test_places():
    text = 'one 1\n\n  two { three "x" ; }\r\nfour // hm\n'
    one, two, four = parse(text)
    three = two.children[0]
    assert [n.line for n in (one, two, three, four)] == [1, 3, 3, 4]
    assert [text[n.start:n.end] for n in (one, two, three, four)] == ["one 1", 'two { three "x" ; }', 'three "x"', "four"]


@pytest.mark.parametrize("text, line, hint", [
    ("a {\n b { quit }\n}", 2, "put a ;"),
    ("a {\n b\n", 1, "never closed"),
    ("a\n}\n", 2, "without a {"),
    ("a;\n;", 2, "unexpected ';'"),
    ('a "x\n\n', 1, "closing quote"),
    ('a\nb r#"x"', 2, "closing"),
    ("a /* /* */", 1, "never ends"),
    ("a kitty", 1, "double quotes"),
    ("a\na 12px", 2, "not a number"),
    ("a \\ b", 1, "end of a line"),
    ('a "\\q"', 1, "means nothing"),
    ('a "\\u{d800}"', 1, "not a character"),
    ('a "\\u{110000}"', 1, "not a character"),
    ('a"b"', 1, "unexpected"),
    ("1 2", 1, "a name"),
    ("a true=1", 1, "keyword"),
    ("a { } b", 1, "after the }"),
    ("a (x", 1, ")"),
    ("a k=", 1, "missing at the end"),
    ("a \udc80", 1, "not valid text"),
])
def test_errors_name_the_line(text, line, hint):
    with pytest.raises(KdlError) as error:
        parse(text)
    assert error.value.line == line
    assert hint in error.value.message


@pytest.mark.parametrize("text", [
    "a { " * 100_000, "/*" * 500_000, "a " + "/-" * 200_000, "(" * 100_000, "a " + "9" * 1_000_000, "\\" * 100_000,
    "a " + "1 " * 100_000, 'a "' + "\\" * 1_000_001, "r" + "#" * 1_000_000, "x" * (kdl.MAX_SIZE + 1), "a\n" * 100_000,
    'a r#"' + '"' * 500_000, "a " + "\\\n" * 300_000, "-" * 500_000,
], ids=range(14))
def test_hostile_input_ends_quickly(text):
    start = time.monotonic()
    try:
        parse(text)
    except KdlError:
        pass
    assert time.monotonic() - start < 8


def test_writing_is_reading_backwards():
    node = make("a b", "x\"; } evil {", 'back\\slash "', None, True, 3, 0.25, 12.0, "line\nbreak\u2028\x00\x7f\u202e",
                props={"k y": "v", "n": -1},
                children=[make("true"), make("Mod+Shift+1", children=[make("spawn", "sh")]), make("-5"), make("")])
    assert shape(only(kdl.dump(node))) == shape(only(inline(node))) == shape(node)
    assert "\n" not in inline(node)
    assert "\u202e" not in inline(node) and "\u2028" not in inline(node)


def test_numbers_are_copied_as_written():
    assert inline(only("a 0xff 1_000 1.0 (px)3 k=1e3")) == "a 0xff 1_000 1.0 (px)3 k=1e3"
    assert inline(make("a", 1.0, 1, 0.25)) == "a 1.0 1 0.25", "niri does not take opacity 1"
    with pytest.raises(KdlError):
        inline(make("a", float("inf")))


def test_dump_looks_hand_made():
    node = make("layout", children=[make("gaps", 4), make("border", children=[make("on"), make("width", 2)]), make("struts")])
    assert kdl.dump(node) == ("layout {\n    gaps 4\n\n    border {\n        on\n        width 2\n    }\n\n    struts\n}\n")


PIECES = ['a', 'b-c', '"s"', '"\\u{41}"', 'r#"r"x"#', '{', '}', '{ x; }', ';', '\n', '\r\n', ' ', ' ', ' ', '//c\n', '/* c */', '/-',
          '\\\n', '1', '-1', '0x1f', '1.5', '1e3', 'true', 'null', 'k=1', 'k="v"', '(t)', '=', '\u00a0', '\f', '+', '-', '/*', '\\',
          '!', '-5x', '1.', '""']


def test_random_text_never_crashes_and_survives_a_round_trip():
    dice = random.Random(7)
    accepted = 0
    for _ in range(20_000):
        text = "".join(dice.choice(PIECES) for _ in range(dice.randint(1, 9)))
        try:
            nodes = parse(text)
        except KdlError:
            continue
        accepted += 1
        assert [shape(n) for n in parse("".join(map(kdl.dump, nodes)))] == [shape(n) for n in nodes], text
        assert [shape(n) for n in parse(";".join(map(inline, nodes)))] == [shape(n) for n in nodes], text
    assert accepted > 1000


@pytest.mark.skipif(not shutil.which("niri"), reason="niri is not installed")
def test_same_verdict_as_niri(tmp_path):
    """Syntax errors come from niri's KDL library. Complaints about unknown nodes mean that the syntax was fine."""
    dice = random.Random(3)
    for _ in range(150):
        text = "".join(dice.choice(PIECES) for _ in range(dice.randint(1, 8)))
        (tmp_path / "c.kdl").write_bytes(text.encode())
        done = subprocess.run(["niri", "validate", "-c", tmp_path / "c.kdl"], capture_output=True, text=True)
        wrong = any(f"× {start}" in done.stderr for start in ("found", "unexpected end", "unexpected number",
                                                              "unexpected keyword",
                                                              "unexpected identifier", "identifiers cannot",
                                                              "numbers cannot", "unclosed"))
        try:
            parse(text)
            ours = False
        except KdlError:
            ours = True
        assert ours == wrong, f"{text!r}: {done.stderr}"
