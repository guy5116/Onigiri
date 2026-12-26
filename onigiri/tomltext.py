"""TOML as text: change single values in a file that a person edits too, and leave the rest as they wrote it.

tomllib only reads. Writing a file anew from what it read would lose comments, the order of lines and every setting that
Onigiri does not know.
"""

from __future__ import annotations

import copy
import json
import re
import tomllib
from collections.abc import Iterator, Mapping
from typing import Any

Key = tuple[str, ...]  # ("colors", "accent")


def _skip_string(text: str, i: int) -> int:
    """The position after the string that starts at i, or the end of the text if nothing closes it."""
    quote = text[i] * 3 if text.startswith(text[i] * 3, i) else text[i]
    i += len(quote)
    while i < len(text) and not text.startswith(quote, i):
        i += 2 if quote[0] == '"' and text[i] == "\\" else 1
    i += len(quote)
    while len(quote) == 3 and text.startswith(quote[0], i):  # """a"""" ends with a quote of its own
        i += 1
    return i


def tokens(text: str, i: int = 0) -> Iterator[tuple[int, int]]:
    """Start and end of every piece of TOML from i on. Strings are one piece, comments and spaces are left out."""
    while i < len(text):
        if text[i] in "\"'":
            start, i = i, _skip_string(text, i)
            yield start, i
        elif text[i] == "#":
            i = text.find("\n", i) if text.find("\n", i) >= 0 else len(text)
        else:
            if text[i] not in " \t\r":
                yield i, i + 1
            i += 1


def _comments(text: str) -> list[str]:
    """All comments between the pieces of a value."""
    ends = [0, *(end for _, end in tokens(text))]
    gaps = [text[end:start].strip() for end, (start, _) in zip(ends, tokens(text))]
    return [gap for gap in gaps if gap]


def statements(text: str) -> Iterator[tuple[int, int]]:
    """The lines of a valid file, those that belong together (arrays over several lines) as one."""
    start = 0
    while start < len(text):
        depth, end = 0, len(text)
        for a, b in tokens(text, start):
            if text[a:b] in ("[", "{"):
                depth += 1
            elif text[a:b] in ("]", "}"):
                depth -= 1
            elif text[a] == "\n" and not depth:
                end = b
                break
        yield start, end
        start = end


def parses(text: str) -> bool:
    try:
        tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError):
        return False
    return True


def key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else value(name)


def value(data: Any) -> str:
    if isinstance(data, str):
        if re.search(r'["\\]', data) and "'" not in data and data.isprintable():
            return f"'{data}'"  # 'spawn "kitty"' reads better with no backslashes
        return json.dumps(data, ensure_ascii=False).replace("\x7f", "\\u007f")  # JSON's escapes are valid TOML
    if isinstance(data, bool):
        return "true" if data else "false"
    if isinstance(data, (list, tuple)):
        return "[" + ", ".join(map(value, data)) + "]"
    if isinstance(data, dict):
        return "{ " + ", ".join(f"{key(k)} = {value(v)}" for k, v in data.items()) + " }"
    return str(data)


def _first(tree: dict[str, Any], depth: int = 99) -> Key:
    """The names of the first entry, down to its value: {"a": {"b": 1}} -> ("a", "b")."""
    names: list[str] = []
    while isinstance(tree, dict) and tree and len(names) < depth:
        names.append(next(iter(tree)))
        tree = tree[names[-1]]
    return tuple(names)


def _changed(tree: dict[str, Any], changes: Mapping[Key, Any]) -> dict[str, Any]:
    tree = copy.deepcopy(tree)
    for (*tables, name), new in changes.items():
        inner = tree
        for table in tables:
            inner = inner.setdefault(table, {})
            if not isinstance(inner, dict):
                raise ValueError(f"{table} is not a table")
        if new is None:
            inner.pop(name, None)
        else:
            inner[name] = list(new) if isinstance(new, tuple) else new
    return tree


def edit(text: str, changes: Mapping[Key, Any]) -> str:
    """The text with these values set; None takes a line out. ValueError if it is written in a way that does not allow it."""
    wanted = _changed(tomllib.loads(text), changes)
    line_end = "\r\n" if "\r\n" in text else "\n"
    if text and not text.endswith("\n"):
        text += line_end
    left = dict(changes)
    pieces = [""]
    table: Key | None = ()
    last: dict[Key | None, int] = {(): 0}  # the piece after which the next line of a table goes
    for start, end in statements(text):
        piece = text[start:end]
        tree = tomllib.loads(piece)
        if piece.lstrip().startswith("["):
            table = None if piece.lstrip().startswith("[[") else _first(tree)
        elif tree:
            equals = next(a for a, _ in tokens(piece) if piece[a] == "=")
            dots = sum(piece[a] == "." for a, _ in tokens(piece[:equals]))
            name = None if table is None else (*table, *_first(tree, dots + 1))
            if name in left:
                new = left.pop(name)
                parts = [(a, b) for a, b in tokens(piece, equals + 1) if piece[a] != "\n"]
                a, b = parts[0][0], parts[-1][1]
                notes = "".join(note + line_end for note in _comments(piece[a:b]))  # those inside a list go above it
                piece = "" if new is None else notes + piece[:a] + value(new) + piece[b:]
        if tree:
            last[table] = len(pieces)
        pieces.append(piece)

    for (*tables, name), new in left.items():
        if new is None:
            continue
        table = tuple(tables)
        if table not in last:
            pieces.append(f"{line_end if any(pieces) else ''}[{'.'.join(map(key, table))}]{line_end}")
            last[table] = len(pieces) - 1
        at = last[table]
        pieces[at] += f"{key(name)} = {value(new)}{line_end}"
    done = "".join(pieces)
    if tomllib.loads(done) != wanted:
        raise ValueError("this file cannot be edited line by line")
    return done
