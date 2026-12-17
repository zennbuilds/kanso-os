-- A dense ink contour with a narrow warm edge.
hl.config({
    general = {
        border_size = 3,
        col = {
            active_border = "rgb(111918)",
            inactive_border = "rgb(3a4642)",
        },
    },
    decoration = {
        rounding = 27,
        rounding_power = 2.2,
        shadow = {
            enabled = true,
            sharp = true,
            range = 2,
            color = "rgba(8a715cab)",
            color_inactive = "rgba(887b6c82)",
        },
    },
})
