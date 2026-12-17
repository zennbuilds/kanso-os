-- Converted from the legacy Hyprland theme.

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(1c385ecc)", "rgba(1c385ecc)", "rgba(1c385ecc)", "rgba(1c385ecc)", "rgba(1c385ecc)", "rgba(2b6cb0d9)", "rgba(63b3edeb)", "rgba(90e0efff)", "rgba(ffffffff)", "rgba(90e0efff)" }, ["angle"] = 205.0 }, ["inactive_border"] = { ["colors"] = { "rgba(132845aa)", "rgba(1c385ecc)", "rgba(0a192caa)" }, ["angle"] = 215.0 } } }, ["decoration"] = { ["rounding"] = 24, ["rounding_power"] = 3, ["shadow"] = { ["enabled"] = true, ["range"] = 20, ["render_power"] = 3, ["color"] = "rgba(031b4038)" } } })

hl.animation({ ["leaf"] = "border", ["enabled"] = true, ["speed"] = 4.5, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "borderangle", ["enabled"] = true, ["speed"] = 30.0, ["bezier"] = "easeOutQuint", ["style"] = "once" })
