"""Applying a theme, and getting back.

    plan     every target describes its result on a Stage; apps' own checkers look at a copy. Nothing is written.
    commit   back up what is about to change, note it in a journal, write files atomically, read them back, set settings.
             Any failure puts everything back. If the power goes out in the middle, the next start finishes the job
             of putting things back, using the journal and the backup. The moment our own state file is replaced is the
             moment the change counts as done.
    reload   ask running programs to pick up the change. Failing here is a message, not an error.

The journal and each step of the history have the same form: which backup holds the state before, the checksums of the files
after it, and the values of the settings after it. That is how undo and recover tell our changes from later ones of the person.
A step also says what the "originals" below were before it.

Files say for themselves what is ours (marked blocks, files of our own). Settings do not, so state.json keeps "originals":
the value of each setting before Onigiri first changed it, and what Onigiri made of it. A theme that has no opinion about
a setting gives it back, and so does eject, unless the person has chosen something else in the meantime.

Going forward is all or nothing. Going back does as much as it can: an app that cannot be reached right now (Noctalia is not
running, a file belongs to root) is left as it is as a whole, named, and kept in mind, so that the same command finishes it.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from onigiri import fsio
from onigiri.backup import KEEP_AUTO, Backup, Backups, Setting, sound_originals
from onigiri.ctx import Ctx
from onigiri.desktop import alike
from onigiri.errors import ApplyError, BackupError, ConflictError, OnigiriError
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.targets import Problem, Target, all_targets, get_targets
from onigiri.theme import Theme

FORMAT = 1  # of state.json
MAX_HISTORY = 30
BASELINE = "before Onigiri"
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
    partial: bool = False  # only some apps were asked for
    seen: str | None = None  # the last change when this was planned. None: whatever it was

    @property
    def fatal(self) -> list[Problem]:
        return [p for p in self.problems if p.fatal]

    @property
    def empty(self) -> bool:
        return not self.files and not self.settings

    def of(self, target: Target) -> tuple[list[FileChange], list[SettingChange]]:
        return ([f for f in self.files if target in self.owners.get(str(f.path), ())],
                [s for s in self.settings if target in self.owners.get(s.name, ())])


@dataclass
class Outcome:
    files: int
    settings: int
    backup: str = ""
    messages: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)  # what could not be put back yet
    again: str = ""  # and how to go on with that on the command line


@dataclass
class Back:
    """The way back to an earlier state, as far as it is open right now. Also unpacks as (files, settings)."""

    files: list[FileChange] = field(default_factory=list)
    settings: list[SettingChange] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)  # paths and "provider key"s that cannot be reached now...
    left: list[str] = field(default_factory=list)  # ...and why, for people
    notes: list[str] = field(default_factory=list)  # what stays as it is for good
    chosen: list[str] = field(default_factory=list)  # settings that the person has changed since
    originals: dict[str, dict[str, Any] | None] = field(default_factory=dict)  # what state.json says about them afterwards
    lost: list[str] = field(default_factory=list)  # files with edits of the person that go with --force

    def __iter__(self) -> Iterator[Any]:
        return iter((self.files, self.settings))


@dataclass
class Done:
    """What came of a commit."""

    step: dict[str, Any] = field(default_factory=dict)  # for the history; empty if there was nothing to change
    refused: dict[str, str] = field(default_factory=dict)  # "provider key" -> why it was not set
    remarks: list[str] = field(default_factory=list)

    @property
    def backup(self) -> str:
        return self.step.get("backup", "")


Finish = Callable[[dict[str, Any], Done], None]


class _Refused(ApplyError):
    """This one file cannot be replaced, which nobody could know before."""

    def __init__(self, path: Path, why: str, message: str):
        super().__init__(message)
        self.path, self.why = path, why


def _digest(data: bytes | None) -> str | None:
    return None if data is None else fsio.digest(data)


def _by_provider(settings: Iterable[tuple[str, str, str | None]]) -> dict[str, dict[str, str | None]]:
    """Ask and set all of a provider's settings at once: it usually means starting a program."""
    found: dict[str, dict[str, str | None]] = {}
    for provider, key, value in settings:
        found.setdefault(provider, {})[key] = value
    return found


