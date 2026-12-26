"""Reading and writing KDL 1, the language of niri's config.

The reader follows the grammar of knuffel, the library niri uses, and is as strict as niri: `{ quit }` without a ; is an
error there and here. Every node knows where it stands in the text, so that single lines can be shown or replaced.

Text is only ever written by quote() and name(). Configs are built from Nodes, never by pasting strings together, so no
value can end its string or its block early.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from onigiri.errors import OnigiriError

MAX_SIZE = 2 * 1024 * 1024  # characters; real configs have a few thousand
MAX_DEPTH = 32  # niri itself needs six
MAX_NUMBER = 64

Plain = str | int | float | bool | None

_WS = "\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff"
_NL = "\n\r\f\x85\u2028\u2029"
_SPACE = re.compile(f"[{_WS}]+")
_NEWLINE = re.compile(f"\r\n|[{_NL}]")
_REST_OF_LINE = re.compile(f"[^{_NL}]*")
_COMMENT_EDGE = re.compile(r"/\*|\*/")
_NOT_IN_WORDS = rf"\x00-\x20\\/(){{}}<>;\[\]=,\"{_WS}{_NL}"
_WORD = re.compile(rf"[+-]?[^{_NOT_IN_WORDS}][^{_NOT_IN_WORDS}!]*|[+-]")
_NUMBER = re.compile(r"[+-]?(?:0x[0-9a-fA-F][0-9a-fA-F_]*|0o[0-7][0-7_]*|0b[01][01_]*"
                     r"|[0-9][0-9_]*(?P<point>\.[0-9][0-9_]*)?(?P<power>[eE][+-]?[0-9][0-9_]*)?)\Z")
_STARTS_NUMBER = re.compile(r"[+-]?[0-9]")
_STRING = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"', re.S)
_RAW = re.compile(r'r(#*)"')
_ESCAPE = re.compile(r"\\(u\{[0-9a-fA-F]{1,6}\}|.)", re.S)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "\\": "\\", "/": "/", '"': '"'}
_KEYWORDS = {"true": True, "false": False, "null": None}
_BARE = re.compile(r"(?:[A-Za-z_]|[+-](?![0-9]))[A-Za-z0-9_+.:-]*\Z")  # names that are safe without quotes
_UNPRINTABLE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]")
_WRITTEN = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


class KdlError(OnigiriError):
    def __init__(self, message: str, line: int = 0):
        super().__init__(f"line {line}: {message}" if line else message)
        self.reason = message
        self.line = line


@dataclass(frozen=True)
class Value:
    data: Plain
    type: str | None = None  # (type)"value"; niri has no use for them
    raw: str = ""  # numbers as they were written (0xff, 1_000), so that copying does not change them


@dataclass
class Node:
    name: str
    args: list[Value] = field(default_factory=list)
    props: dict[str, Value] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)
    type: str | None = None
    line: int = 0  # counted from 1; 0 for nodes that were not read from text
    start: int = 0  # text[start:end] is the node, without the ; or line break after it
    end: int = 0

    @property
    def values(self) -> list[Plain]:
        return [v.data for v in self.args]

    @property
    def value(self) -> Plain:
        """The first argument, or None."""
        return self.args[0].data if self.args else None

    def prop(self, key: str, default: Plain = None) -> Plain:
        return self.props[key].data if key in self.props else default

    def child(self, name: str) -> Node | None:
        return next((c for c in self.children if c.name == name), None)


# ---- reading
class _Reader:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self._breaks = [m.end() for m in re.finditer(r"\r\n|\r|\n", text)]

    def line(self, at: int) -> int:
        return bisect_right(self._breaks, at) + 1

    def fail(self, message: str, at: int | None = None) -> KdlError:
        return KdlError(message, self.line(self.pos if at is None else at))

    def match(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        """Take what the pattern matches right here. Empty matches do not count."""
        found = pattern.match(self.text, self.pos)
        if not found or found.end() == self.pos:
            return None
        self.pos = found.end()
        return found

    def take(self, literal: str) -> bool:
        if not self.text.startswith(literal, self.pos):
            return False
        self.pos += len(literal)
        return True

    # ---- what does not matter
    def long_comment(self) -> bool:
        """/* these /* can */ be nested */"""
        start = self.pos
        if not self.take("/*"):
            return False
        depth = 1
        while depth:
            edge = _COMMENT_EDGE.search(self.text, self.pos)
            if not edge:
                raise self.fail("this /* comment never ends", start)
            depth += 1 if edge.group() == "/*" else -1
            self.pos = edge.end()
        return True

    def line_comment(self) -> bool:
        if not self.take("//"):
            return False
        self.match(_REST_OF_LINE)
        return True

    def space(self) -> bool:
        """Space inside a node. A \\ at the end of a line continues the node on the next one."""
        start = self.pos
        while True:
            if self.match(_SPACE) or self.long_comment():
                continue
            if not self.text.startswith("\\", self.pos):
                return self.pos > start
            slash = self.pos
            self.pos += 1
            while self.match(_SPACE) or self.long_comment():
                pass
            comment = self.line_comment()
            if not self.match(_NEWLINE) and not comment:
                raise self.fail("a \\ outside quotes may only stand at the end of a line", slash)

    def between_nodes(self) -> None:
        while self.match(_SPACE) or self.match(_NEWLINE) or self.long_comment() or self.line_comment():
            pass

    # ---- nodes
    def nodes(self, depth: int = 0) -> list[Node]:
        found = []
        while True:
            self.between_nodes()
            if self.pos >= len(self.text) or self.text[self.pos] == "}":
                return found
            hidden = self.take("/-")
            if hidden:
                self.space()
            node = self.node(depth)
            if not hidden:
                found.append(node)

    def node(self, depth: int) -> Node:
        start = self.pos
        kind = self.type()
        node = Node(self.node_name(), type=kind, line=self.line(start), start=start)
        block = False
        while True:
            node.end = self.pos
            spaced = self.space()
            if self.ends():
                return node
            if block:
                raise self.fail(f"put a ; or a new line after the }} of {node.name}")
            hidden = self.take("/-")
            if hidden:
                self.space()
            if self.text.startswith("{", self.pos):
                children = self.block(depth, node.name)
                block = True
                if not hidden:
                    node.children = children
                continue
            if self.text.startswith("}", self.pos):
                raise self.fail(f"put a ; after {node.name} before the }}")
            if not spaced:
                raise self.fail(f"unexpected {self.text[node.end]!r}", node.end)
            key, value = self.entry()
            if hidden:
                continue
            if key is None:
                node.args.append(value)
            else:
                node.props[key] = value  # the last one counts, as in niri

    def ends(self) -> bool:
        return self.pos >= len(self.text) or self.take(";") or bool(self.match(_NEWLINE)) or self.line_comment()

    def block(self, depth: int, name: str) -> list[Node]:
        start = self.pos
        self.pos += 1
        if depth + 1 >= MAX_DEPTH:
            raise self.fail("nested too deeply", start)
        children = self.nodes(depth + 1)
        if not self.take("}"):
            raise self.fail(f"the {{ of {name} is never closed", start)
        return children

    def type(self) -> str | None:
        if not self.take("("):
            return None
        kind = self.node_name()
        if not self.take(")"):
            raise self.fail("a ) is missing here")
        return kind

    def node_name(self) -> str:
        start = self.pos
        if _RAW.match(self.text, start):
            raise self.fail("names cannot be raw text; use plain quotes")
        found = self.token()
        if isinstance(found, str):
            return found
        if not isinstance(found.data, str):
            raise self.fail("expected a name here", start)
        return found.data

    def entry(self) -> tuple[str | None, Value]:
        """An argument (None, value) or a property (key, value)."""
        start = self.pos
        kind = self.type()
        found = self.token()
        if kind is None and self.take("="):
            key = found if isinstance(found, str) else found.data
            if not isinstance(key, str):
                raise self.fail("a setting name cannot be a number or keyword", start)
            kind = self.type()
            start = self.pos
            return key, self.as_value(self.token(), kind, start)
        return None, self.as_value(found, kind, start)

    def as_value(self, found: str | Value, kind: str | None, start: int) -> Value:
        if isinstance(found, str):
            raise self.fail(f'text needs double quotes: "{found[:40]}"', start)
        return Value(found.data, kind, found.raw) if kind else found

    def token(self) -> str | Value:
        """A bare word as str, everything else as Value."""
        start = self.pos
        if self.text.startswith('"', start):
            found = self.match(_STRING)
            if not found:
                raise self.fail("this text has no closing quote")
            return Value(self.unescape(found.group(1), start))
        raw = self.match(_RAW)
        if raw:
            closing = '"' + raw.group(1)
            end = self.text.find(closing, self.pos)
            if end < 0:
                raise self.fail(f"this raw text has no closing {closing}", start)
            text = self.text[self.pos:end]
            self.pos = end + len(closing)
            return Value(text)
        word = self.match(_WORD)
        if not word:
            raise self.fail(f"unexpected {self.text[start]!r}" if start < len(self.text) else "something is missing at the end")
        text = word.group()
        if text in _KEYWORDS:
            return Value(_KEYWORDS[text])
        return self.number(text, start) if _STARTS_NUMBER.match(text) else text

    def number(self, text: str, start: int) -> Value:
        found = _NUMBER.match(text) if len(text) <= MAX_NUMBER else None
        if not found:
            raise self.fail(f"{text[:40]} is not a number (text needs double quotes)", start)
        if found["point"] or found["power"]:
            return Value(float(text.replace("_", "")), raw=text)
        digits = text.replace("_", "")
        base = {"x": 16, "o": 8, "b": 2}.get(digits.lstrip("+-")[1:2], 10)
        return Value(int(digits, base), raw=text)

    def unescape(self, text: str, start: int) -> str:
        def replace(found: re.Match[str]) -> str:
            code = found.group(1)
            if len(code) > 1:
                number = int(code[2:-1], 16)
                if number > 0x10FFFF or 0xD800 <= number <= 0xDFFF:
                    raise self.fail(f"\\{code} is not a character", start)
                return chr(number)
            if code not in _ESCAPES:
                raise self.fail(f"\\{code} means nothing here; write \\\\ for a backslash", start)
            return _ESCAPES[code]

        return _ESCAPE.sub(replace, text) if "\\" in text else text


def parse(text: str) -> list[Node]:
    """The nodes of a document, or KdlError with the line number."""
    if len(text) > MAX_SIZE:
        raise KdlError("far too large for a config file")
    bad = re.search("[\ud800-\udfff]", text)
    if bad:
        raise KdlError("not valid text", text.count("\n", 0, bad.start()) + 1)
    reader = _Reader(text)
    nodes = reader.nodes()
    if reader.pos < len(text):
        raise reader.fail("a } without a { before it")
    return nodes


# ---- writing
def quote(text: str) -> str:
    """The text as a KDL string. Invisible characters are spelled out, so nothing can hide in a config."""
    if any("\ud800" <= ch <= "\udfff" for ch in text):
        raise KdlError("not valid text")
    text = re.sub(r'["\\\n\r\t]', lambda m: _WRITTEN[m.group()], text)
    return '"' + _UNPRINTABLE.sub(lambda m: f"\\u{{{ord(m.group()):x}}}", text) + '"'


def name(text: str) -> str:
    """A node or property name, in quotes only where they are needed."""
    return text if _BARE.match(text) and text not in _KEYWORDS else quote(text)


def _value(value: Value) -> str:
    kind = f"({name(value.type)})" if value.type is not None else ""
    data = value.data
    if data is None or isinstance(data, bool):
        return kind + {None: "null", True: "true", False: "false"}[data]
    if isinstance(data, str):
        return kind + quote(data)
    if value.raw:
        return kind + value.raw
    if data != data or data in (float("inf"), float("-inf")):
        raise KdlError(f"{data} is not a number a config can hold")
    return kind + repr(data)  # 1.0 stays 1.0: niri takes no whole numbers for some settings, such as opacity


def make(name: str, *args: Plain, props: Mapping[str, Plain] | None = None, children: Iterable[Node] = ()) -> Node:
    """A new node from plain values."""
    return Node(name, [Value(a) for a in args], {k: Value(v) for k, v in (props or {}).items()}, list(children))


def _head(node: Node) -> str:
    kind = f"({name(node.type)})" if node.type is not None else ""
    parts = [kind + name(node.name), *map(_value, node.args), *(f"{name(k)}={_value(v)}" for k, v in node.props.items())]
    return " ".join(parts)


def inline(node: Node) -> str:
    """On one line, without a ; at the end: Mod+Q repeat=false { close-window; }"""
    if not node.children:
        return _head(node)
    return f"{_head(node)} {{ {' '.join(inline(c) + ';' for c in node.children)} }}"


def dump(node: Node, indent: int = 0) -> str:
    """On as many lines as it takes, with a blank line around inner blocks. Ends with a line break."""
    pad = " " * 4 * indent
    if not node.children:
        return f"{pad}{_head(node)}\n"
    lines = [f"{pad}{_head(node)} {{\n"]
    before: Node | None = None
    for child in node.children:
        if before and (child.children or before.children):
            lines.append("\n")
        lines.append(dump(child, indent + 1))
        before = child
    return "".join(lines) + f"{pad}}}\n"
