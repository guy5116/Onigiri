# Writing a theme

A theme is one TOML file. Three colours are enough, Onigiri derives the rest from them:

```toml
schema = 1
name = "Evening"

[colors]
background = "#111013"
text = "#efe9e1"
accent = "#e5566d"
```

Your own themes are in `~/.config/onigiri/themes/<name>/theme.toml`, next to their pictures. You never have to open the file:
`onigiri gui` and `onigiri set colors.accent=#e5566d` do the same. If you like editors better, use `onigiri edit`. It checks
the file when you close it.

Rules that hold everywhere:

- **A setting that is missing is left alone.** Onigiri does not touch the font of your terminal unless the theme names one.
- **Colours that are missing are derived** from the ones above them, and kept readable on their background.
- **Colours that you set are used as you wrote them.** Where an app puts one on another surface, it may be a little lighter or
  darker there. If you change the accent or a background with `onigiri set` or in the window, and text that you chose for the
  old one can no longer be read, that text colour is derived again.
- Values are checked. A theme cannot put arbitrary lines into a config file.
- `skip = ["btop", "neovim"]` at the top of the file keeps a theme away from these apps (`onigiri targets` lists the names).

## Hotkeys

```toml
[keys]
"Mod+Return" = 'spawn "kitty"'
"Mod+Shift+S" = "screenshot"
"Mod+Q" = "off"
```

The left side is a key combination as in niri's own config, the right side an action as in niri's own config, or `off`.
Hotkeys in a theme belong to that theme. For hotkeys that you want with every theme, use `onigiri keys set`.
When you import a theme from somebody else, hotkeys that start programs are left out unless you ask for them. If you copy a theme
folder of somebody else into yours by hand, nobody asks: look at its `[keys]` first.

## All settings

"Derived" means that Onigiri works the value out if the theme does not have it, "left alone" that it changes nothing then.

### Colours: `[colors]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `background` | Background. The darkest (or lightest) surface: terminal, windows, boot menu. | colour | **required** |
| `text` | Text. Normal text on the background. | colour | **required** |
| `accent` | Accent. The one colour that stands out: focus, selection, links, the prompt. | colour | **required** |
| `surface` | Surface. Panels and cards, one step above the background. | colour | derived |
| `overlay` | Overlay. Menus, popups and inactive tabs, two steps up. | colour | derived |
| `border` | Border. Quiet lines and unfocused window borders. | colour | derived |
| `muted` | Muted text. Comments, hints, disabled things. | colour | derived |
| `subtext` | Secondary text. Between muted and normal text. | colour | derived |
| `accent_text` | Text on accent. Text that sits on top of the accent colour. | colour | derived |
| `secondary` | Second accent. Used next to the accent, for example for links and paths. | colour | derived |
| `success` | Success. Additions, OK, healthy. | colour | derived |
| `warning` | Warning. Needs attention. | colour | derived |
| `error` | Error. Failures, deletions, urgent windows. | colour | derived |
| `info` | Info. Neutral information. | colour | derived |

### Wallpaper: `[wallpaper]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `path` | Wallpaper. Image file. Relative paths start at the theme's own folder. | file | left alone |
| `fit` | Fit. How the image fills the screen. | `crop`, `fit`, `stretch`, `center`, `tile` | left alone |

