-- Converted from the legacy Hyprland theme.

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(00648bcc)", "rgba(00648bcc)", "rgba(00648bcc)", "rgba(00648bcc)", "rgba(00648bcc)", "rgba(1282bde6)", "rgba(42b5f0eb)", "rgba(71e9ffff)", "rgba(ffffffff)", "rgba(71e9ffff)" }, ["angle"] = 205.0 }, ["inactive_border"] = { ["colors"] = { "rgba(99c2d6aa)", "rgba(b8ddefcc)", "rgba(8aaec2aa)" }, ["angle"] = 215.0 } } }, ["decoration"] = { ["rounding"] = 24, ["rounding_power"] = 3, ["shadow"] = { ["enabled"] = true, ["range"] = 20, ["render_power"] = 3, ["color"] = "rgba(031b4038)" } } })

hl.animation({ ["leaf"] = "border", ["enabled"] = true, ["speed"] = 4.5, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "borderangle", ["enabled"] = true, ["speed"] = 30.0, ["bezier"] = "easeOutQuint", ["style"] = "once" })
