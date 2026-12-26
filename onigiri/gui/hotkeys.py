"""What the hotkeys page needs to know, without GTK: commands and actions, key presses and combinations, steps back."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from onigiri import fsio, kdl, keys
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError
from onigiri.keys import Bind
from onigiri.theme import Theme

_QUOTED = re.compile(r"'[^']*'|\"[^\"$`]*\"|\\.")
_SHELL = re.compile(r"[|&;<>$`*?(){}\n]|(^|\s)~|^\s*\w+=")
_CAPS = {"Return": "Enter", "Escape": "Esc", "Page_Up": "Page up", "Page_Down": "Page down", "space": "Space", "comma": ",",
         "period": ".", "minus": "-", "equal": "=", "slash": "/", "backslash": "\\", "semicolon": ";", "apostrophe": "'",
         "grave": "`", "bracketleft": "[", "bracketright": "]", "Left": "←", "Right": "→", "Up": "↑", "Down": "↓",
         "ISO_Level3_Shift": "AltGr", "Print": "Print screen", "XF86AudioRaiseVolume": "Volume up",
         "XF86AudioLowerVolume": "Volume down", "XF86AudioMute": "Mute", "XF86AudioMicMute": "Microphone mute",
         "XF86AudioPlay": "Play", "XF86AudioNext": "Next track", "XF86AudioPrev": "Previous track",
         "XF86MonBrightnessUp": "Brighter", "XF86MonBrightnessDown": "Darker", "Alt": "Alt", "Ctrl": "Ctrl", "Shift": "Shift",
         "Super": "Super", "Control": "Ctrl"}
_CAPS = {key.lower(): words for key, words in _CAPS.items()}  # niri does not mind the case of names
ARGUMENTS = {"workspace": "Workspace, by number or name", "index": "Which one, counted from 1",
             "number": "Which one, counted from 1",
             "size": "Size, like 50%, +10% or 800", "text": "Name", "text?": "Screen, or nothing for this one",
             "layout": "next, prev, or a number from 0", "display": "normal or tabbed"}


# ---- everything there is
@dataclass(frozen=True)
class Hotkeys:
    binds: list[Bind]
    warnings: list[str]
    mod: str
    below: frozenset[str]  # keys that the niri config or the theme has something for, also when yours wins
    waiting: bool  # yours or the theme's are not in niri's config yet


def read(ctx: Ctx, shown: Theme, used: Theme | None) -> Hotkeys:
    """shown: the theme that is open. used: the one on the desktop, which decides whether something waits to be applied."""
    niri = keys.NiriConfig(ctx)
    binds = keys.effective_binds(ctx, shown)
    below = {keys.normalize_combo(c, niri.mod) for c in [*(b.combo for b in niri.binds()), *keys.theme_binds(shown)]}
    return Hotkeys(binds, keys.warnings(ctx, binds), niri.mod, frozenset(below), waiting(ctx, used))


def waiting(ctx: Ctx, theme: Theme | None) -> bool:
    """Would applying change any hotkey?"""
    wanted = {keys.to_kdl(bind) for bind in keys.overrides(ctx, theme)}
    data = fsio.read_bytes(keys.on_disk(keys.own_file(ctx)))
    try:
        nodes = kdl.parse(data.decode("utf-8", "replace")) if data else []
    except kdl.KdlError:
        return True
    return wanted != {kdl.inline(bind) for node in nodes if node.name == "binds" for bind in node.children}


def matches(bind: Bind, text: str, mod: str) -> bool:
    """Every word has to be somewhere: in the keys, in what it does, or in who set it."""
    words = f"{bind.combo} {' '.join(caps(bind.combo, mod))} {bind.title} {bind.action} {bind.origin}".lower()
    return all(word in words for word in text.lower().replace("+", " ").split())


# ---- keys
def caps(combo: str, mod: str = "Super") -> list[str]:
    """What stands on the keys: Mod+Shift+Return -> Super, Shift, Enter."""
    return [_cap(mod if part == "Mod" else part) for part in combo.split("+")]


def _cap(key: str) -> str:
    known = _CAPS.get(key.lower())
    if known:
        return known
    if len(key) == 1:
        return key.upper()
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key.removeprefix("XF86")).replace("_", " ")
    return text[:1].upper() + text[1:].lower() if " " in text else text


def pressed(symbols: Iterable[tuple[int, int, int, str]], layout: int, held: Sequence[str], mod: str) -> str:
    """The combination for a key press. symbols: (layout, level, value, name) of everything that is on the key.

    niri compares the letter on the key without Shift, and if that is not a latin one, the latin one of another layout.
    """
    plain = {group: (value, name) for group, level, value, name in symbols if level == 0 and name}
    here = plain.get(layout) or next(iter(plain.values()), (0, ""))
    latin = [here, *plain.values()]
    name = next((name for value, name in latin if value < 0x100 or value >= 0xFD00), here[1])
    return "+".join([*("Mod" if m == mod else m for m in held), name]) if name else ""


# ---- actions
def action_for(command: str) -> str:
    """The action that runs a command line. A shell is only used if the command needs one."""
    text = command.strip()
    if not text:
        raise ThemeError("say which program to run")
    if _SHELL.search(_QUOTED.sub("", text)):
        return keys.check_action(kdl.inline(kdl.make("spawn-sh", text)))
    try:
        parts = shlex.split(text)
    except ValueError:
        raise ThemeError("there is a quote that is not closed") from None
    return keys.check_action(kdl.inline(kdl.make("spawn", *parts)))


def command_of(action: str) -> str | None:
    """The command line of an action that runs one, else None."""
    node = _node(action)
    if not node or node.name not in ("spawn", "spawn-sh") or not node.values:
        return None
    return str(node.value) if node.name == "spawn-sh" else shlex.join(map(str, node.values))


def program_of(action: str) -> str:
    """The program itself, to see whether it is installed. Empty if a shell decides that."""
    node = _node(action)
    return str(node.value) if node and node.name == "spawn" and node.values else ""


def niri_action(name: str, argument: str, before: str = "") -> str:
    """An action with what was typed behind it. Details such as show-pointer=false are kept from the action before."""
    kind = keys.ACTIONS[name].args
    text = argument.strip()
    values: list[kdl.Plain] = []
    if kind and text:
        values = [int(text) if text.isdecimal() and kind in ("index", "number", "workspace") else text]
    old = _node(before)
    props = {k: v.data for k, v in old.props.items()} if old and old.name == name else {}
    return keys.check_action(kdl.inline(kdl.make(name, *values, props=props)))


def parts_of(action: str) -> tuple[str, str]:
    """(name, argument) of an action."""
    node = _node(action)
    return (node.name, " ".join(map(str, node.values))) if node else ("", "")


def _node(action: str) -> kdl.Node | None:
    try:
        nodes = kdl.parse(action) if action != keys.DISABLED else []
    except OnigiriError:
        return None
    return nodes[0] if len(nodes) == 1 else None


def label(name: str) -> str:
    """The action in the picker: its argument is asked for afterwards."""
    return keys.ACTIONS[name].label.replace("{}", "…")


# ---- your own hotkeys
def change(ctx: Ctx, wanted: Mapping[str, str | None]) -> dict[str, str | None]:
    """Set some of your hotkeys, or forget them (None). Returns what brings them back to how they are now."""
    for combo, action in wanted.items():
        keys.check_combo(combo)
        if action is not None:
            keys.check_action(action)
    store, mod = keys.KeyStore(ctx), keys.NiriConfig(ctx).mod
    now = {keys.normalize_combo(combo, mod): (combo, action) for combo, action in store.load().items()}
    back: dict[str, str | None] = {}
    for combo in wanted:
        name, action = now.get(keys.normalize_combo(combo, mod), (combo, None))
        back[name] = action
    for combo, action in wanted.items():
        store.unset(combo) if action is None else store.set(combo, action)
    return back
