"""The shell prompt, fetch and fastfetch. The terminal in the preview shows a fetch meanwhile."""

from __future__ import annotations

from onigiri.gui.pages.base import SettingsPage


class PAGE(SettingsPage):
    title = "Prompt and fetch"
    intro = "The prompt settings are for Tide in fish. Starship takes only the colours."
    content = "fetch"
    parts = (
        ("Prompt", "", ("prompt",)),
        ("fastfetch", "", ("fastfetch",)),
        ("fetch", "The one with the spinning logo.", ("fetch",)),
    )
