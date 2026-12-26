"""What a theme can say about the boot menu and the splash. Colours come from the theme's palette, so all of this is optional."""

from __future__ import annotations

from onigiri.schema import Field

MENU_STYLES = ("hills", "mark", "plain", "wallpaper")
SPLASH_STYLES = ("onigiri", "grains", "ring", "dots", "pulse", "minimal")

BOOT_FIELDS: tuple[Field, ...] = (
    Field("boot.title", "line", "Menu title", "Shown above the boot menu. Without one, the name of your system."),
    Field("boot.menu_style", "enum", "Menu picture",
          "hills and mark are drawn from your colours, plain is only the background colour, wallpaper is a photo.",
          default=lambda r: "wallpaper" if r("boot.wallpaper") else "hills", choices=MENU_STYLES),
    Field("boot.wallpaper", "path", "Menu wallpaper",
          "Image file for the style wallpaper. Without one, that style uses the wallpaper of your desktop."),
    Field("boot.wallpaper_dim", "float", "Darken the wallpaper",
          "0 is as bright as readable text allows, 1 hides the picture. Light themes brighten it instead.",
          default=0.25, min=0, max=1),
    Field("boot.show_help", "bool", "Show the keys", "The lines that explain the keys of the boot menu.", default=True),
    Field("boot.text_scale", "int", "Text size", "1 is small, 3 is large. Without it, the size that suits your screen.",
          min=1, max=3),
    Field("boot.splash_style", "enum", "Animation", "What moves while the computer starts.", default="onigiri",
          choices=SPLASH_STYLES),
    Field("boot.splash_speed", "float", "Animation speed", "1 is normal, 2 is twice as fast.", default=1.0, min=0.25, max=2),
    Field("boot.splash_title", "line", "Text under the animation", "Plain letters, digits, spaces and . _ - only."),
    Field("boot.splash_progress", "bool", "Progress bar", "A thin line that shows how far the start is.", default=False),
)
