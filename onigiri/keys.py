"""Hotkeys: reading them from niri's config, checking new ones, and working out who wins.

Three layers, the later one wins: your niri config, the theme, and your own overrides in ~/.config/onigiri/keys.toml.

What niri does with two binds for one key (26.04, niri-config/src/lib.rs and src/input/mod.rs):
  * A later include replaces an earlier bind only if both name the same key with the same modifiers. Order and letter
    case do not matter, but Mod+Q and Super+Q count as two different binds.
  * When a key is pressed, the first match wins. So a Super+Q of ours behind the Mod+Q of your config would never run.
    Overrides are therefore written with the modifiers your config uses, and for all of its spellings if it has several.
  * A bind must have an action. `spawn` without a program is allowed and returns at once without starting anything; that
    is how a key is turned off. The key is still caught by niri, apps do not get to see it.
"""

from __future__ import annotations

import ctypes
import difflib
import html
import os
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from onigiri import fsio, kdl, tomltext
from onigiri.errors import OnigiriError, ThemeError
from onigiri.stage import count, visible

if TYPE_CHECKING:
    from onigiri.ctx import Ctx
    from onigiri.theme import Theme

DISABLED = "off"  # in themes and keys.toml; in niri's config it becomes a spawn without a program
OWN_FILE = "onigiri.kdl"
MAX_BINDS = 500
MAX_ACTION = 4096
MAX_LEVELS = 10  # niri's own limit for includes in includes
MAX_FILES = 200


@dataclass(frozen=True)
class Bind:
    combo: str  # as written, "Mod+Shift+Return"
    action: str  # KDL text of the action, 'spawn "kitty"' or 'focus-workspace 1' (no trailing ;), or DISABLED
    title: str  # hotkey-overlay-title, or a readable form of the action
    origin: str  # "config", "theme" or "you"
    source: str = ""  # "~/.config/niri/cfg/keybinds.kdl:12" for origin "config"
    replaces: str = ""  # the action that the config has for this combo, if overridden
    options: tuple[tuple[str, kdl.Plain], ...] = ()  # repeat, cooldown-ms, allow-when-locked, allow-inhibiting, title


# ---- actions
@dataclass(frozen=True)
class Action:
    name: str
    args: str  # one of the kinds in _check_args, or "" for none
    props: dict[str, str]  # name -> "bool" or "ms"
    label: str  # what it does; {} stands for the argument


