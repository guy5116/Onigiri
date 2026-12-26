"""Settings that do not live in files: GNOME/GTK settings, fish's universal variables, Noctalia's live state.

Each kind has a Provider with get and set for many keys at once, so they can be previewed, backed up and put back just
like files. Values are plain text; None means "not set".
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from onigiri.errors import OnigiriError

if TYPE_CHECKING:
    from onigiri.ctx import Ctx


class Provider:
    id = ""
    name = ""
    can_unset = True  # False: None cannot be brought back

    def __init__(self, ctx: Ctx):
        self.ctx = ctx

    def available(self) -> bool:
        raise NotImplementedError

    def valid_key(self, key: str) -> bool:
        """Only keys that Onigiri itself uses. Backups can come from elsewhere, so this is a security check."""
        raise NotImplementedError

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        raise NotImplementedError

    def set(self, values: Mapping[str, str | None]) -> None:
        """Raises OnigiriError if a value did not stick."""
        raise NotImplementedError

    def _check(self, keys: Iterable[str]) -> None:
        for key in keys:
            if not self.valid_key(key):
                raise OnigiriError(f"{self.name} has no setting {key!r} that Onigiri may touch")


class GSettings(Provider):
    """Keys look like 'org.gnome.desktop.interface cursor-theme', values are GVariant text such as "'Adwaita'"."""

    id = "gsettings"
    name = "GNOME/GTK settings"
    ALLOWED = {"org.gnome.desktop.interface": {
        "cursor-theme", "cursor-size", "icon-theme", "gtk-theme", "color-scheme", "accent-color", "font-name",
        "document-font-name", "monospace-font-name"}}

    def available(self) -> bool:
        if not self.ctx.has("gsettings"):
            return False
        return self.ctx.runner.run(["gsettings", "writable", "org.gnome.desktop.interface", "cursor-theme"],
                                   effect=False, timeout=5).out.strip() == "true"

    def valid_key(self, key: str) -> bool:
        schema, _, name = key.partition(" ")
        return name in self.ALLOWED.get(schema, ())

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        keys = list(keys)
        self._check(keys)
        found: dict[str, str | None] = {}
        for key in keys:
            result = self.ctx.runner.run(["gsettings", "get", *key.split(" ")], effect=False, timeout=5)
            found[key] = result.out.strip() if result.ok else None
        return found

    def set(self, values: Mapping[str, str | None]) -> None:
        self._check(values)
        for key, value in values.items():
            schema, name = key.split(" ")
            argv = ["gsettings", "reset", schema, name] if value is None else ["gsettings", "set", schema, name, value]
            result = self.ctx.runner.run(argv, timeout=5)
            if not result.ok:
                raise OnigiriError(f"could not set {name}: {result.err.strip() or 'gsettings failed'}")


class FishVars(Provider):
    """Tide keeps its look in fish universal variables. Values are JSON lists, because fish variables are lists.

    Only tide_* is ever read or written: the other universal variables may hold tokens and are none of our business.
    """

    id = "fish"
    name = "fish prompt (Tide)"
    _KEY = re.compile(r"tide_[a-z0-9_]{1,80}\Z")

    def available(self) -> bool:
        return self.ctx.has("fish") and (self.ctx.config / "fish/functions/tide.fish").exists()

    def valid_key(self, key: str) -> bool:
        return bool(self._KEY.match(key))

    @staticmethod
    def quote(text: str) -> str:
        if "\0" in text:
            raise OnigiriError("a fish variable cannot hold a NUL character")
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        keys = list(keys)
        self._check(keys)
        # one record per value, separated by NUL, so that newlines and spaces in values survive
        script = "for k in (set -Un | string match 'tide_*'); printf '%s\\0' $k (count $$k) $$k; end"
        result = self.ctx.runner.run(["fish", "-c", script], effect=False, timeout=10)
        if not result.ok:
            raise OnigiriError(f"fish did not list its variables: {result.err.strip()[:200]}")
        parts = result.out.split("\0")
        known: dict[str, str] = {}
        i = 0
        while i + 1 < len(parts):
            name, count = parts[i], int(parts[i + 1])
            known[name] = json.dumps(parts[i + 2:i + 2 + count], ensure_ascii=False)
            i += 2 + count
        return {key: known.get(key) for key in keys}

    def everything(self) -> dict[str, str | None]:
        result = self.ctx.runner.run(["fish", "-c", "set -Un | string match 'tide_*'"], effect=False, timeout=10)
        return self.get([k for k in result.out.split() if self.valid_key(k)])

    def set(self, values: Mapping[str, str | None]) -> None:
        self._check(values)
        if not values:
            return
        lines = []
        for key, value in values.items():
            if value is None:
                lines.append(f"set -eU {key}")
            else:
                items = json.loads(value)
                if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
                    raise OnigiriError(f"{key}: not a list of text")
                lines.append(" ".join([f"set -U {key}", *map(self.quote, items)]))
        result = self.ctx.runner.run(["fish", "-c", "\n".join(lines) + "\ntrue"], timeout=20)
        if not result.ok:
            raise OnigiriError(f"fish did not accept the prompt settings: {result.err.strip()[:200]}")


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
    _READ_ONLY = {"config:bar.order", "config:shell.greeter_sync.auto_sync"}
    # where the chosen palette is stored, per kind; color-scheme-get answers with what shows right now instead
    _SCHEMES = {"wallpaper": "wallpaper_scheme", "builtin": "builtin", "community": "community_palette", "custom": "custom_palette"}
    _VALUE = re.compile(r"[^\x00-\x1f\x7f]{0,400}\Z")
    _MONITOR = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
    _SCHEME = re.compile(r"(builtin|wallpaper|community|custom) [\w .+\-]{1,80}\Z")

    def available(self) -> bool:
        return self.ctx.has("noctalia") and self.ctx.runner.run(["noctalia", "msg", "status"], effect=False, timeout=4).ok

    def valid_key(self, key: str) -> bool:
        return key in ("wallpaper", "scheme", "mode") or bool(self._CONFIG.match(key))

    def _msg(self, *args: str, effect: bool = True) -> str:
        result = self.ctx.runner.run(["noctalia", "msg", *args], effect=effect, timeout=8)
        text = result.out.strip()
        if not result.ok or text.lower().startswith("error"):
            raise OnigiriError(f"Noctalia refused {args[0]}: {(result.err.strip() or text)[:200]}")
        return text

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        keys = list(keys)
        self._check(keys)
        special = {"wallpaper": self._wallpaper, "scheme": self._scheme, "mode": lambda: self._saved("theme.mode")}
        found: dict[str, str | None] = {}
        for key in keys:
            try:
                found[key] = (special[key]() if key in special
                              else self._msg("config-get", key.removeprefix("config:"), effect=False)) or None
            except OnigiriError:
                found[key] = None
        return found

    def _saved(self, path: str) -> str:
        return self._msg("config-get", path, effect=False).strip("'\"")

    def _scheme(self) -> str | None:
        source = self._saved("theme.source")
        name = self._saved(f"theme.{self._SCHEMES[source]}") if source in self._SCHEMES else ""
        return f"{source} {name}" if name else None

    def _wallpaper(self) -> str | None:
        """One path, or a JSON table if monitors differ, so that undo gives each its own picture back."""
        main = self._msg("wallpaper-get", effect=False)
        result = self.ctx.runner.run(["niri", "msg", "--json", "outputs"], effect=False, timeout=4)
        try:
            monitors = [m for m in json.loads(result.out) if self._MONITOR.match(m)] if result.ok else []
        except (ValueError, TypeError):
            monitors = []
        each = {m: self._msg("wallpaper-get", m, effect=False) for m in monitors}
        if all(path == main for path in each.values()):
            return main
        return json.dumps({"": main, **each}, ensure_ascii=False)

    def _set_wallpaper(self, value: str) -> None:
        try:
            wanted = json.loads(value) if value.startswith("{") else {"": value}
        except ValueError:
            wanted = {"": ""}
        for monitor, path in wanted.items():
            if not isinstance(path, str) or not (path.startswith("/") or re.match(r"color:#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})\Z", path)):
                raise OnigiriError("the wallpaper must be an absolute path")
            if monitor and not self._MONITOR.match(monitor):
                raise OnigiriError(f"not a monitor: {monitor!r}")
        for monitor, path in wanted.items():  # the one for all comes first and would overwrite the others
            self._msg("wallpaper-set", *([monitor] if monitor else []), path)

    def set(self, values: Mapping[str, str | None]) -> None:
        self._check(values)
        for key, value in values.items():
            if value is None:
                continue  # Noctalia has no "unset" over IPC; its default was in effect and stays reachable in its settings
            if key in self._READ_ONLY or not self._VALUE.match(value):  # a line break could smuggle in a second setting
                raise OnigiriError(f"Noctalia: {key} cannot be set to {value[:60]!r}")
            if key == "wallpaper":
                self._set_wallpaper(value)
            elif key == "scheme":
                if not self._SCHEME.match(value):
                    raise OnigiriError(f"not a Noctalia colour scheme: {value!r}")
                self._msg("color-scheme-set", *value.split(" ", 1))
            elif key == "mode":
                if value not in ("dark", "light", "auto"):
                    raise OnigiriError(f"not a Noctalia mode: {value!r}")
                self._msg("theme-mode-set", value)
            else:
                self._msg("config-set", key.removeprefix("config:"), value)


class Memory(Provider):
    """Stands in for a real provider in the sandbox and in tests."""

    def __init__(self, ctx: Ctx, real: Provider, values: dict[str, str | None] | None = None):
        super().__init__(ctx)
        self.id, self.name, self.real, self.can_unset = real.id, real.name, real, real.can_unset
        self.values: dict[str, str | None] = dict(values or {})
        self.fail_on: set[str] = set()  # tests: pretend these keys cannot be set

    def available(self) -> bool:
        return True

    def valid_key(self, key: str) -> bool:
        return self.real.valid_key(key)

    def get(self, keys: Iterable[str]) -> dict[str, str | None]:
        keys = list(keys)
        self._check(keys)
        return {key: self.values.get(key) for key in keys}

    def everything(self) -> dict[str, str | None]:
        return dict(self.values)

    def set(self, values: Mapping[str, str | None]) -> None:
        self._check(values)
        for key, value in values.items():
            if key in self.fail_on:
                raise OnigiriError(f"{key} cannot be set (test)")
            self.values[key] = value


def make_providers(ctx: Ctx) -> dict[str, Provider]:
    real = [GSettings(ctx), FishVars(ctx), Noctalia(ctx)]
    return {p.id: Memory(ctx, p) if ctx.sandbox else p for p in real}
