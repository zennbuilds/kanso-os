-- Dot Spectrum (light) — mineral paper geometry with pastel-ink active border and clean slide motion

hl.config({ ["general"] = { ["border_size"] = 2, ["col"] = { ["active_border"] = { ["colors"] = { "rgba(6748c7ee)", "rgba(2b61b8ee)", "rgba(1c7252ee)", "rgba(8d6200ee)", "rgba(c43e52ee)" }, ["angle"] = 45.0 }, ["inactive_border"] = "rgba(cfd3e0cc)" } }, ["decoration"] = { ["rounding"] = 20, ["rounding_power"] = 3, ["shadow"] = { ["enabled"] = true, ["range"] = 10, ["render_power"] = 3, ["color"] = "rgba(14151c1c)" } } })

hl.curve("dotSlide", { ["type"] = "bezier", ["points"] = { { 0.16, 1.0 }, { 0.30, 1.0 } } })
hl.curve("dotSlideOut", { ["type"] = "bezier", ["points"] = { { 0.40, 0.0 }, { 0.20, 1.0 } } })

hl.animation({ ["leaf"] = "border", ["enabled"] = true, ["speed"] = 4.5, ["bezier"] = "dotSlide" })
hl.animation({ ["leaf"] = "borderangle", ["enabled"] = true, ["speed"] = 28.0, ["bezier"] = "dotSlide", ["style"] = "once" })
hl.animation({ ["leaf"] = "windows", ["enabled"] = true, ["speed"] = 3.2, ["bezier"] = "dotSlide", ["style"] = "slide" })
hl.animation({ ["leaf"] = "windowsIn", ["enabled"] = true, ["speed"] = 3.2, ["bezier"] = "dotSlide", ["style"] = "slide" })
hl.animation({ ["leaf"] = "windowsOut", ["enabled"] = true, ["speed"] = 2.4, ["bezier"] = "dotSlideOut", ["style"] = "slide" })
hl.animation({ ["leaf"] = "windowsMove", ["enabled"] = true, ["speed"] = 3.0, ["bezier"] = "dotSlide" })
hl.animation({ ["leaf"] = "layersIn", ["enabled"] = true, ["speed"] = 2.8, ["bezier"] = "dotSlide", ["style"] = "slide" })
hl.animation({ ["leaf"] = "layersOut", ["enabled"] = true, ["speed"] = 2.2, ["bezier"] = "dotSlideOut", ["style"] = "slide" })
hl.animation({ ["leaf"] = "fadeLayersIn", ["enabled"] = true, ["speed"] = 2.4, ["bezier"] = "dotSlide" })
hl.animation({ ["leaf"] = "fadeLayersOut", ["enabled"] = true, ["speed"] = 2.0, ["bezier"] = "dotSlideOut" })
hl.animation({ ["leaf"] = "workspaces", ["enabled"] = true, ["speed"] = 2.8, ["bezier"] = "dotSlide", ["style"] = "slide" })
hl.animation({ ["leaf"] = "specialWorkspace", ["enabled"] = true, ["speed"] = 2.8, ["bezier"] = "dotSlide", ["style"] = "slidevert" })

hl.window_rule({ ["name"] = "kanso-dot-pickers-slide", ["match"] = { ["class"] = "^(org\\.kanso_os\\.(PowerMenu|AppLauncher|ThemePicker|ClipboardPicker|WallpaperPicker))$" }, ["animation"] = "windowsIn, 1, 3.2, dotSlide, slide" })