# Everything that may stand in a bind in niri 26.04 (niri-config/src/binds.rs): name, argument, properties, label.
# Of these, only spawn and spawn-sh start programs.
_ACTIONS = """
spawn                                  words      -                Run {}
spawn-sh                               text       -                Run {}
close-window                           -          -                Close the window
show-hotkey-overlay                    -          -                Show the important hotkeys
toggle-overview                        -          -                Open or close the overview
open-overview                          -          -                Open the overview
close-overview                         -          -                Close the overview
quit                                   -          skip-confirmation:bool  Quit niri
suspend                                -          -                Suspend the computer
power-off-monitors                     -          -                Turn the screens off
power-on-monitors                      -          -                Turn the screens on
toggle-keyboard-shortcuts-inhibit      -          -                Give the hotkeys back when an app has grabbed them
switch-layout                          layout     -                Keyboard layout: {}
screenshot                             -          show-pointer:bool  Take a screenshot
screenshot-screen                      -          write-to-disk:bool,show-pointer:bool  Take a screenshot of the screen
screenshot-window                      -          write-to-disk:bool,show-pointer:bool  Take a screenshot of the window
do-screen-transition                   -          delay-ms:ms      Fade the screen to its new contents
fullscreen-window                      -          -                Fullscreen on or off
toggle-windowed-fullscreen             -          -                Fullscreen inside the window on or off
maximize-column                        -          -                Maximize the column
maximize-window-to-edges               -          -                Maximize the window up to the screen edges
expand-column-to-available-width       -          -                Widen the column into the free space
center-column                          -          -                Center the column
center-window                          -          -                Center the window
center-visible-columns                 -          -                Center all visible columns
toggle-window-floating                 -          -                Float the window, or put it back
move-window-to-floating                -          -                Float the window
move-window-to-tiling                  -          -                Put the window back among the columns
focus-floating                         -          -                Go to the floating windows
focus-tiling                           -          -                Go to the columns
switch-focus-between-floating-and-tiling  -       -                Switch between floating windows and columns
toggle-window-rule-opacity             -          -                Window opacity on or off
toggle-column-tabbed-display           -          -                Tabs in this column on or off
set-column-display                     display    -                Show the column as {}
set-column-width                       size       -                Column width {}
set-window-width                       size       -                Window width {}
set-window-height                      size       -                Window height {}
reset-window-height                    -          -                Window height back to automatic
switch-preset-column-width             -          -                Next column width
switch-preset-column-width-back        -          -                Previous column width
switch-preset-window-width             -          -                Next window width
switch-preset-window-width-back        -          -                Previous window width
switch-preset-window-height            -          -                Next window height
switch-preset-window-height-back       -          -                Previous window height
focus-window-previous                  -          -                Go to the window used before
focus-window-in-column                 index      -                Go to window {} of the column
focus-window-up                        -          -                Go to the window above
focus-window-down                      -          -                Go to the window below
focus-window-top                       -          -                Go to the top window
focus-window-bottom                    -          -                Go to the bottom window
focus-window-down-or-top               -          -                Go to the window below, or the top one
focus-window-up-or-bottom              -          -                Go to the window above, or the bottom one
focus-window-down-or-column-left       -          -                Go to the window below, or left
focus-window-down-or-column-right      -          -                Go to the window below, or right
focus-window-up-or-column-left         -          -                Go to the window above, or left
focus-window-up-or-column-right        -          -                Go to the window above, or right
focus-window-or-workspace-up           -          -                Go to the window or workspace above
focus-window-or-workspace-down         -          -                Go to the window or workspace below
focus-window-or-monitor-up             -          -                Go to the window or screen above
focus-window-or-monitor-down           -          -                Go to the window or screen below
focus-column                           number     -                Go to column {}
focus-column-left                      -          -                Go to the column on the left
focus-column-right                     -          -                Go to the column on the right
focus-column-first                     -          -                Go to the first column
focus-column-last                      -          -                Go to the last column
focus-column-right-or-first            -          -                Go right, or back to the first column
focus-column-left-or-last              -          -                Go left, or on to the last column
focus-column-or-monitor-left           -          -                Go to the column or screen on the left
focus-column-or-monitor-right          -          -                Go to the column or screen on the right
focus-workspace                        workspace  -                Go to workspace {}
focus-workspace-up                     -          -                Go to the workspace above
focus-workspace-down                   -          -                Go to the workspace below
focus-workspace-previous               -          -                Go to the workspace used before
focus-monitor                          text       -                Go to screen {}
focus-monitor-left                     -          -                Go to the screen on the left
focus-monitor-right                    -          -                Go to the screen on the right
focus-monitor-up                       -          -                Go to the screen above
focus-monitor-down                     -          -                Go to the screen below
focus-monitor-previous                 -          -                Go to the previous screen
focus-monitor-next                     -          -                Go to the next screen
move-window-up                         -          -                Move the window up
move-window-down                       -          -                Move the window down
move-window-up-or-to-workspace-up      -          -                Move the window up, or to the workspace above
move-window-down-or-to-workspace-down  -          -                Move the window down, or to the workspace below
consume-or-expel-window-left           -          -                Move the window into or out of the column on the left
consume-or-expel-window-right          -          -                Move the window into or out of the column on the right
consume-window-into-column             -          -                Pull the next window into this column
expel-window-from-column               -          -                Push the bottom window out of the column
swap-window-left                       -          -                Swap with the window on the left
swap-window-right                      -          -                Swap with the window on the right
move-window-to-workspace               workspace  focus:bool       Move the window to workspace {}
move-window-to-workspace-up            -          focus:bool       Move the window to the workspace above
move-window-to-workspace-down          -          focus:bool       Move the window to the workspace below
move-window-to-monitor                 text       -                Move the window to screen {}
move-window-to-monitor-left            -          -                Move the window to the screen on the left
move-window-to-monitor-right           -          -                Move the window to the screen on the right
move-window-to-monitor-up              -          -                Move the window to the screen above
move-window-to-monitor-down            -          -                Move the window to the screen below
move-window-to-monitor-previous        -          -                Move the window to the previous screen
move-window-to-monitor-next            -          -                Move the window to the next screen
move-column-left                       -          -                Move the column left
move-column-right                      -          -                Move the column right
move-column-to-first                   -          -                Move the column to the start
move-column-to-last                    -          -                Move the column to the end
move-column-to-index                   number     -                Move the column to position {}
move-column-left-or-to-monitor-left    -          -                Move the column left, or to the screen on the left
move-column-right-or-to-monitor-right  -          -                Move the column right, or to the screen on the right
move-column-to-workspace               workspace  focus:bool       Move the column to workspace {}
move-column-to-workspace-up            -          focus:bool       Move the column to the workspace above
move-column-to-workspace-down          -          focus:bool       Move the column to the workspace below
move-column-to-monitor                 text       -                Move the column to screen {}
move-column-to-monitor-left            -          -                Move the column to the screen on the left
move-column-to-monitor-right           -          -                Move the column to the screen on the right
move-column-to-monitor-up              -          -                Move the column to the screen above
move-column-to-monitor-down            -          -                Move the column to the screen below
move-column-to-monitor-previous        -          -                Move the column to the previous screen
move-column-to-monitor-next            -          -                Move the column to the next screen
move-workspace-up                      -          -                Move the workspace up
move-workspace-down                    -          -                Move the workspace down
move-workspace-to-index                number     -                Move the workspace to position {}
move-workspace-to-monitor              text       -                Move the workspace to screen {}
move-workspace-to-monitor-left         -          -                Move the workspace to the screen on the left
move-workspace-to-monitor-right        -          -                Move the workspace to the screen on the right
move-workspace-to-monitor-up           -          -                Move the workspace to the screen above
move-workspace-to-monitor-down         -          -                Move the workspace to the screen below
move-workspace-to-monitor-previous     -          -                Move the workspace to the previous screen
move-workspace-to-monitor-next         -          -                Move the workspace to the next screen
set-workspace-name                     text       -                Name the workspace {}
unset-workspace-name                   -          -                Remove the workspace name
set-dynamic-cast-window                -          -                Share this window in a running screencast
set-dynamic-cast-monitor               text?      -                Share this screen in a running screencast
clear-dynamic-cast-target              -          -                Share nothing in a running screencast
toggle-debug-tint                      -          -                Debugging: tint windows
debug-toggle-opaque-regions            -          -                Debugging: show solid areas
debug-toggle-damage                    -          -                Debugging: show redrawn areas
"""


