"""Everything about terminals but the 16 colours, which are on the page Colours."""

from __future__ import annotations

from onigiri.gui.pages.base import SettingsPage


class PAGE(SettingsPage):
    title = "Terminal"
    intro = "For kitty, Alacritty, foot, Ghostty and WezTerm. The 16 colours are on the page Colours."
    parts = (
        ("Text", "", ("terminal.font", "terminal.font_size", "terminal.padding")),
        ("Window", "", ("terminal.opacity", "terminal.blur", "terminal.tab_style")),
        ("Cursor", "", ("terminal.cursor_shape", "terminal.cursor_blink", "terminal.cursor_trail")),
        ("Colours", "They follow your main colours until you change them.",
         ("terminal.background", "terminal.foreground", "terminal.cursor", "terminal.selection_bg", "terminal.selection_fg",
          "terminal.cursor_text", "terminal.min_contrast")),
    )
