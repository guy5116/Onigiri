"""The pages, in the order of the sidebar. Their modules are loaded when a page is first shown."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module

from onigiri.errors import OnigiriError


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    icon: str
    part: int  # the sidebar has a line between parts
    aliases: tuple[str, ...] = ()

    def load(self) -> type:
        return import_module(f"onigiri.gui.pages.{self.id}").PAGE


PAGES: tuple[Entry, ...] = (
    Entry("themes", "Themes", "view-grid-symbolic", 0, ("gallery", "theme")),
    Entry("colors", "Colours", "color-select-symbolic", 1, ("colours", "palette")),
    Entry("wallpaper", "Wallpaper", "folder-pictures-symbolic", 1),
    Entry("terminal", "Terminal", "utilities-terminal-symbolic", 1, ("kitty",)),
    Entry("windows", "Windows", "view-restore-symbolic", 1, ("niri", "borders")),
    Entry("bar", "Bar and launcher", "view-app-grid-symbolic", 1, ("launcher", "notifications", "noctalia")),
    Entry("cursor", "Cursor, icons, fonts", "input-mouse-symbolic", 1, ("icons", "fonts")),
    Entry("prompt", "Prompt and fetch", "go-next-symbolic", 1, ("fetch", "fastfetch", "tide")),
    Entry("apps", "Apps and Claude Code", "application-x-executable-symbolic", 1, ("targets", "claude")),
    Entry("keys", "Hotkeys", "input-keyboard-symbolic", 2, ("hotkeys",)),
    Entry("boot", "Boot", "computer-symbolic", 2, ("splash", "bootloader")),
    Entry("backups", "Backups", "drive-harddisk-symbolic", 2, ("backup",)),
    Entry("checkup", "Check-up", "emblem-system-symbolic", 2, ("doctor", "check")),
)


def find(name: str) -> Entry:
    wanted = name.strip().lower()
    for entry in PAGES:
        if wanted == entry.id or wanted in entry.aliases:
            return entry
    raise OnigiriError(f"there is no page called {name!r}", f"Pages: {', '.join(entry.id for entry in PAGES)}")