def _table(text: str) -> dict[str, Action]:
    table = {}
    for line in text.strip().splitlines():
        name, args, props, label = line.split(None, 3)
        pairs = dict(p.split(":") for p in props.split(",")) if props != "-" else {}
        table[name] = Action(name, "" if args == "-" else args, pairs, label)
    return table


ACTIONS: dict[str, Action] = _table(_ACTIONS)  # for pickers and `onigiri keys actions`
_RUNS = ("spawn", "spawn-sh")
_SIZE = re.compile(r"[+-]?(\d{1,5}|\d{1,5}(\.\d{1,6})?%)\Z")
_HIDDEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")  # all but tab and line break


def _whole(value: kdl.Plain, highest: int, lowest: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and lowest <= value <= highest


def _check_args(action: Action, values: list[kdl.Plain]) -> None:
    """Raises ThemeError if niri would not take these arguments."""

    def need(text: str) -> ThemeError:
        return ThemeError(f"{action.name} needs {text}")

    kind = action.args
    if not kind:
        if values:
            raise ThemeError(f"{action.name} takes nothing after it")
        return
    if kind == "text?" and not values:
        return
    if kind == "words":
        if not values or not all(isinstance(v, str) for v in values) or not values[0]:
            raise need(f'a program, each part in its own quotes: {action.name} "kitty" "--hold". '
                       f"To turn a key off, use {DISABLED}")
        return
    if len(values) != 1:
        raise need("exactly one thing after it")
    value = values[0]
    if kind == "index" and not _whole(value, 255, 1):
        raise need("a number from 1 to 255")
    if kind == "number" and not _whole(value, 9999, 1):
        raise need("a number, counted from 1")
    if kind == "workspace" and not _whole(value, 255) and not (isinstance(value, str) and value):
        raise need('a workspace number up to 255, or its name in quotes: 1 or "chat"')
    if kind in ("text", "text?") and not (isinstance(value, str) and value.strip()):
        raise need("text in quotes")
    if kind == "size" and not (isinstance(value, str) and _SIZE.match(value)):
        raise need('a size in quotes: "50%", "+10%", "800" or "-50"')
    if kind == "display" and value not in ("normal", "tabbed"):
        raise need('"normal" or "tabbed"')
    if kind == "layout" and not (isinstance(value, str) and (value in ("next", "prev") or re.match(r"\d{1,2}\Z", value))):
        raise need('"next", "prev", or a number in quotes, counted from "0"')


def _one_action(text: str) -> kdl.Node:
    if len(text) > MAX_ACTION:
        raise ThemeError("this action is far too long")
    try:
        nodes = kdl.parse(text)
    except kdl.KdlError as error:
        raise ThemeError(f"{text.strip()[:80]!r} is not an action: {error.reason}",
                         'It looks like this: close-window, or spawn "firefox"') from None
    if len(nodes) != 1:
        raise ThemeError("a hotkey has exactly one action" if nodes else "the action is missing",
                         f"To turn a key off, use {DISABLED}." if not nodes else 'For several commands use spawn-sh "a; b".')
    return nodes[0]


def check_action(action: str) -> str:
    """Tidy KDL for exactly one niri action, or ThemeError. DISABLED stays as it is.

    The text is read, checked against niri's list and written anew, so nothing can break out of the bind it ends up in.
    """
    if not isinstance(action, str):
        raise ThemeError(f"an action is text, not {action!r}")
    if action.strip().lower() == DISABLED:
        return DISABLED
    node = _one_action(action)
    known = ACTIONS.get(node.name)
    if not known:
        close = difflib.get_close_matches(node.name, ACTIONS, 3, 0.6)
        raise ThemeError(f"niri has no action called {node.name[:60]!r}", f"Did you mean {', '.join(close)}?" if close else
                         'To start a program, write spawn "name". `niri msg action` lists all actions.')
    if node.type is not None or any(v.type is not None for v in [*node.args, *node.props.values()]) or node.children:
        raise ThemeError(f"{node.name} takes no {{ }} or (type)")
    _check_args(known, node.values)
    for key, value in node.props.items():
        kind = known.props.get(key)
        if not kind:
            raise ThemeError(f"{node.name} has no setting {key[:60]!r}",
                             f"It has {', '.join(known.props)}." if known.props else "")
        if kind == "bool" and not isinstance(value.data, bool):
            raise ThemeError(f"{node.name}: {key} is true or false")
        if kind == "ms" and not _whole(value.data, 65535):
            raise ThemeError(f"{node.name}: {key} is a number of milliseconds up to 65535")
    if any(isinstance(v, str) and _HIDDEN.search(v) for v in node.values):
        raise ThemeError(f"{node.name}: there are invisible characters in this command")
    return kdl.inline(node)


def runs_command(action: str) -> bool:
    """Can this action start a program? What we do not know or cannot read counts as yes."""
    if not isinstance(action, str):
        return True
    if action.strip().lower() == DISABLED:
        return False
    try:
        nodes = kdl.parse(action)
    except kdl.KdlError:
        return True
    return any(node.name in _RUNS or node.name not in ACTIONS for node in nodes)


def readable(action: str) -> str:
    """The action as it is, for people who have to decide whether to trust it: nothing is left out or invisible, and a long gap,
    which could push the rest out of sight, is said in words."""
    return re.sub("[\\s\u115f\u1160\u2800\u3164\uffa0]{4,}", lambda gap: f" [{len(gap[0])} spaces] ", visible(action))


def upsetting(binds: Mapping[str, str]) -> list[str]:
    """What these hotkeys take away or interrupt, for somebody who did not write them. None of them starts a program."""
    off = [combo for combo, action in binds.items() if action == DISABLED]
    found = [f"it turns {count(len(off), 'hotkey')} off: {', '.join(off[:6])}{' and more' * (len(off) > 6)}"] if off else []
    for name, what in (("suspend", "suspends the computer"), ("power-off-monitors", "turns the screens off"), ("quit", "ends the session")):
        combos = [combo for combo, action in binds.items() if action.split(" ")[0] == name]
        if combos:
            found.append(f"{', '.join(combos[:3])}{' and more' * (len(combos) > 3)} {what}")
    return found


def describe(action: str) -> str:
    """The action in plain words."""
    if action == DISABLED:
        return "Turned off"
    try:
        nodes = kdl.parse(action)
    except kdl.KdlError:
        return action
    if len(nodes) != 1:
        return action
    values = " ".join(str(v) for v in nodes[0].values)
    known = ACTIONS.get(nodes[0].name)
    if not known:
        return f"{nodes[0].name.replace('-', ' ').capitalize()} {values}".strip()
    return known.label.format(values) if "{}" in known.label else f"{known.label} {values}".strip()


# ---- key names
class _Xkb:
    """The library that niri itself asks for key names, so that we accept exactly the same ones."""

    def __init__(self) -> None:
        self._lib = ctypes.CDLL("libxkbcommon.so.0")
        self._lib.xkb_keysym_from_name.argtypes = [ctypes.c_char_p, ctypes.c_int]
        self._lib.xkb_keysym_from_name.restype = ctypes.c_uint32
        self._lib.xkb_keysym_get_name.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t]
        self._lib.xkb_keysym_get_name.restype = ctypes.c_int
        self._lib.xkb_keysym_to_utf32.argtypes = [ctypes.c_uint32]
        self._lib.xkb_keysym_to_utf32.restype = ctypes.c_uint32

    def key(self, name: str) -> tuple[str, bool] | None:
        """(the key's proper name, does it type something), or None if there is no such key."""
        symbol = self._lib.xkb_keysym_from_name(name.encode("ascii"), 1)
        if not symbol:
            return None
        buffer = ctypes.create_string_buffer(64)
        self._lib.xkb_keysym_get_name(symbol, buffer, len(buffer))
        return buffer.value.decode("ascii", "replace"), bool(self._lib.xkb_keysym_to_utf32(symbol))


