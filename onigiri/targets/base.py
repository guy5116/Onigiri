"""What it takes to theme one app.

A Target never writes to disk. It describes the wanted result on a Stage; the engine shows the difference, backs up,
writes, and rolls back. To add an app, subclass Target in a new module in this folder and list it in MODULES of
targets/__init__.py. docs/TARGETS.md walks through an example.

House rules
  * Prefer a file of our own (onigiri.conf, onigiri.css...) plus one marked include in the person's config
    (stage.set_block). Only if the app has no includes, change single values in place and leave the rest byte for byte.
  * A setting that is None is left alone. Never write a default the person did not ask for.
  * Everything from the theme that is written into a config must come from a checked Field.
  * No sleeping, no network, no shell. Programs are started through ctx.runner only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from onigiri.ctx import Ctx
from onigiri.schema import Field
from onigiri.stage import FileChange, SettingChange, Stage
from onigiri.theme import Theme

HEADER = "Written by Onigiri. Changes here are lost; edit the theme instead (onigiri gui, or onigiri edit)."


@dataclass(frozen=True)
class Problem:
    target: str
    message: str
    hint: str = ""
    fatal: bool = True  # False: worth knowing, but no reason to stop


@dataclass
class Sources:
    """What belongs to a target, for backups. Folders are taken whole, but for backup.EXCLUDE and what looks like a secret."""

    paths: list[Path] = field(default_factory=list)
    settings: list[tuple[str, str]] = field(default_factory=list)  # (provider, key)


class Target:
    id: str = ""
    name: str = ""  # as people know it
    section: str = ""  # schema.SECTIONS key under which the GUI lists it
    summary: str = ""  # one line: what changes when this is applied
    fields: tuple[Field, ...] = ()  # settings this target adds to themes
    restart: str = ""  # who has to be reopened to see the change, if anyone

    def detect(self, ctx: Ctx) -> str | None:
        """None if this target can be themed here, else the reason why not ("kitty is not installed")."""
        raise NotImplementedError

    def missed(self, ctx: Ctx) -> str:
        """If `detect` refuses although the person uses the app, because it is not running, say: what they should know."""
        return ""

    def render(self, theme: Theme, stage: Stage) -> None:
        """Put the wanted result on the stage. Raise TargetError if the person's config cannot be handled."""
        raise NotImplementedError

    def check(self, theme: Theme, stage: Stage) -> list[Problem]:
        """Let the app's own checker look at the staged result. Must not change anything outside a temp folder."""
        return []

    def reload(self, ctx: Ctx, files: Sequence[FileChange], settings: Sequence[SettingChange]) -> list[str]:
        """Make running programs pick up the change. Only called if something of this target changed.

        Returns messages for the person. Failing here is never fatal.
        """
        return []

    def eject(self, stage: Stage) -> None:
        """Remove every trace: marked blocks and files of our own."""
        raise NotImplementedError

    def sources(self, ctx: Ctx) -> Sources:
        raise NotImplementedError