### Terminal: `[terminal]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `background` | Background | colour | derived |
| `foreground` | Text | colour | derived |
| `cursor` | Cursor | colour | derived |
| `cursor_text` | Text under the cursor | colour | derived |
| `selection_bg` | Selection | colour | derived |
| `selection_fg` | Selected text | colour | derived |
| `color0` | Black | colour | derived |
| `color1` | Red | colour | derived |
| `color2` | Green | colour | derived |
| `color3` | Yellow | colour | derived |
| `color4` | Blue | colour | derived |
| `color5` | Magenta | colour | derived |
| `color6` | Cyan | colour | derived |
| `color7` | White | colour | derived |
| `color8` | Bright black | colour | derived |
| `color9` | Bright red | colour | derived |
| `color10` | Bright green | colour | derived |
| `color11` | Bright yellow | colour | derived |
| `color12` | Bright blue | colour | derived |
| `color13` | Bright magenta | colour | derived |
| `color14` | Bright cyan | colour | derived |
| `color15` | Bright white | colour | derived |
| `opacity` | Opacity. 1 is solid. | number, 0.1 to 1 | left alone |
| `padding` | Padding. Space around the text. | whole number, 0 to 80 px | left alone |
| `font` | Font. A monospace font family. | name | left alone |
| `font_size` | Font size | number, 5 to 48 pt | left alone |
| `cursor_shape` | Cursor shape | `block`, `beam`, `underline` | left alone |
| `cursor_blink` | Blinking cursor | true or false | left alone |
| `blur` | Blur behind. Blur what shines through. Needs an opacity below 1 and some battery. kitty, foot and Ghostty. | true or false | left alone |
| `min_contrast` | Minimum contrast. Text that is hard to read is made lighter or darker. 1 is off, 4.5 reads well. kitty and Ghostty. | number, 1 to 21 | left alone |
| `cursor_trail` | Cursor trail. The cursor draws a trail when it jumps. kitty only. | true or false | left alone |
| `tab_style` | Tab shape. kitty only. | `fade`, `slant`, `separator`, `powerline`, `hidden` | left alone |

### Fonts: `[fonts]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `ui` | Interface font | name | left alone |
| `ui_size` | Interface font size | number, 6 to 32 pt | left alone |
| `mono` | Monospace font. For apps that ask the desktop for one. | name | left alone |
| `mono_size` | Monospace font size | number, 6 to 32 pt | left alone |

### Mouse cursor: `[cursor]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `theme` | Cursor theme | name | left alone |
| `size` | Cursor size | whole number, 12 to 128 px | left alone |

### Icons: `[icons]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `theme` | Icon theme | name | left alone |

### Windows (niri): `[niri]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `border` | Border. A line around every window. | true or false | left alone |
| `border_width` | Border width | whole number, 0 to 32 px | left alone |
| `border_active` | Focused window. Border and tab of the window you work in. | colour | derived |
| `border_active2` | Second colour. Makes the focused window's border and ring a gradient. | colour | left alone |
| `border_angle` | Gradient angle. 0 runs upwards, 90 to the right. | whole number, 0 to 359 ° | left alone |
| `border_inactive` | Other windows | colour | derived |
| `border_urgent` | Window that wants attention | colour | derived |
| `ring` | Focus ring. A line around the focused window only. Takes no space, unlike the border. | true or false | left alone |
| `ring_width` | Focus ring width | whole number, 0 to 32 px | left alone |
| `ring_active` | Focus ring colour | colour | derived |
| `ring_inactive` | Focus ring on other screens | colour | derived |
| `gaps` | Gaps. Space between windows. | whole number, 0 to 128 px | left alone |
| `corner_radius` | Round corners. 0 is square. Apps that have a corner rule of their own in your niri config keep it. | whole number, 0 to 64 px | left alone |
| `inactive_opacity` | Opacity of other windows. 1 is solid. | number, 0.2 to 1 | left alone |
| `shadow` | Shadow | true or false | left alone |
| `shadow_softness` | Shadow softness | whole number, 0 to 200 px | left alone |
| `shadow_spread` | Shadow size. How far it reaches beyond the window. | whole number, -100 to 100 px | left alone |
| `shadow_offset` | Shadow offset. How far it falls below the window. | whole number, -100 to 100 px | left alone |
| `shadow_color` | Shadow colour | colour | left alone |
| `blur` | Blur. Blurs what shines through see-through windows. Needs niri 26.04. | true or false | left alone |
| `blur_passes` | Blur strength. Each step doubles it, and costs a little speed. | whole number, 1 to 8 | left alone |
| `blur_noise` | Blur grain | number, 0 to 1 | left alone |
| `blur_saturation` | Blur saturation. 1 keeps the colours as they are. | number, 0 to 5 | left alone |
| `animations` | Animations | true or false | left alone |
| `animation_speed` | Animation speed. 2 is twice as fast, 0.5 half as fast. | number, 0.2 to 5 × | left alone |
| `backdrop` | Overview background. Behind the workspaces when you zoom out. | colour | derived |

