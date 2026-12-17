-- Sunlit cobalt borders with an alabaster highlight.
hl.config({
    general = {
        border_size = 2,
        col = {
            active_border = {
                colors = { "rgba(5b84d7da)", "rgba(9bbcf7ee)", "rgba(e2eeffff)", "rgba(ffffffff)", "rgba(dceaffff)", "rgba(8ab6f9f4)", "rgba(567ecdde)" },
                angle = 205.0,
            },
            inactive_border = { colors = { "rgba(b2c8edb0)", "rgba(e9f0ffd8)", "rgba(c0d3f5b6)" }, angle = 205.0 },
        },
    },
    decoration = {
        rounding = 24,
        rounding_power = 3,
        shadow = { enabled = true, range = 14, render_power = 3, color = "rgba(2657b61e)", color_inactive = "rgba(2c478613)" },
    },
})

hl.animation({ leaf = "border", enabled = true, speed = 4.5, bezier = "easeOutQuint" })
hl.animation({ leaf = "borderangle", enabled = true, speed = 30.0, bezier = "easeOutQuint", style = "once" })
