-- Sea Glass (light) — sunlit frosted coastal glass with balanced shadow and clean squircle corners

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(79c4a4ee)", "rgba(79cdddee)", "rgba(e9cf86ee)" }, ["angle"] = 35.0 }, ["inactive_border"] = "rgba(9dbeb588)" } }, ["decoration"] = { ["rounding"] = 20, ["rounding_power"] = 3, ["active_opacity"] = 1.0, ["inactive_opacity"] = 0.98, ["shadow"] = { ["enabled"] = true, ["range"] = 22, ["render_power"] = 3, ["color"] = "rgba(153a3b38)", ["color_inactive"] = "rgba(153a3b1e)", ["offset"] = "0 6" }, ["blur"] = { ["enabled"] = true, ["size"] = 7, ["passes"] = 3, ["vibrancy"] = 0.14, ["brightness"] = 1.02, ["contrast"] = 0.90, ["noise"] = 0.022 } } })

hl.layer_rule({ ["match"] = { ["namespace"] = "^glass-.*$" }, ["blur"] = true, ["ignore_alpha"] = 0.05, ["name"] = "kanso-theme-0" })
