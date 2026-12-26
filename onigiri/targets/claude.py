"""Claude Code: a theme file of our own, and the one setting that selects it.

settings.json also holds permissions and hooks, and Claude Code ignores all of it if it is not valid JSON. So single
values are replaced in the text and the result is compared with the original before it goes on the stage.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from onigiri import color as c
from onigiri.ctx import Ctx
from onigiri.errors import TargetError
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets.apps import Before, json_get, json_set, newline, palette, tint
from onigiri.targets.base import Sources, Target
from onigiri.theme import Theme

CHOSEN = '"custom:onigiri"'
WRITTEN = "spinnerVerbs from the theme"  # what we wrote last, to tell it from verbs of your own


class Claude(Target):
    id = "claude"
    name = "Claude Code"
    section = "claude"
    summary = "A matching theme for the interface, diffs and messages."
    fields = (
        Field("claude.ansi", "bool", "Code in terminal colours", "Highlight code with the terminal's 16 colours instead of "
              "Claude Code's own.", default=True),
        Field("claude.spinner_verbs", "list", "Spinner words", "Shown while Claude works, instead of the built-in ones: "
              "Folding, Steaming, Wrapping..."),
    )

    def _own(self, ctx: Ctx) -> Path:
        return ctx.claude / "themes/onigiri.json"

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.claude.is_dir():
            return "Claude Code has not been used here yet"
        if not ctx.claude.is_relative_to(ctx.home):
            return "CLAUDE_CONFIG_DIR is outside your home folder"
        return None

    def render(self, theme: Theme, stage: Stage) -> None:
        if not stage.ctx.claude.is_dir():
            return
        path = stage.ctx.claude / "settings.json"
        stage.write(self._own(stage.ctx), theme_file(theme))
        text = stage.read(path) or ""
        old = self._parse(stage, path, text)
        before = Before(stage, self.id)
        new = text
        if old.get("theme") != json.loads(CHOSEN):
            before.values["theme"] = json_get(text, "theme") if old else None
            new = json_set(new, "theme", CHOSEN)
        new = self._verbs(new, [verb for verb in theme["claude.spinner_verbs"] or () if verb.strip()], before)
        if new != text:
            self._compare(old, self._parse(stage, path, new))
            stage.write(path, new)
        if before.values:
            before.save()

    def eject(self, stage: Stage) -> None:
        path, own, before = stage.ctx.claude / "settings.json", self._own(stage.ctx), Before(stage, self.id)
        text = stage.read(path) or ""
        try:
            old = self._parse(stage, path, text)
        except TargetError as error:
            stage.notes.append(f"{error.message}. It was left as it is.")
        else:
            new = text
            if old.get("theme") == json.loads(CHOSEN):
                new = json_set(new, "theme", before.values.get("theme", self._plain(stage.read(own))))
            new = self._verbs(new, [], before)
            if new != text:
                left = self._parse(stage, path, new)
                self._compare(old, left)
                stage.write(path, new) if left else stage.delete(path)
        before.forget()
        if stage.exists(own):
            stage.delete(own)

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        if any(change.path == self._own(ctx) and change.kind == "create" for change in files):
            return ["Claude Code picks the theme up by itself. If an open session does not, restart it once."]
        return []

    def sources(self, ctx: Ctx) -> Sources:
        return Sources([ctx.claude / "settings.json", ctx.claude / "themes", Before.file(ctx, self.id)])

    # ---- settings.json
    @staticmethod
    def _parse(stage: Stage, path: Path, text: str) -> dict:
        try:
            settings = json.loads(text) if text.strip() else {}
        except (ValueError, RecursionError) as error:
            raise TargetError(f"{stage.ctx.tilde(path)} is not valid JSON: {error}",
                              "Claude Code ignores all your settings until it is fixed. Fix it, or use --skip claude.") from None
        if not isinstance(settings, dict):
            raise TargetError(f"{stage.ctx.tilde(path)} does not hold a list of settings", "Fix it, or use --skip claude.")
        return settings

    @staticmethod
    def _compare(old: dict, new: dict) -> None:
        def others(settings: dict) -> list:
            return [(key, value) for key, value in settings.items() if key not in ("theme", "spinnerVerbs")]

        if others(old) != others(new):
            raise TargetError("Claude Code's settings.json could not be changed safely", "Leave it out with --skip claude.")

    @staticmethod
    def _plain(own: str | None) -> str:
        """The built-in theme closest to ours, for when nobody knows what was set before."""
        try:
            return json.dumps(json.loads(own or "{}")["base"].removesuffix("-ansi"))
        except (ValueError, KeyError, TypeError, AttributeError):
            return '"dark"'

    @staticmethod
    def _verbs(text: str, verbs: list[str], before: Before) -> str:
        """Set the theme's spinner words, or put your own back if the ones there are from an earlier theme."""
        now = json_get(text, "spinnerVerbs") if text.strip() else None
        try:  # compared by meaning, because Claude Code may have saved the file in its own layout
            ours = now is not None and json.loads(now) == json.loads(before.values.get(WRITTEN) or "null")
        except ValueError:
            ours = False
        if verbs:
            if not ours:
                before.values["spinnerVerbs"] = now
            raw = json.dumps({"mode": "replace", "verbs": verbs}, indent=2, ensure_ascii=False)
            before.values[WRITTEN] = raw = raw.replace("\n", newline(text) + "  ")
            return text if ours and now == raw else json_set(text, "spinnerVerbs", raw)
        if ours:
            text = json_set(text, "spinnerVerbs", before.values.get("spinnerVerbs"))
        before.values.pop("spinnerVerbs", None)
        before.values.pop(WRITTEN, None)
        return text