### App launcher: `[launcher]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `font` | Font | name | left alone |
| `width` | Width | whole number, 200 to 2000 px | left alone |
| `radius` | Round corners | whole number, 0 to 60 px | left alone |
| `border_width` | Border width | whole number, 0 to 12 px | left alone |
| `opacity` | Opacity. 1 is solid. | number, 0.1 to 1 | left alone |
| `icons` | Show app icons | true or false | left alone |
| `position` | Place on the screen | `center`, `top`, `bottom`, `left`, `right` | left alone |
| `lines` | Lines. How many results are shown. | whole number, 3 to 40 | left alone |
| `layout` | Layout. Launchers that only know lists stay lists. | `list`, `grid` | left alone |

### Bar and shell: `[bar]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `position` | Position. Which edge of the screen the bar sits on. | `top`, `bottom`, `left`, `right` | left alone |
| `thickness` | Thickness | whole number, 16 to 120 px | left alone |
| `opacity` | Opacity. 1 is solid, 0 shows only the icons and text. | number, 0 to 1 | left alone |
| `radius` | Round corners | whole number, 0 to 60 px | left alone |
| `margin` | Distance from the edge. Above 0 the bar floats. | whole number, 0 to 100 px | left alone |
| `inset` | Space at both ends. 0 makes the bar as long as the screen. | whole number, 0 to 1500 px | left alone |
| `border_width` | Border. In the theme's border colour. 0 for none. | number, 0 to 6 px | left alone |
| `shadow` | Shadow | true or false | left alone |
| `capsules` | Pills. Puts every item of the bar on a small rounded background. | true or false | left alone |
| `font_scale` | Text size. 1 is normal. | number, 0.5 to 2 | left alone |
| `roundness` | Roundness of the shell. For panels, buttons and cards. 0 is square, 1 normal, 2 very round. | number, 0 to 2 | left alone |
| `panels` | See-through panels. How much of the desktop shines through menus and panels. | `solid`, `soft`, `glass` | left alone |
| `panel_border` | Panel border. Floating panels only. | number, 0 to 6 px | left alone |
| `panel_shadow` | Panel shadow | true or false | left alone |

### Notifications: `[notifications]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `radius` | Round corners. How round notifications are. | whole number, 0 to 40 px | left alone |
| `border_width` | Border width | whole number, 0 to 12 px | left alone |

### Shell prompt: `[prompt]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `sudo` | sudo in the theme's colours. sudo asks for your password with a coloured dot. For fish, bash and zsh. | true or false | left alone |
| `style` | Style. lean: coloured text only. classic: one bar. rainbow: every part has its own colour. | `lean`, `classic`, `rainbow` | left alone |
| `character` | Prompt character. The sign in front of what you type. | `❯`, `›`, `»`, `➜`, `→`, `▶`, `●`, `λ`, `$`, `%` | left alone |
| `lines` | Lines. 2 puts what you type on a line of its own. | whole number, 1 to 2 | left alone |
| `newline` | Blank line before the prompt | true or false | left alone |
| `time` | Clock. On the right side. | `off`, `24h`, `12h` | left alone |
| `icons` | Icons. The system's logo, and signs for folders, git and durations. Needs a Nerd Font. | true or false | left alone |
| `separators` | Separators. Between the parts. Not used by the lean style. Needs a Nerd Font. | `sharp`, `slanted`, `round`, `straight` | left alone |
| `ends` | Ends. Where the bar starts and stops. Not used by the lean style. Needs a Nerd Font. | `flat`, `sharp`, `slanted`, `round` | left alone |
| `frame` | Frame. Lines that tie the two lines of the prompt together. Not used by the lean style. | true or false | left alone |
| `connection` | Middle. What fills the gap between the left and the right side. | `none`, `dots`, `line` | left alone |
| `transient` | Short old prompts. Prompts shrink to the prompt character once you press Enter. | true or false | left alone |

