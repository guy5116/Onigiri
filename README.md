# Onigiri

[![tests](https://github.com/guy5116/Onigiri/actions/workflows/test.yml/badge.svg)](https://github.com/guy5116/Onigiri/actions/workflows/test.yml)

One theme for your whole [niri](https://github.com/YaLTeR/niri) desktop, edited in a window or in the terminal.

## Progress

**Finished and tested in virtual machines, now being tried on a real computer.** Updated on 26 December 2026.

| | Part | Where it stands |
| --- | --- | --- |
| ✅ | Engine: preview, apply, undo, backups at any time | works on a real niri desktop in a virtual machine |
| ✅ | Terminal commands | work there too |
| ✅ | Window: themes, colours, hotkeys, boot, backups | works there too, with the mouse or with the keyboard alone |
| ✅ | 13 themes, about 40 programs | done |
| ✅ | Repairs after two reviews: engine, themes, window, imports | done, about 2670 tests |
| ✅ | Boot menu and splash | installs, starts and goes back in virtual machines, also with an encrypted disk and a stuck splash. **Read [RECOVERY.md](docs/RECOVERY.md) before you install it** |
| ✅ | Acceptance test: this page followed word for word on a fresh desktop | done, 13 faults found and repaired |
| 🔧 | First try on a real computer | going well: on a laptop, a theme was applied and taken back three times, and afterwards every config was as in the backup from before. Still to do: keeping a theme for daily use, and the boot menu and splash |

Want to look? `dev/sandbox gui` opens the window on a throwaway copy of your settings.

![The editor](docs/images/themes.png)

Pick three colours, or a picture, and Onigiri carries them everywhere: wallpaper, window borders, terminal, shell prompt, app
launcher, bar, notifications, fetch, editor, Claude Code, and if you like the boot menu and the animation while your computer
starts. It backs up everything before the first change, and one word takes the last change back: `onigiri undo`.

## Install

You need niri and Python 3.11 or newer, and for the window libadwaita 1.7 or newer. On Arch and CachyOS:

```sh
sudo pacman -S --needed python python-gobject gtk4 libadwaita python-pillow
git clone https://github.com/guy5116/Onigiri
cd Onigiri
./install.sh
```

This copies the program to `~/.local/share/onigiri` and changes nothing on your desktop. To update, run `git pull` and
`./install.sh` again. To remove it, run `onigiri eject` and then `./install.sh --uninstall`.

## Use

```sh
onigiri                        # open the window
onigiri list                   # 13 themes come with it
onigiri apply ume --dry-run    # show every line that would change, and change nothing
onigiri apply ume
onigiri undo
```

Make it yours:

```sh
onigiri new evening --image ~/Pictures/wall.png           # colours from a picture, always readable
onigiri apply evening
onigiri set accent=#e46767 niri.border_width=3 --apply    # change the theme you use, and your desktop with it
onigiri settings                                          # everything a theme can say
onigiri keys set Mod+T 'spawn "kitty"'                    # change a hotkey, for all themes
onigiri keys unset Mod+T                                  # what your niri config says is back
onigiri keys                                              # all hotkeys, your own marked with *
```

The window does the same things and shows the result while you edit. Before anything changes, you see what it will be, app by app
and line by line.

| | |
| --- | --- |
| ![Colours](docs/images/colours.png) | ![Review](docs/images/review.png) |

## What it themes

| | |
| --- | --- |
| Desktop | niri (borders, gaps, corners, shadow, blur, animations, hotkeys), wallpaper, mouse cursor, icons, fonts, GTK 3 and 4, Qt |
| Shell | Noctalia, Waybar, mako, dunst, SwayNC, swaylock, wlogout |
| Launchers | Noctalia, fuzzel, rofi, wofi, tofi |
| Terminals | kitty, Alacritty, foot, Ghostty, WezTerm |
| Command line | fish, bash, zsh, Tide, Starship, fzf, ls, eza, grep, ripgrep, bat, sudo's password prompt |
| Fetch | fastfetch, fetch |
| Apps | Neovim, micro, Yazi, btop, cava, tmux, Zellij, Zathura, Claude Code |
| Boot | Limine's menu, the Plymouth splash |

Only what is installed is touched, and you can leave out any part: `onigiri apply ume --skip neovim`, or for good with `skip` in the
theme. [docs/TARGETS.md](docs/TARGETS.md) says what changes in each app, [docs/THEMES.md](docs/THEMES.md) lists every setting.

## Backups

```sh
onigiri backup create "before the weekend"     # all configs that Onigiri knows, at any time
onigiri backup list
onigiri backup diff latest                     # what going back would change
onigiri backup restore latest                  # everything, or only: --only kitty,niri
onigiri backup export latest --to ~/backup.tar.gz
```

The first `apply` makes a full backup called "before Onigiri" and keeps it. Every later change is backed up as well. `latest` is
the newest backup you made yourself, or else the one from before Onigiri.

Backups are private to you (mode 0600). Files whose names look like passwords, keys, tokens or shell history are left out, and
`onigiri backup show latest` says which. A token that you wrote into `.bashrc` or Claude Code's `settings.json` is copied along,
so look through a backup before you give it to somebody.

## Why you can trust it with your configs

- **Nothing is written before everything was checked.** The apps' own checkers (`niri validate`, `fish --no-execute`, kitty's parser
  and others) look at a copy first.
- **All or nothing.** If one file cannot be written, all of them go back. After a crash or a power cut, `onigiri recover` finishes
  the job.
- **Undo is exact**, byte for byte, and it will not throw away what you edited since. If a program does not answer, undo says what
  is left, and running it again does the rest. Two harmless things stay: empty folders, and defaults that Noctalia and GTK have
  written out in their own settings by then.
- **Your files stay yours.** Onigiri writes files of its own and adds one marked include to yours. `onigiri eject` removes all of it.
- **Themes are data.** A theme from the internet cannot run commands or add lines to your configs. If it has hotkeys that start
  programs, they are shown and left out unless you allow them.
- **No network, no telemetry, no daemon.** Onigiri runs when you start it and is gone when it is done.

[docs/DESIGN.md](docs/DESIGN.md) explains how this works.

## Boot menu and splash

![The boot menu](docs/images/boot-menu.png)

`onigiri apply` never touches these. They have their own command, because a mistake here could leave you with a computer that does
not start. Works with Limine, and with Plymouth on systems that use `limine-mkinitcpio` (CachyOS, for example).

```sh
onigiri boot preview                    # pictures of both, no password needed
onigiri boot preview --vm               # the real menu in a virtual machine (needs qemu and edk2-ovmf)
sudo packaging/install-boot-helper      # once: the small program that is allowed to change it
onigiri boot check                      # every check and a trial build, without changing anything
onigiri boot install
onigiri boot undo
```

Your boot entries are never changed, the old look is kept on the boot partition itself, and only the kernel that is running gets the
new splash until you have seen it work. Read [docs/BOOT.md](docs/BOOT.md) for how it works and what could still go wrong, and put
[docs/RECOVERY.md](docs/RECOVERY.md) on your phone before you install it.

## Share a theme

```sh
onigiri export evening            # evening.onigiri, with its wallpaper
onigiri import evening.onigiri    # on the other computer, or here with --name for a second one
```

Paths, texts with your user name and the picture's metadata are left out. The names of the theme and of its author stay as you
wrote them.

## Try things without risk

```sh
dev/sandbox apply ume             # works on a throwaway copy of your configs
dev/sandbox --shell               # look around in there
```

## Developing

```sh
dev/test                          # all tests, in parallel
dev/test niri keys                # only these
dev/roundtrip                     # every theme on a copy of your real configs and back, compared byte for byte
```

[docs/DESIGN.md](docs/DESIGN.md) describes the parts, [docs/TARGETS.md](docs/TARGETS.md) how to add an app.

## Licence

[MIT](LICENSE)
