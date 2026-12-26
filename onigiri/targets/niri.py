"""niri itself: borders, gaps, corners, shadow, blur, animations, cursor, hotkeys.

Everything goes into onigiri.kdl next to niri's config.kdl, which includes it as its last line. niri merges sections, so a
section here changes only what it names. The rest of your config keeps working as you wrote it.

Window rules are not merged; the last one that fits a window wins, and ours come last. To keep your own exceptions ("no
round corners for this app") alive, our general rules leave out every window that one of your rules treats specially for
the same setting. Your rule stays the one that counts, also when you edit it later.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from onigiri import color as c
from onigiri import kdl, keys
from onigiri.ctx import Ctx, Result
from onigiri.errors import OnigiriError
from onigiri.kdl import Node, make
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets.base import HEADER, Problem, Sources, Target
from onigiri.targets.terminals import stay_below
from onigiri.theme import Theme

SYSTEM_CONFIG = Path("/etc/niri/config.kdl")
INCLUDES_SINCE = (25, 11)
BLUR_SINCE = (26, 4)  # also: include optional=true
SHADOW_STRENGTH = 0.47  # that of niri's own default, #0007
# App ids of terminals that Onigiri can make see-through
TERMINALS = r"^(kitty|Alacritty|foot(client)?|com\.mitchellh\.ghostty|org\.wezfurlong\.wezterm)$"
# A window rule that only asks about focus is still a rule for all apps
_FOCUS = {"is-active", "is-focused", "is-active-in-column"}

FIELDS = (
    Field("niri.border", "bool", "Border", "A line around every window."),
    Field("niri.border_width", "int", "Border width", min=0, max=32, unit="px"),
    Field("niri.border_active", "color", "Focused window", "Border and tab of the window you work in.",
          lambda r: r("colors.accent")),
    Field("niri.border_active2", "color", "Second colour", "Makes the focused window's border and ring a gradient."),
    Field("niri.border_angle", "int", "Gradient angle", "0 runs upwards, 90 to the right.", min=0, max=359, unit="°"),
    Field("niri.border_inactive", "color", "Other windows", default=lambda r: r("colors.border")),
    Field("niri.border_urgent", "color", "Window that wants attention", default=lambda r: r("colors.error")),
    Field("niri.ring", "bool", "Focus ring", "A line around the focused window only. Takes no space, unlike the border."),
    Field("niri.ring_width", "int", "Focus ring width", min=0, max=32, unit="px"),
    Field("niri.ring_active", "color", "Focus ring colour", default=lambda r: r("niri.border_active"), advanced=True),
    Field("niri.ring_inactive", "color", "Focus ring on other screens", default=lambda r: r("niri.border_inactive"),
          advanced=True),
    Field("niri.gaps", "int", "Gaps", "Space between windows.", min=0, max=128, unit="px"),
    Field("niri.corner_radius", "int", "Round corners",
          "0 is square. Apps that have a corner rule of their own in your niri config keep it.", min=0, max=64, unit="px"),
    Field("niri.inactive_opacity", "float", "Opacity of other windows", "1 is solid.", min=0.2, max=1),
    Field("niri.shadow", "bool", "Shadow"),
    Field("niri.shadow_softness", "int", "Shadow softness", min=0, max=200, unit="px"),
    Field("niri.shadow_spread", "int", "Shadow size", "How far it reaches beyond the window.", min=-100, max=100, unit="px"),
    Field("niri.shadow_offset", "int", "Shadow offset", "How far it falls below the window.", min=-100, max=100, unit="px"),
    Field("niri.shadow_color", "color", "Shadow colour"),
    Field("niri.blur", "bool", "Blur", "Blurs what shines through see-through windows. Needs niri 26.04."),
    Field("niri.blur_passes", "int", "Blur strength", "Each step doubles it, and costs a little speed.", min=1, max=8),
    Field("niri.blur_noise", "float", "Blur grain", min=0, max=1, advanced=True),
    Field("niri.blur_saturation", "float", "Blur saturation", "1 keeps the colours as they are.", min=0, max=5, advanced=True),
    Field("niri.animations", "bool", "Animations"),
    Field("niri.animation_speed", "float", "Animation speed", "2 is twice as fast, 0.5 half as fast.", min=0.2, max=5,
          unit="×"),
    Field("niri.backdrop", "color", "Overview background", "Behind the workspaces when you zoom out.",
          lambda r: r("colors.surface"), advanced=True),
)


def _block(name: str, children: Iterable[Node | None]) -> Node | None:
    """A section, or None if it has nothing to say."""
    found = [child for child in children if child]
    return make(name, children=found) if found else None


def _set(theme: Theme, name: str, key: str) -> Node | None:
    value = theme.get(key)
    return None if value is None else make(name, value)


def _switch(theme: Theme, key: str) -> Node | None:
    value = theme.get(key)
    return None if value is None else make("on" if value else "off")


# ---- sections
def _line(theme: Theme, name: str, key: str) -> Node | None:
    """The border or the focus ring. Naming a colour also ends a gradient that your config has."""
    active, second, angle = theme.get(f"niri.{key}_active"), theme.get("niri.border_active2"), theme.get("niri.border_angle")
    gradient = second and make("active-gradient", props={"from": active, "to": second, "angle": 45 if angle is None else angle})
    return _block(name, (_switch(theme, f"niri.{key}"), _set(theme, "width", f"niri.{key}_width"),
                         make("active-color", active), gradient,
                         _set(theme, "inactive-color", f"niri.{key}_inactive"),
                         _set(theme, "urgent-color", "niri.border_urgent")))


def _shadow(theme: Theme) -> Node | None:
    offset, color = theme.get("niri.shadow_offset"), theme.get("niri.shadow_color")
    return _block("shadow", (_switch(theme, "niri.shadow"), _set(theme, "softness", "niri.shadow_softness"),
                             _set(theme, "spread", "niri.shadow_spread"),
                             None if offset is None else make("offset", props={"x": 0, "y": offset}),
                             make("color", c.with_alpha(color, SHADOW_STRENGTH)) if color else None))


def _layout(theme: Theme) -> Node | None:
    active, urgent = theme.get("niri.border_active"), theme.get("niri.border_urgent")
    tabs = [make("active-color", active), make("inactive-color", theme.get("niri.border_inactive")),
            make("urgent-color", urgent)]
    return _block("layout", (_set(theme, "gaps", "niri.gaps"), _line(theme, "border", "border"),
                             _line(theme, "focus-ring", "ring"), _shadow(theme), make("tab-indicator", children=tabs),
                             make("insert-hint", children=[make("color", c.with_alpha(active, 0.4))])))


def _animations(theme: Theme) -> Node | None:
    speed = theme.get("niri.animation_speed")
    return _block("animations", (_switch(theme, "niri.animations"), make("slowdown", round(1 / speed, 3)) if speed else None))


def _blur(theme: Theme) -> Node | None:
    return _block("blur", (_switch(theme, "niri.blur"), _set(theme, "passes", "niri.blur_passes"),
                           _set(theme, "noise", "niri.blur_noise"), _set(theme, "saturation", "niri.blur_saturation")))


def _recent_windows(theme: Theme) -> Node | None:
    """Alt+Tab. The highlight is a large area behind the window, so the accent is toned down. The window's title stands on
    it, and niri always writes that in white."""
    active = c.mix(theme.get("colors.background"), theme.get("niri.border_active"), 0.6)
    highlight = make("highlight", children=[
        make("active-color", c.ensure_contrast(active, "#ffffff")),
        make("urgent-color", c.ensure_contrast(theme.get("niri.border_urgent"), "#ffffff"))])
    radius = theme.get("niri.corner_radius")
    if radius is not None:
        highlight.children.append(make("corner-radius", radius))
    return make("recent-windows", children=[highlight])


def _cursor(theme: Theme) -> Node | None:
    return _block("cursor", (_set(theme, "xcursor-theme", "cursor.theme"), _set(theme, "xcursor-size", "cursor.size")))


# ---- window rules
def _heads(rules: Iterable[Node], sets: Callable[[Node], bool]) -> list[list[Node]]:
    """Where one setting of the theme goes, as the match and exclude lines of our rules: all windows except those that your
    own rules treat specially.

    A rule counts as special if it asks for more than focus, for example for an app. A general rule of yours is what the
    theme replaces; the windows it leaves out are left out by ours as well, and rules before it no longer matter. What a
    special rule excludes would get the setting from neither side, so it needs a rule of its own.
    """
    special: list[tuple[list[Node], list[Node]]] = []  # the windows of a rule, and what it excludes
    for rule in filter(sets, rules):
        matches, excludes = ([n for n in rule.children if n.name == name] for name in ("match", "exclude"))
        if matches and all(set(m.props) - _FOCUS for m in matches):
            special.append((matches, excludes))
        else:
            special = [(excludes, [])]

    def leave_out(entries: Sequence[tuple[list[Node], list[Node]]]) -> list[Node]:
        lines = {kdl.inline(n): _line_for("exclude", n) for windows, _ in entries for n in windows}
        return list(lines.values())

    heads = [leave_out(special)]
    for i, (matches, excludes) in enumerate(special):
        missed = [_line_for("match", m, e) for m in matches for e in excludes if not m.props.keys() & e.props.keys()]
        if missed:
            heads.append([*missed, *leave_out(special[:i] + special[i + 1:])])
    return heads


def _line_for(name: str, *nodes: Node) -> Node:
    return make(name, props={key: value.data for node in nodes for key, value in node.props.items()})


def _blurs(rule: Node) -> bool:
    effect = rule.child("background-effect")
    return bool(effect and effect.child("blur"))


def _describe(rule: Node) -> str:
    if rule.child("match"):
        return "Windows that a rule of yours leaves out"
    return "All windows" + (", except those that your own rules treat specially" if rule.child("exclude") else "")


def _window_rules(theme: Theme, own: Sequence[Node], blur: bool) -> list[tuple[str, Node]]:
    """(comment, rule)"""
    radius, opacity = theme.get("niri.corner_radius"), theme.get("niri.inactive_opacity")
    everywhere: list[tuple[Callable[[Node], bool], Node]] = []
    if radius is not None:
        everywhere += [(lambda r: bool(r.child("geometry-corner-radius")), make("geometry-corner-radius", radius)),
                       (lambda r: bool(r.child("clip-to-geometry")), make("clip-to-geometry", True))]
    if blur:
        everywhere.append((_blurs, make("background-effect", children=[make("blur", True)])))
    grouped: dict[str, Node] = {}  # settings for the same windows share a rule
    for sets, setting in everywhere:
        for head in _heads(own, sets):
            rule = grouped.setdefault("\n".join(map(kdl.inline, head)), make("window-rule", children=head))
            rule.children.append(setting)
    rules = [(_describe(rule), rule) for rule in grouped.values()]
    see_through = make("draw-border-with-background", False)
    if opacity is not None:
        inactive = make("match", props={"is-active": False})
        for head in _heads(own, lambda r: bool(r.child("opacity"))):
            matches = [_line_for("match", n, inactive) for n in head if n.name == "match"
                       if "is-active" not in n.props or n.props["is-active"].data is False]
            if not matches and any(n.name == "match" for n in head):
                continue
            rules.append(("Windows you are not working in", make("window-rule", children=[
                *(matches or [inactive]), *(n for n in head if n.name == "exclude"), make("opacity", opacity),
                *([see_through] if opacity < 1 else [])])))
    if (theme.get("terminal.opacity") or 1) < 1:
        rules.append(("Without this, the border colour would shine through see-through terminals", make("window-rule", children=[
            make("match", props={"app-id": TERMINALS}), see_through])))
    return rules


# ---- the target
def _version(ctx: Ctx) -> tuple[int, int] | None:
    found = re.match(r"niri (\d+)\.(\d+)", ctx.runner.run(["niri", "--version"], effect=False, timeout=5).out)
    return (int(found[1]), int(found[2])) if found else None


class Niri(Target):
    id = "niri"
    name = "niri"
    section = "niri"
    summary = "Borders, gaps, corners, shadow, blur, animations, mouse cursor and hotkeys."
    fields = FIELDS

    def detect(self, ctx: Ctx) -> str | None:
        if not ctx.has("niri"):
            return "niri is not installed"
        if (_version(ctx) or INCLUDES_SINCE) < INCLUDES_SINCE:
            return "niri 25.11 or newer is needed (older ones cannot include files)"
        config = keys.config_path(ctx)
        if not config.is_relative_to(ctx.home) and not config.is_relative_to(ctx.config):
            return f"your niri config is outside your home folder ({config})"
        if not config.is_file():
            # A config with nothing but our include would leave you without any hotkeys, so we never make one.
            if SYSTEM_CONFIG.is_file():
                return f"niri uses {SYSTEM_CONFIG}; copy it to {ctx.tilde(config)} first"
            return f"niri has no config yet; start niri once and it makes {ctx.tilde(config)}"
        return None

    def render(self, theme: Theme, stage: Stage) -> None:
        ctx = stage.ctx
        config, own = keys.config_path(ctx), keys.own_file(ctx)
        recent = (_version(ctx) or BLUR_SINCE) >= BLUR_SINCE
        stage.write(own, self._text(theme, stage, recent))
        if stage.read_bytes(config) is None:
            stage.notes.append(f"niri has no config at {ctx.tilde(config)}, so nothing loads {ctx.tilde(own)} yet.")
            return
        if not self._hooked_by_hand(stage):
            stay_below(stage, config, "niri", r'^include "noctalia\.kdl"$')
            optional = "optional=true " if recent else ""  # niri then starts even if onigiri.kdl gets lost
            stage.set_block(config, "niri", f'include {optional}"{own.name}"', comment="//")
        self._note_later_settings(stage, own)

    def _text(self, theme: Theme, stage: Stage, recent: bool) -> str:
        if not recent and _blur(theme):
            stage.notes.append("Blur needs niri 26.04 or newer, so it is left out.")
        blur = recent and theme.get("niri.blur") is True
        yours = []
        if blur or any(theme.get(f"niri.{k}") is not None for k in ("corner_radius", "inactive_opacity")):
            niri = keys.NiriConfig(stage.ctx, stage.read_bytes)  # only read if we are about to add general rules
            yours = [node for _, node in niri.nodes if node.name == "window-rule"]
        overview = make("overview", children=[make("backdrop-color", theme.get("niri.backdrop"))])
        parts = [f"// {HEADER}\n"]
        for section in (_layout(theme), overview, _recent_windows(theme), _animations(theme), _blur(theme) if recent else None,
                        _cursor(theme)):
            if section:
                parts.append(kdl.dump(section))
        parts += [f"// {comment}\n{kdl.dump(rule)}" for comment, rule in _window_rules(theme, yours, blur)]
        binds = self._binds(theme, stage)
        if binds:
            parts.append(binds)
        return "\n".join(parts)

    def _binds(self, theme: Theme, stage: Stage) -> str:
        found = keys.overrides(stage.ctx, theme)
        if not found:
            return ""
        lines = []
        for origin, comment in (("theme", "from the theme"), ("you", "yours, from `onigiri keys`")):
            mine = [bind for bind in found if bind.origin == origin]
            if mine:
                lines += ["\n"] * bool(lines) + [f"    // {comment}\n"]
            lines += [f"    {keys.to_kdl(bind)}{' // off' if bind.action == keys.DISABLED else ''}\n" for bind in mine]
        before = keys.warnings(stage.ctx, keys.config_binds(stage.ctx))
        stage.notes += [w for w in keys.warnings(stage.ctx, keys.effective_binds(stage.ctx, theme)) if w not in before]
        return "binds {\n" + "".join(lines) + "}\n"

    def _hooked_by_hand(self, stage: Stage) -> bool:
        """You may have put the include somewhere yourself. Then it stays where it is and there is no marked block."""
        without = Stage(stage.ctx, stage)
        without.remove_block(keys.config_path(stage.ctx), "niri")
        try:
            return bool(keys.NiriConfig(stage.ctx, without.read_bytes).hooks)
        except OnigiriError:
            return False  # check() has more to say about a config that cannot be read

    def _note_later_settings(self, stage: Stage, own: Path) -> None:
        try:
            niri = keys.NiriConfig(stage.ctx, stage.read_bytes)
            ours = {node.name for node in kdl.parse(stage.read(own) or "")}
        except OnigiriError:
            return
        if not niri.hooks:
            return
        later = [(path, node) for path, node in niri.nodes[niri.hooks[-1][2]:] if node.name in ours]
        if later:
            path, node = later[0]
            names = ", ".join(dict.fromkeys(node.name for _, node in later))
            stage.notes.append(f"{stage.ctx.tilde(path)} sets {names} after the Onigiri include (line {node.line}). What comes "
                               "later wins over the theme. Move it above the include if you do not want that.")

    # ---- checking
    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        ctx = stage.ctx
        config, own = keys.config_path(ctx), keys.own_file(ctx)
        if stage.read_bytes(config) is None:
            return []
        without = Stage(ctx, stage)
        without.write(own, "")  # your config as if there was no Onigiri
        try:
            result = self._validate(stage)
            original = result if result.ok else self._validate(without)
        except OSError as error:  # no room for the copy, for example
            result = original = Result(126, "", str(error))
        except OnigiriError as error:
            return [Problem(self.id, f"your niri config cannot be read: {error.message}", error.hint)]
        if result.ok:
            return []
        if result.code in (124, 126, 127):  # the codes of Runner for programs that did not run properly
            return [Problem(self.id, f"niri's own check did not run, so the new settings are not checked: {result.err}",
                            fatal=False)]
        if not original.ok:
            return [Problem(self.id, f"your niri config already has an error, which is not the theme's fault: "
                            f"{original.err}", "Fix it first; `niri validate` shows the place.")]
        return [Problem(self.id, f"niri does not accept the result: {result.err}",
                        "This looks like a bug in Onigiri. Use --skip niri to apply the rest.")]

    def _validate(self, stage: Stage) -> Result:
        """`niri validate` on a copy of the config and everything it includes. `err` is niri's complaint in one line.

        The copy keeps the full path of each file, so relative includes work, also `../other.kdl`. Absolute ones lead to the
        real files, which is fine: they are only read, and we never change them. The exception is an absolute include of our
        own file, which is pointed at the copy.
        """
        ctx = stage.ctx
        niri = keys.NiriConfig(ctx, stage.read_bytes)
        own = keys.own_file(ctx)
        with tempfile.TemporaryDirectory(prefix="onigiri-niri-") as folder:
            root = os.path.realpath(folder)

            def copy_of(path: Path) -> Path:
                return Path(f"{root}{path}")

            files = {path: niri.files[path].decode("utf-8") for path in niri.relative if path in niri.files}
            for path, node, _ in reversed(niri.hooks):
                if path in files:
                    files[path] = f"{files[path][:node.start]}include {kdl.quote(str(copy_of(own)))}{files[path][node.end:]}"
            files[own] = stage.read(own) or ""
            for path, text in files.items():
                if not os.path.normpath(copy_of(path)).startswith(f"{root}/"):
                    continue  # so many ../ that it would leave our folder; never write there
                os.makedirs(copy_of(path).parent, exist_ok=True)
                copy_of(path).write_text(text, encoding="utf-8", newline="")
            result = ctx.runner.run(["niri", "validate", "-c", copy_of(niri.path)], effect=False, timeout=15)
        return Result(result.code, "", explain(result.err).replace(root, "").replace(f"{ctx.home}/", "~/"))

    # ----
    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """niri watches its config and all includes, and reloads by itself."""
        if os.path.exists(os.environ.get("NIRI_SOCKET", "")):
            return []
        return ["niri is not running here. It uses the new settings when it starts."]

    def eject(self, stage: Stage) -> None:
        ctx = stage.ctx
        config, own = keys.config_path(ctx), keys.own_file(ctx)
        stage.remove_block(config, "niri")
        try:
            hooks = keys.NiriConfig(ctx, stage.read_bytes).hooks
        except OnigiriError:
            hooks = []
        for path, node, _ in reversed(hooks):  # includes you added by hand would point to nothing and stop niri from loading
            text = stage.read(path) or ""
            head, tail = text[:node.start], text[node.end:]
            stage.write(path, head + re.sub(r"\A[ \t]*;?[ \t]*(\r?\n)?", "", tail))
        if stage.exists(own):
            stage.delete(own)

    def sources(self, ctx: Ctx) -> Sources:
        """The whole niri folder, and included files elsewhere in your home."""
        config = keys.config_path(ctx)
        paths = [config.parent] if config.parent == ctx.config / "niri" else [config, keys.own_file(ctx)]
        try:
            included = keys.NiriConfig(ctx).files
        except OnigiriError:
            included = {}
        for path in map(keys.on_disk, included):
            if path.suffix == ".kdl" and path.is_relative_to(ctx.home) and not any(path.is_relative_to(p) for p in paths):
                paths.append(path)
        return Sources(paths)


def explain(output: str) -> str:
    """The point of niri's error message in one line: "cfg/keys.kdl line 3: invalid key: Foo"."""
    reports, current = [], None
    for line in output.splitlines():
        if found := re.match(r"(?:Error:)?\s*× (.*)", line):
            current = {"reason": found[1].strip(), "file": "", "line": "", "seen": ""}
            reports.append(current)
        elif current is None:
            continue
        elif found := re.match(r"\s*[├╰]─▶ (.*)", line):
            current["reason"] = found[1].strip()  # the last cause is the precise one
        elif found := re.search(r"╭─\[(.+?):\d+:\d+\]", line):
            current["file"] = found[1]
        elif not current["file"] and (found := re.match(r"\s*│ (.*)", line)):
            glue = "" if current["reason"].endswith(("/", "-")) else " "  # long reasons are broken there, or at a space
            current["reason"] += glue + found[1].strip()
        elif found := re.match(r"\s*(\d+) │", line):
            current["seen"] = found[1]
        elif re.match(r"\s*· .*\S", line) and not current["line"]:
            current["line"] = current["seen"]  # the marks stand below the line they are about
    vague = ("error loading config", "error parsing", "error parsing KDL", "failed to parse included config")
    telling = [r for r in reports if r["reason"] not in vague]
    if not telling:
        return " ".join(output.split())[:300] or "no reason given"
    best = telling[0]
    place = f"{best['file']} line {best['line']}: " if best["file"] and best["line"] else ""
    return (place + best["reason"])[:400]


TARGETS: tuple[Target, ...] = (Niri(),)