@lru_cache(maxsize=1)
def _xkb() -> _Xkb | None:
    try:
        return _Xkb()
    except (OSError, AttributeError):
        return None


# Only used where libxkbcommon is missing, that is, on a computer without niri.
_COMMON_KEYS = {k.lower(): k for k in """
    Return Escape Tab BackSpace Delete Insert Home End Prior Next Left Right Up Down Print Pause Menu Scroll_Lock Num_Lock
    Caps_Lock space minus equal bracketleft bracketright backslash semicolon apostrophe grave comma period slash less
    KP_Enter KP_Add KP_Subtract KP_Multiply KP_Divide KP_Decimal Super_L Super_R Shift_L Shift_R Control_L Control_R Alt_L
    Alt_R ISO_Level3_Shift ISO_Left_Tab""".split()}
_TYPES = {"return", "escape", "tab", "backspace", "delete", "space", "minus", "equal", "bracketleft", "bracketright",
          "backslash", "semicolon", "apostrophe", "grave", "comma", "period", "slash", "less"}

_POINTER = {k.lower(): k for k in """
    MouseLeft MouseRight MouseMiddle MouseBack MouseForward WheelScrollDown WheelScrollUp WheelScrollLeft WheelScrollRight
    TouchpadScrollDown TouchpadScrollUp TouchpadScrollLeft TouchpadScrollRight""".split()}
