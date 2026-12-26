# How Onigiri works

One theme file describes the look of the whole desktop. Applying it is a transaction: plan, check, back up, write, refresh.
This page is the contract between the parts. Read it before changing any of them.

## Promises

1. **Nothing is written before everything was checked.** Targets describe results on a `Stage`; apps' own checkers
   (`niri validate`, kitty's parser, `fish --no-execute`...) look at a copy.
2. **All or nothing.** If one write fails, all are put back. If the power goes out, the next start puts things back. A change
   counts as done at the moment `state.json` is replaced, which is the last step.
3. **Undo is exact**, byte for byte, and refuses to lose edits made since.
4. **Your files stay yours.** Onigiri writes its own files and hooks them in with one marked include. Where an app has no
   includes, single values are changed in place, and the old ones kept in `~/.config/onigiri/before/<target>.json`. Desktop settings
   (gsettings, Noctalia, Tide) go back to what they were as soon as a theme has no opinion about them, see `Engine._give_back`.
   Apps that Noctalia colours with its own templates are left to it, see `noctalia.does_itself`.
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
| `theme.py` | `Theme` (`theme.get("colors.accent")`), `Library`, and `READ_ON`: which text has to be readable on what |
| `tomltext.py` | changes values in a theme.toml in place, so that your comments and order stay |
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

### desktop.py

A `Provider` reads and sets values that are not files. The engine relies on this:

- `get` answers None for a value that is not set, and raises `OnigiriError` if the program gives no answer. The two must never be
  mixed up: taking silence for "not set" would delete somebody's setting on the way back.
- `installed` means that the program is there, `available` that it answers now.
- `set` does all or raises, and returns remarks for the person. `harmless` says whether a value may be set at all, and `fit_for_import`
  whether it may come from an imported backup.

### engine.py and backup.py

Undo, restore and eject do as much as they can. What could not be put back, because a program is silent or a file is write-protected,
is in `Outcome.left`. The step stays in the history until it is done, and `Engine.traces` tells whether anything of a theme is still
in the configs.

`~/.local/state/onigiri/state.json` holds:

| Key | |
| --- | --- |
| `theme` | the theme in use |
| `look` | what it said when it was applied as a whole (`Theme.look`), so that later edits are noticed. Empty if nobody knows |
| `history` | the steps that undo can take back: the backup from before, checksums of the files after, the settings it set |
| `originals` | per setting: the value from before Onigiri, and the values that Onigiri has set |
| `baseline`, `last_change` | the backup from before Onigiri, and the one of the last change |
| `format` | raise `engine.FORMAT` if an older Onigiri would damage the file. It refuses to change anything then |

What is easy to get wrong:

- A link to nowhere is not "no file": the drive may only be unplugged. `fsio.read_bytes` and `real_target` raise `fsio.Away`, so
  nothing is created there, no backup says "did not exist", and undo and eject wait. Only a dangling link that is the file itself
  reads as None; ask `fsio.away` where that matters.
- Replace a person's file with `atomic_write(..., expected=what it held)`. It looks again right before the rename, because
  writing to a slow disk takes long enough for an editor to save.
- A plan is only good until the next change (`Plan.seen`).
- Some files turn out to be out of reach only when they are replaced (something mounted on them, `chattr +a`). Undo, restore and
  eject then start again without them, see `Engine._as_far_as_possible`.
- `Stage.set_block` leaves a blank line before a block unless there was no file. `remove_block` tells from it what was there.

Backups leave out `backup.EXCLUDE` (caches and the like) and every name that `backup.secret` takes for passwords, keys, tokens or a
history. Your own backups may go back to wherever they came from. Those from elsewhere are only written to places that a target
names in `sources()`, and files in them that can start programs are listed first.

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
    options: tuple[tuple[str, Plain], ...] = ()  # repeat=false, allow-when-locked=true...

DISABLED = "off"                                    # the action that turns a key off
ACTIONS: dict[str, Action]                          # what niri can do, for pickers: arguments, title, group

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
def describe(action: str) -> str                    # "Close the window"
def overrides(ctx, theme) -> list[Bind]             # what has to be written so that niri behaves like effective_binds
def to_kdl(bind: Bind) -> str
```

`config_binds`, `effective_binds` and `warnings` raise `OnigiriError` if niri's config is broken. Show the message.

niri facts (26.04): a later include overrides earlier sections and binds; an empty bind is an error, so "off" is a bind that
does nothing (niri still catches the key, so apps do not get it). `Mod+q` and `Super+Q` are the same key in a normal session; niri
accepts both and the first one in the config wins, so overrides are written with the spelling that the config uses. niri removes
`NIRI_CONFIG` from the environment of what it starts: whoever uses it has to set it for Onigiri too.

### images.py

```python
def palette(path: Path, mode: str | None = None) -> dict[str, str]   # "colors.*" and "terminal.color0..15", contrast ensured
def clean_copy(source: Path | bytes) -> tuple[bytes, str]            # re-encoded without metadata, and its file ending
def thumbnail(ctx, path: Path, width: int) -> Path | None            # cached PNG
def check_image(path: Path) -> tuple[int, int]                       # size, or ThemeError. Limits pixels before decoding
```

### share.py

```python
def export_theme(ctx, slug: str, destination: Path) -> Path          # <slug>.onigiri, a zip: theme.toml + wallpaper
def inspect_theme(ctx, source: Path) -> Incoming     # .theme (with .warnings), .commands (hotkeys that run programs), .wallpaper,
                                                     # .care (what to know first: unreadable text, hotkeys that are gone)
def import_theme(ctx, source: Path | Incoming, *, allow_commands=False, name: str | None = None) -> Theme
```

### boot

`boot/helper.py` is installed as `/usr/lib/onigiri/boot-helper` (root:root 0755) and started with `pkexec`. It imports nothing but
Python's standard library, and nothing of Onigiri. It runs as `#!/usr/bin/python3 -I`.

    boot-helper status | check | install | undo | backup | restore <id> | list

The request comes as JSON on stdin and never contains a path or a script:

```json
{"version": 1,
 "menu":   {"settings": {"interface_branding": "onigiri", "term_palette": "..."}, "files": {"wallpaper.png": "<base64>", "font.f16": "<base64>"}},
 "splash": {"params": {"fps": 25, "loop_from": 20}, "files": {"background.png": "<base64>", "frame-000.png": "<base64>"}}}
```

Unknown names are refused. Besides the frames, a splash may have `background.png`, `logo.png` and `bullet.png`. After the first
start with a new splash, `{"version": 1, "all_kernels": true}` gives it to the other kernels as well.

`menu` or `splash` may be missing or null: that part is then left alone. Answers are lines of JSON: any number of
`{"progress": "text"}`, then exactly one `{"ok": true, "warnings": [...], ...}` or
`{"ok": false, "error": "...", "hint": "...", "safe_to_restart": true}`.

The client compares the installed helper with the one in the package. Whenever `helper.py` changes, people have to run
`sudo packaging/install-boot-helper` again; say so in the release notes.

`boot/client.py`:

```python
class Boot:
    def __init__(self, ctx, progress=None)
    def helper_problem(self) -> str | None         # None if installed, root-owned, right version; else what to do
    def supported(self) -> dict[str, str | None]   # {"menu": None, "splash": "plymouth is not installed"}
    def build(self, theme, parts=("menu", "splash")) -> dict      # the request above; pure, no root, no writing
    def status(self) -> dict; def check(self, request) -> dict
    def install(self, request=None, all_kernels=False) -> dict
    def undo(self, parts) -> dict; def backup(self, note="") -> dict; def backups(self) -> list[dict]; def restore(self, id) -> dict
    def preview_menu(self, theme, size=(1920, 1080)) -> Path          # drawn picture of the menu
    def preview_splash(self, theme, size=(1280, 720)) -> tuple[list[Path], float]   # frames, frames per second
    def vm_preview(self, request, seconds=30) -> Path               # the real Limine in QEMU, screenshot; no root
```

### Theme settings added by targets

`Target.fields` adds settings to `schema.SECTIONS` sections. Core sections (`colors`, `wallpaper`, `terminal`, `fonts`,
`cursor`, `icons`, `keys`) are defined in `schema.py` only.
