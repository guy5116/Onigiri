"""Where things are, and the only door to the outside world.

Everything that touches the machine goes through a Ctx: paths come from it, programs are started by its Runner.
With ONIGIRI_SANDBOX=1 (all tests, and safe for experiments) the Runner refuses every command that could change the
running desktop, and desktop settings are kept in memory instead.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from onigiri.errors import OnigiriError

if TYPE_CHECKING:
    from onigiri.desktop import Provider


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""
    err: str = ""

    @property
    def ok(self) -> bool:
        return self.code == 0


class Runner:
    """Starts programs. Always a list of arguments, never a shell; always with a time limit."""

    def __init__(self, sandbox: bool = False):
        self.sandbox = sandbox
        self.log: list[tuple[str, ...]] = []
        self._which: dict[str, str | None] = {}

    def which(self, name: str) -> str | None:
        if name not in self._which:
            self._which[name] = shutil.which(name)
        return self._which[name]

    def run(self, argv: Sequence[str], *, effect: bool = True, timeout: float = 10, input: str | None = None,
            env: Mapping[str, str] | None = None, cwd: str | os.PathLike | None = None) -> Result:
        """Never raises for a failing program: a missing one gives code 127, a stuck one 124.

        effect=False promises that the command only looks (validators, queries). Everything else is skipped in the
        sandbox and reported as successful.
        """
        argv = [os.fspath(a) for a in argv]
        self.log.append(tuple(argv))
        if self.sandbox and effect:
            return Result(0)
        try:
            # Files, no pipes: what a config.fish starts in the background would keep a pipe open, and we would wait for that
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                done = subprocess.run(argv, stdout=out, stderr=err, timeout=timeout, cwd=cwd,
                                      **({"stdin": subprocess.DEVNULL} if input is None else {"input": input.encode()}),
                                      env={**os.environ, "LC_ALL": "C.UTF-8", **(env or {})})
                said = [_text(stream) for stream in (out, err)]
        except FileNotFoundError:
            return Result(127, "", f"{argv[0]} is not installed")
        except subprocess.TimeoutExpired:
            return Result(124, "", f"{argv[0]} did not answer within {timeout:g} seconds")
        except OSError as error:
            return Result(126, "", str(error))
        return Result(done.returncode, *said)


def _text(stream: BinaryIO) -> str:
    stream.seek(0)
    return stream.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _xdg(name: str, home: Path, fallback: str) -> Path:
    value = os.environ.get(name, "")
    return Path(os.path.normpath(value)) if value.startswith("/") else home / fallback


@dataclass
class Ctx:
    home: Path
    config: Path  # ~/.config
    data: Path  # ~/.local/share
    state: Path  # ~/.local/state
    cache: Path  # ~/.cache
    runner: Runner
    sandbox: bool = False
    providers: dict[str, Provider] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> Ctx:
        home = Path(os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~")))
        if not home.is_absolute():
            raise OnigiriError("HOME is not set to an absolute path")
        if os.geteuid() == 0 and not os.environ.get("ONIGIRI_ALLOW_ROOT"):
            raise OnigiriError("Do not run Onigiri as root.",
                               "Run it as yourself. It asks for your password only for the boot menu and splash.")
        sandbox = os.environ.get("ONIGIRI_SANDBOX", "") not in ("", "0")
        ctx = cls(home=home, config=_xdg("XDG_CONFIG_HOME", home, ".config"),
                  data=_xdg("XDG_DATA_HOME", home, ".local/share"), state=_xdg("XDG_STATE_HOME", home, ".local/state"),
                  cache=_xdg("XDG_CACHE_HOME", home, ".cache"), runner=Runner(sandbox), sandbox=sandbox)
        from onigiri.desktop import make_providers

        ctx.providers = make_providers(ctx)
        return ctx

    # Onigiri's own folders
    @property
    def own_config(self) -> Path:
        return self.config / "onigiri"

    @property
    def own_data(self) -> Path:
        return self.data / "onigiri"

    @property
    def own_state(self) -> Path:
        return self.state / "onigiri"

    @property
    def own_cache(self) -> Path:
        return self.cache / "onigiri"

    @property
    def user_themes(self) -> Path:
        return self.own_config / "themes"

    @property
    def claude(self) -> Path:
        value = os.environ.get("CLAUDE_CONFIG_DIR", "")
        return Path(os.path.normpath(value)) if value.startswith("/") and not self.sandbox else self.home / ".claude"

    def has(self, *programs: str) -> bool:
        return any(self.runner.which(p) for p in programs)

    def tilde(self, path: str | os.PathLike) -> str:
        """For showing to people: ~/.config/kitty/kitty.conf. Always one line: a line break in a name could pass for our words."""
        text = os.fspath(path)
        home = os.fspath(self.home)
        text = "~" + text[len(home):] if text == home or text.startswith(home + "/") else text
        return re.sub(r"[\x00-\x1f\x7f-\x9f]", lambda odd: ascii(odd[0])[1:-1], text)