# What people call keys, and what niri calls them
_NICKNAMES = {
    "enter": "Return", "esc": "Escape", "del": "Delete", "ins": "Insert", "spacebar": "space", "pageup": "Page_Up",
    "pgup": "Page_Up", "pagedown": "Page_Down", "pgdn": "Page_Down", "printscreen": "Print", "prtsc": "Print",
    "capslock": "Caps_Lock", ",": "comma", ".": "period", "-": "minus", "=": "equal", "/": "slash", "\\": "backslash",
    ";": "semicolon", "'": "apostrophe", "`": "grave", "[": "bracketleft", "]": "bracketright"}
_BETTER_NAMES = {"Prior": "Page_Up", "Next": "Page_Down"}
_MODIFIERS = {"mod": "Mod", "super": "Super", "win": "Super", "ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift",
              "iso_level3_shift": "ISO_Level3_Shift", "mod5": "ISO_Level3_Shift", "iso_level5_shift": "ISO_Level5_Shift",
              "mod3": "ISO_Level5_Shift"}
_ORDER = ("Mod", "Super", "Ctrl", "Alt", "Shift", "ISO_Level3_Shift", "ISO_Level5_Shift")
# Alone, these would make the computer hard to use. Everything that types a letter is refused as well.
_NEVER_ALONE = {"left", "right", "up", "down", "shift_l", "shift_r", "control_l", "control_r", "alt_l", "alt_r",
                "iso_level3_shift", "mouseleft", "mouseright"}


@lru_cache(maxsize=1024)
def _key(name: str) -> tuple[str, bool] | None:
    """(proper name, does it type something) of a key as niri knows it, or None."""
    if name.lower() in _POINTER:
        return _POINTER[name.lower()], False
    if not re.match(r"[A-Za-z0-9_]{1,64}\Z", name):
        return None
    xkb = _xkb()
    if name.lower() == "xf86screensaver":  # two different keys that differ only in case; niri prefers the capital S
        return ("XF86Screensaver" if name == "XF86Screensaver" else "XF86ScreenSaver"), False
    if xkb:
        return xkb.key(name)
    if len(name) == 1:
        return name.lower(), True
    if re.match(r"(F([1-9]|[12][0-9]|3[0-5])|XF86[A-Za-z0-9_]+)\Z", name, re.I):
        return name[0].upper() + name[1:], False
    proper = _COMMON_KEYS.get(name.lower().replace("page_up", "prior").replace("page_down", "next"))
    return (proper, proper.lower() in _TYPES) if proper else None


def _split(combo: str) -> tuple[frozenset[str], str] | None:
    """What tells binds apart for niri: (modifiers, key). None if niri would not take the combination."""
    *modifiers, key = combo.split("+")
    known = [_MODIFIERS.get(m.strip().lower()) for m in modifiers]
    found = _key(key)
    if not found or None in known:
        return None
    return frozenset(m for m in known if m), found[0]


def _join(modifiers: Iterable[str], key: str) -> str:
    key = _BETTER_NAMES.get(key, key.upper() if len(key) == 1 else key)
    return "+".join([m for m in _ORDER if m in modifiers] + [key])


def normalize_combo(combo: str, mod: str = "Super") -> str:
    """One spelling for each key, for comparing: 'super + shift+q' and 'Shift+Mod+Q' both give 'Mod+Shift+Q'.

    `mod` is the key that Mod stands for; see NiriConfig.mod. Unknown keys come back as they are.
    """
    parts = _split("+".join(p.strip() for p in combo.split("+")))
    if not parts:
        return combo.strip()
    return _join({"Mod" if m == mod else m for m in parts[0]}, parts[1])


def check_combo(combo: str) -> str:
    """The key combination in tidy spelling, or ThemeError. Mod and Super are left as they are written."""
    if not isinstance(combo, str) or len(combo) > 200:
        raise ThemeError("a key combination is a short text such as Mod+Shift+T")
    *modifiers, key = [part.strip() for part in combo.split("+")]
    for modifier in modifiers:
        if modifier.lower() not in _MODIFIERS:
            raise ThemeError(f"{combo!r}: {modifier!r} is not a modifier",
                             "Use Mod, Super, Ctrl, Alt, Shift, ISO_Level3_Shift (AltGr) or ISO_Level5_Shift.")
    key = _NICKNAMES.get(key.lower(), key)
    found = _key(key)
    if not found:
        if key.lower() in _MODIFIERS or not key:
            raise ThemeError(f"{combo!r} has no key, only modifiers" if modifiers or key else "the key combination is empty",
                             "Add one, for example Mod+Shift+T.")
        raise ThemeError(f"{combo!r}: there is no key called {key!r}",
                         "niri uses the names that `wev` shows, such as Return, comma, bracketleft or XF86AudioPlay.")
    proper, types = found
    wanted = {_MODIFIERS[m.lower()] for m in modifiers}
    alone = proper.lower()
    if wanted <= {"Shift"} and (types or alone in _NEVER_ALONE or "scroll" in alone and alone in _POINTER):
        raise ThemeError(f"{combo!r} alone would stop that key from working everywhere else", "Add Mod, Ctrl or Alt.")
    return _join(wanted, proper)


