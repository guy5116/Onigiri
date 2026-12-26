"""The command line. Every command does one thing the GUI can do too; the logic lives elsewhere."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from onigiri import __version__
from onigiri.ctx import Ctx
from onigiri.errors import OnigiriError, ThemeError

if TYPE_CHECKING:
    from onigiri.engine import Engine, Outcome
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


def confirm(question: str, args: argparse.Namespace) -> bool:
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        raise OnigiriError("this needs a yes, and there is nobody to ask", "Add --yes if you are sure.")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def progress(message: str) -> None:
    if sys.stderr.isatty():
        note(out.dim(f"  {message}"))


def engine(ctx: Ctx) -> Engine:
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
        colors = "".join(out.swatch(theme[f"colors.{c}"]) for c in ("background", "surface", "text", "accent", "secondary", "success"))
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
        return ", ".join(value)
    return str(value)


def cmd_show(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema

    theme = library(ctx).load(current_slug(ctx, args.theme))
    if args.json:
        say(json.dumps({key: theme.get(key) for key in schema.fields()}, indent=1))
        return 0
    say(out.bold(clean(theme.name)), out.dim(f"({theme.slug}, {theme.mode})"), clean(theme.description))
    for warning in theme.warnings:
        note(out.warn(f"! {warning}"))
    for section, specs in schema.by_section().items():
        rows = [s for s in specs if s.key in theme.values or (args.all and s.kind != "map")]
        if not rows:
            continue
        say(f"\n{out.bold(schema.SECTIONS.get(section, section))}")
        for spec in rows:
            value = theme.get(spec.key)
            if spec.kind == "map":
                for name, action in value.items():
                    say(f"  {name:<28} {action}")
                continue
            swatch = out.swatch(value) + " " if spec.kind == "color" and value and out.fancy else ""
            say(f"  {spec.key:<28} {swatch}{_shown(value)}{'' if spec.key in theme.values else out.dim('  (derived)')}")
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
        values = images.palette(image, args.mode)
        base = lib.load(args.base) if args.base else None
        start = parse('[colors]\nbackground="#000"\ntext="#fff"\naccent="#f00"\n', "new")
        kept = {k: v for k, v in base.values.items() if not k.startswith(("colors.", "terminal.color"))} if base else {}
        theme = start.with_values({**kept, **values, "wallpaper.path": str(image)})
    else:
        theme = lib.load(args.base or current_slug(ctx))
    made = lib.create(args.name, theme)
    say(f"Created {out.bold(made.slug)}. See it with: onigiri apply {made.slug} --dry-run")
    return 0


def cmd_set(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import schema

    lib = library(ctx)
    theme = lib.load(current_slug(ctx, args.theme))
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
    was_builtin = theme.builtin
    saved = lib.save(theme.with_values(changes))
    for key in changes:
        say(f"{key} = {_shown(saved.get(key))}")
    if was_builtin:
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
    from onigiri import theme as t

    lib = library(ctx)
    slug = current_slug(ctx, args.theme)
    theme = lib.load(slug)
    if theme.builtin:
        theme = lib.save(theme)
        say(out.dim(f"Editing your own copy of {slug}. Go back with: onigiri reset {slug}"))
    path = ctx.user_themes / slug / "theme.toml"
    before = path.read_text()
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
            t.parse(path.read_text(), slug, folder=path.parent)
        except (ThemeError, UnicodeDecodeError) as error:
            note(out.bad(str(error)))
            if sys.stdin.isatty() and input("Edit again? [Y/n] ").strip().lower() not in ("n", "no"):
                continue
            path.write_text(before)
            raise OnigiriError("your changes were not kept, because the theme would not load") from None
        break
    say("Saved." if path.read_text() != before else "Nothing changed.")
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
    from onigiri import share

    say(str(share.export_theme(ctx, current_slug(ctx, args.theme), Path(args.to).expanduser())))
    return 0


def cmd_import(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import share

    source = Path(args.file).expanduser()
    incoming = share.inspect_theme(ctx, source)
    if incoming.commands:
        note(out.warn(f"This theme has {len(incoming.commands)} hotkeys that start programs:"))
        for combo, action in incoming.commands.items():
            note(f"  {clean(combo):<24} {clean(action)}")
        note("They are kept, as you asked." if args.allow_commands else
             "They are left out. If you trust whoever made it: --allow-commands")
    others = {combo: action for combo, action in (incoming.theme.get("keys.binds") or {}).items() if combo not in incoming.commands}
    if others:
        note(f"It also changes {len(others)} other hotkeys:")
        for combo, action in others.items():
            note(f"  {clean(combo):<24} {clean(action)}")
    for warning in incoming.theme.warnings:
        note(out.warn(f"! {clean(warning)}"))
    theme = share.import_theme(ctx, incoming, allow_commands=args.allow_commands, name=args.name)
    say(f"Imported {out.bold(theme.slug)}. See it with: onigiri apply {theme.slug} --dry-run")
    return 0


# ---- applying
def _report(outcome: Outcome) -> None:
    for message in outcome.messages:
        say(out.dim(f"  {message}"))


def _apply(ctx: Ctx, theme: Theme, args: argparse.Namespace) -> int:
    only = args.only.split(",") if getattr(args, "only", None) else None
    skip = args.skip.split(",") if getattr(args, "skip", None) else []
    work = engine(ctx)
    plan = work.plan(theme, only, skip)
    for problem in plan.problems:
        note((out.bad("✗") if problem.fatal else out.warn("!")) + f" {problem.target}: {problem.message}"
             + (f"\n  {problem.hint}" if problem.hint else ""))
    for text in plan.notes:
        note(out.warn("! ") + text)
    if only:
        for name, reason in plan.absent.items():
            note(out.warn(f"! {name}: {reason}"))
    if args.dry_run:
        for change in plan.files:
            say(out.diff(change.diff(ctx)) if not args.short else f"{change.kind:<7} {ctx.tilde(change.path)}")
        for setting in plan.settings:
            say(f"{setting.provider}: {setting.key}: {setting.before} → {setting.after}")
        say(out.bold(f"{len(plan.files)} files and {len(plan.settings)} settings would change. Nothing was written."))
        return 1 if plan.fatal else 0
    if plan.empty and not plan.fatal:
        work.apply(plan)
        say(f"{theme.slug} is already in place. Nothing to do.")
        return 0
    outcome = work.apply(plan)
    say(out.good("✓ ") + f"{out.bold(clean(theme.name))} applied: {outcome.files} files, {outcome.settings} settings, "
        f"{len(plan.targets)} apps checked.")
    _report(outcome)
    say(out.dim("  Take it back with: onigiri undo"))
    return 0


def cmd_apply(ctx: Ctx, args: argparse.Namespace) -> int:
    return _apply(ctx, library(ctx).load(current_slug(ctx, args.theme)), args)


def cmd_undo(ctx: Ctx, args: argparse.Namespace) -> int:
    outcome = engine(ctx).undo(force=args.force)
    say(out.good("✓ ") + f"Undone: {outcome.files} files and {outcome.settings} settings are as they were.")
    _report(outcome)
    return 0


def cmd_eject(ctx: Ctx, args: argparse.Namespace) -> int:
    say("This removes Onigiri's lines and files from all your configs. Your themes and backups stay.")
    if not confirm("Go on?", args):
        return 1
    outcome = engine(ctx).eject()
    say(out.good("✓ ") + f"Removed from {outcome.files} files. (onigiri undo brings it back)")
    _report(outcome)
    return 0


def cmd_targets(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.targets import all_targets

    rows = [(t, t.detect(ctx)) for t in all_targets()]
    if args.json:
        say(json.dumps([{"id": t.id, "name": t.name, "section": t.section, "summary": t.summary, "available": not why, "reason": why}
                        for t, why in rows], indent=1))
        return 0
    for target, why in sorted(rows, key=lambda row: bool(row[1])):
        mark = out.good("✓") if not why else out.dim("-")
        say(f"{mark} {target.id:<14} {out.dim(why) if why else target.summary}")
    return 0


def cmd_status(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.targets import all_targets

    work = engine(ctx)
    state = work.state()
    if work.interrupted():
        say(out.warn("! The last change was cut off. Run `onigiri recover` to put things back."))
    say(f"Theme     {state['theme'] or 'none yet'}")
    if state["theme"]:
        plan = work.plan(library(ctx).load(state["theme"]))
        drift = "" if plan.empty else f"{len(plan.files)} files and {len(plan.settings)} settings differ from the theme"
        say(f"In place  {out.good('yes') if not drift else out.warn(drift + ' (onigiri apply --dry-run)')}")
    say(f"Apps      {sum(1 for t in all_targets() if t.detect(ctx) is None)} can be themed (onigiri targets)")
    backups = work.backups.list()
    say(f"Backups   {len(backups)}" + (f", newest {when(backups[0].created)}" if backups else ""))
    say(f"Undo      {len(state['history'])} steps")
    return 0


def cmd_recover(ctx: Ctx, args: argparse.Namespace) -> int:
    work = engine(ctx)
    with work.lock():
        say(work.recover() or "Nothing was cut off. All is well.")
    return 0


# ---- hotkeys
def cmd_keys(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri import keys

    store = keys.KeyStore(ctx)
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
            say(f"{mark} {out.bold(bind.combo.ljust(30))} {bind.title}")
        for warning in keys.warnings(ctx, binds):
            note(out.warn(f"! {warning}"))
        return 0
    if args.action == "set":
        combo, action = keys.check_combo(args.combo), keys.check_action(args.bind)
        if args.theme:
            assert theme
            library(ctx).save(theme.with_values({"keys.binds": {**(theme.get("keys.binds") or {}), combo: action}}))
        else:
            store.set(combo, action)
        say(f"{combo} → {action}")
    elif args.action == "off":
        store.disable(keys.check_combo(args.combo))
        say(f"{args.combo} is off")
    elif args.action == "unset":
        if not store.unset(args.combo):
            raise OnigiriError(f"you have no override for {args.combo}", "`onigiri keys list` marks yours with *")
        say(f"{args.combo} is back to what your niri config says")
    if slug:
        args.only, args.skip, args.dry_run, args.short = "niri", None, False, False
        return _apply(ctx, library(ctx).load(slug), args)
    say(out.dim("It takes effect with the next `onigiri apply <theme>`."))
    return 0


# ---- backups
def cmd_backup(ctx: Ctx, args: argparse.Namespace) -> int:
    work = engine(ctx)
    store = work.backups
    if args.action == "create":
        made = work.backup_now(" ".join(args.note), args.only.split(",") if args.only else None)
        say(out.good("✓ ") + f"Backup {out.bold(made.id)}: {sum(1 for e in made.entries if e.sha256)} files ({size(made.size)}), "
            f"{len(made.settings)} settings")
        for text in made.skipped:
            note(out.warn(f"! left out {text}"))
        if args.boot:
            from onigiri.boot.client import Boot

            answer = Boot(ctx, progress).backup(" ".join(args.note))
            say(out.good("✓ ") + f"Boot backup {answer.get('id', '')}")
    elif args.action == "list":
        backups = store.list()
        if args.json:
            say(json.dumps([{"id": b.id, "created": b.created, "kind": b.kind, "note": b.note, "theme": b.theme, "size": b.size,
                             "files": len(b.entries)} for b in backups], indent=1))
            return 0
        if not backups:
            say("No backups yet. Make one with: onigiri backup create")
        for b in backups:
            say(f"{out.bold(b.id)}  {when(b.created)}  {b.kind:<8} {len(b.entries):>4} files {size(b.size):>8}  {clean(b.note)}")
    elif args.action == "show":
        b = store.load(args.id)
        say(f"{out.bold(b.id)}  {when(b.created)}  {b.kind}  {clean(b.note)}")
        for entry in b.entries:
            say(f"  {ctx.tilde(store.path_of(entry))}" + ("" if entry.sha256 else out.dim("  (did not exist)")))
        for provider, key, value in b.settings:
            say(f"  {provider}: {key} = {clean(str(value))}")
    elif args.action in ("diff", "restore"):
        backup_id = store.load(args.id).id
        files, settings = work.restore(backup_id, args.only.split(",") if args.only else None)
        if not files and not settings:
            say("Everything already is as in this backup.")
            return 0
        for change in files:
            say(out.diff(change.diff(ctx)) if args.action == "diff" else f"  {change.kind:<7} {ctx.tilde(change.path)}")
        for setting in settings:
            say(f"  {setting.provider}: {setting.key}: {clean(str(setting.before))} → {clean(str(setting.after))}")
        if args.action == "diff":
            return 0
        if not confirm(f"Restore these {len(files)} files and {len(settings)} settings?", args):
            return 1
        outcome = work.commit_restore(backup_id, files, settings)
        say(out.good("✓ ") + "Restored. (onigiri undo takes this back)")
        _report(outcome)
    elif args.action == "delete":
        b = store.load(args.id)
        if any(h["backup"] == b.id for h in work.state()["history"]):
            raise OnigiriError(f"{b.id} is needed for `onigiri undo`")
        if not confirm(f"Delete the backup {b.id} ({clean(b.note) or b.kind}) for good?", args):
            return 1
        store.delete(b.id)
        say("Deleted.")
    elif args.action == "prune":
        gone = store.prune(args.keep, protect=[h["backup"] for h in work.state()["history"]])
        say(f"Deleted {gone} old automatic backups.")
    elif args.action == "export":
        say(str(store.export(args.id, Path(args.to).expanduser())))
        note(out.dim("It holds your configs in readable form. Look through it before you share it."))
    elif args.action == "import":
        made = store.import_(Path(args.file).expanduser())
        say(f"Imported as {out.bold(made.id)}. Look at it with: onigiri backup diff {made.id}")
    return 0


# ---- boot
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
    if args.action == "status":
        for part, why in unsupported.items():
            say(f"{part:<8} {out.good('supported') if not why else out.dim(why)}")
        problem = boot.helper_problem()
        say(f"helper   {out.good('installed') if not problem else problem}")
        if not problem and args.full:
            answer = boot.status()
            say(json.dumps(answer, indent=1))
            if (answer.get("splash") or {}).get("all_kernels"):
                say("The new splash has worked. To give it to your other kernels too: onigiri boot install --all-kernels")
        return 0
    if args.action in ("undo", "backup", "restore", "list"):
        if args.action == "list":
            for b in boot.backups():
                say(f"{out.bold(str(b.get('id')))}  {clean(str(b.get('note', '')))}")
            return 0
        if args.action == "backup":
            say(out.good("✓ ") + f"Boot backup {boot.backup(' '.join(args.note)).get('id', '')}")
            return 0
        what = f"Bring back the boot {' and '.join(parts)} from before Onigiri?" if args.action == "undo" else f"Restore {args.id}?"
        if not confirm(what, args):
            return 1
        return finished(boot.undo(parts) if args.action == "undo" else boot.restore(args.id), "Done.")
    if args.action == "install" and args.all_kernels:
        say("This gives your other kernels the splash that the running one already has. "
            "After it, no boot entry has the old splash any more.")
        return finished(boot.install(all_kernels=True), "Done.") if confirm("Go on?", args) else 1
    usable = [p for p in parts if not unsupported.get(p)]
    for part in parts:
        if unsupported.get(part):
            note(out.warn(f"! {part}: {unsupported[part]}"))
    if not usable:
        raise OnigiriError("nothing to do here")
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
    request = boot.build(theme, usable)
    if args.action == "check":
        return finished(boot.check(request), "All checks passed. Nothing was changed.")
    say("This changes how the boot " + " and ".join(usable) + " look. Your boot entries stay as they are.")
    say(out.dim("Everything is backed up and checked first. Read docs/RECOVERY.md once, ideally on your phone."))
    if not confirm("Go on?", args):
        return 1
    return finished(boot.install(request), "Done.")


# ---- the rest
def cmd_doctor(ctx: Ctx, args: argparse.Namespace) -> int:
    from onigiri.doctor import examine

    worst = 0
    for finding in examine(ctx):
        mark = {"ok": out.good("✓"), "warn": out.warn("!"), "bad": out.bad("✗")}[finding.level]
        say(f"{mark} {finding.message}" + (f"\n    {out.dim(finding.hint)}" if finding.hint else ""))
        worst = max(worst, {"ok": 0, "warn": 0, "bad": 1}[finding.level])
    return worst


def cmd_gui(ctx: Ctx, args: argparse.Namespace) -> int:
    try:
        from onigiri.gui.app import run
    except (ImportError, ValueError) as error:
        raise OnigiriError(f"the window needs GTK 4 and libadwaita: {error}",
                           "On Arch: sudo pacman -S python-gobject gtk4 libadwaita. The command line works without them.") from None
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

    def add(name: str, run: Callable[[Ctx, argparse.Namespace], int], help: str, parent: Any = commands) -> argparse.ArgumentParser:
        sub = parent.add_parser(name, help=help, description=help)
        sub.set_defaults(run=run)
        return sub

    def group(name: str, run: Callable[[Ctx, argparse.Namespace], int], help: str) -> Any:
        sub = add(name, run, help)
        return sub.add_subparsers(dest="action", metavar="action", required=True)

    def apply_flags(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--only", metavar="A,B", help="only these targets (see `onigiri targets`)")
        sub.add_argument("--skip", metavar="A,B", help="leave these targets alone")
        sub.add_argument("-n", "--dry-run", action="store_true", help="show the changes, write nothing")
        sub.add_argument("--short", action="store_true", help="with --dry-run: only file names")

    sub = add("gui", cmd_gui, "open the editor window")
    sub.add_argument("--page", help="open at this page, e.g. colors, keys, boot, backups")
    add("status", cmd_status, "what is in use, and whether anything drifted")
    add("list", cmd_list, "all themes").add_argument("--json", action="store_true")
    sub = add("show", cmd_show, "the settings of a theme")
    sub.add_argument("theme", nargs="?")
    sub.add_argument("--all", action="store_true", help="also derived and unset ones")
    sub.add_argument("--json", action="store_true")
    sub = add("apply", cmd_apply, "use a theme")
    sub.add_argument("theme", nargs="?", help="default: the current one")
    apply_flags(sub)
    add("undo", cmd_undo, "take back the last change").add_argument("--force", action="store_true", help="even if files were edited since")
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

    keys = group("keys", cmd_keys, "hotkeys")
    sub = keys.add_parser("list", help="all hotkeys; * marks yours")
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

    backup = group("backup", cmd_backup, "save and restore your configs")
    sub = backup.add_parser("create", help="back up all configs now")
    sub.add_argument("note", nargs="*")
    sub.add_argument("--only", metavar="A,B")
    sub.add_argument("--boot", action="store_true", help="also the boot menu settings (asks for your password)")
    backup.add_parser("list", help="newest first").add_argument("--json", action="store_true")
    for name, help in (("show", "what is in a backup"), ("diff", "what restoring would change"), ("restore", "go back to a backup"),
                       ("delete", "delete a backup"), ("export", "save a backup as one file")):
        sub = backup.add_parser(name, help=help)
        sub.add_argument("id", help="or `latest`")
        if name in ("diff", "restore"):
            sub.add_argument("--only", metavar="A,B")
        if name in ("restore", "delete"):
            sub.add_argument("-y", "--yes", action="store_true")
        if name == "export":
            sub.add_argument("--to", default=".", metavar="FILE")
    backup.add_parser("import", help="add an exported backup").add_argument("file")
    backup.add_parser("prune", help="delete old automatic backups").add_argument("--keep", type=int, default=10)

    boot = group("boot", cmd_boot, "boot menu and splash (needs the helper, asks for your password)")
    boot.add_parser("status", help="what is supported here").add_argument("--full", action="store_true")
    for name, help in (("preview", "draw it, no password needed"), ("check", "all checks, no changes"), ("install", "use it")):
        sub = boot.add_parser(name, help=help)
        sub.add_argument("--theme")
        sub.add_argument("--part", choices=("menu", "splash", "both"), default="both")
        if name == "preview":
            sub.add_argument("--vm", action="store_true", help="start the real boot menu in a virtual machine")
        if name == "install":
            sub.add_argument("--all-kernels", action="store_true", help="the splash for the other kernels too, after a good start")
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
        note(out.bad("✗ ") + error.message + (f"\n  {error.hint}" if error.hint else ""))
        return 1
    except KeyboardInterrupt:
        note("")
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 141
