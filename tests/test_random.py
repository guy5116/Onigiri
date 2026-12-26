"""Thousands of random operations on a small desktop, and after each one: is everything as promised?

The person edits configs and settings by hand, programs stop answering or refuse a value, folders are write-protected, the
disk is full, the process dies in the middle. A model keeps what must be true.
ONIGIRI_RANDOM=5000 tries that many desktops instead of a few (5000-9000: others); ONIGIRI_SEED=17 only that one.
"""

import contextlib
import errno
import os
import random
import shutil
import tempfile
from dataclasses import dataclass, field

import pytest

from onigiri import engine as e
from onigiri import targets as registry
from onigiri.errors import ConflictError, OnigiriError
from onigiri.targets.base import Sources, Target
from onigiri.theme import parse

SEEDS = [*range(12), 185, 196, 1435, 1945]  # the last ones have found something once
if "ONIGIRI_SEED" in os.environ:
    SEEDS = [int(os.environ["ONIGIRI_SEED"])]
elif "ONIGIRI_RANDOM" in os.environ:
    SEEDS = range(*map(int, os.environ["ONIGIRI_RANDOM"].split("-")))
STEPS = 80
SETTINGS = [("gsettings", "org.gnome.desktop.interface cursor-size"), ("gsettings", "org.gnome.desktop.interface icon-theme"),
            ("noctalia", "wallpaper")]
SHARED = ("one.conf", "two.conf")


class App(Target):
    """Marked lines in a config that it may share with another app, a file of its own, and a setting."""

    section = "terminal"

    def __init__(self, number, shared, at):
        self.id = self.name = f"app{number}"
        self.shared, self.at, self.setting = shared, at, SETTINGS[number]

    def detect(self, ctx):
        return None

    def render(self, theme, stage):
        accent, own = theme["colors.accent"], stage.ctx.config / self.id / "own.conf"
        stage.set_block(stage.ctx.config / self.shared, self.id, f"include {self.id} {accent}", comment="#", at=self.at)
        if theme.slug in "ab":
            stage.write(own, f"own {accent}\n")
        elif stage.exists(own):
            stage.delete(own)
        if theme.slug != "c":  # c has no opinion about settings
            stage.set_setting(*self.setting, f"/{theme.slug}/{self.id}")

    def eject(self, stage):
        stage.remove_block(stage.ctx.config / self.shared, self.id)
        stage.delete(stage.ctx.config / self.id / "own.conf")

    def sources(self, ctx):
        return Sources([ctx.config / self.shared, ctx.config / self.id / "own.conf"], [self.setting])


@dataclass
class Look:
    files: dict
    settings: dict


@dataclass
class Step:
    """What undo has to bring back."""

    before: Look
    after: Look
    theirs: dict
    theme: str
    pending: set = field(default_factory=set)  # names that have not gone back yet
    given_up: set = field(default_factory=set)  # settings that a later step has changed for good

    def __post_init__(self):
        self.pending = {f for f in {*self.before.files, *self.after.files} if self.before.files.get(f) != self.after.files.get(f)}
        self.pending |= {s for s in SETTINGS if self.before.settings[s] != self.after.settings[s]}


class Dead(BaseException):
    """The process ends here. Nothing in Python gets to clean up."""