# ---- niri's config
def config_path(ctx: Ctx) -> Path:
    """The config niri uses. niri hides $NIRI_CONFIG from the programs it starts, so set it for Onigiri too if you use it."""
    value = os.environ.get("NIRI_CONFIG", "")
    return Path(os.path.abspath(value)) if value else ctx.config / "niri/config.kdl"


def own_file(ctx: Ctx) -> Path:
    return config_path(ctx).with_name(OWN_FILE)


def on_disk(path: Path) -> Path:
    """The path without `..`. Behind a linked folder, `..` leads out of the folder it links to, as for niri."""
    return Path(os.path.realpath(path.parent)) / path.name if ".." in path.parts else path


class NiriConfig:
    """niri's config the way niri reads it: includes are followed in place, Onigiri's own file is left out.

    Missing files are passed over; niri complains about those itself. `read` lets a target look at staged files.
    """

    def __init__(self, ctx: Ctx, read: Callable[[Path], bytes | None] = fsio.read_bytes):
        self.ctx = ctx
        self.path = config_path(ctx)
        self.nodes: list[tuple[Path, kdl.Node]] = []  # top level, in the order in which niri applies them
        self.files: dict[Path, bytes] = {}  # path as niri sees it -> content
        self.relative: set[Path] = set()  # those reached from the config by relative includes only
        self.hooks: list[tuple[Path, kdl.Node, int]] = []  # includes of our own file: (file, node, position in nodes)
        self._read = read
        self._own = os.path.realpath(own_file(ctx))
        self._parsed: dict[Path, list[kdl.Node]] = {}
        self._visits = 0
        self._follow(self.path, (), True)

    def _load(self, path: Path) -> list[kdl.Node]:
        if path in self._parsed:
            return self._parsed[path]
        data = self._read(on_disk(path))
        if data is None:
            return []
        self.files[path] = data
        try:
            nodes = kdl.parse(data.decode("utf-8"))
        except UnicodeDecodeError:
            raise OnigiriError(f"{self.ctx.tilde(path)} is not UTF-8 text", "niri cannot read it either.") from None
        except kdl.KdlError as error:
            raise OnigiriError(f"{self.ctx.tilde(path)}, line {error.line}: {error.reason}",
                               "Fix this in your niri config first; `niri validate` shows the place.") from None
        self._parsed[path] = nodes
        return nodes

    def _follow(self, path: Path, above: tuple[Path, ...], relative: bool) -> None:
        self._visits += 1
        if path in above or len(above) >= MAX_LEVELS or self._visits > MAX_FILES:
            raise OnigiriError(f"{self.ctx.tilde(path)} is included in circles or too many times")
        if relative:
            self.relative.add(path)
        for node in self._load(path):
            if node.name != "include" or not isinstance(node.value, str):
                self.nodes.append((path, node))
                continue
            wanted = Path(node.value)
            here = relative and not wanted.is_absolute()
            if wanted.parts[:1] == ("~",):
                target, here = self.ctx.home.joinpath(*wanted.parts[1:]), False
            else:
                target = path.parent / wanted
            if os.path.realpath(target) == self._own:
                self.hooks.append((path, node, len(self.nodes)))
            else:
                self._follow(target, (*above, path), here)

    @property
    def mod(self) -> str:
        """The key that Mod stands for, from input { mod-key "Alt"; }."""
        found = "Super"
        for _, node in self.nodes:
            wanted = node.child("mod-key") if node.name == "input" else None
            if wanted:
                found = _MODIFIERS.get(str(wanted.value).lower(), found)
        return "Super" if found == "Mod" else found

    def binds(self) -> list[Bind]:
        """As niri merges them: a later section replaces earlier binds for the same key."""
        found: dict[tuple[frozenset[str], str], Bind] = {}
        for path, section in self.nodes:
            if section.name != "binds":
                continue
            new = {}
            for node in section.children:
                key = _split(node.name)
                if key and node.children:
                    new[key] = self._bind(path, node)
            found = {k: b for k, b in found.items() if k not in new} | new
        return list(found.values())

    def _bind(self, path: Path, node: kdl.Node) -> Bind:
        action = DISABLED if node.children[0].name == "spawn" and not node.children[0].args else kdl.inline(node.children[0])
        options = tuple((k, v.data) for k, v in node.props.items() if k in _OPTIONS)
        return _titled(Bind(node.name, action, "", "config", f"{self.ctx.tilde(path)}:{node.line}", options=options))


_OPTIONS = ("repeat", "cooldown-ms", "allow-when-locked", "allow-inhibiting", "hotkey-overlay-title")


def _titled(bind: Bind) -> Bind:
    title = dict(bind.options).get("hotkey-overlay-title")
    if isinstance(title, str) and title.strip():  # may hold Pango markup, which is for niri's own overlay
        return replace(bind, title=html.unescape(re.sub(r"<[^<>]*>", "", title)).strip())
    return replace(bind, title=describe(bind.action))


