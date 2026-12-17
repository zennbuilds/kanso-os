-- Converted from the legacy Hyprland theme.

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(0077b6cc)", "rgba(0077b6cc)", "rgba(0077b6cc)", "rgba(0077b6cc)", "rgba(0077b6cc)", "rgba(0284c7e6)", "rgba(38bdf8eb)", "rgba(bae6fdff)", "rgba(ffffffff)", "rgba(bae6fdff)" }, ["angle"] = 205.0 }, ["inactive_border"] = { ["colors"] = { "rgba(cfe4f5aa)", "rgba(e2effacc)", "rgba(b9daf0aa)" }, ["angle"] = 215.0 } } }, ["decoration"] = { ["rounding"] = 24, ["rounding_power"] = 3, ["shadow"] = { ["enabled"] = true, ["range"] = 20, ["render_power"] = 3, ["color"] = "rgba(031b4038)" } } })

hl.animation({ ["leaf"] = "border", ["enabled"] = true, ["speed"] = 4.5, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "borderangle", ["enabled"] = true, ["speed"] = 30.0, ["bezier"] = "easeOutQuint", ["style"] = "once" })
