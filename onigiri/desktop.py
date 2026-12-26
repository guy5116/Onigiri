"""Settings that do not live in files: GNOME/GTK settings, fish's universal variables, Noctalia's live state.

Each kind has a Provider with get and set for many keys at once, so they can be previewed, backed up and put back just
like files. Values are plain text; None means "not set". Not getting an answer is something else, and an error: a value that
is taken for "not set" by mistake would be lost.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from onigiri.errors import OnigiriError

if TYPE_CHECKING:
    from onigiri.ctx import Ctx

_PLAIN = re.compile(r"[^\x00-\x1f\x7f]{0,400}\Z")


def alike(a: str | None, b: str | None) -> bool:
    """The same value, although some programs store 0.88 and answer 0.8799999952316284."""
    try:
        return a == b or abs(float(a or "") - float(b or "")) < 1e-4
    except ValueError:
        return False


class Provider:
    id = ""
    name = ""
    can_unset = True  # False: None cannot be brought back
    hints: frozenset[str] = frozenset()  # keys for the targets, never set or backed up. Without an answer they read as None

    def __init__(self, ctx: Ctx):
        self.ctx = ctx

    def installed(self) -> bool:
        """False: this computer has no such settings at all."""
        raise NotImplementedError

    def available(self) -> bool:
        """Does it answer right now?"""
        raise NotImplementedError

    def valid_key(self, key: str) -> bool:
        """Only keys that Onigiri itself uses. Backups can come from elsewhere, so this is a security check."""
        raise NotImplementedError

    def harmless(self, key: str, value: str | None) -> bool:
        """The same for values: False if this one could do more than change the look. Such a value is never set."""
        return value is None or bool(_PLAIN.match(value))

    def fit_for_import(self, key: str, value: str | None) -> bool:
        """Stricter, for values that somebody else chose."""
        return self.harmless(key, value)

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        """None: not set. Raises OnigiriError if there is no answer. Ask for many at once: each question starts a program."""
        keys = list(keys)
        self._check(keys)
        return self._get(keys) if keys and self.installed() else dict.fromkeys(keys)

    def _get(self, keys: list[str]) -> dict[str, str | None]:
        raise NotImplementedError

    def set(self, values: Mapping[str, str | None]) -> list[str]:
        """Raises OnigiriError if a value did not stick. Returns what the person should know."""
        raise NotImplementedError

    def theirs(self, key: str, now: str | None, ours: Iterable[str | None], before: str | None) -> str | None:
        """What the setting would say without us. `ours` is what we have set, `before` what was there then. The same as `now`
        if the person has chosen something else since."""
        return before if any(alike(now, value) for value in ours) else now

    def _check(self, keys: Iterable[str]) -> None:
        for key in keys:
            if not self.valid_key(key):
                raise OnigiriError(f"{self.name} has no setting {key!r} that Onigiri may touch")

    def _check_values(self, values: Mapping[str, str | None]) -> None:
        self._check(values)
        for key, value in values.items():
            if not self.harmless(key, value):
                raise OnigiriError(f"{self.name}: {key} cannot be set to {(value or '')[:60]!r}")


class GSettings(Provider):
    """Keys look like 'org.gnome.desktop.interface cursor-theme', values are GVariant text such as "'Adwaita'"."""

    id = "gsettings"
    name = "GNOME/GTK settings"
    ALLOWED = {"org.gnome.desktop.interface": {
        "cursor-theme", "cursor-size", "icon-theme", "gtk-theme", "color-scheme", "accent-color", "font-name",
        "document-font-name", "monospace-font-name"}}

    def installed(self) -> bool:
        return self.ctx.has("gsettings")

    def available(self) -> bool:
        if not self.installed():
            return False
        return self.ctx.runner.run(["gsettings", "writable", "org.gnome.desktop.interface", "cursor-theme"],
                                   effect=False, timeout=5).out.strip() == "true"

    def valid_key(self, key: str) -> bool:
        schema, _, name = key.partition(" ")
        return name in self.ALLOWED.get(schema, ())

    def _get(self, keys: list[str]) -> dict[str, str | None]:
        found: dict[str, str | None] = {}
        for key in keys:
            result = self.ctx.runner.run(["gsettings", "get", *key.split(" ")], effect=False, timeout=5)
            if not result.ok and "No such" not in result.err:  # "No such schema", "No such key": older GNOME versions
                raise OnigiriError(f"could not read {key.split(' ')[1]}: {result.err.strip()[:200] or 'gsettings failed'}")
            found[key] = result.out.strip() if result.ok else None
        return found

    def set(self, values: Mapping[str, str | None]) -> list[str]:
        self._check_values(values)
        for key, value in values.items():
            schema, name = key.split(" ")
            argv = ["gsettings", "reset", schema, name] if value is None else ["gsettings", "set", schema, name, value]
            result = self.ctx.runner.run(argv, timeout=5)
            if not result.ok or "failed to commit" in result.err:  # without a session bus it only warns, and ends with 0
                raise OnigiriError(f"could not set {name}: {result.err.strip()[:200] or 'gsettings failed'}")
        return []


class FishVars(Provider):
    """Tide keeps its look in fish universal variables. Values are JSON lists, because fish variables are lists.

    Only tide_* is ever read or written: the other universal variables may hold tokens and are none of our business.
    """

    id = "fish"
    name = "fish prompt (Tide)"
    _KEY = re.compile(r"tide_[a-z0-9_]{1,80}\Z")
    # Tide pastes these between quotes into code that it evaluates, so a quote in there would end the text and start a command
    _PASTED = ("tide_prompt_icon_connection", "tide_pwd_icon", "tide_pwd_icon_home", "tide_pwd_icon_unwritable")
    _CODE = re.compile(r"""['"\\$()\n]""")
    _CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # the terminal would obey these at every prompt
    # Tide runs _tide_item_<name>, and with a slash in it that is a program in the folder you are in
    _ITEMS = ("tide_left_prompt_items", "tide_right_prompt_items")
    # Tide pastes this into a regular expression, where (?<PATH>) would set a variable
    _NUMBERS = ("tide_context_hostname_parts",)
    _MARK = "\0onigiri\0"

    def installed(self) -> bool:
        return self.ctx.has("fish") and (self.ctx.config / "fish/functions/tide.fish").exists()

    def available(self) -> bool:
        return self.installed()

    def valid_key(self, key: str) -> bool:
        return bool(self._KEY.match(key))

    def harmless(self, key: str, value: str | None) -> bool:
        try:
            items = json.loads(value) if value is not None else []
        except (ValueError, RecursionError):
            return False
        if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
            return False
        return not (any(map(self._CONTROL.search, items)) or key in self._PASTED and any(map(self._CODE.search, items))
                    or key in self._ITEMS and any("/" in item for item in items)
                    or key in self._NUMBERS and not all(re.fullmatch(r"\d{0,9}", item, re.A) for item in items))

    def fit_for_import(self, key: str, value: str | None) -> bool:
        """Also no "\\e]52;..." spelled out. Tide unescapes the right side of the prompt, and an icon that starts with -e makes
        echo do it, so the terminal would obey that too. Your own values may have it."""
        return self.harmless(key, value) and "\\" not in "".join(json.loads(value or "[]"))

    @staticmethod
    def quote(text: str) -> str:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    def _get(self, keys: list[str]) -> dict[str, str | None]:
        # one record per value, separated by NUL, so that newlines and spaces in values survive. The mark comes first,
        # because the person's config.fish runs before this and may print something
        script = "printf '\\0onigiri\\0'; for k in (set -Un | string match 'tide_*'); printf '%s\\0' $k (count $$k) $$k; end"
        result = self.ctx.runner.run(["fish", "-c", script], effect=False, timeout=10)
        _, mark, answer = result.out.rpartition(self._MARK)
        if not result.ok or not mark:
            raise OnigiriError(f"fish did not list its variables: {result.err.strip()[:200] or 'no answer'}")
        parts = answer.split("\0")
        known: dict[str, str] = {}
        i = 0
        while i + 1 < len(parts):
            name, count = parts[i], int(parts[i + 1])
            known[name] = json.dumps(parts[i + 2:i + 2 + count], ensure_ascii=False)
            i += 2 + count
        return {key: known.get(key) for key in keys}

    def set(self, values: Mapping[str, str | None]) -> list[str]:
        self._check_values(values)
        if not values:
            return []
        lines = [f"set -eU {key}" if value is None else " ".join([f"set -U {key}", *map(self.quote, json.loads(value))])
                 for key, value in values.items()]
        result = self.ctx.runner.run(["fish", "-c", "\n".join(lines) + "\ntrue"], timeout=20)
        if not result.ok:
            raise OnigiriError(f"fish did not accept the prompt settings: {result.err.strip()[:200]}")
        return []


class _Unknown(OnigiriError):
    """Noctalia answered: it has no such setting, or no such screen."""


class Noctalia(Provider):
    """The Noctalia shell, over its own command interface. Its settings.toml is never edited behind its back.

    Keys: wallpaper, scheme ('custom Onigiri'), mode, and 'config:<path>' for single settings. The list of settings is
    exact on purpose: Noctalia also has settings that hold commands to run, and an imported backup must not reach those.
    """

    id = "noctalia"
    name = "Noctalia"
    can_unset = False
    _CONFIG = re.compile(
        r"config:(?:bar\.[A-Za-z0-9_-]{1,40}\."
        r"(?:background_opacity|radius|border_width|shadow|capsule|font_scale|position|thickness|margin_edge|margin_ends)"
        r"|shell\.(?:corner_radius_scale|font_family)"
        r"|shell\.panel\.(?:transparency_mode|border_width|shadow|launcher_placement|launcher_position)"
        r"|shell\.launcher\.(?:show_icons|width|app_grid)"
        r"|wallpaper\.fill_mode|notification\.border_width"
        r"|bar\.order|shell\.greeter_sync\.auto_sync)\Z")
    hints = frozenset({"config:bar.order", "config:shell.greeter_sync.auto_sync"})
    # where the chosen palette is stored, per kind; color-scheme-get answers with what shows right now instead
    _SCHEMES = {"wallpaper": "wallpaper_scheme", "builtin": "builtin", "community": "community_palette",
                "custom": "custom_palette"}
    _MONITOR = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
    _SCHEME = re.compile(r"(builtin|wallpaper|community|custom) [^\x00-\x1f\x7f/]{1,200}\Z")
    _PICTURE = re.compile(r"(?:/[^\x00-\x1f\x7f]{1,4095}|color:#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8}))\Z")

    def installed(self) -> bool:
        return self.ctx.has("noctalia")

    def available(self) -> bool:
        return self.installed() and self.ctx.runner.run(["noctalia", "msg", "status"], effect=False, timeout=4).ok

    def valid_key(self, key: str) -> bool:
        return key in ("wallpaper", "scheme", "mode") or bool(self._CONFIG.match(key))

    def harmless(self, key: str, value: str | None) -> bool:
        """A line break, for one, could smuggle in a second setting."""
        if value is None:
            return True
        if key == "wallpaper":
            return bool(self._pictures(value))
        if key == "scheme":
            return bool(self._SCHEME.match(value))
        if key == "mode":
            return value in ("dark", "light", "auto")
        return super().harmless(key, value)

    def _msg(self, *args: str, effect: bool = True) -> str:
        result = self.ctx.runner.run(["noctalia", "msg", *args], effect=effect, timeout=8)
        text = result.out.strip()
        # A refusal is an answer too: it comes on stdout, whatever the exit code (1 in version 5.8.0). If nobody is there to
        # answer, the command says so on stderr.
        if text.lower().startswith("error"):
            kind = _Unknown if "path not found" in text or "unknown output" in text else OnigiriError
            raise kind(f"Noctalia refused {args[0]}: {text[:200]}")
        if not result.ok:
            raise OnigiriError(f"Noctalia does not answer: {(result.err.strip() or text or 'it said nothing')[:200]}")
        return text

    def _get(self, keys: list[str]) -> dict[str, str | None]:
        special = {"wallpaper": self._wallpaper, "scheme": self._scheme, "mode": lambda: self._saved("theme.mode")}
        found: dict[str, str | None] = {}
        for key in keys:
            try:
                found[key] = (special[key]() if key in special
                              else self._msg("config-get", key.removeprefix("config:"), effect=False)) or None
            except _Unknown:
                found[key] = None
            except OnigiriError:
                if key not in self.hints:
                    raise
                found[key] = None
        return found

    def _saved(self, path: str) -> str:
        return self._msg("config-get", path, effect=False).strip("'\"")

    def _scheme(self) -> str | None:
        source = self._saved("theme.source")
        if source not in self._SCHEMES:
            raise OnigiriError(f"Noctalia takes its colours from {source[:40]!r}, which Onigiri could not put back")
        name = self._saved(f"theme.{self._SCHEMES[source]}")
        return f"{source} {name}" if name else None

    def _wallpaper(self) -> str | None:
        """One path, or a JSON table if monitors differ, so that undo gives each its own picture back."""
        main = self._msg("wallpaper-get", effect=False)
        each = {}
        for monitor in sorted(self._monitors()):  # niri lists them in another order every time
            try:
                each[monitor] = self._msg("wallpaper-get", monitor, effect=False)
            except _Unknown:  # niri also lists screens that are switched off
                continue
        return self._as_text({"": main, **each})

    @staticmethod
    def _as_text(pictures: Mapping[str, str]) -> str:
        main = pictures.get("", "")
        if all(path == main for path in pictures.values()):
            return main
        return json.dumps({monitor: path for monitor, path in sorted(pictures.items()) if path}, ensure_ascii=False)

    def theirs(self, key: str, now: str | None, ours: Iterable[str | None], before: str | None) -> str | None:
        """Screens come and go. One that was plugged in since then, or given another picture, keeps it; the others go back."""
        ours = list(ours)
        value = super().theirs(key, now, ours, before)
        if key != "wallpaper" or value != now or not now or not before:
            return value
        old, showing, mine = self._pictures(before), self._pictures(now), [self._pictures(v or "") for v in ours]
        back = {monitor: old.get(monitor, old.get("", path))
                if any(path == table.get(monitor, table.get("")) for table in mine) else path for monitor, path in showing.items()}
        return now if back == showing else self._as_text({**old, **back})

    def _monitors(self) -> list[str]:
        if not self.ctx.has("niri"):
            return []
        result = self.ctx.runner.run(["niri", "msg", "--json", "outputs"], effect=False, timeout=4)
        try:
            if result.ok:
                return [m for m in json.loads(result.out) if self._MONITOR.match(m)]
        except (ValueError, TypeError):
            pass
        raise OnigiriError(f"niri did not list its screens, which may have a wallpaper each: {result.err.strip()[:200]}")

    def _pictures(self, value: str) -> dict[str, str]:
        """Monitor -> picture; "" stands for all of them. Empty if this is not a wallpaper."""
        try:
            table = json.loads(value) if value.startswith("{") else {"": value}
        except (ValueError, RecursionError):
            return {}
        fine = all((not monitor or self._MONITOR.match(monitor)) and isinstance(path, str) and self._PICTURE.match(path)
                   for monitor, path in table.items())
        return table if fine else {}

    def _set_wallpaper(self, value: str) -> list[str]:
        remarks = []
        pictures = self._pictures(value)
        for monitor in sorted(pictures):  # the one for all has no name, so it comes first: it overwrites the others
            try:
                if monitor:  # "wallpaper-set" takes the name of a screen that it does not know for a part of the path
                    self._msg("wallpaper-get", monitor, effect=False)
                self._msg("wallpaper-set", *([monitor] if monitor else []), pictures[monitor])
            except _Unknown:
                if not monitor:
                    raise
                remarks.append(f"The screen {monitor} is not connected, so it could not get this wallpaper: {pictures[monitor]}")
        return remarks

    def set(self, values: Mapping[str, str | None]) -> list[str]:
        self._check_values(values)
        if self.hints & values.keys():
            raise OnigiriError("Noctalia: this setting is only read")
        remarks: list[str] = []
        for key, value in values.items():
            if value is None:
                continue  # Noctalia has no "unset" over IPC; its default was in effect and stays reachable in its settings
            if key == "wallpaper":
                remarks += self._set_wallpaper(value)
            elif key == "scheme":
                self._msg("color-scheme-set", *value.split(" ", 1))
            elif key == "mode":
                self._msg("theme-mode-set", value)
            else:
                self._msg("config-set", key.removeprefix("config:"), value)
        return remarks


class Memory(Provider):
    """Stands in for a real provider in the sandbox and in tests."""

    def __init__(self, ctx: Ctx, real: Provider, values: dict[str, str | None] | None = None):
        super().__init__(ctx)
        self.id, self.name, self.real, self.can_unset = real.id, real.name, real, real.can_unset
        self.values: dict[str, str | None] = dict(values or {})
        self.fail_on: set[str] = set()  # tests: pretend these keys cannot be set
        self.silent = False  # tests: pretend that nobody answers

    def installed(self) -> bool:
        return True

    def available(self) -> bool:
        return not self.silent

    def valid_key(self, key: str) -> bool:
        return self.real.valid_key(key)

    def harmless(self, key: str, value: str | None) -> bool:
        return self.real.harmless(key, value)

    def theirs(self, key: str, now: str | None, ours: Iterable[str | None], before: str | None) -> str | None:
        return self.real.theirs(key, now, ours, before)

    def fit_for_import(self, key: str, value: str | None) -> bool:
        return self.real.fit_for_import(key, value)

    def _answer(self, keys: Iterable[str]) -> None:
        if self.silent and not self.real.hints.issuperset(keys):
            raise OnigiriError(f"{self.name} does not answer")

    def _get(self, keys: list[str]) -> dict[str, str | None]:
        self._answer(keys)
        return {key: self.values.get(key) for key in keys}

    def everything(self) -> dict[str, str | None]:
        return dict(self.values)

    def set(self, values: Mapping[str, str | None]) -> list[str]:
        self._check_values(values)
        self._answer(values)
        for key, value in values.items():
            if key in self.fail_on:
                raise OnigiriError(f"{key} cannot be set (test)")
            if value is not None or self.can_unset:
                self.values[key] = value
        return []


def make_providers(ctx: Ctx) -> dict[str, Provider]:
    real = [GSettings(ctx), FishVars(ctx), Noctalia(ctx)]
    return {p.id: Memory(ctx, p) if ctx.sandbox else p for p in real}