def config_binds(ctx: Ctx) -> list[Bind]:
    """The hotkeys in niri's own config, without Onigiri's."""
    return NiriConfig(ctx).binds()


# ---- your own overrides
class KeyStore:
    """Your own hotkeys in ~/.config/onigiri/keys.toml. They win over every theme."""

    HEADER = ("# Your own hotkeys. They win over the ones in themes and in your niri config.\n"
              "# Change them with `onigiri keys` or here; run `onigiri apply` afterwards.\n"
              "# \"Mod+T\" = 'spawn \"kitty\"' starts a program, \"Mod+T\" = \"off\" turns a key off.\n")

    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.path = ctx.own_config / "keys.toml"

    def _problem(self, message: str, hint: str = "") -> OnigiriError:
        return OnigiriError(f"{self.ctx.tilde(self.path)}: {message}", hint or "Fix or delete the line there.")

    def _entries(self) -> dict[str, str]:
        """What the file says, not checked yet, so that wrong entries can be removed too."""
        data = fsio.read_bytes(self.path, 1024 * 1024)
        if data is None:
            return {}
        try:
            raw: dict[str, Any] = tomllib.loads(data.decode("utf-8-sig"))
        except (ValueError, RecursionError) as error:  # wrong TOML and wrong text are both ValueErrors
            raise self._problem(str(error) or "cannot be read") from None
        table = raw.get("keys", raw)
        if not isinstance(table, dict):
            raise self._problem("keys must be a table")
        for combo, action in table.items():
            if not isinstance(action, str):
                raise self._problem(f"the action for {combo!r} must be text in quotes")
        return dict(table)

    def load(self) -> dict[str, str]:
        """combo -> action, checked; the action DISABLED turns a key off."""
        found = {}
        for combo, action in self._entries().items():
            try:
                found[check_combo(combo)] = check_action(action)
            except ThemeError as error:
                raise self._problem(error.message, error.hint) from None
        return found

    def _save(self, entries: dict[str, str]) -> None:
        """Only the lines that changed are written, because people edit this file too."""
        if len(entries) > MAX_BINDS:
            raise OnigiriError(f"more than {MAX_BINDS} hotkeys")
        before = self._entries()
        text = (fsio.read_bytes(self.path) or f"{self.HEADER}\n[keys]\n".encode()).decode("utf-8-sig")
        table = () if before and "keys" not in tomllib.loads(text) else ("keys",)
        changes = {(*table, combo): entries.get(combo) for combo in sorted(before.keys() | entries.keys())
                   if before.get(combo) != entries.get(combo)}
        try:
            text = tomltext.edit(text, changes)
        except ValueError:
            raise self._problem("the hotkeys are written in a way that Onigiri cannot change",
                                'Write one hotkey per line there: "Mod+T" = \'spawn "kitty"\'') from None
        fsio.atomic_write(self.path, text.encode())

    def _without(self, combo: str) -> dict[str, str]:
        mod = _mod(self.ctx)
        gone = normalize_combo(combo, mod)
        return {c: a for c, a in self._entries().items() if normalize_combo(c, mod) != gone}

    def saved(self, combo: str) -> tuple[str, str | None]:
        """These keys as the file writes them, and what it says about them, checked or not. None: nothing."""
        mod = _mod(self.ctx)
        wanted = normalize_combo(combo, mod)
        return next(((c, a) for c, a in self._entries().items() if normalize_combo(c, mod) == wanted), (combo, None))

    def set(self, combo: str, action: str) -> None:
        combo, action = check_combo(combo), check_action(action)
        self._save({**self._without(combo), combo: action})

    def disable(self, combo: str) -> None:
        self.set(combo, DISABLED)

    def unset(self, combo: str) -> bool:
        """Forget the override; the bind of the theme or config is back. False if there was none."""
        entries, left = self._entries(), self._without(combo)
        if len(left) == len(entries):
            return False
        self._save(left)
        return True


def _mod(ctx: Ctx) -> str:
    """What Mod stands for, also while niri's config cannot be read."""
    try:
        return NiriConfig(ctx).mod
    except OnigiriError:
        return "Super"


# ---- who wins
def theme_binds(theme: Theme | None) -> dict[str, str]:
    """combo -> action from the theme, checked."""
    raw = (theme.get("keys.binds") if theme else None) or {}
    if len(raw) > MAX_BINDS:
        raise ThemeError(f"more than {MAX_BINDS} hotkeys in one theme")
    found = {}
    for combo, action in raw.items():
        try:
            found[check_combo(combo)] = check_action(action)
        except ThemeError as error:
            raise ThemeError(f"hotkey {combo!r}: {error.message}", error.hint) from None
    return found


def _by_key(binds: Iterable[Bind], mod: str) -> dict[str, list[Bind]]:
    groups: dict[str, list[Bind]] = {}
    for bind in binds:
        groups.setdefault(normalize_combo(bind.combo, mod), []).append(bind)
    return groups


