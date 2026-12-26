"""GTK, cursor, icons, fonts and Qt: what is installed, and what the programs make of the files we write."""

import configparser
import re

import pytest

from onigiri import color as c
from onigiri.ctx import Result
from onigiri.stage import Stage
from onigiri.targets import gtk
from onigiri.theme import parse

DARK = parse('[colors]\nbackground = "#101014"\ntext = "#e8e6e3"\naccent = "#e46767"\n', "dark")
LIGHT = parse('[colors]\nbackground = "#faf6ef"\ntext = "#2a2622"\naccent = "#a83a3a"\n', "light")
PALE = parse('[colors]\nbackground = "#1e1e2e"\ntext = "#cdd6f4"\naccent = "#cba6f7"\n', "pale")
YELLOW = parse('[colors]\nbackground = "#ffffff"\ntext = "#000000"\naccent = "#ffe100"\n', "yellow")
GTK, CURSOR, ICONS, FONTS, QT = gtk.TARGETS


@pytest.fixture(autouse=True)
def nothing_installed(home, monkeypatch):
    """Only what a test puts there, not what this computer has."""
    monkeypatch.setenv("XDG_DATA_DIRS", str(home / "usr/share"))
    monkeypatch.delenv("QT_QPA_PLATFORMTHEME", raising=False)
    monkeypatch.delenv("GTK_THEME", raising=False)
    gtk._font_families.cache_clear()
    gtk.css_errors.cache_clear()


@pytest.fixture
def fonts(ctx, monkeypatch):
    real = ctx.runner.run

    def run(argv, **options):
        if argv[0] != "fc-list":
            return real(argv, **options)
        everything = {":spacing=mono": "Some Mono\tSome Mono Medium\t\n", ":spacing=dual": "Wide Mono\t\n"}
        return Result(0, everything.get(argv[-1]) or "Inter\tInter Variable\t\nNoto Sans\t\n" + "".join(everything.values()), "")

    monkeypatch.setattr(ctx.runner, "run", run)