def _difference(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """What undo has to put back: name -> entry before, or None if there was none."""
    return {name: before.get(name) for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def _among(value: str | None, values: Iterable[str | None]) -> bool:
    return any(alike(value, v) for v in values)


def _inside(path: Path, places: Iterable[Path]) -> bool:
    name = f"{path}/"  # is_relative_to takes a tenth of a second for the thousands there are to compare
    return any(name.startswith(f"{place}/") for place in places)


class Engine:
    def __init__(self, ctx: Ctx, progress: Progress | None = None):
        self.ctx = ctx
        self.backups = Backups(ctx, self._needed)
        self.progress = progress or (lambda message: None)
        self._state_file = ctx.own_state / "state.json"
        self._journal = ctx.own_state / "journal.json"
        self._stuck: dict[Path, str] = {}  # what turned out to be out of reach while going back, and why

    # ---- what we remember between runs
    def _stored(self) -> Any:
        try:
            return json.loads(fsio.read_bytes(self._state_file) or b"{}")
        except (ValueError, RecursionError):
            return None

    def damaged(self) -> bool:
        """Is what we remember unreadable? Then only the backups know the way back."""
        return not isinstance(self._stored(), dict)

    def state(self) -> dict[str, Any]:
        state = self._stored()
        if not isinstance(state, dict):
            state = {}
        for key in ("theme", "look", "baseline", "last_change"):  # look: what the theme said when it was applied as a whole
            if not isinstance(state.get(key), str):
                state[key] = ""
        history = state.get("history")
        state["history"] = [step for step in (history if isinstance(history, list) else ()) if isinstance(step, dict)
                            and isinstance(step.get("backup"), str) and isinstance(step.get("after"), dict)
                            and isinstance(step.get("set", {}), dict)]
        for step in state["history"]:
            step.setdefault("note", "")
        state["originals"] = sound_originals(state.get("originals")) or {}
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        try:
            fsio.private_dir(self.ctx.own_state)
            if self.damaged():
                damaged = fsio.read_bytes(self._state_file) or b""
                fsio.atomic_write(self._state_file.with_name("state.json.damaged"), damaged, 0o600)
            fsio.atomic_write(self._state_file, json.dumps(state | {"format": FORMAT}, indent=1).encode(), 0o600)
        except OSError as error:
            raise ApplyError(f"cannot write {self.ctx.tilde(self._state_file)}: {error.strerror or error}") from error

    def _needed(self) -> set[str]:
        """The backups that undo still needs."""
        if self.interrupted():
            raise ConflictError("an earlier change was cut off and needs its backup", "Run `onigiri recover` first.")
        return {step["backup"] for step in self.state()["history"]}

    def lock(self):
        return fsio.lock(self.ctx.own_state / "lock")

    def unfinished(self) -> list[str]:
        """Changes that were taken back, but not all of it. `onigiri undo` goes on with them."""
        found = []
        for step in self.state()["history"]:
            if step.get("waiting"):
                names = [self.ctx.tilde(Path(w)) if w.startswith("/") else self._name(w) for w in step["waiting"]]
                found.append(f"{step['note']}”, {_some(names)}")
        return found

    def _name(self, setting: str) -> str:
        provider, _, key = setting.partition(" ")
        source = self.ctx.providers.get(provider)
        return f"{source.name if source else provider} {key.removeprefix('config:').rpartition(' ')[2]}"

    # ---- plan
    def plan(self, theme: Theme, only: Sequence[str] | None = None, skip: Sequence[str] = ()) -> Plan:
        get_targets(list(skip))  # complain about typos
        chosen = get_targets(list(only) if only is not None else None)
        stage = Stage(self.ctx)
        state = self.state()
        plan = Plan(theme, [], [], [], {}, partial=only is not None, seen=state["last_change"])
        for target in chosen:
            if target.id in skip or (only is None and target.id in theme.skip):
                continue
            reason = target.detect(self.ctx)
            if reason:
                plan.absent[target.id] = reason
                if only is None and (missed := target.missed(self.ctx)):  # else it would look as if all had been done
                    stage.notes.append(missed)
                continue
            self.progress(f"Preparing {target.name}")
            child = Stage(self.ctx, stage)
            try:
                target.render(theme, child)
                child.setting_changes()  # no answer about the values of now: better to hear that here
                self._check_writable(child)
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
        for target in plan.targets:
            back = self._give_back(stage, target.sources(self.ctx).settings, state["originals"])
            plan.problems += [Problem(target.id, why) for why in back.left]
            for setting in back.settings:
                plan.owners.setdefault(setting.name, []).append(target)
        plan.files, plan.notes = stage.file_changes(), list(dict.fromkeys(stage.notes))
        plan.settings, stay = [], []
        for setting in stage.setting_changes():
            back = setting.before is None or self.ctx.providers[setting.provider].harmless(setting.key, setting.before)
            (plan.settings if back else stay).append(setting)
        if stay:
            plan.notes.append("These settings have odd values that Onigiri could not put back later, so they stay as they are: "
                              + _some([self._name(s.name) for s in stay]))
        plan.notes += [f"{self.ctx.tilde(f.path)} is a hard link. Its other names will keep the old content"
                       for f in plan.files if f.before is not None and self._other_names(f.path)]
        return plan

    @staticmethod
    def _other_names(path: Path) -> bool:
        try:
            return path.stat().st_nlink > 1
        except OSError:
            return False

    def _locked(self, change: FileChange) -> str:
        return self._stuck.get(change.path) or fsio.locked(change.path, remove=change.after is None)

    def _check_writable(self, stage: Stage) -> None:
        for change in stage.file_changes():
            why = self._locked(change)
            if why:
                raise ConflictError(f"{self.ctx.tilde(change.path)} cannot be changed: {why}",
                                    "Onigiri only changes your own files." if "user" in why else "")

    # ---- settings we changed and nobody asks for any more
    def _give_back(self, stage: Stage, keys: Iterable[Setting], originals: Mapping[str, dict[str, Any]]) -> Back:
        """Put the original values of these settings on the stage, except where a target or the person decided otherwise."""
        back = Back()
        entries = {(provider, key): originals[f"{provider} {key}"] for provider, key in keys if f"{provider} {key}" in originals}
        wanted = [(*key, entry["before"]) for key, entry in entries.items() if key not in stage._settings]
        self._settings_back(back, wanted, {}, {f"{p} {k}": entry["ours"] for (p, k), entry in entries.items()}, stage)
        for setting in back.settings:
            stage.set_setting(setting.provider, setting.key, setting.after)
        return back

    def _settings_back(self, back: Back, settings: Iterable[tuple[str, str, str | None]], originals: Mapping[str, dict[str, Any]],
                       ours: Mapping[str, Sequence[str | None]] | None = None, stage: Stage | None = None) -> None:
        """Look up what has to be set to get these values back. A value that is not among `ours` was chosen by the person."""
        for provider, values in _by_provider(settings).items():
            source = self.ctx.providers.get(provider)
            unknown = [key for key in values if not source or not source.valid_key(key)]  # from another version
            if unknown:
                names = _some([*map(repr, unknown)])
                back.notes.append(f"This Onigiri does not know these settings, so they are left out: {names}")
                values = {key: value for key, value in values.items() if key not in unknown}
            if not source or not values:
                continue
            if not source.installed():
                back.notes.append(f"{source.name}: not installed any more, so its settings are left out")
                continue
            try:
                now = stage.live(provider, values) if stage else source.get(values)
            except OnigiriError as error:
                back.waiting += [f"{provider} {key}" for key in values]
                named = error.message.startswith(source.name)
                back.left.append(error.message if named else f"{source.name}: {error.message}")
                continue
            stuck = []
            for key, value in values.items():
                name = f"{provider} {key}"
                if not alike(now[key], value):
                    if ours is not None and name in ours:
                        value = source.theirs(key, now[key], ours[name], value)
                        if alike(now[key], value):
                            back.chosen.append(name)
                            back.originals[name] = None
                            continue
                    if value is None and not source.can_unset or not source.harmless(key, value):
                        stuck.append(self._name(name))
                        continue
                    back.settings.append(SettingChange(provider, key, now[key], value))
                back.originals[name] = originals.get(name)
            if stuck:
                back.notes.append(f"These settings had no value that {source.name} could go back to, so they stay as they are: "
                                  + _some(stuck))

    def _leave_for_later(self, back: Back, whole_apps: bool = True) -> None:
        """Take out what cannot be written, and the rest of the same app with it: half of its configs may not fit together."""
        for change in back.files:
            why = self._locked(change)
            if why:
                back.waiting.append(str(change.path))
                back.left.append(f"{self.ctx.tilde(change.path)}: {why}")
        if not back.waiting:
            return
        waiting, stuck = set(back.waiting), [Path(name) for name in back.waiting if name.startswith("/")]
        for target in all_targets():
            sources = target.sources(self.ctx)
            names = {f"{provider} {key}" for provider, key in sources.settings}
            if whole_apps and (names & waiting or any(_inside(path, sources.paths) for path in stuck)):
                waiting |= {str(f.path) for f in back.files if _inside(f.path, sources.paths)}
                waiting |= {s.name for s in back.settings} & names
        back.files = [f for f in back.files if str(f.path) not in waiting]
        back.lost = [name for name in back.lost if name in {self.ctx.tilde(f.path) for f in back.files}]
        back.settings = [s for s in back.settings if s.name not in waiting]
        back.originals = {name: entry for name, entry in back.originals.items() if name not in waiting}
        back.waiting = sorted(waiting)

    # ---- whose a value is
    def _note_originals(self, state: dict[str, Any], settings: Iterable[SettingChange], step: Mapping[str, Any]) -> None:
        for setting in settings:
            theirs = self._theirs(state, setting.name, setting.before)
            if alike(setting.after, theirs):
                state["originals"].pop(setting.name, None)
            else:
                state["originals"][setting.name] = {"before": theirs, "ours": step["set"][setting.name]}

    def _theirs(self, state: Mapping[str, Any], name: str, value: str | None) -> str | None:
        known, (provider, _, key) = state["originals"].get(name), name.partition(" ")
        return self.ctx.providers[provider].theirs(key, value, known["ours"], known["before"]) if known else value

    @staticmethod
    def _settle_originals(state: dict[str, Any], back: Back, done: Done) -> None:
        for setting in back.settings:  # one that was refused may have arrived all the same, and is no choice of the person then
            entry, then = state["originals"].get(setting.name), back.originals.get(setting.name)
            if setting.name not in done.refused or not then or not _among(setting.after, then["ours"]):
                continue
            if not entry or not _among(setting.before, entry["ours"]):
                state["originals"][setting.name] = then
            elif not _among(setting.after, entry["ours"]):
                entry["ours"].append(setting.after)
        for name, entry in back.originals.items():
            if name in done.refused:
                continue
            if entry is None:
                state["originals"].pop(name, None)
            else:
                state["originals"][name] = entry

    # ---- the only place that changes anything
    def commit(self, files: Sequence[FileChange], settings: Sequence[SettingChange], *, note: str, finish: Finish,
               strict: bool = True) -> Done:
        """All or nothing. The caller holds the lock.

        `finish` brings our own state up to date; it is saved together with the fact that this change is complete.
        Not `strict`: settings that are refused do not stop the rest, for the way back.
        """
        done = Done()
        if files or settings:
            try:
                backup = self._prepare(done, files, settings, note)
            except OSError as error:
                with contextlib.suppress(OSError):
                    fsio.remove(self._journal)
                raise ApplyError(f"{error.strerror or error}. Nothing was changed.") from error
        try:
            if done.backup:
                self._write(files)
                self._set_all(done, settings, strict)
            state, known = self.state(), self.state()["originals"]
            finish(state, done)
            if done.backup:
                done.step["originals"] = _difference(known, state["originals"])
                state["last_change"] = done.backup
            self._save_state(state)
        except BaseException as error:
            if not done.backup:  # nothing but our own notes would have changed
                raise
            if not self._counts(done.backup):
                self._take_back(backup, done.step, error)
            if not isinstance(error, Exception):
                raise
        if done.backup:
            with contextlib.suppress(OSError, OnigiriError):  # it is done; the next start tidies up
                fsio.remove(self._journal)
                self.backups.thin_out(KEEP_AUTO, protect=[done.backup])
        return done

    def _prepare(self, done: Done, files: Sequence[FileChange], settings: Sequence[SettingChange], note: str) -> Backup:
        """Is all still as planned? Then back it up and open the journal."""
        for change in files:
            self._unchanged(change)
        for folder in {fsio.real_target(change.path).parent for change in files}:
            # After a power cut, btrfs may bring back what was gone already. Themes and hotkeys are saved without the lock
            fsio.sweep(folder, older=60 if _inside(folder, [self.ctx.own_config]) else 0)
        for provider, planned in _by_provider((s.provider, s.key, s.before) for s in settings).items():
            try:
                now = self.ctx.providers[provider].get(planned)
            except OnigiriError as error:
                raise ApplyError(f"{error.message}. Nothing was changed.", error.hint) from error
            changed = [self._name(f"{provider} {key}") for key in planned if not alike(now[key], planned[key])]
            if changed:
                raise ConflictError(f"{_some(changed)}: changed by you or another program just now", "Try again.")
        state = self.state()
        backup = self.backups.create(kind="auto", note=note, theme=state["theme"], only=[], originals=state["originals"],
                                     contents={c.path: c.before for c in files},
                                     values={(s.provider, s.key): s.before for s in settings})
        done.step |= {"backup": backup.id, "note": note, "time": time.time(), "theme_before": state["theme"],
                      "look_before": state["look"], "after": {str(c.path): _digest(c.after) for c in files},
                      "set": {s.name: [s.after] for s in settings}}
        fsio.private_dir(self.ctx.own_state)
        fsio.atomic_write(self._journal, json.dumps(done.step).encode(), 0o600)
        return backup

    def _unchanged(self, change: FileChange) -> None:
        if fsio.read_bytes(change.path) != change.before:
            raise self._changed(change)

    def _changed(self, change: FileChange) -> ConflictError:
        return ConflictError(f"{self.ctx.tilde(change.path)} was changed by another program just now", "Try again.")

    def _write(self, files: Sequence[FileChange]) -> None:
        for change in files:
            self.progress(f"Writing {self.ctx.tilde(change.path)}")
            self._unchanged(change)
            try:
                if change.after is None:
                    fsio.remove(change.path)
                else:
                    fsio.atomic_write(change.path, change.after, change.mode, expected=change.before)
            except fsio.Changed:
                raise self._changed(change) from None
            except OSError as error:
                why = error.strerror or str(error)
                said = f"{self.ctx.tilde(change.path)} cannot be changed: {why}"
                if error.errno in (errno.EPERM, errno.EACCES, errno.EBUSY, errno.EROFS):
                    raise _Refused(change.path, why, said) from error
                raise ApplyError(said) from error
        for change in files:  # before the settings: Noctalia may rewrite some of these when its colours change
            if fsio.read_bytes(change.path) != change.after:
                raise ApplyError(f"{self.ctx.tilde(change.path)} does not hold what was written")

    def _set_all(self, done: Done, settings: Sequence[SettingChange], strict: bool) -> None:
        before = {s.name: s.before for s in settings}
        for provider, values in _by_provider((s.provider, s.key, s.after) for s in settings).items():
            source, made = self.ctx.providers[provider], done.step["set"]
            self.progress(f"Changing {source.name}")
            if strict:
                done.remarks += source.set(values)
            else:
                self._set_what_goes(done, provider, values)
            try:  # some programs store 0.88 and answer 0.8799999952316284, so both count as ours
                now = source.get(values)
            except OnigiriError:
                continue
            deaf = []
            for key, value in values.items():
                name = f"{provider} {key}"
                if name in done.refused and alike(now[key], before[name]):
                    del made[name]
                    continue
                if alike(now[key], value):  # perhaps it only answered late
                    done.refused.pop(name, None)
                elif value is not None and alike(now[key], before[name]) and name not in done.refused:
                    deaf.append(self._name(name).removeprefix(f"{source.name} "))
                    continue  # what it says is still theirs, not ours
                made[name] = [value] if now[key] == value else [value, now[key]]
            if deaf:
                done.remarks.append(f"{source.name} accepted these settings, but still answers with the old values: {_some(deaf)}")

    def _set_what_goes(self, done: Done, provider: str, values: Mapping[str, str | None]) -> None:
        source = self.ctx.providers[provider]
        try:
            done.remarks += source.set(values)
            return
        except OnigiriError as error:
            why = error.message
        reachable = source.available()
        for key, value in values.items():
            try:
                if reachable:
                    done.remarks += source.set({key: value})
                    continue
            except OnigiriError as error:
                why = error.message
            done.refused[f"{provider} {key}"] = why

    # ---- when it went wrong
    def _counts(self, backup_id: str) -> bool:
        """Has our own state seen this change? Then it is complete, whatever happened after that."""
        try:
            return self.state()["last_change"] == backup_id
        except (OSError, OnigiriError):
            return False

    def _take_back(self, backup: Backup, step: dict[str, Any], error: BaseException) -> None:
        """Put everything back and say so. Always raises."""
        back = self._put_back(backup, step, False)
        said = getattr(error, "message", "") or str(error)
        if self._unwritable(back):
            raise ApplyError(f"{said}. Not everything could be put back: {'; '.join(back.left + back.notes)}",
                             "When that is solved, run `onigiri recover`. "
                             f"The state before is kept in backup {backup.id}.") from error
        with contextlib.suppress(OSError):  # if it stays, the next start finds everything in order
            fsio.remove(self._journal)
        if not isinstance(error, (OSError, OnigiriError)):
            raise error
        rest = "; ".join(back.left + back.notes)
        hint = "`onigiri undo` puts the rest back." if back.waiting else getattr(error, "hint", "")
        raise ApplyError(f"{said}. Everything was put back{f', except: {rest}' if rest else ''}.", hint) from error

    @staticmethod
    def _unwritable(back: Back) -> bool:
        return any(name.startswith("/") for name in back.waiting)

    def _put_back(self, backup: Backup, step: dict[str, Any], crashed: bool) -> Back:
        """Undo a commit that stopped half way.

        Files that somebody else changed since are left alone and named, and after a crash also settings: that may have been
        days ago. Settings that cannot be reached become a step for undo.
        """
        back = Back()
        self._same_folders(backup, step)
        fsio.sweep(self.ctx.own_state)
        for entry in backup.entries:
            path = self.backups.path_of(entry)
            name = self.ctx.tilde(path)
            try:
                fsio.sweep(fsio.real_target(path).parent)
                held = fsio.read_bytes(path)
                now = _digest(held)
                if now == entry.sha256:
                    continue
                if now != step["after"].get(str(path)):
                    back.notes.append(f"{name} has other changes")
                    continue
                try:
                    before = self.backups.content(entry)
                except OnigiriError as error:
                    back.notes.append(f"{name}: {error.message}")
                    continue
                if before is None:
                    fsio.remove(path)
                else:
                    fsio.atomic_write(path, before, entry.mode, expected=held)
            except (OSError, OnigiriError) as error:
                back.waiting.append(str(path))
                back.left.append(f"{name}: {error}")
        self._settings_back(back, backup.settings, {}, step.get("set") if crashed else None)
        back.notes += [f"{self._name(name)} was changed since" for name in back.chosen]
        done = Done(step={"set": {}})
        for provider, values in _by_provider((s.provider, s.key, s.after) for s in back.settings).items():
            self._set_what_goes(done, provider, values)
        back.waiting += done.refused
        back.left += [f"{self._name(name)}: {why}" for name, why in done.refused.items()]
        waiting = [name for name in back.waiting if not name.startswith("/")]
        if waiting and not self._unwritable(back):
            try:
                self._remember(backup, step, waiting)
            except OnigiriError as error:
                back.waiting.append(str(self._state_file))
                back.left.append(error.message)
        return back

    def _same_folders(self, backup: Backup, step: Mapping[str, Any]) -> None:
        """With another XDG_CONFIG_HOME than back then, we would write to other files, and take these for put back."""
        for path in map(self.backups.path_of, backup.entries):
            if str(path) not in step["after"]:
                raise ConflictError(f"this change was made in other folders, and {self.ctx.tilde(path)} is not one of its files",
                                    "Set XDG_CONFIG_HOME and the like as they were then, and try again.")

    def _remember(self, backup: Backup, step: dict[str, Any], waiting: list[str]) -> None:
        """Settings that a failed change left behind: undo goes on with them, and eject knows whose they are."""
        state, before = self.state(), {f"{provider} {key}": value for provider, key, value in backup.settings}
        noted = [s for s in state["history"] if s["backup"] == step["backup"]]  # the recovery itself was cut off after this
        state["history"] = [s for s in state["history"] if s["backup"] != step["backup"]]
        originals = dict(state["originals"])
        for name in waiting:
            known = state["originals"].get(name, {"ours": []})["ours"]
            theirs = self._theirs(state, name, before[name])
            ours = [v for v in dict.fromkeys([*known, *step.get("set", {}).get(name, ())]) if v != theirs]
            state["originals"][name] = {"before": theirs, "ours": ours}
        difference = _difference(originals, state["originals"])
        for earlier in noted:
            difference |= {name: entry for name, entry in earlier.get("originals", {}).items() if name in waiting}
        step = {**step, "waiting": waiting, "originals": difference}
        state["history"] = [*state["history"], step][-MAX_HISTORY:]
        self._save_state(state)

    def interrupted(self) -> bool:
        return self._journal.exists()

    def cut_off(self) -> bool:
        """The same, for telling people: while another Onigiri is still at work, nothing was cut off."""
        try:
            with fsio.lock(self.ctx.own_state / "lock", wait=0):
                return self.interrupted()
        except ConflictError:
            return False
        except OnigiriError:  # a folder that cannot be written
            return self.interrupted()

    def recover(self) -> str:
        """Finish putting back a change that was cut off (crash, power loss). The caller holds the lock."""
        stored = self._stored()
        if isinstance(stored, dict) and isinstance(stored.get("format"), int) and stored["format"] > FORMAT:
            raise OnigiriError("Onigiri's notes were written by a newer version, which this one would damage", "Update Onigiri.")
        data = fsio.read_bytes(self._journal)
        if data is None:
            return ""
        try:
            step = json.loads(data)
            backup, note, _ = self.backups.load(step["backup"]), str(step["note"]), dict(step["after"])
        except (ValueError, KeyError, TypeError, OnigiriError) as error:
            raise ApplyError(f"an earlier change was cut off and its journal is unusable: {error}",
                             f"Look at `onigiri backup list`, then delete {self.ctx.tilde(self._journal)}.") from error
        if self._counts(backup.id):  # it was complete, only the journal was still there
            fsio.remove(self._journal)
            return ""
        back = self._put_back(backup, step, True)
        rest = "; ".join(back.left + back.notes)
        if self._unwritable(back):
            raise ApplyError(f"an earlier change ({note}) was cut off, and not everything can be put back yet: {rest}",
                             "When that is solved, run `onigiri recover`. "
                             f"To leave it as it is, delete {self.ctx.tilde(self._journal)}. "
                             f"The state before is kept in backup {backup.id}.")
        fsio.remove(self._journal)
        if rest:
            more = " `onigiri undo` puts the rest back." if back.waiting else ""
            return f"An earlier change ({note}) was cut off. Everything is back, except: {rest} (backup {backup.id}).{more}"
        return f"An earlier change ({note}) was cut off; everything is back as it was before it."

    def _settle(self) -> None:
        """What was planned before a recovery no longer fits what is on the disk after it."""
        fsio.sweep(self.ctx.own_state)  # half-written notes of an Onigiri that was killed
        recovered = self.recover()
        if recovered:
            raise ConflictError(recovered, "Run the command again.")

    def _as_far_as_possible(self, attempt: Callable[[], Outcome]) -> Outcome:
        """Going back. Some files turn out to be out of reach only when they are to be replaced (`chattr +a`, a mount). All of
        that attempt was taken back then, and the next one leaves them out."""
        try:
            while True:
                try:
                    return attempt()
                except ApplyError as error:
                    cause = error.__cause__
                    if not isinstance(cause, _Refused) or cause.path in self._stuck or self.interrupted():
                        raise
                    self._stuck[cause.path] = cause.why
        finally:
            self._stuck = {}

    # ---- what people do
    def apply(self, plan: Plan) -> Outcome:
        if plan.fatal:
            raise ApplyError("nothing was changed, because: " + "; ".join(f"{p.target}: {p.message}" for p in plan.fatal),
                             "Leave a target out with --skip, or fix the problem.")

        def finish(state: dict[str, Any], done: Done) -> None:
            self._add_step(state, done)
            self._note_originals(state, plan.settings, done.step)
            if not plan.partial:
                state |= {"theme": plan.theme.slug, "look": plan.theme.look}
            elif not state["theme"]:  # else a few apps in other colours do not change the theme in use
                state |= {"theme": plan.theme.slug, "look": "only a part of it"}

        with self.lock():
            self._settle()
            if plan.seen not in (None, self.state()["last_change"]):  # also files that were right already may differ now
                raise ConflictError("another Onigiri has changed something just now", "Try again.")
            left_out = self._baseline(plan)
            done = self.commit(plan.files, plan.settings, note=f"apply {plan.theme.slug}", finish=finish)
        return Outcome(len(plan.files), len(plan.settings), done.backup,
                       [*left_out, *done.remarks, *self.reload(plan.targets, plan)])

    @staticmethod
    def _add_step(state: dict[str, Any], done: Done) -> None:
        if done.step:
            state["history"] = [*state["history"], done.step][-MAX_HISTORY:]

    def _baseline(self, plan: Plan) -> list[str]:
        """Before the very first change, keep a full copy of how everything looked. It is never pruned.

        Returns what is not in it, for people.
        """
        state = self.state()
        if plan.empty or self.backups.holds(state["baseline"]):
            return []
        known, lost = self._first_backup(), not state["baseline"]
        if known:
            said = self._settings_nobody_knows(known, "so what they are now counts as yours") if lost else []
            state["baseline"] = known.id
            self._save_state(state)
            return said
        if not lost and (state["theme"] or self.traces()):  # it was deleted, and now is not "before Onigiri" any more
            return []
        self.progress("Backing up your configs as they are now")
        paths, settings = self.everything()
        made = self.backups.create(paths, settings, note=BASELINE, theme=state["theme"], originals=state["originals"])
        state["baseline"] = made.id
        self._save_state(state)
        if not made.skipped:
            return []
        more = len(made.skipped) - 5
        return ["The backup of how everything looked before Onigiri leaves this out:", *made.skipped[:5],
                *([f"and {more} more. The backup “{BASELINE}” lists them all."] if more > 0 else [])]

    def _first_backup(self) -> Backup | None:
        return next((b for b in reversed(self.backups.list()) if b.kind == "manual" and b.note == BASELINE), None)

    def _settings_nobody_knows(self, first: Backup, so: str) -> list[str]:
        """Our notes got lost. Files say for themselves what is ours, settings do not."""
        back = Back()
        self._settings_back(back, first.settings, {})
        if not back.settings:
            return []
        return [f"Onigiri's notes are gone, {so}: {_some([self._name(s.name) for s in back.settings])}. "
                f"What they were before Onigiri is in backup {first.id}."]

    def reload(self, targets: Sequence[Target], plan: Plan) -> list[str]:
        messages = []
        for target in targets:
            files, settings = plan.of(target)
            if files or settings:
                self.progress(f"Refreshing {target.name}")
                messages += self._refresh(target, files, settings)
        return list(dict.fromkeys(messages))

    def _refresh(self, target: Target, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        messages = []
        try:
            messages += target.reload(self.ctx, files, settings)
        except Exception as error:  # a broken reload must not look like a failed apply
            messages.append(f"{target.name}: saved, but could not refresh it ({error})")
        return [*messages, target.restart] if target.restart else messages

    def _outcome(self, done: Done, back: Back, again: str) -> Outcome:
        """After going back: find out from the paths which programs to refresh, and say what is left."""
        settings = [s for s in back.settings if s.name not in done.refused]
        left = back.left + [f"{self._name(name)}: {why}" for name, why in done.refused.items()]
        messages = [*back.notes, *done.remarks]
        if back.lost:
            messages.append(f"Your later edits of {_some(back.lost)} are kept in backup {done.backup}.")
        for target in all_targets():
            if target.detect(self.ctx):
                continue
            sources = target.sources(self.ctx)
            mine = [f for f in back.files if _inside(f.path, sources.paths)]
            my_settings = [s for s in settings if (s.provider, s.key) in sources.settings]
            if mine or my_settings:
                messages += self._refresh(target, mine, my_settings)
        return Outcome(len(back.files), len(settings), done.backup, list(dict.fromkeys(messages)), left, again if left else "")

    def undo(self, *, force: bool = False) -> Outcome:
        """Take back the last change, exactly. Refuses if files were edited since; settings chosen since stay.

        What cannot be reached stays on the history, and the next undo goes on with it, or with `force` gives it up.
        """
        with self.lock():
            recovered = self.recover()
            if recovered:
                return Outcome(0, 0, "", [recovered])
            return self._as_far_as_possible(lambda: self._undo(force))

    def _undo(self, force: bool) -> Outcome:
        state = self.state()
        if not state["history"]:
            raise OnigiriError("there is nothing to undo")
        step = state["history"][-1]
        try:
            back = self._before(self.backups.load(step["backup"]), step, force)
        except BackupError as error:
            if not force:
                raise BackupError(f"the last change cannot be taken back: {error.message}",
                                  "`onigiri undo --force` leaves out what is damaged; "
                                  "the next undo reaches the change before it.") from error
            back = Back(notes=[f"The change “{step['note']}” cannot be taken back: {error.message}. "
                               "It stays, and the next undo reaches the change before it."])
            step |= {"theme_before": state["theme"], "look_before": state["look"]}
        give_up = force and "waiting" in step

        def finish(state: dict[str, Any], done: Done) -> None:
            self._settle_originals(state, back, done)
            waiting = [*back.waiting, *done.refused]
            if waiting and not give_up:
                rest = {name: entry for name, entry in step.get("originals", {}).items()
                        if name not in back.originals or name in done.refused}
                state["history"][-1] |= {"waiting": waiting, "originals": rest}
            else:
                state["history"].pop()
                state |= {"theme": str(step.get("theme_before", "")), "look": str(step.get("look_before", ""))}
                for earlier in state["history"]:  # they knew these settings before what stays now
                    noted = earlier.get("originals") or {}
                    earlier["originals"] = {name: entry for name, entry in noted.items() if name not in waiting}

        done = self.commit(back.files, back.settings, note=f"undo {step['note']}", finish=finish, strict=False)
        return self._outcome(done, back, "That stays as it is now. `onigiri eject` takes out what is left." if give_up else
                             "Run `onigiri undo` again when that is solved. `onigiri undo --force` gives it up.")

    def _before(self, backup: Backup, step: Mapping[str, Any], force: bool) -> Back:
        """The way back to the state before this step."""
        back, waiting, noctalia = Back(), step.get("waiting"), []
        self._same_folders(backup, step)
        for path, entry in self.backups.files(backup):
            if waiting is not None and str(path) not in waiting:
                continue  # done already
            try:
                before = fsio.read_bytes(path)
                if before is None and fsio.away(path):
                    raise fsio.Away(fsio.away(path))
            except OnigiriError as error:
                back.waiting.append(str(path))
                back.left.append(error.message)
                continue
            if _digest(before) == entry.sha256:
                continue
            try:
                back.files.append(FileChange(path, before, self.backups.content(entry), entry.mode))
            except BackupError as error:
                if not force:
                    raise
                back.notes.append(f"{self.ctx.tilde(path)} stays as it is: {error.message}")
                continue
            if _digest(before) != step["after"].get(str(path)):
                back.lost.append(self.ctx.tilde(path))
                if b"noctalia" in (before or b"") and b"noctalia" not in (back.files[-1].after or b""):
                    noctalia.append(self.ctx.tilde(path))
        names = step.get("set", {f"{s[0]} {s[1]}" for s in backup.settings}) if waiting is None else waiting
        settings = [s for s in backup.settings if f"{s[0]} {s[1]}" in names]
        known = self.state()["originals"]  # also ours: what a later step has left behind that was given up
        ours = {name: [*values, *known.get(name, {}).get("ours", ())] for name, values in step.get("set", {}).items()}
        self._settings_back(back, settings, {}, None if force else ours)
        self._originals_before(back, backup, step, settings)
        if back.lost and not force:
            also = f". Settings that you changed since: {_some([*map(self._name, back.chosen)])}" if back.chosen else ""
            theirs = f". Noctalia has added its own lines to {_some(noctalia)}" if noctalia else ""
            raise ConflictError(f"edited since then: {_some(back.lost)}{also}{theirs}",
                                "Undo anyway, losing those edits, with --force. (They are kept in an automatic backup.)")
        if back.chosen:
            back.notes.append(f"You changed these since, so they stay: {_some([*map(self._name, back.chosen)])}. "
                              f"Their values before are in backup {backup.id}.")
        self._leave_for_later(back, whole_apps=not (force and waiting is not None))
        return back

    @staticmethod
    def _originals_before(back: Back, backup: Backup, step: Mapping[str, Any], settings: Iterable[tuple[str, str, Any]]) -> None:
        """Whose the values were before this step. Settings that do not go back keep what we know now."""
        whose = backup.originals if backup.originals is not None else sound_originals(step.get("originals_before")) or {}
        back.originals = {name: None if name in back.chosen else whose.get(name) for name in back.originals}
        mine, noted = {f"{provider} {key}" for provider, key, _ in settings}, step.get("originals")
        if isinstance(noted, dict):  # also for settings that kept their value in this step, but changed their owner
            before = sound_originals(noted) or {}
            back.originals |= {name: before.get(name) for name in noted if name not in mine}

    def everything(self) -> tuple[list[Path], list[Setting]]:
        """All files and settings a full backup covers. Also those of programs that do not answer, so that it says so, and the
        configs of apps that cannot be themed right now, because Noctalia colours them itself, say."""
        paths, settings = [self.ctx.own_config], []
        for target in all_targets():
            sources = target.sources(self.ctx)
            settings += [(provider, key) for provider, key in sources.settings if self.ctx.providers[provider].installed()]
            if any(map(os.path.lexists, sources.paths)) or target.detect(self.ctx) is None:
                paths += sources.paths
        return paths, list(dict.fromkeys(settings))

    def backup_now(self, note: str = "", only: Sequence[str] | None = None) -> Backup:
        chosen = None if only is None else get_targets(list(only))
        with self.lock():
            self._settle()  # half a change is not worth keeping, and nobody would know whose its settings are
            if chosen is None:
                paths, settings = self.everything()
            else:
                sources = [target.sources(self.ctx) for target in chosen]
                paths = [path for source in sources for path in source.paths]
                settings = list(dict.fromkeys(key for source in sources for key in source.settings
                                              if self.ctx.providers[key[0]].installed()))
            state = self.state()
            return self.backups.create(paths, settings, note=note, theme=state["theme"], originals=state["originals"],
                                       only=None if only is None else list(only))

    # ---- back to a backup
    def restore(self, backup_id: str, only: Sequence[str] | None = None) -> Back:
        """What restoring this backup would change."""
        backup = self.backups.load(backup_id)
        covered = [t for t in all_targets() if backup.only is None or t.id in backup.only]
        places = keys = None
        if only is not None:
            chosen = get_targets(list(only))
            covered = [t for t in covered if t in chosen]
            if backup.only and not covered:
                raise BackupError(f"this backup holds only {', '.join(backup.only)}")
            sources = [t.sources(self.ctx) for t in chosen]
            places, keys = [p for s in sources for p in s.paths], {key for s in sources for key in s.settings}
        back, stage, listed = Back(), Stage(self.ctx), set()
        for path, entry in self.backups.files(backup, places):
            if entry.sha256 is None and (path.is_dir() or path.is_symlink()):
                continue  # not there then, a folder or a link now: what is in it is not ours
            listed.add(path)
            refused = self.backups.refused(backup, path)
            if refused:
                back.notes.append(f"{self.ctx.tilde(path)}: {refused}")
            else:
                strange = backup.kind == "imported" and path.exists()  # who may read a file of yours is not for them to say
                self._stage_entry(stage, back, path, self.backups.content(entry), None if strange else entry.mode)
        self._take_out_what_came_since(stage, back, backup, covered, listed)
        back.files = stage.file_changes()

        settings = [s for s in backup.settings if keys is None or (s[0], s[1]) in keys]
        self.backups.check_settings(backup, settings)
        now = self.state()["originals"]
        originals = backup.originals
        if originals is None:  # an older version did not say whose they were
            names = {f"{provider} {key}": value for provider, key, value in settings}
            originals = {name: now[name] for name, value in names.items() if name in now and _among(value, now[name]["ours"])}
        self._settings_back(back, settings, originals)
        if not backup.theme:  # made without a theme, so what a theme has set since goes back, too
            known = {(s[0], s[1]) for s in backup.settings}
            since = {key for target in covered for key in target.sources(self.ctx).settings} - known
            entries = {key: now[f"{key[0]} {key[1]}"] for key in sorted(since) if f"{key[0]} {key[1]}" in now}
            self._settings_back(back, [(*key, entry["before"]) for key, entry in entries.items()], {},
                                {f"{key[0]} {key[1]}": entry["ours"] for key, entry in entries.items()})
        self._leave_for_later(back)
        return back

    def _stage_entry(self, stage: Stage, back: Back, path: Path, content: bytes | None, mode: int | None) -> None:
        try:
            if content is None:
                stage.delete(path)
            else:
                stage.write(path, content, mode)
        except OnigiriError as error:
            back.waiting.append(str(path))
            back.left.append(error.message)

    def _take_out_what_came_since(self, stage: Stage, back: Back, backup: Backup, targets: Iterable[Target],
                                  listed: set[Path]) -> None:
        """A backup knows nothing of files that a later theme has added, but the apps would go on loading them."""
        for target in targets:
            child, paths = Stage(self.ctx, stage), target.sources(self.ctx).paths
            try:
                target.eject(child)
            except OnigiriError as error:
                back.left.append(f"{target.name}: {error.message}")
                continue
            for path, content in child._files.items():
                if path in listed or content == child._disk[path]:
                    continue
                if backup.theme and not self.backups.would_hold(path, paths):  # else it cannot have been there
                    back.notes.append(f"{self.ctx.tilde(path)} is not in this backup, so it stays as it is")
                    continue
                if content is None:
                    stage.delete(path)
                else:
                    stage.write(path, content)

    def commit_restore(self, backup_id: str, files: Sequence[FileChange], settings: Sequence[SettingChange],
                       only: Sequence[str] | None = None) -> Outcome:
        """`files` and `settings` are what `restore` said and the person has seen."""
        with self.lock():
            self._settle()
            return self._as_far_as_possible(lambda: self._restore(self.backups.load(backup_id), files, settings, only))

    def _restore(self, backup: Backup, files: Sequence[FileChange], settings: Sequence[SettingChange],
                 only: Sequence[str] | None) -> Outcome:
        back = self.restore(backup.id, only)
        known = {f.path for f in back.files} <= {f.path for f in files}
        missing = {s.name for s in back.settings} - {s.name for s in settings}
        back.files = [f for f in files if str(f.path) not in back.waiting]
        back.settings = [s for s in settings if s.name not in back.waiting]
        back.originals = {name: entry for name, entry in back.originals.items() if name not in missing}
        # Only a whole backup, restored as a whole, brings its theme back
        whole = backup.only is None and only is None and not back.left and known

        def finish(state: dict[str, Any], done: Done) -> None:
            self._add_step(state, done)
            self._settle_originals(state, back, done)
            if whole and not missing and not done.refused:
                state |= {"theme": backup.theme, "look": ""}

        done = self.commit(back.files, back.settings, note=f"restore {backup.id}", finish=finish, strict=False)
        return self._outcome(done, back, f"Run `onigiri backup restore {backup.id}` again when that is solved.")

    # ---- without Onigiri
    def _without_us(self) -> Back:
        """The way to configs that know nothing of Onigiri."""
        stage, left, waiting, places = Stage(self.ctx), [], set(), []
        state = self.state()
        changed = {Path(name) for step in state["history"] for name in step["after"]}
        for target in all_targets():
            child = Stage(self.ctx, stage)
            sources = target.sources(self.ctx)
            places += sources.paths
            try:
                target.eject(child)
                child.setting_changes()
                self._check_writable(child)
            except OnigiriError as error:
                away = isinstance(error, fsio.Away)
                if away and not any(_inside(path, sources.paths) for path in changed):
                    continue  # somebody's dead link, and we were never there
                left.append(f"{target.name} {'may still have' if away else 'still has'} Onigiri's lines: {error.message}. "
                            f"{error.hint}".strip())
                waiting |= set(sources.settings)
                continue
            stage.merge(child)
        for path in sorted(changed):
            if fsio.away(path) and not any(fsio.away(path) in text for text in left):
                left.append(f"{self.ctx.tilde(path)} may still have Onigiri's lines: {fsio.away(path)}")
            elif not _inside(path, places) and self._speaks_of_us(path):
                left.append(f"{self.ctx.tilde(path)} still has Onigiri's lines, but is not where that app's config is now. "
                            "Set XDG_CONFIG_HOME and the like as they were then")
        names = [name.partition(" ") for name in state["originals"]]
        back = self._give_back(stage, [(provider, key) for provider, _, key in names if (provider, key) not in waiting],
                               state["originals"])
        back.files, back.settings = self._keep_empty(stage.file_changes(), state["baseline"]), stage.setting_changes()
        back.left, back.notes = left + back.left, back.notes + stage.notes
        return back

    def _keep_empty(self, files: list[FileChange], first: str) -> list[FileChange]:
        """A config that held nothing before us goes back to that. zsh, for one, asks questions if there is no .zshrc at all."""
        if not first or all(change.after is not None for change in files):
            return files
        try:
            backup = self.backups.load(first)
            small = {self.backups.path_of(entry): entry for entry in backup.held if entry.size < 100}
            empty = {path: content for path, entry in small.items() if path in {f.path for f in files if f.after is None}
                     and (content := self.backups.content(entry) or b"").strip() in (b"", b"{}")}
        except OnigiriError:
            return files
        return [replace(f, after=empty.get(f.path)) if f.after is None else f for f in files]

    @staticmethod
    def _speaks_of_us(path: Path) -> bool:
        try:
            return b"onigiri" in (fsio.read_bytes(path) or b"").lower()
        except OnigiriError:
            return False

    def traces(self) -> bool:
        """Is anything of a theme left, although none is in use? After `undo --force`, say, or if our notes got lost."""
        back = self._without_us()
        return bool(back.files or back.settings or back.left)

    def eject(self) -> Outcome:
        """Take Onigiri out of every config. Themes and backups stay. One config that cannot be cleaned stops no other."""
        with self.lock():
            self._settle()
            return self._as_far_as_possible(self._eject)

    def _eject(self) -> Outcome:
        back, first = self._without_us(), None if self.state()["baseline"] else self._first_backup()
        if first:
            back.notes += self._settings_nobody_knows(first, "so these settings stay as they are")

        def finish(state: dict[str, Any], done: Done) -> None:
            self._add_step(state, done)
            self._note_originals(state, [s for s in back.settings if s.name not in done.refused], done.step)
            self._settle_originals(state, back, done)
            if not back.left and not done.refused:
                state |= {"theme": "", "look": ""}

        done = self.commit(back.files, back.settings, note="eject", finish=finish, strict=False)
        return self._outcome(done, back, "Run `onigiri eject` again when that is solved.")
