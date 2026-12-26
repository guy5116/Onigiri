"""The bar, the launcher and notifications."""

from __future__ import annotations

from onigiri.gui.pages.base import SettingsPage


class PAGE(SettingsPage):
    title = "Bar and launcher"
    intro = "They always take your colours. Here you can change their shape as well."
    parts = (
        ("Bar", "", ("bar.position", "bar.thickness", "bar.opacity", "bar.radius", "bar.margin", "bar.inset", "bar.border_width",
                     "bar.shadow", "bar.capsules", "bar.font_scale")),
        ("Panels and menus", "", ("bar",)),
        ("App launcher", "", ("launcher",)),
        ("Notifications", "", ("notifications",)),
    )

    def groups(self):
        """The second part is what is left of the bar's settings, so that new ones show up by themselves."""
        from onigiri.gui.pages.base import choose

        used = set(self.parts[0][2])
        for title, description, names in self.parts:
            found = choose(names)
            if names == ("bar",):
                found = [spec for spec in found if spec.key not in used]
            if found:
                yield self.settings(found, title, description)
