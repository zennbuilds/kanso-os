-- Converted from the legacy Hyprland theme.

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(2567aeff)", "rgba(38bdf8ff)" }, ["angle"] = 45.0 }, ["inactive_border"] = "rgba(d6e3f3ff)" } }, ["decoration"] = { ["shadow"] = { ["enabled"] = true, ["range"] = 12, ["render_power"] = 3, ["color"] = "rgba(21324d2b)" }, ["rounding"] = 10, ["rounding_power"] = 3, ["active_opacity"] = 1.0, ["inactive_opacity"] = 1.0, ["blur"] = { ["enabled"] = true } } })

hl.layer_rule({ ["match"] = { ["namespace"] = "^glass-.*$" }, ["blur"] = true, ["ignore_alpha"] = 0.05, ["name"] = "kanso-theme-0" })
