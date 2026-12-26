source /usr/share/some-distro/config.fish 2>/dev/null

# ── my evening colours ──
if status is-interactive
    fish_config theme choose "Rosé Pine"
    abbr -a gs git status
end

set -gx BAT_THEME Dracula
set -gx FZF_DEFAULT_OPTS "\
--color=fg:#908caa,hl:#ebbcba,fg+:#e0def4:bold \
--prompt='❯ ' --border=rounded --layout=reverse"

set -l rose '38;2;235;188;186'
set -gx LS_COLORS "di=1;97:*.png=$rose"

function mkcd --description 'make a folder and go there'
    mkdir -p $argv[1]; and cd $argv[1]
end
# last line, without a line break at the end