"""Mouse cursor, icons and fonts: things that are chosen from what is installed."""

from __future__ import annotations

from onigiri.gui.pages.base import SettingsPage


class PAGE(SettingsPage):
    title = "Cursor, icons, fonts"
    intro = "You can choose from what is installed on this computer. The preview does not show icons."
    parts = (
        ("Mouse cursor", "", ("cursor",)),
        ("Icons", "", ("icons",)),
        ("Fonts", "Terminals have a font of their own on the page Terminal.", ("fonts",)),
    )