class World:
    def __init__(self, seed, ctx):
        self.dice, self.ctx, self.engine, self.count, self.log = random.Random(seed), ctx, e.Engine(ctx), 0, []
        self.links, self.dots = random.Random(f"links {seed}"), ctx.home / "dots"  # dice of their own, so that old seeds stay
        self.more = random.Random(f"more {seed}")
        self.dots.mkdir()
        self.theirs = dict.fromkeys(SETTINGS, "/theirs")  # what each setting would be without Onigiri
        self.steps, self.backups, self.protected = [], {}, None
        for name in ("app0", "app2"):
            (ctx.config / name).mkdir()
        for provider, key in SETTINGS:
            ctx.providers[provider].values[key] = "/theirs"
        for name in SHARED:
            if self.dice.random() < 0.8:
                (ctx.config / name).write_bytes(self.dice.choice(
                    [b"", b"\n", b"mine", b"mine\n", b"mine\n\n", b"\n\nmine\n\n\n", b"mine\r\nmore\r\n", b"\xef\xbb\xbfmine\n"]))

    def look(self):
        files = {str(p.relative_to(self.ctx.config)): p.read_bytes() for p in self.ctx.config.rglob("*") if p.is_file()}
        return Look({name: data for name, data in files.items() if not name.startswith("onigiri/")},
                    {(p, k): self.ctx.providers[p].values.get(k) for p, k in SETTINGS})

    def theme(self):
        accent = self.dice.choice(["#ff0000", "#00ff00", "#0000ff"])
        return parse(f'[colors]\nbackground="#101014"\ntext="#e8e6e3"\naccent="{accent}"\n', self.dice.choice("abcd"))

    # ---- by hand
    def edit(self):
        path = self.ctx.config / self.dice.choice(SHARED)
        if self.links.random() < 0.2:
            self.adopt(path)
        if self.more.random() < 0.1 and path.exists():
            self.log[-1] += f" (deletes {path.name})"
            return path.unlink()
        text, self.count = path.read_bytes() if path.exists() else b"", self.count + 1
        line = b"edit%d\n" % self.count
        path.write_bytes(self.dice.choice([line + text, text + (b"" if not text or text.endswith(b"\n") else b"\n") + line]))

    def adopt(self, path):
        """Move it to the dotfiles and leave a link, or the other way round."""
        if path.is_symlink():
            text = path.read_bytes()
            path.unlink()
            path.write_bytes(text)
        elif path.exists():
            path.replace(self.dots / path.name)
            path.symlink_to(self.dots / path.name)

    def choose(self):
        self.count += 1
        provider, key = setting = self.dice.choice(SETTINGS)
        value = None if provider == "gsettings" and self.dice.random() < 0.2 else f"/chosen{self.count}"
        self.ctx.providers[provider].values[key] = self.theirs[setting] = value

    def silence(self):
        provider = self.ctx.providers[self.dice.choice(("gsettings", "noctalia"))]
        provider.silent = not provider.silent

    def refuse(self):
        self.ctx.providers["gsettings"].fail_on ^= {self.dice.choice(SETTINGS[:2])[1]}

    def protect(self):
        """Such as a folder that belongs to root, or comes from a read-only place."""
        if self.protected:
            (self.ctx.config / self.protected).chmod(0o755)
        self.protected = None if self.protected else self.dice.choice(("app0", "app2"))
        if self.protected:
            (self.ctx.config / self.protected).chmod(0o555)

    def stuck(self, item=None):
        """Is there a reason why this (or anything) cannot be changed right now?"""
        if isinstance(item, str):
            return bool(self.protected) and item.startswith(self.protected)
        if item:
            return self.ctx.providers[item[0]].silent or item[1] in self.ctx.providers[item[0]].fail_on
        return bool(self.protected) or any(map(self.stuck, SETTINGS))

    # ---- with Onigiri. Each returns what to run, what to check if it says that it worked, and what it needs for that
    def apply(self):
        only = self.dice.choice([None, None, ["app0"], ["app1", "app2"]])
        theme, was = self.theme(), self.engine.state()["theme"]
        self.log[-1] += f" {theme.slug} {theme['colors.accent']} {only or ''}"

        def check(outcome):
            assert self.engine.plan(theme, only).empty, "a second apply would change something"
            assert self.engine.state()["theme"] == (was if only and was else theme.slug)

        return lambda plan: self.engine.apply(plan), check, self.engine.plan(theme, only)

    def undo(self):
        force = self.dice.random() < 0.3
        self.log[-1] += " --force" * force
        return lambda _: self.engine.undo(force=force), lambda _: None, force

    def eject(self):
        def check(outcome):
            if not outcome.left:
                look = self.look()
                assert look.settings == self.theirs, "eject did not give the settings back"
                assert not any(b"onigiri" in data for data in look.files.values()) and self.engine.state()["theme"] == ""
                assert not self.engine.traces()

        return lambda _: self.engine.eject(), check, None

    def restore(self):
        name = self.dice.choice(list(self.backups))
        made, look, theirs, theme = self.backups[name]
        only, before = self.dice.choice([None, None, ["app2"]]), self.look()
        self.log[-1] += f" {name} {only or ''}"

        def check(outcome):
            now = self.look()
            held = {(p, k) for p, k, _ in made.settings if not only or (p, k) == SETTINGS[2]}
            if not outcome.left:
                for f in {*now.files, *look.files}:
                    if only and f not in ("two.conf", "app2/own.conf"):
                        continue
                    if f not in look.files and (self.ctx.config / f).is_symlink():
                        assert b"onigiri" not in now.files[f], f"{f} is a link of the person, but still themed"
                    else:
                        assert now.files.get(f) == look.files.get(f), f"{f} is not as in the backup"
                assert all(now.settings[s] == look.settings[s] for s in held), "a setting is not as in the backup"
                if not only:
                    assert self.engine.state()["theme"] == theme
            for s in held:  # what has that value already is not set, so it does not matter whether it could be
                there = before.settings[s] == look.settings[s] and not self.ctx.providers[s[0]].silent
                if now.settings[s] != look.settings[s]:
                    continue
                if outcome.left and not there and self.says(s, now) == self.theirs[s]:
                    continue  # it arrived, but nobody said so: then both are right
                if there or not self.stuck(s):
                    self.theirs[s] = theirs[s]

        return lambda _: self.engine.commit_restore(name, *self.engine.restore(name, only), only), check, None

    def backup(self):
        made = self.engine.backup_now("mine")
        self.backups[made.id] = (made, self.look(), dict(self.theirs), self.engine.state()["theme"])

    def tidy(self):
        self.engine.backups.prune(self.dice.randrange(4))
        if self.backups and self.dice.random() < 0.3:
            name = self.dice.choice(list(self.backups))
            self.engine.backups.delete(name)
            del self.backups[name]

    # ---- what must be true
    def change(self, name):
        """Run one of the operations above, perhaps with an accident, and compare."""
        accident = self.dice.choice([None, None, None, None, "dies", "full", "mute"])
        before, state, was = self.look(), self.engine.state(), dict(self.theirs)
        try:
            run, check, prepared = getattr(self, name)()
        except OnigiriError as error:
            assert self.stuck(), error
            return
        outcome = None
        try:
            with self.accident(accident):
                outcome = run(prepared)
            assert name != "undo" or prepared or not self.edited(before), "undo took back edits without asking"
        except Dead:
            self.engine = e.Engine(self.ctx)
        except ConflictError as error:
            assert name == "undo" and "edited since" in str(error) and self.edited(before) and not prepared, error
            assert self.look() == before, "it refused, but changed something"
        except OnigiriError as error:
            assert accident or self.stuck() or not state["history"] and name == "undo", error
            said = "Not everything" in str(error) or "except:" in str(error)
            assert said or self.look() == before, f"half done, without a word: {error}"
        if self.engine.interrupted() and self.more.random() < 0.3:  # the next command need not be `recover`
            self.log[-1] += " (backup first)"
            with contextlib.suppress(OnigiriError):
                made = self.engine.backup_now("after an accident")
                assert not self.engine.interrupted() and self.holds(made, self.look()), "a backup of half a change"
        with self.engine.lock():
            self.engine.recover()
        assert not self.engine.interrupted()
        self.compare(name, before, state, was, prepared, outcome, check)

    def holds(self, made, look):
        held = {entry.path: self.engine.backups.content(entry) for entry in made.held if not entry.path.startswith("onigiri/")}
        return held == look.files

    def edited(self, look):
        step = self.steps[-1]
        files = [name for name in step.pending if isinstance(name, str)]
        return any(look.files.get(f) not in (step.after.files.get(f), step.before.files.get(f)) for f in files)

    def compare(self, name, before, state, was, prepared, outcome, check):
        now, history = self.look(), self.engine.state()["history"]
        if name == "undo":
            if len(history) < len(state["history"]) or history and history[-1] != state["history"][-1]:
                self.compare_undo(before, now, history if len(history) == len(state["history"]) else [], prepared, outcome)
            else:
                assert now == before or not state["history"], "undo changed something and does not know it"
            return
        new = bool(history) and history[-1]["backup"] not in {step["backup"] for step in state["history"]}
        if not new and outcome is None:
            assert now == before, "half changed after an accident"
        elif outcome:
            check(outcome)
        elif not history[-1].get("waiting"):  # it was complete before the accident
            check(e.Outcome(0, 0, left=["perhaps"]))
        assert new or now == before, "a change that cannot be undone"
        if new:
            self.steps.append(Step(before, now, was, state["theme"]))

    def chosen(self, before, step, setting):
        """Has the person picked another value since this step?"""
        value = before.settings[setting]
        return value == self.theirs[setting] and value not in (step.after.settings[setting], step.before.settings[setting])

    def compare_undo(self, before, now, waiting_step, forced, outcome):
        step, waiting = self.steps[-1], set()
        assert not outcome or bool(outcome.left) == bool(waiting_step) or forced, "what is left has to be said"
        for text in waiting_step[-1]["waiting"] if waiting_step else ():
            waiting.add(text.removeprefix(f"{self.ctx.config}/") if text.startswith("/") else tuple(text.split(" ", 1)))
        for item in step.pending - waiting:
            if self.stuck(item) or outcome and outcome.left and forced:
                continue  # given up with --force
            if isinstance(item, str):
                assert now.files.get(item) == step.before.files.get(item), f"undo of {item} is not exact"
            elif forced or not self.chosen(before, step, item):
                assert now.settings[item] == step.before.settings[item], f"undo of {item} is not exact"
            else:
                assert now.settings[item] == before.settings[item], f"undo lost the later choice for {item}"
        for item in waiting:
            if isinstance(item, str):
                assert now.files.get(item) == before.files.get(item), f"{item} waits, but was changed"
            elif now.settings[item] != before.settings[item]:  # it arrived, but there was no answer to say so
                assert now.settings[item] == step.before.settings[item], f"{item} waits, but was changed"
                self.theirs[item] = step.theirs[item]
        untouched = {*before.files, *now.files, *SETTINGS} - step.pending
        for item in untouched:
            if isinstance(item, str):
                assert now.files.get(item) == before.files.get(item), f"undo touched {item}, which that step had not"
            else:
                kept = before.settings[item], step.before.settings[item] if forced else ()  # perhaps it was not sure
                assert now.settings[item] in kept, f"undo touched {item}, which that step had not"
        if forced and not waiting_step:
            stayed = {s for s in step.pending if s in SETTINGS and now.settings[s] != step.before.settings[s]}
            for earlier in self.steps[:-1]:
                earlier.given_up |= stayed - earlier.pending
        unknown = {s for s in SETTINGS if self.ctx.providers[s[0]].silent and now.settings[s] == before.settings[s]}
        for setting in set(SETTINGS) - waiting - (unknown & step.pending):
            went = (now.settings[setting] != before.settings[setting]
                    or setting not in step.given_up and not self.chosen(before, step, setting))
            if went and now.settings[setting] == step.before.settings[setting]:
                self.theirs[setting] = step.theirs[setting]
        step.pending &= waiting
        if not waiting_step:
            self.steps.pop()
            assert self.engine.state()["theme"] == step.theme

    def says(self, setting, now):
        """What Onigiri takes for the person's own value."""
        known, live = self.engine.state()["originals"].get(" ".join(setting)), now.settings[setting]
        return known["before"] if known and live in known["ours"] else live

    def always(self, before, name):
        """True after every single operation."""
        now = self.look()
        for setting in SETTINGS:
            theirs, really = self.says(setting, now), self.theirs[setting]
            assert theirs == really, f"Onigiri takes {theirs} for the person's {setting[1]}, but it is {really}"
        gone = {line for name, data in before.files.items() for line in data.splitlines() if line.startswith(b"edit")
                and line not in now.files.get(name, b"").splitlines()}
        if gone and name != "edit":  # or the person has deleted them
            store = self.engine.backups
            kept = b"\n".join(store.content(entry) or b"" for made in store.list() for entry in made.entries).splitlines()
            assert gone <= set(kept), f"{gone} is in no config any more, and in no backup"
        assert not list(self.ctx.config.rglob(".onigiri-*.tmp")), "half-written files are left"

    # ---- accidents
    def accident(self, kind):
        return Accident(self, kind, self.dice.randrange(1, 10 if kind == "mute" else 60))