def _options(action: str, combo: str, here: list[Bind], config: list[Bind]) -> tuple[tuple[str, kdl.Plain], ...]:
    """The options for an override.

    Options belong to the action: one that your config already uses keeps the options it has there (no repeating, works on
    the lock screen, title), also on another key. A new action starts without any. Only the pause between two scroll steps
    (cooldown-ms) belongs to the key.
    """
    if action == DISABLED:
        return (("hotkey-overlay-title", None),)
    options = next((b.options for b in [*here, *config] if b.action == action), ())
    keep = here and ("scroll" in combo.lower() or here[0].action == action)
    pause = tuple(o for o in here[0].options if o[0] == "cooldown-ms") if keep else ()
    return pause + tuple(o for o in options if o[0] != "cooldown-ms")


def _resolve(ctx: Ctx, theme: Theme | None) -> tuple[dict[str, list[Bind]], dict[str, list[Bind]]]:
    """(binds of the config, overrides), both by normal spelling. An override has one Bind per spelling in the config."""
    layers = [("theme", theme_binds(theme)), ("you", KeyStore(ctx).load())]
    niri = NiriConfig(ctx)
    config = niri.binds()
    by_key = _by_key(config, niri.mod)
    wanted: dict[str, list[Bind]] = {}
    for origin, binds in layers:
        for combo, action in binds.items():
            key = normalize_combo(combo, niri.mod)
            here = by_key.get(key, [])
            options = _options(action, combo, here, config)
            before = here[0].action if here else ""
            wanted[key] = [_titled(Bind(c, action, "", origin, replaces=before if before != action else "", options=options))
                           for c in ([b.combo for b in here] or [combo])]
    return by_key, wanted


def overrides(ctx: Ctx, theme: Theme | None) -> list[Bind]:
    """What has to be written so that theme and you win over the config."""
    if not theme_binds(theme) and not KeyStore(ctx).load():
        return []
    return [bind for binds in _resolve(ctx, theme)[1].values() for bind in binds]


def effective_binds(ctx: Ctx, theme: Theme | None) -> list[Bind]:
    """All hotkeys as they will work: config < theme < you. The order is that of the config, new ones come last."""
    config, wanted = _resolve(ctx, theme)
    result = []
    for key, binds in config.items():
        result += wanted.pop(key)[:1] if key in wanted else binds
    return result + [binds[0] for binds in wanted.values()]


def to_kdl(bind: Bind) -> str:
    """The line for niri's binds block, built from checked parts."""
    action = kdl.make("spawn") if bind.action == DISABLED else _one_action(bind.action)
    runs = bind.action != DISABLED and action.name in _RUNS
    props = {k: v for k, v in bind.options if runs or k != "allow-when-locked"}  # niri allows that one for commands only
    return kdl.inline(kdl.make(bind.combo, props=props, children=[action]))


# ---- worth telling
_TERMINALS = re.compile(r"\b(kitty|alacritty|foot(client)?|ghostty|wezterm|konsole|gnome-terminal|kgx|ptyxis|xterm|urxvt|rio|"
                        r"tilix|terminator|xfce4-terminal|cosmic-term|contour|blackbox|xdg-terminal-exec|warp-terminal)\b"
                        r"|\$\{?TERM|terminal", re.I)


def _opens_terminal(bind: Bind) -> bool:
    return bind.action.startswith("spawn") and bool(_TERMINALS.search(bind.action))


def _does(name: str) -> Callable[[Bind], bool]:
    return lambda bind: bind.action.split(" ")[0] == name


_NEEDED = (
    (_opens_terminal, "No hotkey opens a terminal any more"),
    (_does("close-window"), "No hotkey closes windows any more"),
    (_does("quit"), "No hotkey leaves niri any more"),
    (_does("show-hotkey-overlay"), "No hotkey shows the list of hotkeys any more"),
)


def warnings(ctx: Ctx, binds: list[Bind]) -> list[str]:
    """What you probably did not intend. Things your own config never had are not mentioned."""
    if not binds:
        return ["There are no hotkeys at all, not even one to open a terminal or to leave niri."]
    niri = NiriConfig(ctx)
    found = []
    for test, message in _NEEDED:
        lost = [b for b in niri.binds() if test(b)]
        if lost and not any(test(b) for b in binds):
            found.append(f"{message}; it was {lost[0].combo}.")
    for same in _by_key(binds, niri.mod).values():
        if len(same) > 1:
            found.append(f"{' and '.join(b.combo for b in same)} are the same key. Only the first one works: {same[0].title}.")
        if _switches_console(same[0].combo, niri.mod):
            found.append(f"{same[0].combo} never reaches niri's hotkeys: Ctrl+Alt+F1 to F12 switch to a text console.")
    return found


def _switches_console(combo: str, mod: str) -> bool:
    parts = _split(combo)
    if not parts or not re.match(r"F([1-9]|1[0-2])\Z", parts[1]):
        return False
    modifiers = {mod if m == "Mod" else m for m in parts[0]}
    return {"Ctrl", "Alt"} <= modifiers and not modifiers & {"Shift", "ISO_Level3_Shift"}
