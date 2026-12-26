"""Applying a theme, and getting back.

    plan     every target describes its result on a Stage; apps' own checkers look at a copy. Nothing is written.
    commit   back up what is about to change, note it in a journal, write files atomically, set settings, read back.
             Any failure puts everything back. If the power goes out in the middle, the next start finishes the job
             of putting things back, using the journal and the backup.
    reload   ask running programs to pick up the change. Failing here is a message, not an error.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from onigiri import fsio
from onigiri.backup import KEEP_AUTO, Backup, Backups
from onigiri.ctx import Ctx
from onigiri.errors import ApplyError, ConflictError, OnigiriError
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets import Problem, Target, all_targets, get_targets
from onigiri.theme import Theme

MAX_HISTORY = 30
Progress = Callable[[str], None]


@dataclass
class Plan:
    theme: Theme
    targets: list[Target]
    files: list[FileChange]
    settings: list[SettingChange]
    owners: dict[str, list[Target]]  # str(path) or "provider key" -> who asked for it
    problems: list[Problem] = field(default_factory=list)
    absent: dict[str, str] = field(default_factory=dict)  # target id -> why it cannot be themed here
    notes: list[str] = field(default_factory=list)

    @property
    def fatal(self) -> list[Problem]:
        return [p for p in self.problems if p.fatal]

    @property
    def empty(self) -> bool:
        return not self.files and not self.settings

    def of(self, target: Target) -> tuple[list[FileChange], list[SettingChange]]:
        return ([f for f in self.files if target in self.owners.get(str(f.path), ())],
                [s for s in self.settings if target in self.owners.get(f"{s.provider} {s.key}", ())])


@dataclass
class Outcome:
    files: int
    settings: int
    backup: str = ""
    messages: list[str] = field(default_factory=list)


class Engine:
    def __init__(self, ctx: Ctx, progress: Progress | None = None):
        self.ctx = ctx
        self.backups = Backups(ctx)
        self.progress = progress or (lambda message: None)
        self._state_file = ctx.own_state / "state.json"
        self._journal = ctx.own_state / "journal.json"

    # ---- what we remember between runs
    def state(self) -> dict[str, Any]:
        data = fsio.read_bytes(self._state_file)
        try:
            state = json.loads(data) if data else {}
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        state.setdefault("theme", "")
        if not isinstance(state.get("history"), list):
            state["history"] = []
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        fsio.private_dir(self.ctx.own_state)
        fsio.atomic_write(self._state_file, json.dumps(state, indent=1).encode(), 0o600)

    def lock(self):
        return fsio.lock(self.ctx.own_state / "lock")

    # ---- plan
    def plan(self, theme: Theme, only: Sequence[str] | None = None, skip: Sequence[str] = ()) -> Plan:
        get_targets(list(skip))  # complain about typos
        chosen = get_targets(list(only) if only is not None else None)
        stage = Stage(self.ctx)
        plan = Plan(theme, [], [], [], {})
        for target in chosen:
            if target.id in skip or (only is None and target.id in theme.skip):
                continue
            reason = target.detect(self.ctx)
            if reason:
                plan.absent[target.id] = reason
                continue
            self.progress(f"Preparing {target.name}")
            child = Stage(self.ctx, stage)
            try:
                target.render(theme, child)
                plan.problems += target.check(theme, child)
            except OnigiriError as error:
                plan.problems.append(Problem(target.id, error.message, error.hint))
                continue
            for path in child._files:
                plan.owners.setdefault(str(path), []).append(target)
            for provider, key in child._settings:
                plan.owners.setdefault(f"{provider} {key}", []).append(target)
            stage.merge(child)
            plan.targets.append(target)
        plan.files, plan.settings, plan.notes = stage.file_changes(), stage.setting_changes(), stage.notes
        return plan

    # ---- the only place that changes anything
    def commit(self, files: Sequence[FileChange], settings: Sequence[SettingChange], *, note: str, theme: str = "",
               remember: bool = True) -> Backup | None:
        """All or nothing. The caller holds the lock. Returns the backup of the state before."""
        if not files and not settings:
            return None
        for change in files:
            if fsio.read_bytes(change.path) != change.before:
                raise ConflictError(f"{self.ctx.tilde(change.path)} was changed by another program just now", "Try again.")
        backup = self.backups.create([c.path for c in files], [(s.provider, s.key) for s in settings], kind="auto", note=note,
                                     theme=theme, contents={c.path: c.before for c in files})
        fsio.private_dir(self.ctx.own_state)
        after = {str(c.path): None if c.after is None else fsio.digest(c.after) for c in files}
        fsio.atomic_write(self._journal, json.dumps({"backup": backup.id, "after": after, "note": note}).encode(), 0o600)
        try:
            for change in files:
                self.progress(f"Writing {self.ctx.tilde(change.path)}")
                if fsio.read_bytes(change.path) != change.before:
                    raise ConflictError(f"{self.ctx.tilde(change.path)} was changed by another program just now", "Try again.")
                if change.after is None:
                    fsio.remove(change.path)
                else:
                    fsio.atomic_write(change.path, change.after, change.mode)
            by_provider: dict[str, dict[str, str | None]] = {}
            for setting in settings:
                by_provider.setdefault(setting.provider, {})[setting.key] = setting.after
            for provider, values in by_provider.items():
                self.progress(f"Changing {self.ctx.providers[provider].name}")
                self.ctx.providers[provider].set(values)
            for change in files:
                if fsio.read_bytes(change.path) != change.after:
                    raise ApplyError(f"{self.ctx.tilde(change.path)} does not hold what was written")
        except BaseException as error:
            left = self._put_back(backup, after)
            if left:
                raise ApplyError(f"{error}. Not everything could be put back: {'; '.join(left)}",
                                 f"The state before is kept: onigiri backup restore {backup.id}") from error
            fsio.remove(self._journal)
            if isinstance(error, OSError):
                raise ApplyError(f"{error}. Everything was put back.") from error
            if isinstance(error, OnigiriError):
                raise ApplyError(f"{error.message}. Everything was put back.", error.hint) from error
            raise
        if remember:
            state = self.state()
            state["history"].append({"backup": backup.id, "theme_before": state["theme"], "note": note, "after": after,
                                     "time": time.time()})
            state["history"] = state["history"][-MAX_HISTORY:]
            state["theme"] = theme
            self._save_state(state)
        fsio.remove(self._journal)
        self.backups.prune(KEEP_AUTO, protect=[h["backup"] for h in self.state()["history"]])
        return backup

    def _put_back(self, backup: Backup, after: dict[str, str | None]) -> list[str]:
        """Undo a commit that stopped half way. Files that somebody else changed since are left alone and reported."""
        left = []
        for entry in backup.entries:
            path = self.backups.path_of(entry)
            try:
                now, before = fsio.read_bytes(path), self.backups.content(entry)
                if now == before:
                    continue
                if (None if now is None else fsio.digest(now)) != after.get(str(path)):
                    left.append(f"{self.ctx.tilde(path)} has other changes")
                elif before is None:
                    fsio.remove(path)
                else:
                    fsio.atomic_write(path, before, entry.mode)
            except (OSError, OnigiriError) as error:
                left.append(f"{self.ctx.tilde(path)}: {error}")
        by_provider: dict[str, dict[str, str | None]] = {}
        for provider, key, value in backup.settings:
            by_provider.setdefault(provider, {})[key] = value
        for provider, values in by_provider.items():
            try:
                now_values = self.ctx.providers[provider].get(values)
                self.ctx.providers[provider].set({k: v for k, v in values.items() if now_values[k] != v})
            except (OSError, OnigiriError) as error:
                left.append(f"{self.ctx.providers[provider].name}: {error}")
        return left

    def interrupted(self) -> bool:
        return self._journal.exists()

    def recover(self) -> str:
        """Finish putting back a change that was cut off (crash, power loss). The caller holds the lock."""
        data = fsio.read_bytes(self._journal)
        if data is None:
            return ""
        try:
            journal = json.loads(data)
            backup, after, note = self.backups.load(journal["backup"]), dict(journal["after"]), str(journal["note"])
        except (ValueError, KeyError, TypeError, OnigiriError) as error:
            raise ApplyError(f"an earlier change was cut off and its journal is unusable: {error}",
                             f"Look at `onigiri backup list`, then delete {self.ctx.tilde(self._journal)}.") from error
        left = self._put_back(backup, after)
        fsio.remove(self._journal)
        if left:
            return f"An earlier change ({note}) was cut off. Put back, except: {'; '.join(left)} (backup {backup.id})"
        return f"An earlier change ({note}) was cut off; everything is back as it was before it."

    # ---- what people do
    def apply(self, plan: Plan) -> Outcome:
        if plan.fatal:
            raise ApplyError("nothing was changed, because: " + "; ".join(f"{p.target}: {p.message}" for p in plan.fatal),
                             "Leave a target out with --skip, or fix the problem.")
        with self.lock():
            messages = [m for m in [self.recover()] if m]
            if messages:
                raise ConflictError(messages[0], "Run the command again.")
            self._baseline(plan)
            backup = self.commit(plan.files, plan.settings, note=f"apply {plan.theme.slug}", theme=plan.theme.slug)
            if backup is None:
                state = self.state()
                if state["theme"] != plan.theme.slug:
                    state["theme"] = plan.theme.slug
                    self._save_state(state)
        messages += self.reload(plan.targets, plan)
        return Outcome(len(plan.files), len(plan.settings), backup.id if backup else "", messages)

    def _baseline(self, plan: Plan) -> None:
        """Before the very first change, keep a full copy of how everything looked. It is never pruned."""
        state = self.state()
        if plan.empty or state.get("baseline"):
            return
        self.progress("Backing up your configs as they are now")
        paths, settings = self.everything()
        state["baseline"] = self.backups.create(paths, settings, note="before Onigiri").id
        self._save_state(state)

    def reload(self, targets: Sequence[Target], plan: Plan) -> list[str]:
        messages = []
        for target in targets:
            files, settings = plan.of(target)
            if not files and not settings:
                continue
            self.progress(f"Refreshing {target.name}")
            try:
                messages += target.reload(self.ctx, files, settings)
            except Exception as error:  # a broken reload must not look like a failed apply
                messages.append(f"{target.name}: saved, but could not refresh it ({error})")
            if target.restart:
                messages.append(target.restart)
        return list(dict.fromkeys(messages))

    def _reload_for(self, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """After undo or restore, find out from the paths which programs to refresh."""
        messages = []
        for target in all_targets():
            if target.detect(self.ctx):
                continue
            sources = target.sources(self.ctx)
            mine = [f for f in files if any(f.path == p or f.path.is_relative_to(p) for p in sources.paths)]
            my_settings = [s for s in settings if (s.provider, s.key) in sources.settings]
            if mine or my_settings:
                try:
                    messages += target.reload(self.ctx, mine, my_settings)
                except Exception as error:
                    messages.append(f"{target.name}: saved, but could not refresh it ({error})")
                if target.restart:
                    messages.append(target.restart)
        return list(dict.fromkeys(messages))

    def undo(self, *, force: bool = False) -> Outcome:
        """Take back the last change, exactly, unless files were edited since."""
        with self.lock():
            recovered = self.recover()
            if recovered:
                return Outcome(0, 0, "", [recovered])
            state = self.state()
            if not state["history"]:
                raise OnigiriError("there is nothing to undo")
            last = state["history"][-1]
            backup = self.backups.load(last["backup"])
            files, settings = self.backups.changes(backup)
            edited = [self.ctx.tilde(f.path) for f in files
                      if (None if f.before is None else fsio.digest(f.before)) != last["after"].get(str(f.path))]
            if edited and not force:
                raise ConflictError(f"edited since then: {', '.join(edited)}", "Undo anyway, losing those edits, with --force. "
                                    "(They are kept in an automatic backup.)")
            self.commit(files, settings, note=f"undo {last['note']}", remember=False)
            state["history"].pop()
            state["theme"] = last.get("theme_before", "")
            self._save_state(state)
        return Outcome(len(files), len(settings), "", self._reload_for(files, settings))

    def everything(self) -> tuple[list[Path], list[tuple[str, str]]]:
        """All files and settings a full backup covers."""
        paths, settings = [self.ctx.own_config], []
        for target in all_targets():
            if target.detect(self.ctx) is None:
                sources = target.sources(self.ctx)
                paths += sources.paths
                settings += sources.settings
        return paths, list(dict.fromkeys(settings))

    def backup_now(self, note: str = "", only: Sequence[str] | None = None) -> Backup:
        if only is None:
            paths, settings = self.everything()
        else:
            paths, settings = [], []
            for target in get_targets(list(only)):
                sources = target.sources(self.ctx)
                paths += sources.paths
                settings += sources.settings
        with self.lock():
            return self.backups.create(paths, settings, kind="manual", note=note, theme=self.state()["theme"])

    def restore(self, backup_id: str, only: Sequence[str] | None = None) -> tuple[list[FileChange], list[SettingChange]]:
        """What restoring this backup would change."""
        backup = self.backups.load(backup_id)
        if only is None:
            return self.backups.changes(backup)
        sources = [t.sources(self.ctx) for t in get_targets(list(only))]
        files, settings = self.backups.changes(backup, [p for s in sources for p in s.paths])
        mine = {key for s in sources for key in s.settings}
        return files, [s for s in settings if (s.provider, s.key) in mine]

    def commit_restore(self, backup_id: str, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> Outcome:
        with self.lock():
            recovered = self.recover()
            if recovered:
                raise ConflictError(recovered, "Run the command again.")
            theme = self.backups.load(backup_id).theme
            backup = self.commit(files, settings, note=f"restore {backup_id}", theme=theme)
        return Outcome(len(files), len(settings), backup.id if backup else "", self._reload_for(files, settings))

    def eject(self) -> Outcome:
        """Take Onigiri out of every config. Themes and backups stay."""
        stage = Stage(self.ctx)
        for target in all_targets():
            target.eject(stage)
        files, settings = stage.file_changes(), stage.setting_changes()
        with self.lock():
            self.recover()
            backup = self.commit(files, settings, note="eject", theme="")
        return Outcome(len(files), len(settings), backup.id if backup else "", self._reload_for(files, settings))