class Accident:
    """From the n-th call on, nothing works any more: the process is dead, the disk is full, or nobody answers."""

    CALLS = [(os, "replace"), (os, "unlink"), (os, "fsync"), (os, "mkdir"), (tempfile, "mkstemp"), (shutil, "rmtree")]
    NEED_NO_ROOM = {"replace", "unlink", "rmtree"}

    def __init__(self, world, kind, at):
        self.world, self.kind, self.at, self.patch = world, kind, at, pytest.MonkeyPatch()

    def tick(self, name):
        self.at -= 1
        if self.at > 0:
            return
        if self.kind == "dies":
            raise Dead
        if self.kind == "mute":
            raise OnigiriError("no answer")
        if name not in self.NEED_NO_ROOM:
            raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self):
        if not self.kind:
            return
        self.world.log[-1] += f" ({self.kind} at {self.at})"
        for module, name in self.CALLS if self.kind != "mute" else ():
            self.patch.setattr(module, name, self.wrap(name, getattr(module, name)))
        for provider in self.world.ctx.providers.values():
            for name in ("get", "set") if self.kind == "mute" else ("set",):
                self.patch.setattr(provider, name, self.wrap("unlink", getattr(provider, name)))

    def wrap(self, name, real):
        def call(*args, **kwargs):
            self.tick(name)
            return real(*args, **kwargs)
        return call

    def __exit__(self, *_):
        self.patch.undo()


