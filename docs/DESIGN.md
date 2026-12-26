# How Onigiri works

One theme file describes the look of the whole desktop. Applying it is a transaction: plan, check, back up, write, refresh.
This page is the contract between the parts. Read it before changing any of them.

## Promises

1. **Nothing is written before everything was checked.** Targets describe results on a `Stage`; apps' own checkers
   (`niri validate`, kitty's parser, `fish --no-execute`...) look at a copy.
2. **All or nothing.** If one write fails, all are put back. If the power goes out, the next start puts things back.
3. **Undo is exact**, byte for byte, and refuses to lose edits made since.
4. **Your files stay yours.** Onigiri writes its own files and hooks them in with one marked include. Where an app has no
   includes, single values are changed in place.
5. **None means "leave alone".** A colour palette never changes your font, gaps, or hotkeys by accident.
6. **Themes are data, never code.** Values are checked against narrow types before they reach a config. Hotkeys are the one
   place where a theme could start programs, so they are stripped on import unless you allow them.
7. **The boot menu and splash are never touched by `apply`.** They have their own command, their own checks, and a
   small root helper that takes data, not paths or scripts.

## Modules

| Module | Job |
| --- | --- |
| `color.py` | colour maths (OKLab mixing, contrast) |
| `schema.py` | `Field`: every setting, described once; CLI, GUI and docs are generated from it |
| `theme.py` | `Theme` (`theme.get("colors.accent")`), `Library` |
| `ctx.py` | `Ctx` (paths) and `Runner` (starts programs; the sandbox lives here) |
| `desktop.py` | settings that are not files: gsettings, Tide's fish variables, Noctalia |
| `stage.py` | staging area, marked blocks, diffs |
| `targets/` | one module per group of apps |
| `backup.py`, `engine.py` | backups, transactions, undo, crash recovery |
| `keys.py` | reading and overriding niri hotkeys |
| `images.py` | palettes from wallpapers, thumbnails (needs Pillow, imported only when used) |
| `share.py` | exporting and importing themes |
| `boot/` | boot menu and splash; `boot/helper.py` is the only code that ever runs as root |
| `cli.py`, `gui/` | the two faces; no logic of their own |

## Sandbox

`ONIGIRI_SANDBOX=1` makes the Runner skip every command that has an effect and keeps desktop settings in memory. All tests
run that way, with a throwaway HOME. **Never run `onigiri apply` without the sandbox while developing**: `HOME=/tmp/x` alone does
not protect the running session, because gsettings, Noctalia and kitty are reached through sockets and signals.

## Contracts between modules

### keys.py

```python
@dataclass(frozen=True)
class Bind:
    combo: str        # as written, "Mod+Shift+Return"
    action: str       # KDL text of the action, 'spawn "kitty"' or 'focus-workspace 1' (no trailing ;)
    title: str        # hotkey-overlay-title, or a readable form of the action
    origin: str       # "config", "theme" or "you"
    source: str = ""  # "~/.config/niri/cfg/keybinds.kdl:12" for origin "config"
    replaces: str = ""  # the action that the config has for this combo, if overridden

def normalize_combo(combo: str) -> str              # canonical, for comparing: aliases, order, case. Super == Mod
def check_combo(combo: str) -> str                  # tidy spelling, or ThemeError
def check_action(action: str) -> str                # tidy KDL, or ThemeError. Exactly one action node, nothing after it
def runs_command(action: str) -> bool               # spawn, spawn-sh
def config_binds(ctx) -> list[Bind]                 # from niri's config, includes followed, Onigiri's own file left out
def effective_binds(ctx, theme: Theme | None) -> list[Bind]   # config < theme < you
class KeyStore:                                     # your own overrides, ~/.config/onigiri/keys.toml, valid with every theme
    def __init__(self, ctx)
    def load(self) -> dict[str, str]                # combo -> action; the action DISABLED turns a key off
    def set(self, combo: str, action: str) -> None
    def disable(self, combo: str) -> None
    def unset(self, combo: str) -> bool             # forget the override; the config's own bind is back
def warnings(ctx, binds) -> list[str]               # e.g. nothing opens a terminal any more, two binds for one key
```

niri facts (26.04): a later include overrides earlier sections and binds; an empty bind is an error, so "off" is a bind that
does nothing; `Mod+q` and `Super+Q` count as different binds for niri although they are the same key in a normal session.

### images.py

```python
def palette(path: Path, mode: str | None = None) -> dict[str, str]   # "colors.*" values, contrast already ensured
def thumbnail(ctx, path: Path, width: int) -> Path | None            # cached PNG
def check_image(path: Path) -> tuple[int, int]                       # size, or ThemeError. Limits pixels before decoding
```

### share.py

```python
def export_theme(ctx, slug: str, destination: Path) -> Path          # <slug>.onigiri, a zip: theme.toml + wallpaper
def inspect_theme(ctx, source: Path) -> Incoming                     # .theme, .commands (hotkeys that run programs), .wallpaper
def import_theme(ctx, source: Path, *, allow_commands=False, name: str | None = None) -> Theme
```

### boot

`boot/helper.py` is installed as `/usr/lib/onigiri/boot-helper` (root:root 0755) and started with `pkexec`. It imports nothing but
Python's standard library, and nothing of Onigiri. It runs as `#!/usr/bin/python3 -I`.

    boot-helper status | check | install | undo | backup | restore <id> | list

The request comes as JSON on stdin and never contains a path or a script:

```json
{"version": 1,
 "menu":   {"settings": {"interface_branding": "onigiri", "term_palette": "..."}, "files": {"wallpaper.png": "<base64>", "font.f16": "<base64>"}},
 "splash": {"params": {"style": "onigiri", "fps": 25}, "files": {"bg.png": "<base64>", "frame-00.png": "<base64>"}}}
```

`menu` or `splash` may be missing or null: that part is then left alone. Answers are lines of JSON: any number of
`{"progress": "text"}`, then exactly one `{"ok": true, ...}` or `{"ok": false, "error": "...", "hint": "...", "safe_to_restart": true}`.

`boot/client.py`:

```python
class Boot:
    def __init__(self, ctx, progress=None)
    def helper_problem(self) -> str | None         # None if installed, root-owned, right version; else what to do
    def supported(self) -> dict[str, str | None]   # {"menu": None, "splash": "plymouth is not installed"}
    def build(self, theme, parts=("menu", "splash")) -> dict      # the request above; pure, no root, no writing
    def status(self) -> dict; def check(self, request) -> dict; def install(self, request) -> dict
    def undo(self, parts) -> dict; def backup(self, note="") -> dict; def backups(self) -> list[dict]; def restore(self, id) -> dict
    def preview_menu(self, theme, size=(1920, 1080)) -> Path          # drawn picture of the menu
    def preview_splash(self, theme, size=(1280, 720)) -> tuple[list[Path], float]   # frames, frames per second
    def vm_preview(self, request, seconds=6) -> Path                # the real Limine in QEMU, screenshot; no root
```

### Theme settings added by targets

`Target.fields` adds settings to `schema.SECTIONS` sections. Core sections (`colors`, `wallpaper`, `terminal`, `fonts`,
`cursor`, `icons`, `keys`) are defined in `schema.py` only.
