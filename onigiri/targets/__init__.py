"""All themeable apps, in the order they are applied and listed."""

from __future__ import annotations

from functools import lru_cache
from importlib import import_module

from onigiri.errors import OnigiriError
from onigiri.targets.base import Problem, Sources, Target

__all__ = ["Problem", "Sources", "Target", "all_targets", "get_targets"]

# Each module has a TARGETS tuple of Target instances.
MODULES: tuple[str, ...] = ("niri", "wallpaper", "noctalia", "terminals", "shell", "fetchers", "gtk", "launchers", "notifications",
                            "apps", "claude")


@lru_cache(maxsize=1)
def all_targets() -> tuple[Target, ...]:
    found: list[Target] = []
    for name in MODULES:
        found += import_module(f"onigiri.targets.{name}").TARGETS
    ids = [t.id for t in found]
    if len(ids) != len(set(ids)):
        raise ValueError("two targets share an id")
    return tuple(found)


def get_targets(ids: list[str] | None = None) -> list[Target]:
    if ids is None:
        return list(all_targets())
    known = {t.id: t for t in all_targets()}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise OnigiriError(f"there is no target called {unknown[0]!r}", f"Known targets: {', '.join(known)}")
    return [known[i] for i in ids]