CHANGES = ["apply"] * 5 + ["undo"] * 4 + ["eject", "restore"]
OTHERS = ["edit"] * 3 + ["choose"] * 2 + ["silence", "refuse", "protect", "backup", "tidy"]


@pytest.mark.parametrize("seed", SEEDS)
def test_everything_stays_as_promised(ctx, monkeypatch, seed):
    monkeypatch.setattr(os, "fsync", lambda fd: None)  # nobody pulls the plug here, and it is slow
    apps = (App(0, "one.conf", "end"), App(1, "one.conf", "start"), App(2, "two.conf", "start" if seed % 2 else "end"))
    for module in (registry, e):
        monkeypatch.setattr(module, "all_targets", lambda: apps)
    world = World(seed, ctx)
    for _ in range(STEPS):
        name = world.dice.choice(CHANGES + OTHERS)
        if name == "restore" and not world.backups:
            continue
        world.log.append(name)
        before = world.look()
        try:
            world.change(name) if name in CHANGES else getattr(world, name)()
            world.always(before, name)
        except (AssertionError, Exception) as error:
            raise AssertionError(f"{error}\nseed {seed}, after:\n  " + "\n  ".join(world.log[-12:])) from error
    if world.protected:
        world.protect()  # so that the folder can be deleted
    assert not world.engine.backups.damaged()


