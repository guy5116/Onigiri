#!/bin/bash
# Install Onigiri for yourself. No root needed, nothing outside your home folder is touched.
#   ./install.sh               install or update
#   ./install.sh --uninstall   remove the program (themes and backups stay)
#
# It copies the program to ~/.local/share/onigiri/app and puts a small starter in ~/.local/bin.
# The boot menu and splash need one extra step with sudo, on purpose separate: packaging/install-boot-helper
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
[ "$EUID" != 0 ] || { echo "Run this as yourself, not with sudo." >&2; exit 1; }
data=${XDG_DATA_HOME:-$HOME/.local/share}
app=$data/onigiri/app
bin=$HOME/.local/bin/onigiri
desktop=$data/applications/io.github.guy5116.onigiri.desktop
icon=$data/icons/hicolor/scalable/apps/io.github.guy5116.onigiri.svg
completions=${XDG_CONFIG_HOME:-$HOME/.config}/fish/completions/onigiri.fish

ours() { [ -f "$bin" ] && grep -qx '# starts onigiri; installed by install.sh' "$bin"; }

if [ "${1:-}" = --uninstall ]; then
  if ours; then
    status=$("$bin" status 2>&1 || true)
    if ! grep -q '^Theme  *none yet' <<< "$status" || grep -q '^! ' <<< "$status"; then  # if in doubt, ask
      echo "Onigiri is still part of your configs. Remove it from them first with: onigiri eject"
      read -rp "Uninstall the program anyway? [y/N] " answer; [[ $answer == [yY]* ]] || exit 1
    fi
    rm -f "$bin"
  fi
  rm -rf "${app:?}"; rm -f "$desktop" "$icon" "$completions"
  echo "Onigiri is uninstalled. Your themes (~/.config/onigiri) and backups ($data/onigiri/backups) are still there."
  exit 0
fi
[ $# = 0 ] || { echo "usage: ./install.sh [--uninstall]" >&2; exit 1; }

python3 -P -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Onigiri needs Python 3.11 or newer." >&2; exit 1; }
if [ -e "$bin" ] && ! ours; then echo "$bin already exists and is something else." >&2; exit 1; fi

rm -rf "${app:?}.new"; mkdir -p "$app.new" "$(dirname "$bin")" "$(dirname "$desktop")" "$(dirname "$icon")"
cp -r "$here/onigiri" "$here/packaging" "$here/docs" "$app.new/"
find "$app.new" -name __pycache__ -type d -prune -exec rm -rf {} +
# A script of its own instead of `python3 -m onigiri`, which would also load modules from the folder you happen to be in
printf '%s\n' 'import sys' 'from onigiri.cli import main' 'sys.exit(main())' > "$app.new/run.py"
python3 -P -m compileall -q "$app.new/onigiri"
rm -rf "${app:?}.old"; [ ! -d "$app" ] || mv "$app" "$app.old"
mv "$app.new" "$app"; rm -rf "${app:?}.old"

single=${app//"'"/"'\\''"}
printf '%s\n' '#!/bin/sh' '# starts onigiri; installed by install.sh' "exec python3 '$single/run.py' \"\$@\"" > "$bin.tmp"
chmod 755 "$bin.tmp"; mv "$bin.tmp" "$bin"
# in Exec= a path has to be quoted twice: for the file, and for whoever splits it into words
python3 -P - "$bin" "$here/packaging/io.github.guy5116.onigiri.desktop" "$desktop" <<'PYTHON'
import re, sys
program, source, target = sys.argv[1:]
quoted = '"' + re.sub(r'([\\"`$])', r"\\\1", program).replace("\\", "\\\\").replace("%", "%%") + '"'
with open(source) as a, open(target, "w") as b:
    b.write(a.read().replace("Exec=onigiri", "Exec=" + quoted))
PYTHON
[ ! -f "$here/packaging/onigiri.svg" ] || cp "$here/packaging/onigiri.svg" "$icon"
if command -v fish >/dev/null; then mkdir -p "$(dirname "$completions")"; "$bin" completions fish > "$completions"; fi

echo "Onigiri is installed. Nothing on your desktop has changed yet."
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH to start it by name.";; esac
python3 -P -c 'import PIL' 2>/dev/null || echo "For colours from pictures: sudo pacman -S python-pillow"
python3 -P -c 'import gi; gi.require_version("Adw", "1"); from gi.repository import Adw; Adw.ToggleGroup' 2>/dev/null ||
  echo "For the window, libadwaita 1.7 or newer: sudo pacman -S python-gobject gtk4 libadwaita"
echo "Start with: onigiri      or: onigiri list"
