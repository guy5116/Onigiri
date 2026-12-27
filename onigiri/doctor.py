"""`onigiri doctor`: look for problems, change nothing."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass

from onigiri.ctx import Ctx
from onigiri.engine import Engine
from onigiri.errors import OnigiriError, ThemeError
from onigiri.targets import all_targets
from onigiri.theme import Library


@dataclass(frozen=True)
class Finding:
    level: str  # ok, warn, bad
    message: str
    hint: str = ""


def _engine(ctx: Ctx, engine: Engine) -> Iterator[Finding]:
    if engine.interrupted() and engine.cut_off():
        yield Finding("bad", "The last change was cut off half way.", "Run: onigiri recover")
    if engine.damaged():
        yield Finding("bad", "Onigiri's own notes (state.json) are damaged, so undo is not possible.",
                      "Your backups are not affected: onigiri backup list")
    for text in engine.unfinished():
        yield Finding("warn", f"Not finished: undo of “{text}.", "Run: onigiri undo")
    damaged = engine.backups.damaged()
    for text in damaged:
        yield Finding("bad", f"Damaged backup {text}", "Delete it with: onigiri backup delete <id>")
    count = len(engine.backups.list())
    if not damaged:
        yield Finding("ok", f"All {count} backups are intact." if count else "No backups yet.",
                      "" if count else "Make one with: onigiri backup create")


def _themes(ctx: Ctx, engine: Engine) -> Iterator[Finding]:
    library = Library(ctx)
    good = 0
    for theme in library.all():
        if isinstance(theme, ThemeError):
            yield Finding("bad", theme.message, theme.hint)
            continue
        good += 1
        wallpaper = theme.wallpaper()
        if wallpaper and not wallpaper.is_file():
            yield Finding("warn", f"Theme {theme.slug}: its wallpaper {ctx.tilde(wallpaper)} is gone.",
                          f"Pick another: onigiri set wallpaper.path=... --theme {theme.slug}")
        for warning in theme.warnings if not theme.builtin else ():
            yield Finding("warn", f"Theme {theme.slug}: {warning}")
    yield Finding("ok", f"{good} themes load fine.")
    slug = engine.state()["theme"]
    if not slug:
        if engine.traces():
            yield Finding("warn", "Something of an earlier theme is left in your configs.", "Take it out with: onigiri eject")
        return
    try:
        theme = library.load(slug)
        plan = engine.plan(theme)
    except OnigiriError as error:
        yield Finding("bad", f"The theme in use cannot be loaded: {error.message}", error.hint)
        return
    for problem in plan.problems:
        yield Finding("bad" if problem.fatal else "warn", f"{problem.target}: {problem.message}", problem.hint)
    for text in plan.notes:
        yield Finding("warn", text)
    if plan.empty:
        yield Finding("ok", f"{theme.name} is fully in place.")
    elif not engine.unfinished():  # else that is the reason, and has been said
        places = [ctx.tilde(f.path) for f in plan.files] + [s.key for s in plan.settings]
        more = f" and {len(places) - 4} more" if len(places) > 4 else ""
        yield Finding("warn", f"Something changed since {theme.name} was applied: {', '.join(places[:4])}{more}",
                      "See: onigiri apply --dry-run. Put it back with: onigiri apply")


def _files(ctx: Ctx) -> Iterator[Finding]:
    """Configs that belong to root are a classic after `sudo nano`: every later write fails."""
    foreign = []
    for target in all_targets():
        if target.detect(ctx):
            continue
        for path in target.sources(ctx).paths:
            try:
                if path.exists() and path.stat().st_uid != os.getuid():
                    foreign.append(ctx.tilde(path))
            except OSError:
                foreign.append(ctx.tilde(path))
    if foreign:
        yield Finding("bad", f"These are not yours, so they cannot be themed: {', '.join(sorted(set(foreign)))}",
                      "Usually the result of `sudo nano`. Fix: sudo chown $USER: <file>")
    else:
        yield Finding("ok", "All configs belong to you.")


def _boot(ctx: Ctx) -> Iterator[Finding]:
    from onigiri.boot.client import Boot

    boot = Boot(ctx)
    supported = [part for part, why in boot.supported().items() if not why]
    if not supported:
        return
    problem = boot.helper_problem()
    if problem:
        yield Finding("warn", f"Boot {' and '.join(supported)}: {problem}")
    else:
        yield Finding("ok", "The boot helper is installed and unchanged.")


def examine(ctx: Ctx) -> Iterator[Finding]:
    engine = Engine(ctx)
    for part in (lambda: _engine(ctx, engine), lambda: _themes(ctx, engine), lambda: _files(ctx), lambda: _boot(ctx)):
        try:
            yield from part()
        except OnigiriError as error:
            yield Finding("bad", error.message, error.hint)
