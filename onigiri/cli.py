"""The command line. Every command does one thing the GUI can do too; the logic lives elsewhere."""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import shlex
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from onigiri import __version__
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError
from onigiri.stage import count, visible

if TYPE_CHECKING:
    from onigiri.backup import Backup, Backups
    from onigiri.engine import Engine, Outcome
    from onigiri.keys import Bind
    from onigiri.stage import SettingChange
    from onigiri.theme import Theme

EXAMPLES = """\
start here:
  onigiri                       open the editor window
  onigiri list                  see all themes
  onigiri apply ume --dry-run   show what would change
  onigiri apply ume             change it (undo with: onigiri undo)

make it yours:
  onigiri new mine --image ~/Pictures/wall.png     colours from a picture
  onigiri set accent=#e46767 niri.border_width=3   change the current theme
  onigiri keys set Mod+T 'spawn "kitty"'           change a hotkey

stay safe:
  onigiri backup create "before the weekend"
  onigiri backup restore latest
"""


class Out:
    """Colour only on a real terminal, and never if NO_COLOR is set."""

    def __init__(self) -> None:
        self.fancy = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"

    def style(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.fancy else text

    def bold(self, text: str) -> str:
        return self.style(text, "1")

    def dim(self, text: str) -> str:
        return self.style(text, "2")

    def good(self, text: str) -> str:
        return self.style(text, "32")

    def bad(self, text: str) -> str:
        return self.style(text, "31")

    def warn(self, text: str) -> str:
        return self.style(text, "33")

    def swatch(self, color: str, width: int = 2) -> str:
        from onigiri.color import sgr

        return f"\033[{sgr(color, background=True)}m{' ' * width}\033[0m" if self.fancy else ""

    def diff(self, text: str) -> str:
        if not self.fancy:
            return text
        paint = {"+": "32", "-": "31", "@": "36"}
        return "\n".join(self.style(line, paint[line[0]]) if line[:1] in paint else line for line in text.split("\n"))


out = Out()


def say(*parts: object) -> None:
    print(*parts)


def note(text: str) -> None:
    print(text, file=sys.stderr)


def clean(text: str) -> str:
    """Names and descriptions from themes are data: no control characters reach the terminal."""
    import unicodedata

    return "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")


def line(text: str) -> str:
    return visible(text).replace("\n", "\\n")


def place(ctx: Ctx, path: Path | str) -> str:
    return visible(ctx.tilde(path))


def names(text: str | None) -> list[str] | None:
    """--only kitty,niri"""
    if text is None:
        return None
    found = [name.strip() for name in text.split(",") if name.strip()]
    if not found:  # an empty variable in a script must not mean "all of them"
        raise OnigiriError("--only and --skip need the name of a target", "See `onigiri targets`.")
    return found


def confirm(question: str, args: argparse.Namespace) -> bool:
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        raise OnigiriError("this needs a yes, and there is nobody to ask", "Add --yes if you are sure.")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def progress(message: str) -> None:
    if sys.stderr.isatty():
        note(out.dim(f"  {message}"))


def engine(ctx: Ctx, progress: Callable[[str], None] | None = progress) -> Engine:
    from onigiri.engine import Engine

    return Engine(ctx, progress)


def library(ctx: Ctx):
    from onigiri.theme import Library

    return Library(ctx)


def current_slug(ctx: Ctx, wanted: str | None = None) -> str:
    slug = wanted or engine(ctx).state()["theme"]
    if not slug:
        raise OnigiriError("no theme is in use yet", "Name one, or start with `onigiri apply <theme>`. See `onigiri list`.")
    return slug