def theme_file(theme: Theme) -> str:
    p = palette(theme)
    dark = c.is_dark(p.bg)

    def shimmer(color: str) -> str:
        """A step away from the background, or towards it where there is no room left."""
        moved = c.adjust(color, lightness=0.1 if dark else -0.1)
        return moved if abs(c.oklch(moved)[0] - c.oklch(color)[0]) > 0.05 else c.ensure_contrast(c.mix(color, p.bg, 0.4), p.bg, 3)

    named = {"red": p.red, "blue": p.blue, "green": p.green, "yellow": p.yellow, "purple": p.magenta,
             "orange": c.mix(p.red, p.yellow, 0.5), "pink": c.mix(p.magenta, p.red, 0.45), "cyan": p.cyan}
    rainbow = {**{name: named[name] for name in ("red", "orange", "yellow", "green", "blue")},
               "indigo": c.mix(p.blue, p.magenta, 0.5), "violet": p.magenta}
    groups: list[dict[str, str]] = [
        {"claude": p.accent, "claudeShimmer": shimmer(p.accent), "text": p.text, "inverseText": p.bg, "inactive": p.muted,
         "inactiveShimmer": p.subtext, "subtle": c.ensure_contrast(p.border, p.bg, 3), "suggestion": p.secondary,
         "permission": p.info, "permissionShimmer": shimmer(p.info), "remember": p.info},
        {"success": p.success, "error": p.error, "warning": p.warning, "warningShimmer": shimmer(p.warning), "merged": p.magenta},
        {"promptBorder": p.muted, "promptBorderShimmer": p.subtext, "planMode": p.cyan, "autoAccept": p.magenta,
         "bashBorder": p.error, "ide": p.blue, "fastMode": p.yellow, "fastModeShimmer": shimmer(p.yellow),
         "effortUltra": shimmer(p.magenta)},
        # Backgrounds behind code: weak enough for the text on them
        {"diffAdded": tint(p.bg, p.success, 0.16, p.text), "diffRemoved": tint(p.bg, p.error, 0.16, p.text),
         "diffAddedDimmed": tint(p.bg, p.success, 0.08, p.text), "diffRemovedDimmed": tint(p.bg, p.error, 0.08, p.text),
         "diffAddedWord": tint(p.bg, p.success, 0.36, p.text), "diffRemovedWord": tint(p.bg, p.error, 0.36, p.text)},
        {"userMessageBackground": p.surface, "userMessageBackgroundHover": p.overlay,
         "bashMessageBackgroundColor": tint(p.bg, p.error, 0.1, p.text), "memoryBackgroundColor": tint(p.bg, p.info, 0.1, p.text),
         "composerSidebarBackground": c.mix(p.bg, p.surface, 0.5), "selectionBg": tint(p.bg, p.fg, 0.22, p.text)},
        {"rate_limit_fill": p.accent, "rate_limit_empty": p.overlay, "briefLabelYou": p.secondary, "briefLabelClaude": p.accent},
        {f"{name}_FOR_SUBAGENTS_ONLY": color for name, color in named.items()},
        {f"rainbow_{name}": color for name, color in rainbow.items()},
        {f"rainbow_{name}_shimmer": shimmer(color) for name, color in rainbow.items()},
    ]
    body = ",\n\n".join(",\n".join(f'    "{token}": "{color}"' for token, color in group.items()) for group in groups)
    base = ("dark" if dark else "light") + ("-ansi" if theme["claude.ansi"] else "")
    return f'{{\n  "name": "Onigiri",\n  "base": "{base}",\n  "overrides": {{\n{body}\n  }}\n}}\n'


TARGETS: tuple[Target, ...] = (Claude(),)