@pytest.mark.parametrize("seed", SEEDS)
def test_an_editor_that_saves_all_the_time(ctx, monkeypatch, seed):
    """Whatever Onigiri does at that moment: a line that somebody wrote is in the config afterwards, or at least in a backup."""
    monkeypatch.setattr(os, "fsync", lambda fd: None)
    apps = (App(0, "one.conf", "end"), App(1, "one.conf", "start"), App(2, "two.conf", "end"))
    for module in (registry, e):
        monkeypatch.setattr(module, "all_targets", lambda: apps)
    world, wait, lines = World(seed, ctx), [0], set()
    dice = world.more

    def save():
        wait[0] -= 1
        if wait[0] == 0:
            lines.add(line := b"saved%d" % len(lines))
            path = ctx.config / dice.choice(SHARED)
            path.write_bytes((path.read_bytes() if path.exists() else b"") + b"\n" + line + b"\n")

    def busy(real):
        def call(*args, **kwargs):
            save()
            return real(*args, **kwargs)
        return call

    with monkeypatch.context() as patch:
        for module, name in ((os, "fchmod"), (os, "mkdir"), (os, "fsync"), (tempfile, "mkstemp")):
            patch.setattr(module, name, busy(getattr(module, name)))
        for _ in range(STEPS // 2):
            wait[0], name = dice.randrange(1, 40), dice.choice(CHANGES[:-1])
            try:
                if name == "apply":
                    world.engine.apply(world.engine.plan(world.theme()))
                elif name == "undo":
                    world.engine.undo(force=dice.random() < 0.5)
                else:
                    world.engine.eject()
            except OnigiriError as error:
                assert any(words in str(error) for words in ("changed by another", "edited since", "nothing to undo", "does not hold")), error
            assert not world.engine.interrupted()
            store = world.engine.backups
            there = b"\n".join([*world.look().files.values(), *(path.read_bytes() for path in store.objects.glob("??/*"))])
            assert lines <= set(there.splitlines()), f"lost in {name}, seed {seed}"
    world.engine.eject()
    look = world.look()
    assert look.settings == world.theirs and not any(b"onigiri" in data for data in look.files.values())