### fetch: `[fetch]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `label` | Labels. Names in front of the values. | colour | derived |
| `logo` | Logo. Works together with your own ~/.config/fetch/logo.txt. | colour | derived |
| `logo_shade` | Darker part of the logo | colour | derived |
| `speed` | Speed. 1 is normal, 0 stands still. | number, 0 to 10 | left alone |
| `spin` | Spins around | `x`, `y`, `xy` | left alone |
| `shading` | Drawn with. ascii: letters and signs. blocks and sextants are finer. | `ascii`, `blocks`, `sextants` | left alone |
| `light` | Light from | `top-left`, `top-right`, `top`, `left`, `right`, `front`, `bottom-left`, `bottom-right` | left alone |
| `size` | Size. 1 is normal. | number, 0.3 to 4 | left alone |
| `box` | Box around the text. If you start fetch with --box, for example through an alias, that wins. | true or false | left alone |

### fastfetch: `[fastfetch]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `layout` | Layout. What is shown. Your own list comes back when a theme does not set this. | `compact`, `full`, `boxes` | left alone |
| `logo` | Logo. auto: your system's logo. small: a smaller one. image: the picture below. | `auto`, `small`, `none`, `image` | left alone |
| `logo_image` | Logo picture. For Logo: image. Full path of a picture. Shown in kitty and Ghostty. | file | left alone |
| `logo_width` | Width of the picture | whole number, 8 to 100 columns | left alone |
| `separator` | Separator. Text between a name and its value. | text | left alone |

### Claude Code: `[claude]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `ansi` | Code in terminal colours. Highlight code with the terminal's 16 colours instead of Claude Code's own. | true or false | `true` |
| `spinner_verbs` | Spinner words. Shown while Claude works, instead of the built-in ones: Folding, Steaming, Wrapping... | list of texts | left alone |

### Boot menu and splash: `[boot]`

| Setting | What it is | Values | If missing |
| --- | --- | --- | --- |
| `title` | Menu title. Shown above the boot menu. Without one, the name of your system. | text | left alone |
| `menu_style` | Menu picture. Hills and mark are drawn from your colours, plain is only the background colour, wallpaper is a photo. | `hills`, `mark`, `plain`, `wallpaper` | derived |
| `wallpaper` | Menu wallpaper. Image file for the style wallpaper. Without one, that style uses the wallpaper of your desktop. | file | left alone |
| `wallpaper_dim` | Darken the wallpaper. 0 is as bright as readable text allows, 1 hides the picture. Light themes brighten it instead. | number, 0 to 1 | `0.25` |
| `show_help` | Show the keys. The lines that explain the keys of the boot menu. | true or false | `true` |
| `text_scale` | Text size. 1 is small, 3 is large. Without it, the size that suits your screen. | whole number, 1 to 3 | left alone |
| `splash_style` | Animation. What moves while the computer starts. | `onigiri`, `grains`, `ring`, `dots`, `pulse`, `minimal` | `onigiri` |
| `splash_speed` | Animation speed. 1 is normal, 2 is twice as fast. | number, 0.25 to 2 | `1.0` |
| `splash_title` | Text under the animation. Plain letters, digits, spaces and . _ - only. | text | left alone |
| `splash_progress` | Progress bar. A thin line that shows how far the start is. | true or false | `false` |