def put(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    return path


def cursor_theme(home, name, folder=".local/share/icons"):
    put(home / folder / name / "cursors/left_ptr", "x")


def icon_theme(home, name, more="Directories=16x16/apps\n", folder="usr/share/icons"):
    put(home / folder / name / "index.theme", f"[Icon Theme]\nName={name}\n{more}")


def apply(target, theme, ctx, eject=False):
    """Render and write. Returns the stage and all settings by name."""
    stage = Stage(ctx)
    target.eject(stage) if eject else target.render(theme, stage)
    for change in stage.file_changes():
        change.path.parent.mkdir(parents=True, exist_ok=True)
        change.path.write_bytes(change.after) if change.after is not None else change.path.unlink()
    for change in stage.setting_changes():
        ctx.providers["gsettings"].set({change.key: change.after})
    return stage, {k.split()[-1]: v for k, v in ctx.providers["gsettings"].everything().items()}


def remember(ctx, **values):
    ctx.providers["gsettings"].set({f"{gtk.INTERFACE} {k.replace('_', '-')}": v for k, v in values.items()})


def ini(path):
    """As GLib, Qt and KDE read it: sections of the same name add up, the last value wins."""
    parser = configparser.RawConfigParser(strict=False, delimiters="=", comment_prefixes=("#", ";"), interpolation=None)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


# ---- what is installed
def test_installed_themes(home, ctx):
    cursor_theme(home, "Capitaine")
    cursor_theme(home, "bibata", ".icons")
    cursor_theme(home, "default", ".icons")
    icon_theme(home, "Papirus")
    icon_theme(home, "Adwaita", "Hidden=true\nDirectories=16x16\n")
    icon_theme(home, "hicolor", "Hidden=true\nDirectories=16x16\n")
    icon_theme(home, "Capitaine", "", ".local/share/icons")
    put(home / "usr/share/icons/broken/index.theme/oops")
    put(home / "usr/share/themes/adw-gtk3/gtk-3.0/gtk.css")
    assert gtk.installed_cursor_themes(ctx) == ["bibata", "Capitaine"]
    assert gtk.installed_icon_themes(ctx) == ["Adwaita", "Papirus"]
    assert gtk.installed_gtk_themes(ctx) == ["adw-gtk3"]


def test_installed_fonts(ctx, fonts):
    assert gtk.installed_fonts(ctx) == ["Inter", "Noto Sans", "Some Mono", "Wide Mono"]
    assert gtk.installed_fonts(ctx, monospace=True) == ["Some Mono", "Wide Mono"]
    assert gtk.font_installed(ctx, "inter variable") and gtk.font_installed(ctx, "Monospace")
    assert not gtk.font_installed(ctx, "Comic Sans MS")


def test_without_fontconfig_nobody_can_tell(ctx, monkeypatch):
    monkeypatch.setattr(ctx.runner, "run", lambda argv, **options: Result(127, "", "not installed"))
    assert gtk.installed_fonts(ctx) == [] and gtk.font_installed(ctx, "Anything")


@pytest.mark.parametrize("text, value", [("Adwaita Sans 11", "'Adwaita Sans 11'"), ("It's", '"It\'s"'), ("a\\b", "'a\\\\b'"),
                                         ("\u00dcn\u00ef", "'\u00dcn\u00ef'"), ("both ' and \"", '"both \' and \\""')])
def test_gvariant_text(text, value):
    assert gtk.gvariant(text) == value and gtk.plain(value) == text


def test_other_gvariants_are_no_text():
    assert [gtk.plain(v) for v in (None, "", "24", "@ms nothing", "['a']", "'open")] == [None] * 6


# ---- GTK
@pytest.mark.parametrize("theme", [DARK, LIGHT, PALE, YELLOW], ids=lambda t: t.slug)
def test_everything_can_be_read(theme):
    colors = {k: v for group in gtk.named_colors(theme).values() for k, v in group.items()}
    solid = {k: v for k, v in colors.items() if v.startswith("#")}
    for name in ("accent", "success", "warning", "error", "destructive"):
        assert c.contrast(solid[f"{name}_color"], solid["window_bg_color"]) >= 4.4, name
        assert c.contrast(solid[f"{name}_fg_color"], solid[f"{name}_bg_color"]) >= 3, name
    for name in ("window", "view", "headerbar", "sidebar", "secondary_sidebar", "card", "dialog", "popover", "thumbnail"):
        assert c.contrast(solid[f"{name}_fg_color"], solid[f"{name}_bg_color"]) >= 7, name


@pytest.mark.parametrize("theme", [DARK, LIGHT], ids=lambda t: t.slug)
@pytest.mark.parametrize("version", gtk.VERSIONS)
def test_gtk_accepts_the_stylesheet(ctx, theme, version):
    if not gtk.css_errors(ctx.runner, version, "window { color: nonsense(; }"):
        pytest.skip(f"no GTK {version} for Python here")
    assert gtk.css_errors(ctx.runner, version, gtk.stylesheet(theme, version)) == ()


def test_the_import_comes_last_and_the_rest_stays(home, ctx):
    css = put(home / ".config/gtk-4.0/gtk.css", "@define-color accent_bg_color red;\r\nwindow { color: red; }")
    apply(GTK, DARK, ctx)
    text = css.read_bytes().decode()
    assert text.startswith("@define-color accent_bg_color red;\r\nwindow { color: red; }\n")
    assert text.count('@import url("onigiri.css");') == 1
    assert "/* >>> onigiri" in text and (home / ".config/gtk-4.0/onigiri.css").exists()


def test_selected_text_follows_the_theme(home, ctx):
    """Fixed colours for a dark window, as many a gtk.css has them, would hide the selection in a light one."""
    for version in gtk.VERSIONS:
        put(home / f".config/gtk-{version}/gtk.css", "selection { background-color: #f2f2f2; color: #0a0a0a; }\n")
    apply(GTK, LIGHT, ctx)
    for version in gtk.VERSIONS:
        own = (home / f".config/gtk-{version}/onigiri.css").read_text()
        ground, words = re.search(r"^selection { background-color: (#\w{6}); color: (#\w{6}); }$", own, re.M).groups()
        assert c.contrast(ground, LIGHT["colors.background"]) >= 1.3 and c.contrast(ground, words) >= 4.5


def test_your_own_later_lines_stay_later(home, ctx):
    """Somebody who writes below our block wants to override it. A second theme must not move in front."""
    css = put(home / ".config/gtk-4.0/gtk.css", "window { color: red; }\n")
    apply(GTK, DARK, ctx)
    css.write_text(css.read_text() + "@define-color accent_bg_color blue;\n")
    apply(GTK, LIGHT, ctx)
    assert css.read_text().endswith("@define-color accent_bg_color blue;\n")
    apply(GTK, None, ctx, eject=True)
    assert css.read_text() == "window { color: red; }\n\n@define-color accent_bg_color blue;\n"


def test_the_sheet_of_noctalia_stays_above(home, ctx):
    """Its script adds an import at the end if there is none, and the last one wins."""
    css = put(home / ".config/gtk-4.0/gtk.css", "window { color: red; }\n")
    apply(GTK, DARK, ctx)
    css.write_text(css.read_text() + '@import url("noctalia.css");\n')
    assert not [note for note in apply(GTK, DARK, ctx)[0].notes if "gtk.css" in note]
    text = css.read_text()
    assert text.index("noctalia.css") < text.index("onigiri.css")
    assert not apply(GTK, DARK, ctx)[0].file_changes()
    apply(GTK, None, ctx, eject=True)
    assert css.read_text().split() == ["window", "{", "color:", "red;", "}", "@import", 'url("noctalia.css");']


def test_colours_below_the_theme_are_mentioned(home, ctx):
    css = put(home / ".config/gtk-4.0/gtk.css", "")
    apply(GTK, DARK, ctx)
    css.write_text(css.read_text() + "@define-color accent_bg_color blue;\n")
    assert any("accent_bg_color" in note for note in apply(GTK, DARK, ctx)[0].notes)


def test_linked_dotfiles_stay_links(home, ctx):
    real = put(home / "dots/gtk.css", "window { color: red; }\n")
    link = home / ".config/gtk-4.0/gtk.css"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    apply(GTK, DARK, ctx)
    assert link.is_symlink() and "onigiri.css" in real.read_text()
    assert (link.parent / "onigiri.css").exists(), "GTK looks for the import next to the link, not next to the real file"


def test_a_link_into_a_system_theme_is_left_alone(home, ctx, monkeypatch):
    system = put(home / "usr/share/themes/Nice/gtk-4.0/gtk.css", "window { color: red; }\n")
    for name, to in (("gtk-4.0", system), ("gtk-3.0", home / "gone.css")):
        (home / ".config" / name).mkdir(parents=True)
        (home / ".config" / name / "gtk.css").symlink_to(to)
    monkeypatch.setattr(gtk.os, "access", lambda path, mode: False)
    stage, _ = apply(GTK, DARK, ctx)
    assert not (home / ".config/gtk-4.0/onigiri.css").exists() and not (home / "gone.css").exists()
    assert any("write-protected" in note for note in stage.notes)
    assert any("does not exist" in note for note in stage.notes)


@pytest.mark.parametrize("css, broken", [
    ("window { color: red; }\n", False), ("/* never closed\nwindow { color: red; }\n", True), ("window { color: red;\n", True),
    ("", False),
    ("/* { */ window { color: red; }\n", False), ('label { font-family: "a { /* b"; }\n', False)])
def test_css_that_swallows_the_import(home, ctx, css, broken):
    put(home / ".config/gtk-4.0/gtk.css", css)
    stage, _ = apply(GTK, DARK, ctx)
    found = [p for p in GTK.check(DARK, stage) if "never closed" in p.message]
    assert len(found) == broken and not any(p.fatal for p in found)


def test_dark_light_and_accent(ctx):
    _, now = apply(GTK, DARK, ctx)
    assert (now["color-scheme"], now["accent-color"]) == ("'prefer-dark'", "'red'")
    _, now = apply(GTK, LIGHT, ctx)
    assert now["color-scheme"] == "'prefer-light'"


@pytest.mark.parametrize("accent, name", [("#3584e4", "blue"), ("#cba6f7", "purple"), ("#a6e3a1", "green"), ("#fab387", "orange"),
                                          ("#808080", "slate"), ("#ffffff", "slate"), ("#000000", "slate")])
def test_nearest_accent(accent, name):
    assert GTK.nearest_accent(accent) == name


def test_gtk3_theme(home, ctx):
    stage, now = apply(GTK, DARK, ctx)
    assert "gtk-theme" not in now and any("adw-gtk-theme" in note for note in stage.notes)
    for name in ("adw-gtk3", "adw-gtk3-dark"):
        put(home / f"usr/share/themes/{name}/gtk-3.0/gtk.css")
    assert apply(GTK, DARK, ctx)[1]["gtk-theme"] == "'adw-gtk3-dark'"
    assert apply(GTK, LIGHT, ctx)[1]["gtk-theme"] == "'adw-gtk3'"
    for chosen in ("Orchis", "HighContrast", "Adwaita-tweaked"):
        remember(ctx, gtk_theme=f"'{chosen}'")
        stage, now = apply(GTK, DARK, ctx)
        assert now["gtk-theme"] == f"'{chosen}'", "somebody chose that"
        assert any(chosen in note for note in stage.notes)


def test_gtk_theme_variable_is_mentioned(ctx, monkeypatch):
    monkeypatch.setenv("GTK_THEME", "Adwaita:dark")
    assert any("GTK_THEME" in note for note in apply(GTK, DARK, ctx)[0].notes)


def test_a_key_that_old_versions_lack_is_skipped(ctx, monkeypatch):
    """Setting it would fail and undo the whole theme."""
    remember(ctx, color_scheme="'default'")
    monkeypatch.setattr(ctx, "sandbox", False)
    stage = Stage(ctx)
    GTK.render(DARK, stage)
    assert [s.key.split()[-1] for s in stage.setting_changes()] == ["color-scheme"]


# ---- settings.ini
def test_settings_ini_is_not_created(home, ctx):
    cursor_theme(home, "Capitaine")
    put(home / ".config/gtk-4.0/settings.ini", "")
    apply(CURSOR, DARK.with_values({"cursor.theme": "Capitaine", "cursor.size": 30}), ctx)
    assert not (home / ".config/gtk-3.0/settings.ini").exists()
    assert (home / ".config/gtk-4.0/settings.ini").read_text() == ""


def test_several_targets_share_settings_ini(home, ctx, fonts):
    cursor_theme(home, "Capitaine")
    icon_theme(home, "Papirus")
    original = "[Settings]\ngtk-cursor-theme-name = Old\ngtk-enable-animations=1\n"
    path = put(home / ".config/gtk-3.0/settings.ini", original)
    theme = DARK.with_values({"cursor.theme": "Capitaine", "cursor.size": 30, "icons.theme": "Papirus", "fonts.ui": "Inter"})
    for target in (GTK, CURSOR, ICONS, FONTS):
        apply(target, theme, ctx)
    values = dict(ini(path)["Settings"])
    assert values == {"gtk-cursor-theme-name": "Capitaine", "gtk-cursor-theme-size": "30", "gtk-icon-theme-name": "Papirus",
                      "gtk-font-name": "Inter 11", "gtk-enable-animations": "1", "gtk-application-prefer-dark-theme": "true"}
    apply(CURSOR, DARK, ctx)
    assert ini(path)["Settings"]["gtk-cursor-theme-name"] == "Old", "a theme without a cursor gives yours back"
    for target in (ICONS, GTK, FONTS, CURSOR):
        apply(target, None, ctx, eject=True)
    assert path.read_text().rstrip("\n") == original.rstrip("\n")


# ---- cursor, icons
def test_cursor(home, ctx):
    cursor_theme(home, "Capitaine")
    index = put(home / ".local/share/icons/default/index.theme", "[Icon Theme]\nInherits=Adwaita\n")
    theme = DARK.with_values({"cursor.theme": "Capitaine", "cursor.size": 30})
    _, now = apply(CURSOR, theme, ctx)
    assert (now["cursor-theme"], now["cursor-size"]) == ("'Capitaine'", "30")
    assert re.findall(r"^Inherits=(.*)", index.read_text(), re.M) == ["Capitaine", "Adwaita"], "libXcursor takes the first"
    assert not CURSOR.check(theme, Stage(ctx))
    apply(CURSOR, None, ctx, eject=True)
    assert index.read_text() == "[Icon Theme]\nInherits=Adwaita\n"


def test_a_default_cursor_that_is_a_theme_itself(home, ctx):
    cursor_theme(home, "Capitaine")
    cursor_theme(home, "Other")
    (home / ".local/share/icons/default").symlink_to("Other")
    stage, _ = apply(CURSOR, DARK.with_values({"cursor.theme": "Capitaine"}), ctx)
    assert not (home / ".local/share/icons/Other/index.theme").exists() and "of its own" in stage.notes[0]


@pytest.mark.parametrize("target, key, word", [(CURSOR, "cursor.theme", "cursor theme"), (ICONS, "icons.theme", "icon theme"),
                                               (FONTS, "fonts.ui", "font"), (FONTS, "fonts.mono", "font")])
def test_what_is_not_installed_is_left_alone(home, ctx, fonts, target, key, word):
    cursor_theme(home, "Capitaine")
    icon_theme(home, "Capitaine")
    theme = DARK.with_values({key: "Capitain"})
    stage, now = apply(target, theme, ctx)
    problem, = target.check(theme, stage)
    assert not problem.fatal and f"the {word} 'Capitain' is not installed" in problem.message
    assert not now and not stage.file_changes()
    assert target is FONTS or "Capitaine" in problem.hint


# ---- fonts
def test_fonts_keep_what_the_theme_does_not_say(ctx, fonts):
    remember(ctx, font_name="'Cantarell Bold 12.5'", monospace_font_name="'Old Mono, 9'")
    _, now = apply(FONTS, DARK.with_values({"fonts.ui": "Inter", "fonts.mono_size": 13}), ctx)
    assert now == {"font-name": "'Inter 12.5'", "document-font-name": "'Inter 11'", "monospace-font-name": "'Old Mono 13'"}
    _, now = apply(FONTS, DARK.with_values({"fonts.ui_size": 10, "fonts.mono": "Some Mono"}), ctx)
    assert now == {"font-name": "'Inter 10'", "document-font-name": "'Inter 10'", "monospace-font-name": "'Some Mono 13'"}


def test_a_font_name_that_ends_in_a_number(ctx, monkeypatch):
    monkeypatch.setattr(gtk, "font_installed", lambda ctx, family: True)
    _, now = apply(FONTS, DARK.with_values({"fonts.ui": "Source Sans 3"}), ctx)
    assert now["font-name"] == "'Source Sans 3 11'"
    assert not apply(FONTS, DARK.with_values({"fonts.ui": "Source Sans 3"}), ctx)[0].setting_changes()


# ---- Qt
def test_qt(home, ctx, installed):
    installed("qt6ct")
    own = "[Appearance]\ncolor_scheme_path=/x.conf\ncustom_palette=false\nstyle=Fusion\n\n[Fonts]\nfixed=1\n"
    conf = put(home / ".config/qt6ct/qt6ct.conf", own)
    apply(QT, DARK, ctx)
    scheme = home / ".config/qt6ct/colors/onigiri.conf"
    assert dict(ini(conf)["Appearance"]) == {"color_scheme_path": str(scheme), "custom_palette": "true", "style": "Fusion"}
    for row in ini(scheme)["ColorScheme"].values():
        assert len(row.split(", ")) == 22 and all(re.fullmatch("#ff[0-9a-f]{6}", x) for x in row.split(", "))
    assert not (home / ".config/qt5ct").exists()
    apply(QT, None, ctx, eject=True)
    assert conf.read_text() == own and not scheme.exists()


def test_qt6ct_saved_its_settings_since(home, ctx, installed):
    """It drops comments, and with them our marks."""
    installed("qt6ct")
    apply(QT, DARK, ctx)
    scheme = home / ".config/qt6ct/colors/onigiri.conf"
    saved = f"[Appearance]\ncolor_scheme_path={scheme}\ncustom_palette=true\nstyle=Fusion\n"
    conf = put(home / ".config/qt6ct/qt6ct.conf", saved)
    apply(QT, None, ctx, eject=True)
    assert conf.read_text() == "[Appearance]\ncustom_palette=false\nstyle=Fusion\n"


def test_kde_colors_only_where_they_are_used(home, ctx, installed):
    installed()
    path = put(home / ".config/kdeglobals", "[General]\nTerminalApplication=kitty\n")
    assert QT.detect(ctx) and not apply(QT, DARK, ctx)[0].file_changes()
    own = "[Colors:Window]\nBackgroundNormal=1,2,3\n\n[General]\nTerminalApplication=kitty\n"
    path.write_text(own)
    assert QT.detect(ctx) is None
    apply(QT, DARK, ctx)
    values = ini(path)
    assert values["Colors:Window"]["BackgroundNormal"] == "16,16,20" and values["General"]["TerminalApplication"] == "kitty"
    assert all(re.fullmatch(r"\d+,\d+,\d+", v) for name in values.sections() if name.startswith("Colors:")
               for v in values[name].values())
    apply(QT, None, ctx, eject=True)
    assert path.read_text() == own


def test_kde_colors_for_windows_without_focus(home, ctx, installed):
    """KDE keeps the title bars of these in a group of their own, which would stay in the old colours."""
    installed()
    path = put(home / ".config/kdeglobals", "[Colors:Header]\nBackgroundNormal=1,2,3\n\n"
               "[Colors:Header][Inactive]\nBackgroundNormal=1,2,3\n")
    apply(QT, DARK, ctx)
    values = ini(path)
    assert values["Colors:Header][Inactive"]["BackgroundNormal"] == values["Colors:Header"]["BackgroundNormal"] == "16,16,20"


def test_kde_colors_are_left_to_noctalia(home, ctx, installed):
    own = "[Colors:Window]\nBackgroundNormal=1,2,3\n"
    path = put(home / ".config/kdeglobals", own)
    installed("noctalia")
    apply(QT, DARK, ctx)
    assert "onigiri" in path.read_text()
    put(home / ".config/noctalia/settings.toml", '[theme.templates]\nbuiltin_ids = ["kcolorscheme"]\n')
    assert "Noctalia colours KDE apps itself" in QT.detect(ctx)
    installed("noctalia", "qt6ct")  # the other half of this target goes on
    assert QT.detect(ctx) is None
    apply(QT, DARK, ctx)
    assert path.read_text() == own and (home / ".config/qt6ct/colors/onigiri.conf").exists()


def test_qt_follows_gtk(ctx, installed, monkeypatch):
    installed()
    monkeypatch.setenv("QT_QPA_PLATFORMTHEME", "gtk3")
    assert "follow GTK" in QT.detect(ctx)


def test_files_outlives_its_window(ctx, installed):
    installed("gsettings")
    assert not gtk.Gtk().reload(ctx, [], [])
    installed("gsettings", "nautilus")
    assert "nautilus -q" in gtk.Gtk().reload(ctx, [], [])[0]
