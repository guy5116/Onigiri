function fastfetch --wraps fastfetch --description 'with a picture inside kitty'
    # command fastfetch --config old
    if set -q KITTY_WINDOW_ID
        and not string match -qr -- '^(-c|--config|--gen-config)' $argv
        command fastfetch --config inside-kitty $argv
    else
        command fastfetch $argv
    end
end
