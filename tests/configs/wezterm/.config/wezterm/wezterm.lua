-- Harbour
local wezterm = require 'wezterm'
local act = wezterm.action
local config = wezterm.config_builder()

config.color_scheme = 'Nord (Gogh)'
config.font = wezterm.font_with_fallback { 'JetBrains Mono', 'Noto Color Emoji' }
config.font_size = 12.0
config.default_cursor_style = 'BlinkingBar'
config.hide_tab_bar_if_only_one_tab = true
config.window_padding = { left = 12, right = 12, top = 8, bottom = 8 }

config.keys = {
  { key = 'Enter', mods = 'CTRL|SHIFT', action = act.SplitHorizontal { domain = 'CurrentPaneDomain' } },
}

wezterm.on('format-tab-title', function(tab)
  return ' ' .. tab.active_pane.title .. ' '
end)

return config
