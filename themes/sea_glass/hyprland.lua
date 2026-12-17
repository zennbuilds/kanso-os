-- Sea Glass (dark) — frosted coastal glass geometry with balanced shadow and clean squircle corners

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(77dfbfdd)", "rgba(62cbd2dd)", "rgba(93b6efdd)" }, ["angle"] = 35.0 }, ["inactive_border"] = "rgba(335b5f99)" } }, ["decoration"] = { ["rounding"] = 20, ["rounding_power"] = 3, ["active_opacity"] = 1.0, ["inactive_opacity"] = 0.98, ["shadow"] = { ["enabled"] = true, ["range"] = 22, ["render_power"] = 3, ["color"] = "rgba(091c1e55)", ["color_inactive"] = "rgba(091c1e2e)", ["offset"] = "0 6" }, ["blur"] = { ["enabled"] = true, ["size"] = 7, ["passes"] = 3, ["vibrancy"] = 0.14, ["brightness"] = 1.00, ["contrast"] = 0.90, ["noise"] = 0.025 } } })

hl.layer_rule({ ["match"] = { ["namespace"] = "^glass-.*$" }, ["blur"] = true, ["ignore_alpha"] = 0.05, ["name"] = "kanso-theme-0" })
