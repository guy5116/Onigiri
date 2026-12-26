# Apps that Onigiri can theme

Onigiri only touches apps that are installed. `onigiri targets` shows which of these it found on your computer.

<!-- table: written by dev/docs -->
| App | Name | What changes |
| --- | --- | --- |
| niri | `niri` | Borders, gaps, corners, shadow, blur, animations, mouse cursor and hotkeys. |
| Wallpaper | `wallpaper` | The picture behind your windows, shown by awww. With Noctalia, Noctalia shows it. |
| Noctalia | `noctalia` | Colours of the bar, panels, launcher, notifications and lock screen, the bar's shape, and the wallpaper. |
| kitty | `kitty` | Colours, tabs and borders; font, padding, opacity and cursor if the theme sets them. |
| Alacritty | `alacritty` | Colours; font, padding, opacity and cursor if the theme sets them. |
| foot | `foot` | Colours; font, padding, opacity and cursor if the theme sets them. |
| Ghostty | `ghostty` | Colours; font, padding, opacity and cursor if the theme sets them. |
| WezTerm | `wezterm` | Colours and tabs; font, padding, opacity and cursor if the theme sets them. |
| fish | `fish` | Colours of the command line and completions in fish, and of ls, eza, grep, bat and fzf started from it. |
| bash and zsh | `bash-zsh` | Colours of ls, eza, grep, bat and fzf in bash and zsh, and of the command line in zsh with its usual plugins. |
| Tide | `tide` | Colours of the Tide prompt in fish, and its shape if the theme says so. |
| Starship | `starship` | The colour palette of your Starship prompt. Its layout stays as it is. |
| ripgrep | `ripgrep` | Colours of matches, file names and line numbers in rg. |
| fastfetch | `fastfetch` | Colours of your fastfetch config, and its logo and layout if the theme says so. |
| fetch | `fetch` | Colours of fetch and its spinning logo, and how it spins. |
| GTK apps | `gtk` | Colours of file managers, settings and most other windows; also tells apps and websites to be dark or light. |
| Mouse cursor | `cursor` | Cursor theme and size, for all apps. |
| Icons | `icons` | Icon theme of file managers, launchers and the bar. |
| Fonts | `fonts` | The font of menus, buttons and labels, and the one apps use for code. Terminals have their own setting. |
| Qt and KDE apps | `qt` | Colours of Qt apps through qt5ct, qt6ct or KDE's own settings. |
| fuzzel | `fuzzel` | Colours; font, size, place and layout if the theme sets them. |
| rofi | `rofi` | Colours; font, size, place and layout if the theme sets them. |
| wofi | `wofi` | Colours; font, size, place and layout if the theme sets them. |
| tofi | `tofi` | Colours; font, size, place and layout if the theme sets them. |
| mako | `mako` | Colours of notifications, by urgency. |
| dunst | `dunst` | Colours of notifications, by urgency. |
| SwayNC | `swaync` | Colours of notifications and the control center. |
| Waybar | `waybar` | Colours of the bar. Your layout, spacing and fonts stay. |
| wlogout | `wlogout` | Colours of the logout screen. |
| swaylock | `swaylock` | Colours of the lock screen. A picture you have set stays. |
| btop | `btop` | Colours of the boxes, graphs and process list. |
| cava | `cava` | The colours of the bars, quiet to loud. |
| Yazi | `yazi` | A flavor for the file manager. |
| micro | `micro` | Editor colours and syntax highlighting. |
| Neovim | `neovim` | A colorscheme for code, diagnostics and common plugins. |
| tmux | `tmux` | Status bar, borders and copy mode. |
| Zellij | `zellij` | Colours of the tab bar, frames and menus. |
| bat | `bat` | Highlights code with the terminal's own colours. |
| Zathura | `zathura` | Colours around documents, and for recoloured pages (Ctrl+R). |
| Claude Code | `claude` | A matching theme for the interface, diffs and messages. |
<!-- end of table -->

The boot menu and the splash are not in this list on purpose. `onigiri apply` never changes them. See [BOOT.md](BOOT.md).

## How your configs are treated

- Where an app can include files, Onigiri writes a file of its own (`onigiri.conf`, `onigiri.css` and so on) and adds one marked
  include to your config. Everything outside the marks stays byte for byte as you wrote it.
- Where it cannot (fastfetch, btop, micro, Zellij, Claude Code), single values are replaced in place and the old ones remembered.
- The app's own checker looks at the result before anything is written, if it has one (`niri validate`, `fish --no-execute`,
  `foot --check-config`, kitty's and GTK's own parsers and others).
- Noctalia can colour other apps with templates of its own. For kitty, Alacritty, fuzzel, tmux, GTK and niri, Onigiri's include
  stays below that of Noctalia, so that the theme wins. btop, Cava, Yazi, micro, bat, Starship and KDE apps can have only one
  theme, and Noctalia picks its own again after every change. If its template for one of these is on, Onigiri leaves the app
  alone; Noctalia uses the same colours.
- `onigiri eject` takes all of it out again and puts back what was there.

## Adding an app

A target is a class with a handful of methods. This one is complete:

```python
"""onigiri/targets/example.py"""
from onigiri.stage import Stage
from onigiri.targets.base import HEADER, Sources, Target


class Example(Target):
    id = "example"
    name = "Example"
    section = "apps"
    summary = "Text and background colours."

    def _files(self, ctx):
        return ctx.config / "example/config", ctx.config / "example/onigiri.conf"

    def detect(self, ctx):
        return None if ctx.has("example") else "Example is not installed"

    def render(self, theme, stage: Stage):
        config, own = self._files(stage.ctx)
        stage.write(own, f"# {HEADER}\nbackground {theme['colors.background']}\nforeground {theme['colors.text']}\n")
        stage.set_block(config, "example", "include onigiri.conf", comment="#")

    def eject(self, stage: Stage):
        config, own = self._files(stage.ctx)
        stage.remove_block(config, "example")
        stage.delete(own)

    def sources(self, ctx):
        return Sources([*self._files(ctx)])


TARGETS = (Example(),)
```

Add the module to `MODULES` in `onigiri/targets/__init__.py` and an invented config to `tests/configs`. `tests/test_targets.py`
then checks the rules that hold for every target: nothing outside its `sources()` changes, a second apply has nothing to do,
switching themes leaves nothing behind, and eject gives back exactly the file that was there.

What to keep in mind:

- `render` describes a result on the stage. It never writes to the disk, starts nothing that has an effect and never asks the
  network.
- A setting that is `None` in the theme is left alone. Do not write a default that nobody asked for.
- Only put values into a config that come from a checked `Field`. A path or a font name can hold more surprises than you think.
- Implement `check` if the app can check a config, and `reload` if it can pick up changes without a restart. Never kill or
  restart somebody's program.