def when(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def size(count: int) -> str:
    return f"{count / 1048576:.1f} MB" if count >= 1048576 else f"{max(1, round(count / 1024))} KB" if count else "0"


# ---- themes
def cmd_list(ctx: Ctx, args: argparse.Namespace) -> int:
    now = engine(ctx).state()["theme"]
    lib = library(ctx)
    rows = []
    for theme in lib.all():
        if isinstance(theme, ThemeError):
            note(out.warn(f"! {theme.message}"))
            continue
        rows.append(theme)
    if args.json:
        say(json.dumps([{"slug": t.slug, "name": t.name, "mode": t.mode, "builtin": t.builtin, "current": t.slug == now,
                         "description": t.description} for t in rows], indent=1))
        return 0
    width = max((len(t.slug) for t in rows), default=0)
    for theme in rows:
        colors = "".join(out.swatch(theme[f"colors.{name}"])
                         for name in ("background", "surface", "text", "accent", "secondary", "success"))
        mark = out.good("●") if theme.slug == now else " "
        kind = "" if theme.builtin else out.dim(" (yours)")
        say(f"{mark} {out.bold(theme.slug.ljust(width))}  {colors}  {clean(theme.description) or theme.mode}{kind}")
    return 0


def _shown(value: Any) -> str:
    if value is None:
        return out.dim("not set, left alone")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return visible(", ".join(value))
    return visible(str(value))


def cmd_show(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema

    theme = library(ctx).load(current_slug(ctx, args.theme))
    if args.json:
        say(json.dumps({key: theme.get(key) for key in schema.fields()}, indent=1))
        return 0
    say(out.bold(clean(theme.name)), out.dim(f"({theme.slug}, {theme.mode})"), clean(theme.description))
    for warning in theme.warnings:
        note(out.warn(f"! {clean(warning)}"))
    for section, specs in schema.by_section().items():
        rows = [s for s in specs if s.key in theme.values or (args.all and s.kind != "map")]
        if not rows:
            continue
        say(f"\n{out.bold(schema.SECTIONS.get(section, section))}")
        for spec in rows:
            value = theme.get(spec.key)
            if spec.kind == "map":
                for name, action in value.items():
                    say(f"  {visible(name):<28} {visible(action)}")
                continue
            swatch = out.swatch(value) + " " if spec.kind == "color" and value and out.fancy else ""
            derived = "" if spec.key in theme.values else out.dim("  (derived)")
            say(f"  {spec.key:<28} {swatch}{_shown(value)}{derived}")
    return 0


def cmd_settings(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema

    for section, specs in schema.by_section([args.section] if args.section else None).items():
        say(out.bold(f"{schema.SECTIONS.get(section, section)}"))
        for spec in specs:
            kind = "|".join(spec.choices) if spec.kind == "enum" else spec.kind
            if spec.min is not None and spec.max is not None:
                kind = f"{spec.min:g}-{spec.max:g}{spec.unit}"
            say(f"  {spec.key:<30} {out.dim(kind):<24} {spec.label}{'. ' + spec.help if spec.help else ''}")
    return 0


def cmd_new(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.theme import parse

    lib = library(ctx)
    if args.image:
        from onigiri import images

        image = Path(args.image).expanduser().resolve()
        start = lib.load(args.base) if args.base else parse('[colors]\nbackground="#000"\ntext="#fff"\naccent="#f00"\n', "new")
        theme = start.repainted({**images.palette(image, args.mode), "wallpaper.path": str(image)})
    else:
        theme = lib.load(args.base or current_slug(ctx))
    made = lib.create(args.name, theme)
    say(f"Created {out.bold(made.slug)}. See it with: onigiri apply {made.slug} --dry-run")
    return 0


def cmd_set(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema
    from onigiri.theme import given_up

    lib = library(ctx)
    theme = lib.load(current_slug(ctx, args.theme))
    for warning in theme.warnings:
        note(out.warn(f"! {clean(warning)}"))
    changes: dict[str, Any] = {}
    for pair in args.settings:
        key, equals, value = pair.partition("=")
        spec = schema.field(key.strip())
        if args.unset:
            changes[spec.key] = None
        elif not equals:
            raise OnigiriError(f"{pair!r} is not of the form setting=value", "Example: onigiri set accent=#e46767")
        else:
            changes[spec.key] = spec.parse(value)
    saved = lib.save(theme.with_values(changes))
    for key in changes:
        say(f"{key} = {_shown(saved.get(key))}")
    lost = given_up(theme, saved, changes)
    if lost:
        say(out.dim(f"Automatic again, because they could not be read any more: {', '.join(lost)}"))
    for text, ground in saved.hard_to_read():
        if text in changes or ground in changes:
            note(out.warn(f"! {text} is hard to read on {ground}"))
    if theme.builtin:
        say(out.dim(f"This made your own copy of {theme.slug}. Go back to the original with: onigiri reset {theme.slug}"))
    if args.apply:
        return _apply(ctx, saved, args)
    say(out.dim(f"Saved. Use it with: onigiri apply {saved.slug}"))
    return 0


def cmd_get(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema

    value = library(ctx).load(current_slug(ctx, args.theme)).get(schema.field(args.setting).key)
    if value is None:
        note("not set")
        return 1
    say(json.dumps(value) if isinstance(value, dict) else _shown(value))
    return 0


def cmd_edit(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import fsio
    from onigiri import theme as t

    lib = library(ctx)
    slug = current_slug(ctx, args.theme)
    theme = lib.load(slug)
    if theme.builtin:
        theme = lib.save(theme)
        say(out.dim(f"Editing your own copy of {slug}. Go back with: onigiri reset {slug}"))
    path = ctx.user_themes / slug / "theme.toml"
    before = path.read_bytes()
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano")
    import subprocess

    while True:
        try:
            code = subprocess.call([*editor, str(path)])
        except FileNotFoundError:
            raise OnigiriError(f"the editor {editor[0]!r} is not installed", "Set $EDITOR.") from None
        if code:
            raise OnigiriError(f"the editor ended with error {code}")
        try:
            t.parse(path.read_text(encoding="utf-8"), slug, folder=path.parent)
        except (ThemeError, UnicodeDecodeError) as error:
            note(out.bad(str(error)))
            if sys.stdin.isatty() and input("Edit again? [Y/n] ").strip().lower() not in ("n", "no"):
                continue
            rejected = path.with_name("theme.toml.rejected")
            fsio.atomic_write(rejected, path.read_bytes())
            fsio.atomic_write(path, before)
            raise OnigiriError("the theme would not load, so the old one is back",
                               f"Your text is in {place(ctx, rejected)}") from None
        break
    say("Saved." if path.read_bytes() != before else "Nothing changed.")
    return 0


def cmd_reset(ctx: Ctx, args: argparse.Namespace) -> int:
    lib = library(ctx)
    if not lib.is_user(args.theme):
        raise OnigiriError(f"{args.theme} has no changes of yours")
    verb = "Drop your changes to" if lib.is_builtin(args.theme) else "Delete"
    if not confirm(f"{verb} {args.theme}?", args):
        return 1
    lib.delete(args.theme)
    say(f"{args.theme} is " + ("back to the original." if lib.is_builtin(args.theme) else "gone."))
    return 0


def cmd_export(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import keys, share

    made = share.export_theme(ctx, current_slug(ctx, args.theme), Path(args.to).expanduser())
    say(visible(str(made)))
    commands = share.inspect_theme(ctx, made).commands
    if commands:
        note(out.warn("Its hotkeys start these programs. Make sure that no password, token or name is in there:"))
        for combo, action in commands.items():
            note(f"  {visible(combo):<24} {keys.readable(action)}")
    return 0


def cmd_import(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import keys, share

    source = Path(args.file).expanduser()
    incoming = share.inspect_theme(ctx, source)
    others = incoming.theme.get("keys.binds") or {}
    if others:  # first, because what matters more must not scroll out of sight
        note(f"This theme changes {count(len(others), 'hotkey')}:")
        for combo, action in others.items():
            note(f"  {visible(combo):<24} {keys.readable(action)}")
    for text in (*incoming.theme.warnings, *incoming.care):
        note(out.warn(f"! {clean(text)}"))
    if incoming.commands:
        note(out.warn(f"This theme has {count(len(incoming.commands), 'hotkey')} to start programs with, and they could start anything:"))
        for combo, action in incoming.commands.items():
            note(f"  {visible(combo):<24} {keys.readable(action)}")
        note("They are kept, as you asked." if args.allow_commands else
             "They are left out. If you trust whoever made it: --allow-commands")
    theme = share.import_theme(ctx, incoming, allow_commands=args.allow_commands, name=args.name)
    say(f"Imported {out.bold(theme.slug)}. See it with: onigiri apply {theme.slug} --dry-run")
    return 0


# ---- applying
def _changes(files: int, settings: int) -> str:
    return f"{count(files, 'file')} and {count(settings, 'setting')}"


def _report(outcome: Outcome) -> None:
    for message in outcome.messages:
        say(out.dim(f"  {visible(message)}"))


def _went_back(outcome: Outcome, words: str) -> int:
    """Undo, eject and restore do as much as they can. It only counts as a success if nothing is left."""
    if outcome.left:
        say(out.warn("! ") + f"Not finished. {_changes(outcome.files, outcome.settings)} went back. This did not:")
        for text in (*outcome.left, outcome.again):
            say(f"  {visible(text)}")
    elif outcome.files or outcome.settings or not outcome.messages:
        say(out.good("✓ ") + words)
    _report(outcome)
    return 1 if outcome.left else 0


def _setting(change: SettingChange) -> str:
    before, after = ("not set" if value is None else line(value) for value in (change.before, change.after))
    return f"{change.provider}: {line(change.key)}: {before} → {after}"


def _apply(ctx: Ctx, theme: Theme, args: argparse.Namespace, back: str = "onigiri undo") -> int:
    only, skip = names(getattr(args, "only", None)), names(getattr(args, "skip", None)) or []
    work = engine(ctx)
    plan = work.plan(theme, only, skip)
    for problem in plan.problems:
        note((out.bad("✗") if problem.fatal else out.warn("!")) + f" {problem.target}: {visible(problem.message)}"
             + (f"\n  {visible(problem.hint)}" if problem.hint else ""))
    for text in plan.notes:
        note(out.warn("! ") + visible(text))
    if only:
        for name, reason in plan.absent.items():
            note(out.warn(f"! {name}: {reason}"))
    if args.dry_run:
        for change in plan.files:
            say(out.diff(change.diff(ctx)) if not args.short else f"{change.kind:<7} {place(ctx, change.path)}")
        for setting in plan.settings:
            say(_setting(setting))
        say(out.bold(f"{_changes(len(plan.files), len(plan.settings))} would change. Nothing was written."))
        return 1 if plan.fatal else 0
    if plan.empty and not plan.fatal:
        _report(work.apply(plan))
        say(f"{theme.slug} is already in place. Nothing to do.")
        return 0
    outcome = work.apply(plan)
    say(out.good("✓ ") + f"{out.bold(clean(theme.name))} applied: {_changes(outcome.files, outcome.settings)}, "
        f"{count(len(plan.targets), 'app')} checked.")
    _report(outcome)
    say(out.dim(f"  Take it back with: {visible(back)}"))
    return 0


def cmd_apply(ctx: Ctx, args: argparse.Namespace) -> int:
    return _apply(ctx, library(ctx).load(current_slug(ctx, args.theme)), args)


def cmd_undo(ctx: Ctx, args: argparse.Namespace) -> int:
    outcome = engine(ctx).undo(force=args.force)
    code = _went_back(outcome, f"Undone: {_changes(outcome.files, outcome.settings)} went back.")
    _hotkeys_stay(ctx)
    return code


def _hotkeys_stay(ctx: Ctx) -> None:
    """They belong to you and not to a theme, so undo leaves them saved. Better said than found out with the next theme."""
    from onigiri import keys
    from onigiri.gui import hotkeys

    with contextlib.suppress(OnigiriError, OSError):
        mine, slug = keys.KeyStore(ctx).load(), engine(ctx).state()["theme"]
        if mine and hotkeys.waiting(ctx, library(ctx).load(slug) if slug else None):
            some = ", ".join([*mine][:4]) + (", …" if len(mine) > 4 else "")
            say(out.dim(f"  Your own hotkeys stay saved, and the next apply brings them back: {visible(some)}. "
                        "To forget one: onigiri keys unset <keys>"))


def cmd_eject(ctx: Ctx, args: argparse.Namespace) -> int:
    say("This removes Onigiri's lines and files from all your configs. Your themes and backups stay.")
    if not confirm("Go on?", args):
        return 1
    outcome = engine(ctx).eject()
    return _went_back(outcome, f"Removed from {count(outcome.files, 'file')}. (onigiri undo brings it back)" if outcome.backup
                      else "There was nothing of Onigiri in your configs.")


def cmd_targets(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.targets import all_targets

    rows = [(t, t.detect(ctx)) for t in all_targets()]
    if args.json:
        say(json.dumps([{"id": t.id, "name": t.name, "section": t.section, "summary": t.summary,
                         "available": not why, "reason": why} for t, why in rows], indent=1))
        return 0
    for target, why in sorted(rows, key=lambda row: bool(row[1])):
        mark = out.good("✓") if not why else out.dim("-")
        say(f"{mark} {target.id:<14} {out.dim(why) if why else target.summary}")
    return 0


def cmd_status(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.targets import all_targets

    work = engine(ctx, None)
    state = work.state()
    if work.interrupted() and work.cut_off():
        say(out.warn("! The last change was cut off. Run `onigiri recover` to put things back."))
    if work.damaged():
        say(out.warn("! Onigiri's own notes are damaged, so undo is not possible. "
                     "Your backups are not affected: onigiri backup list"))
    for text in work.unfinished():
        say(out.warn(f"! Not finished: undo of “{visible(text)}. Run `onigiri undo` again."))
    say(f"Theme     {clean(state['theme']) or 'none yet'}")
    if state["theme"]:
        say(f"In place  {_in_place(ctx, work, state['theme'])}")
    elif work.traces():
        say(out.warn("! Something of an earlier theme is left in your configs. Take it out with `onigiri eject`."))
    say(f"Apps      {sum(1 for t in all_targets() if t.detect(ctx) is None)} can be themed (onigiri targets)")
    backups = work.backups.list()
    say(f"Backups   {len(backups)}" + (f", newest {when(backups[0].created)}" if backups else ""))
    say(f"Undo      {count(len(state['history']), 'step')}")
    return 0


def _in_place(ctx: Ctx, work: Engine, slug: str) -> str:
    try:
        plan = work.plan(library(ctx).load(slug))
    except OnigiriError as error:
        return out.warn(f"nobody knows: {visible(error.message)}")
    if plan.fatal:
        return out.warn(f"nobody knows: {plan.fatal[0].target}: {visible(plan.fatal[0].message)} (onigiri doctor)")
    if plan.empty:
        return out.good("yes")
    return out.warn(f"not all of it: {_changes(len(plan.files), len(plan.settings))} to go (onigiri apply --dry-run)")


def cmd_recover(ctx: Ctx, args: argparse.Namespace) -> int:
    work = engine(ctx)
    with work.lock():
        say(visible(work.recover()) or "Nothing was cut off. All is well.")
    return 0


# ---- hotkeys
def cmd_keys(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import keys

    store, back = keys.KeyStore(ctx), "onigiri undo"
    slug = args.theme or engine(ctx).state()["theme"]
    theme = library(ctx).load(slug) if slug else None
    if args.action == "list":
        binds = keys.effective_binds(ctx, theme)
        if args.json:
            say(json.dumps([vars(b) for b in binds], indent=1))
            return 0
        for bind in binds:
            if args.filter and args.filter.lower() not in f"{bind.combo} {bind.title} {bind.action}".lower():
                continue
            mark = {"config": " ", "theme": out.warn("t"), "you": out.good("*")}[bind.origin]
            say(f"{mark} {out.bold(visible(bind.combo).ljust(30))} {visible(bind.title)}")
        for warning in keys.warnings(ctx, binds):
            note(out.warn(f"! {visible(warning)}"))
        return 0
    if not args.theme:
        back = _keys_back(*store.saved(args.combo))
    if args.action == "set":
        combo, action = keys.check_combo(args.combo), keys.check_action(args.bind)
        before = _bound(ctx, theme, combo)
        if args.theme:
            assert theme
            library(ctx).save(theme.with_values({"keys.binds": {**(theme.get("keys.binds") or {}), combo: action}}))
        else:
            store.set(combo, action)
        say(f"{combo} → {visible(action)}")
        if before and before.action != action:
            say(out.dim(f"  Instead of: {visible(before.title)}"))
    elif args.action == "off":
        store.disable(keys.check_combo(args.combo))
        say(f"{args.combo} is off")
    elif args.action == "unset":
        if not store.unset(args.combo):
            raise OnigiriError(f"you have no override for {args.combo}", "`onigiri keys list` marks yours with *")
        say(f"{args.combo} is back to what your niri config says")
    if slug:
        args.only, args.skip, args.dry_run, args.short = "niri", None, False, False
        try:
            return _apply(ctx, library(ctx).load(slug), args, back)
        except OnigiriError as error:
            error.hint = f"{error.hint} The hotkey itself is saved, and takes effect with the next `onigiri apply`.".strip()
            raise
    say(out.dim("It takes effect with the next `onigiri apply <theme>`."))
    return 0


def _bound(ctx: Ctx, theme: Theme | None, combo: str) -> Bind | None:
    """What these keys do now, as far as that can be read."""
    from onigiri import keys

    with contextlib.suppress(OnigiriError):
        mod = keys.NiriConfig(ctx).mod
        wanted = keys.normalize_combo(combo, mod)
        return next((b for b in keys.effective_binds(ctx, theme) if keys.normalize_combo(b.combo, mod) == wanted), None)
    return None


def _keys_back(combo: str, action: str | None) -> str:
    """The command that makes a hotkey what it was. Undo alone would change niri, but the hotkey would stay saved."""
    from onigiri import keys

    if action is None or action == keys.DISABLED:
        return f"onigiri keys {'off' if action else 'unset'} {shlex.quote(combo)}"
    return f"onigiri keys set {shlex.quote(combo)} {shlex.quote(action)}"


# ---- backups
def cmd_backup(ctx: Ctx, args: argparse.Namespace) -> int:
    work = engine(ctx)
    store = work.backups
    if args.action == "create":
        made = work.backup_now(" ".join(args.note), names(args.only))
        say(out.good("✓ ") + f"Backup {out.bold(made.id)}: {count(len(made.held), 'file')} ({size(made.size)}), "
            f"{count(len(made.settings), 'setting')}")
        for text in made.skipped:
            note(out.warn(f"! left out {visible(text)}"))
        if args.boot:
            from onigiri.boot.client import Boot

            answer = Boot(ctx, progress).backup(" ".join(args.note))
            say(out.good("✓ ") + f"Boot backup {answer.get('id', '')}")
    elif args.action == "list":
        backups = store.list()
        if args.json:
            say(json.dumps([{"id": b.id, "created": b.created, "kind": b.kind, "note": b.note, "theme": b.theme, "size": b.size,
                             "files": len(b.held)} for b in backups], indent=1))
            return 0
        if not backups:
            say("No backups yet. Make one with: onigiri backup create")
        for b in backups:
            say(f"{out.bold(b.id)}  {when(b.created)}  {b.kind:<8} {len(b.held):>4} files {size(b.size):>8}  {clean(b.note)}")
    elif args.action == "show":
        b = store.load(args.id)
        say(f"{out.bold(b.id)}  {when(b.created)}  {b.kind}  {clean(b.note)}")
        for entry in b.entries:
            say(f"  {place(ctx, store.path_of(entry))}" + ("" if entry.sha256 else out.dim("  (did not exist)")))
        for provider, key, value in b.settings:
            say(f"  {line(provider)}: {line(key)} = {'not set' if value is None else line(value)}")
        for text in b.skipped:
            say(out.warn(f"! not in it: {visible(text)}"))
        _warn_about_programs(ctx, store, b, map(store.path_of, b.entries))
    elif args.action in ("diff", "restore"):
        return _restore(ctx, work, store.load(args.id), args)
    elif args.action == "delete":
        try:
            b = store.load(args.id)
            backup_id, what = b.id, clean(b.note) or b.kind
        except OnigiriError:
            if not store.holds(args.id):
                raise
            backup_id, what = args.id, "damaged"
        if not confirm(f"Delete the backup {backup_id} ({what}) for good?", args):
            return 1
        store.delete(backup_id)
        say("Deleted.")
    elif args.action == "prune":
        say(f"Deleted {store.prune(args.keep)} old automatic backups.")
    elif args.action == "export":
        say(visible(str(store.export(args.id, Path(args.to).expanduser()))))
        note(out.dim("It holds your configs in readable form. Look through it before you share it."))
    elif args.action == "import":
        made = store.import_(Path(args.file).expanduser())
        say(f"Imported as {out.bold(made.id)}. Look at it with: onigiri backup diff {made.id}")
        _warn_about_programs(ctx, store, made, map(store.path_of, made.entries))
    return 0


def _warn_about_programs(ctx: Ctx, store: Backups, backup: Backup, paths: Iterable[Path]) -> None:
    """Somebody else's configs can do more than look different."""
    if backup.kind != "imported":
        return
    able = {store.path_of(entry) for entry in backup.held if store.can_run(entry)} & set(paths)
    if able:
        note(out.warn(f"! This backup was imported, and {len(able)} of these files can start programs or overwrite others. "
                      "Restore it only if you trust whoever made it. They are:"))
        for folder, group in itertools.groupby(sorted(able, key=lambda path: (path.parent, path.name)), lambda path: path.parent):
            note(f"  {place(ctx, folder)}: {', '.join(place(ctx, path.name) for path in group)}")
    else:
        note(out.warn("! This backup was imported. Look at what it changes before you restore it."))


def _restore(ctx: Ctx, work: Engine, backup: Backup, args: argparse.Namespace) -> int:
    only = names(args.only)
    say(f"Backup {out.bold(backup.id)} of {when(backup.created)}{f', {clean(backup.note)}' if backup.note else ''}")
    back = work.restore(backup.id, only)
    for change in back.files:
        say(out.diff(change.diff(ctx)) if args.action == "diff" else f"  {change.kind:<7} {place(ctx, change.path)}")
    for setting in back.settings:
        say(f"  {_setting(setting)}")
    if args.action == "diff":
        for text in back.left + back.notes:
            note(out.warn(f"! {visible(text)}"))
    if not back.files and not back.settings:
        say("Everything else already is as in this backup." if back.left else "Everything already is as in this backup.")
    else:
        _warn_about_programs(ctx, work.backups, backup, (change.path for change in back.files))
    if args.action == "diff":
        return 0
    if (back.files or back.settings) and not confirm(
            f"Restore {_changes(len(back.files), len(back.settings))}?", args):
        return 1
    outcome = work.commit_restore(backup.id, back.files, back.settings, only)  # also if nothing differs, for the theme in use
    if not outcome.backup and not outcome.left:
        _report(outcome)
        return 0
    return _went_back(outcome, "Restored. (onigiri undo takes this back)")


# ---- boot
def boot_words(answer: dict) -> int:
    """What the helper found on the boot partition, for somebody who only wants to know whether the computer still starts."""
    menu, splash = answer.get("menu") or {}, answer.get("splash") or {}
    looks = {"onigiri": "from Onigiri", "other": "a look of your own", "plain": "without a look"}
    say(f"menu     {clean(str(menu.get('problem') or looks.get(menu.get('look'), 'not known')))}")
    say(f"splash   {clean(str(splash.get('problem') or splash.get('theme') or 'none'))}")
    for kernel in splash.get("kernels") or []:
        has = {True: "has the splash of Onigiri", False: "has the splash from before"}.get(kernel.get("onigiri"), "cannot be read")
        say(f"kernel   {clean(str(kernel.get('name')))}: {has}" + (", running now" if kernel.get("running") else "")
            + ("" if kernel.get("healthy") else out.bad(", damaged")))
    if answer.get("busy"):
        say(out.warn("! Another Onigiri is changing the boot files right now. Wait until it is done, then look again."))
        return 1
    for problem in answer.get("damaged") or []:
        say(out.warn(f"! {clean(str(problem))}"))
    if answer.get("starts") is None:
        say(out.warn("! The boot files could not be looked at, so this says nothing about the next start."))
    elif not answer["starts"]:
        say(out.bad("✗ DO NOT RESTART YET. ") + "Put it in order with: onigiri boot undo   If that fails, see docs/RECOVERY.md.")
    elif answer.get("interrupted"):
        say(out.warn("! The last change was cut off. Before you restart, put things in order: onigiri boot undo"))
    else:
        say(out.good("✓ ") + "The kernels of this system check out, it is safe to restart.")
        return 0
    return 1


def cmd_boot(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.boot.client import Boot

    def finished(answer: dict, fallback: str) -> int:
        say(out.good("✓ ") + clean(str(answer.get("message") or fallback)))
        for warning in answer.get("warnings", ()):
            note(out.warn(f"! {clean(warning)}"))
        return 0

    boot = Boot(ctx, progress)
    parts = [p for p in ("menu", "splash") if getattr(args, "part", "both") in (p, "both")]
    unsupported = boot.supported()
    if args.action == "status" and getattr(args, "json", False):
        say(json.dumps(boot.status(), indent=1))
        return 0
    if args.action == "status":
        for part, why in unsupported.items():
            say(f"{part:<8} {out.good('supported') if not why else out.dim(why)}")
        problem = boot.helper_problem()
        say(f"helper   {out.good('installed') if not problem else problem}")
        if not args.full:
            if not problem:
                say(out.dim("Whether the boot files are in order: onigiri boot status --full"))
            return 0
        answer = boot.status()
        if answer.get("sandbox"):
            return finished(answer, "")
        say("")
        code = boot_words(answer)
        if (answer.get("splash") or {}).get("all_kernels"):
            say("The new splash has worked. To give it to your other kernels too: onigiri boot install --all-kernels")
        return code
    if args.action in ("undo", "backup", "restore", "list"):
        if args.action == "list":
            found = boot.backups()
            for b in found:
                say(f"{out.bold(str(b.get('id')))}  {clean(str(b.get('note', '')))}")
            if not found:
                say("No boot backups yet. Every change makes one, and so does: onigiri boot backup")
            return 0
        if args.action == "backup":
            say(out.good("✓ ") + f"Boot backup {boot.backup(' '.join(args.note)).get('id', '')}")
            return 0
        what = (f"Bring back the boot {' and '.join(parts)} from before Onigiri?" if args.action == "undo"
                else f"Restore {args.id}?")
        boot.need_helper()
        if not confirm(what, args):
            return 1
        return finished(boot.undo(parts) if args.action == "undo" else boot.restore(args.id), "Done.")
    if args.action == "install" and args.all_kernels:
        boot.need_helper()
        say("This gives your other kernels the splash that the running one already has. "
            "After it, no boot entry has the old splash any more.")
        return finished(boot.install(all_kernels=True), "Done.") if confirm("Go on?", args) else 1
    usable = [p for p in parts if not unsupported.get(p)]
    for part in parts:
        if unsupported.get(part):
            note(out.warn(f"! {part}: {unsupported[part]}"))
    if not usable:
        raise OnigiriError("nothing to do here")
    if not args.theme and not engine(ctx).state()["theme"]:
        raise OnigiriError("no theme is in use yet, so say which one", f"For example: onigiri boot {args.action} --theme ume   "
                           "See `onigiri list`.")
    theme = library(ctx).load(current_slug(ctx, args.theme))
    if args.action == "preview":
        if args.vm:
            say(str(boot.vm_preview(boot.build(theme, ["menu"]))))
            return 0
        if "menu" in usable:
            say(str(boot.preview_menu(theme)))
        if "splash" in usable:
            frames, fps = boot.preview_splash(theme)
            say(f"{frames[0].parent} ({len(frames)} frames, {fps:g} per second)")
        return 0
    boot.need_helper()
    request = boot.build(theme, usable)
    if args.action == "check":
        finished(boot.check(request), "All checks passed. Nothing was changed.")
        chosen = (f" --theme {args.theme}" if args.theme else "") + (f" --part {args.part}" if args.part != "both" else "")
        say(f"Next: onigiri boot install{chosen}")
        return 0
    say(f"This changes how the boot {' and '.join(usable)} {'look' if len(usable) > 1 else 'looks'}. "
        "Your boot entries stay as they are.")
    say(out.dim("Everything is backed up and checked first. Read docs/RECOVERY.md once, ideally on your phone."))
    if not confirm("Go on?", args):
        return 1
    answer = boot.install(request)
    finished(answer, "Done.")
    if answer.get("fallback"):
        say("Once it has started well: onigiri boot install --all-kernels")
    say("If you do not like it: onigiri boot undo")
    return 0


# ---- the rest
def cmd_doctor(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.doctor import examine

    worst = 0
    for finding in examine(ctx):
        mark = {"ok": out.good("✓"), "warn": out.warn("!"), "bad": out.bad("✗")}[finding.level]
        say(f"{mark} {visible(finding.message)}" + (f"\n    {out.dim(visible(finding.hint))}" if finding.hint else ""))
        worst = max(worst, {"ok": 0, "warn": 0, "bad": 1}[finding.level])
    return worst


def cmd_gui(ctx: Ctx, args: argparse.Namespace) -> int:
    try:
        from onigiri.gui.app import run
    except (ImportError, ValueError) as error:
        raise OnigiriError(f"the window needs GTK 4 and libadwaita: {error}",
                           "On Arch: sudo pacman -S python-gobject gtk4 libadwaita. "
                           "The command line works without them.") from None
    return run(ctx, getattr(args, "page", None))


def cmd_completions(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import completions

    say(completions.script(args.shell, build_parser()))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onigiri", description="One theme for your whole niri desktop.", epilog=EXAMPLES,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"onigiri {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    def add(name: str, run: Callable[[Ctx, argparse.Namespace], int], help: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help, description=help)
        sub.set_defaults(run=run)
        return sub

    def group(name: str, run: Callable[[Ctx, argparse.Namespace], int], help: str, **alone: Any) -> Any:
        """alone: what is meant if no action is named."""
        sub = add(name, run, help)
        actions = sub.add_subparsers(dest="action", metavar="action")
        sub.set_defaults(**alone)
        return actions

    def apply_flags(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--only", metavar="A,B", help="only these targets (see `onigiri targets`)")
        sub.add_argument("--skip", metavar="A,B", help="leave these targets alone")
        sub.add_argument("-n", "--dry-run", action="store_true", help="show the changes, write nothing")
        sub.add_argument("--short", action="store_true", help="with --dry-run: only file names")

    sub = add("gui", cmd_gui, "open the editor window")
    sub.add_argument("--page", help="open at this page, e.g. colors, keys, boot, backups")
    add("status", cmd_status, "what is in use, and whether all of it is in place")
    add("list", cmd_list, "all themes").add_argument("--json", action="store_true")
    sub = add("show", cmd_show, "the settings of a theme")
    sub.add_argument("theme", nargs="?")
    sub.add_argument("--all", action="store_true", help="also derived and unset ones")
    sub.add_argument("--json", action="store_true")
    sub = add("apply", cmd_apply, "use a theme")
    sub.add_argument("theme", nargs="?", help="default: the current one")
    apply_flags(sub)
    sub = add("undo", cmd_undo, "take back the last change")
    sub.add_argument("--force", action="store_true", help="even if files were edited since")
    sub = add("new", cmd_new, "make a theme from another one or from a picture")
    sub.add_argument("name")
    sub.add_argument("--from", dest="base", metavar="THEME")
    sub.add_argument("--image", metavar="FILE", help="take the colours from this picture and use it as wallpaper")
    sub.add_argument("--mode", choices=("dark", "light"), help="with --image: default is what suits the picture")
    sub = add("set", cmd_set, "change settings of a theme")
    sub.add_argument("settings", nargs="+", metavar="setting=value")
    sub.add_argument("--theme", help="default: the current one")
    sub.add_argument("--unset", action="store_true", help="remove the named settings instead")
    sub.add_argument("--apply", action="store_true", help="and apply the theme")
    apply_flags(sub)
    sub = add("get", cmd_get, "print one setting")
    sub.add_argument("setting")
    sub.add_argument("--theme")
    add("settings", cmd_settings, "every setting a theme can have").add_argument("section", nargs="?")
    add("edit", cmd_edit, "open a theme in $EDITOR").add_argument("theme", nargs="?")
    sub = add("reset", cmd_reset, "drop your changes to a bundled theme, or delete one of yours")
    sub.add_argument("theme")
    sub.add_argument("-y", "--yes", action="store_true")
    sub = add("export", cmd_export, "save a theme as one file to share")
    sub.add_argument("theme", nargs="?")
    sub.add_argument("--to", default=".", metavar="FILE")
    sub = add("import", cmd_import, "add a theme somebody shared")
    sub.add_argument("file")
    sub.add_argument("--name")
    sub.add_argument("--allow-commands", action="store_true", help="keep hotkeys that start programs")
    add("targets", cmd_targets, "all apps Onigiri knows, and which are here").add_argument("--json", action="store_true")

    keys = group("keys", cmd_keys, "hotkeys", action="list", filter=None, json=False, theme=None)
    sub = keys.add_parser("list", help="all hotkeys; * marks yours, t those of the theme")
    sub.add_argument("filter", nargs="?")
    sub.add_argument("--json", action="store_true")
    sub.add_argument("--theme")
    sub = keys.add_parser("set", help="""for example: onigiri keys set Mod+T 'spawn "kitty"'""")
    sub.add_argument("combo")
    sub.add_argument("bind", metavar="action")
    sub.add_argument("--theme", help="only for this theme, not for all")
    for name, help in (("off", "make a key do nothing"), ("unset", "forget your override")):
        sub = keys.add_parser(name, help=help)
        sub.add_argument("combo")
        sub.set_defaults(theme=None)

    backup = group("backup", cmd_backup, "save and restore your configs", action="list", json=False)
    sub = backup.add_parser("create", help="back up all configs now")
    sub.add_argument("note", nargs="*")
    sub.add_argument("--only", metavar="A,B")
    sub.add_argument("--boot", action="store_true", help="also the boot menu settings (asks for your password)")
    backup.add_parser("list", help="newest first").add_argument("--json", action="store_true")
    for name, help in (("show", "what is in a backup"), ("diff", "what restoring would change"),
                       ("restore", "go back to a backup"), ("delete", "delete a backup"), ("export", "save a backup as one file")):
        sub = backup.add_parser(name, help=help)
        sub.add_argument("id", help="or `latest`: the newest one that you made yourself")
        if name in ("diff", "restore"):
            sub.add_argument("--only", metavar="A,B")
        if name in ("restore", "delete"):
            sub.add_argument("-y", "--yes", action="store_true")
        if name == "export":
            sub.add_argument("--to", default=".", metavar="FILE")
    backup.add_parser("import", help="add an exported backup").add_argument("file")
    backup.add_parser("prune", help="delete old automatic backups").add_argument("--keep", type=int, default=10)

    boot = group("boot", cmd_boot, "boot menu and splash (needs the helper, asks for your password)", action="status", full=False)
    sub = boot.add_parser("status", help="what is supported here")
    sub.add_argument("--full", action="store_true", help="look at the boot files too (asks for your password)")
    sub.add_argument("--json", action="store_true", help="everything that --full finds, for programs")
    for name, help in (("preview", "draw it, no password needed"), ("check", "all checks, no changes"), ("install", "use it")):
        sub = boot.add_parser(name, help=help)
        sub.add_argument("--theme")
        sub.add_argument("--part", choices=("menu", "splash", "both"), default="both")
        if name == "preview":
            sub.add_argument("--vm", action="store_true", help="start the real boot menu in a virtual machine")
        if name == "install":
            sub.add_argument("--all-kernels", action="store_true",
                             help="the splash for the other kernels too, after a good start")
            sub.add_argument("-y", "--yes", action="store_true")
    sub = boot.add_parser("undo", help="the look from before Onigiri")
    sub.add_argument("--part", choices=("menu", "splash", "both"), default="both")
    sub.add_argument("-y", "--yes", action="store_true")
    boot.add_parser("backup", help="back up the boot settings").add_argument("note", nargs="*")
    boot.add_parser("list", help="boot backups")
    sub = boot.add_parser("restore", help="go back to a boot backup")
    sub.add_argument("id")
    sub.add_argument("-y", "--yes", action="store_true")

    add("doctor", cmd_doctor, "look for problems")
    add("recover", cmd_recover, "put things back after a crash")
    add("eject", cmd_eject, "remove Onigiri from all configs").add_argument("-y", "--yes", action="store_true")
    add("completions", cmd_completions, "shell completions").add_argument("shell", choices=("fish", "bash", "zsh"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a check mark must not end an apply half way where the language is set to "C"
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
            args.run = cmd_gui
        else:
            parser.print_help()
            return 0
    try:
        return args.run(Ctx.from_env(), args)
    except OnigiriError as error:
        note(out.bad("✗ ") + visible(error.message) + (f"\n  {visible(error.hint)}" if error.hint else ""))
        return 1
    except (KeyboardInterrupt, EOFError):
        note("")
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 141
    except OSError as error:  # a full disk, a folder without write permission
        note(out.bad("✗ ") + visible(f"{error.strerror or error}{f': {error.filename}' if error.filename else ''}"))
        return 1
