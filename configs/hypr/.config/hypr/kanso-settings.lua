-- Managed by Kanso OS Settings. Restore defaults from Settings, or edit preferences.json.
hl.config({ ["animations.enabled"] = true, ["input.accel_profile"] = "flat", ["input.kb_layout"] = "de", ["input.left_handed"] = false, ["input.repeat_delay"] = 250, ["input.repeat_rate"] = 25, ["input.sensitivity"] = 0.5, ["input.touchpad.disable_while_typing"] = true, ["input.touchpad.natural_scroll"] = true, ["input.touchpad.scroll_factor"] = 0.8, ["input.touchpad.tap_to_click"] = true })
hl.monitor({ ["output"] = "eDP-1", ["mode"] = "1920x1080@60.00", ["position"] = "auto-down", ["scale"] = 1.0, ["disabled"] = false, ["transform"] = 0 })
hl.layer_rule({ ["name"] = "kanso-shell-blur", ["match"] = { ["namespace"] = "^(glass-.*|kanso-speech-hud)$" }, ["blur"] = true, ["ignore_alpha"] = 0.05 })
hl.layer_rule({ ["name"] = "kanso-shell-popup-anim", ["match"] = { ["namespace"] = "^glass-(?!bar-|notification$).*$" }, ["no_anim"] = true })
hl.layer_rule({ ["name"] = "kanso-bar-position", ["match"] = { ["namespace"] = "^(glass-bar-(pills|continuous)|kanso-bar-drag)$" }, ["no_anim"] = true })
hl.config({ ["decoration.blur.enabled"] = true })
hl.config({ ["decoration.blur.size"] = 6 })
hl.config({ ["decoration.dim_inactive"] = false, ["decoration.dim_strength"] = 0.5 })
