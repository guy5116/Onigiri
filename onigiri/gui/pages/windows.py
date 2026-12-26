"""niri: what windows look like."""

from __future__ import annotations

from onigiri.gui.pages.base import SettingsPage


class PAGE(SettingsPage):
    title = "Windows"
    intro = "How niri draws windows. What you do not change here stays as your niri config has it."
    parts = (
        ("Space and corners", "", ("niri.gaps", "niri.corner_radius", "niri.inactive_opacity")),
        ("Border", "", ("niri.border", "niri.border_width", "niri.border_active", "niri.border_active2", "niri.border_angle",
                        "niri.border_inactive", "niri.border_urgent")),
        ("Focus ring", "", ("niri.ring*",)),
        ("Shadow", "", ("niri.shadow*",)),
        ("Blur", "", ("niri.blur*",)),
        ("Animations and overview", "", ("niri.animation*", "niri.backdrop")),
    )
