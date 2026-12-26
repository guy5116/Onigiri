"""Tests run against a throwaway home folder and can never reach the real desktop.

ONIGIRI_SANDBOX makes the Runner skip every command with an effect and keeps desktop settings in memory.
"""

import os
from pathlib import Path

import pytest

from onigiri.ctx import Ctx

os.environ["ONIGIRI_SANDBOX"] = "1"  # also for anything started outside the fixture


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    for name, folder in {"XDG_CONFIG_HOME": ".config", "XDG_DATA_HOME": ".local/share", "XDG_STATE_HOME": ".local/state",
                         "XDG_CACHE_HOME": ".cache"}.items():
        (home / folder).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(home / folder))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ONIGIRI_SANDBOX", "1")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("NIRI_CONFIG", raising=False)
    return home


@pytest.fixture
def ctx(home) -> Ctx:
    context = Ctx.from_env()
    assert context.sandbox and context.runner.sandbox
    return context


@pytest.fixture
def installed(ctx, monkeypatch):
    """installed('kitty', 'niri') pretends exactly these programs exist (without making them runnable)."""

    def pretend(*names: str) -> None:
        monkeypatch.setattr(ctx.runner, "which", lambda name: f"/usr/bin/{name}" if name in names else None)

    return pretend


@pytest.fixture
def theme():
    from onigiri.theme import parse

    return parse("""
name = "Test"
[colors]
background = "#101014"
text = "#e8e6e3"
accent = "#e46767"
""", "test")


def pytest_collection_modifyitems(config, items):
    """ONIGIRI_SHARD=2/6 runs every sixth test, starting with the third. dev/test uses it to spread slow files."""
    shard = os.environ.get("ONIGIRI_SHARD")
    if shard:
        index, count = map(int, shard.split("/"))
        items[:] = items[index::count]
