-- Moonlit cobalt borders with a soft silver-blue highlight.
hl.config({
    general = {
        border_size = 2,
        col = {
            active_border = {
                colors = { "rgba(627ebdb8)", "rgba(789ee9e8)", "rgba(b7d0fff7)", "rgba(f2f6ffff)", "rgba(c5dbfffa)", "rgba(82acf0eb)", "rgba(526faebd)" },
                angle = 210.0,
            },
            inactive_border = { colors = { "rgba(43577984)", "rgba(5c76a799)", "rgba(37486c82)" }, angle = 210.0 },
        },
    },
    decoration = {
        rounding = 24,
        rounding_power = 3,
        shadow = { enabled = true, range = 15, render_power = 3, color = "rgba(789ffe1f)", color_inactive = "rgba(060e2528)" },
    },
})

hl.animation({ leaf = "border", enabled = true, speed = 4.5, bezier = "easeOutQuint" })
hl.animation({ leaf = "borderangle", enabled = true, speed = 30.0, bezier = "easeOutQuint", style = "once" })
