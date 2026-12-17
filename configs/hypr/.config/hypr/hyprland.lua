-- Native Hyprland configuration. User shortcuts are edited by Settings.
local home = os.getenv("HOME")
hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1 })
hl.monitor({ output = "eDP-1", mode = "preferred", position = "auto", scale = 1 })
hl.monitor({ output = "HDMI-A-1", mode = "1920x1080@144", position = "auto", scale = 1 })
local bin = home .. "/.local/bin"
local path = os.getenv("PATH") or ""
if path:sub(1, #bin + 1) ~= bin .. ":" then hl.env("PATH", bin .. ":" .. path) end
hl.env("PYTHONPATH", home .. "/.local/lib/python3.14/site-packages")
hl.env("KANSO_TERMINAL", "kitty")
hl.env("HYPRCURSOR_THEME", "rose-pine-hyprcursor")
hl.env("XCURSOR_SIZE", "38")
hl.env("HYPRCURSOR_SIZE", "38")
hl.env("QT_QPA_PLATFORMTHEME", "qt6ct")
hl.env("MOZ_ENABLE_WAYLAND", "1")
do
    local function file_exists(path)
        local f = io.open(path, "r")
        if f then f:close(); return true end
        return false
    end
    if not os.getenv("LIBVA_DRIVER_NAME") then
        local va_driver = nil
        for i = 0, 3 do
            local vf = io.open("/sys/class/drm/card" .. i .. "/device/vendor", "r")
            if vf then
                local vendor = (vf:read("*l") or ""):lower()
                vf:close()
                if vendor == "0x8086" and file_exists("/usr/lib/dri/iHD_drv_video.so") then
                    va_driver = "iHD"
                    break
                elseif vendor == "0x1002" and file_exists("/usr/lib/dri/radeonsi_drv_video.so") then
                    va_driver = "radeonsi"
                    break
                elseif vendor == "0x10de" and file_exists("/usr/lib/dri/nvidia_drv_video.so") then
                    va_driver = "nvidia"
                    break
                end
            end
        end
        if va_driver then
            hl.env("LIBVA_DRIVER_NAME", va_driver)
        end
    end
end
hl.config({ general = { gaps_in = 5, gaps_out = 10, resize_on_border = true, allow_tearing = false, layout = "dwindle" }, decoration = { blur = { enabled = false, size = 3, passes = 3, ignore_opacity = true, xray = false, new_optimizations = true } }, animations = { enabled = true } })
hl.curve("easeOutQuint", { ["type"] = "bezier", ["points"] = { { 0.23, 1.0 }, { 0.32, 1.0 } } })
hl.curve("easeInOutCubic", { ["type"] = "bezier", ["points"] = { { 0.65, 0.05 }, { 0.36, 1.0 } } })
hl.curve("linear", { ["type"] = "bezier", ["points"] = { { 0.0, 0.0 }, { 1.0, 1.0 } } })
hl.curve("almostLinear", { ["type"] = "bezier", ["points"] = { { 0.5, 0.5 }, { 0.75, 1.0 } } })
hl.curve("quick", { ["type"] = "bezier", ["points"] = { { 0.15, 0.0 }, { 0.1, 1.0 } } })
hl.curve("swoosh", { ["type"] = "bezier", ["points"] = { { 0.16, 1.0 }, { 0.3, 1.0 } } })
hl.animation({ ["leaf"] = "global", ["enabled"] = true, ["speed"] = 10.0, ["bezier"] = "default" })
hl.animation({ ["leaf"] = "border", ["enabled"] = true, ["speed"] = 5.39, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "windows", ["enabled"] = true, ["speed"] = 4.79, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "windowsIn", ["enabled"] = true, ["speed"] = 4.1, ["bezier"] = "easeOutQuint", ["style"] = "popin 87%" })
hl.animation({ ["leaf"] = "windowsOut", ["enabled"] = true, ["speed"] = 1.49, ["bezier"] = "linear", ["style"] = "popin 87%" })
hl.animation({ ["leaf"] = "fadeIn", ["enabled"] = true, ["speed"] = 1.73, ["bezier"] = "almostLinear" })
hl.animation({ ["leaf"] = "fadeOut", ["enabled"] = true, ["speed"] = 1.46, ["bezier"] = "almostLinear" })
hl.animation({ ["leaf"] = "fade", ["enabled"] = true, ["speed"] = 3.03, ["bezier"] = "quick" })
hl.animation({ ["leaf"] = "layers", ["enabled"] = true, ["speed"] = 3.81, ["bezier"] = "easeOutQuint" })
hl.animation({ ["leaf"] = "layersIn", ["enabled"] = true, ["speed"] = 1.1, ["bezier"] = "almostLinear", ["style"] = "fade" })
hl.animation({ ["leaf"] = "layersOut", ["enabled"] = true, ["speed"] = 0.9, ["bezier"] = "almostLinear", ["style"] = "fade" })
hl.animation({ ["leaf"] = "fadeLayersIn", ["enabled"] = true, ["speed"] = 1.79, ["bezier"] = "almostLinear" })
hl.animation({ ["leaf"] = "fadeLayersOut", ["enabled"] = true, ["speed"] = 1.39, ["bezier"] = "almostLinear" })
hl.animation({ ["leaf"] = "workspaces", ["enabled"] = true, ["speed"] = 1.94, ["bezier"] = "swoosh", ["style"] = "slide" })
-- Keep window motion shared across themes while letting Hyprland own geometry
-- and input throughout each spring. Opening is a little softer and wider;
-- closing settles with less overshoot and a slower return. Themes that define
-- their own motion curves (such as Dot's clean slides) override these below.
hl.curve("kansoWindowMove", { type = "spring", mass = 1, stiffness = 600, dampening = 34 })
hl.curve("kansoWindowOpen", { type = "spring", mass = 1, stiffness = 280, dampening = 18 })
hl.curve("kansoWindowClose", { type = "spring", mass = 1, stiffness = 400, dampening = 26 })
hl.curve("kansoLayerOpen", { type = "spring", mass = 1, stiffness = 420, dampening = 26 })
hl.curve("kansoLayerClose", { type = "spring", mass = 1, stiffness = 500, dampening = 32 })
hl.curve("kansoWorkspaceMotion", { type = "spring", mass = 1, stiffness = 310, dampening = 28.5 })
hl.animation({ leaf = "windows", enabled = true, speed = 3.6, spring = "kansoWindowMove" })
hl.animation({ leaf = "windowsIn", enabled = true, speed = 4.2, spring = "kansoWindowOpen", style = "popin 88%" })
hl.animation({ leaf = "windowsOut", enabled = true, speed = 2.1, spring = "kansoWindowClose", style = "popin 88%" })
hl.animation({ leaf = "windowsMove", enabled = true, speed = 3.6, spring = "kansoWindowMove" })
hl.animation({ leaf = "layersIn", enabled = true, speed = 3.8, spring = "kansoLayerOpen", style = "popin 92%" })
hl.animation({ leaf = "layersOut", enabled = true, speed = 2.6, spring = "kansoLayerClose", style = "popin 94%" })
hl.animation({ leaf = "fadeLayersIn", enabled = true, speed = 3.2, spring = "kansoLayerOpen" })
hl.animation({ leaf = "fadeLayersOut", enabled = true, speed = 2.4, spring = "kansoLayerClose" })
hl.animation({ leaf = "workspaces", enabled = true, speed = 3.5, spring = "kansoWorkspaceMotion", style = "slide" })
hl.config({ master = { new_status = "master" }, misc = { force_default_wallpaper = 0, disable_hyprland_logo = true }, input = { kb_layout = "de", kb_variant = "", kb_model = "", kb_options = "", kb_rules = "", repeat_delay = 250, follow_mouse = 1, sensitivity = 0.5, accel_profile = "flat", touchpad = { natural_scroll = true, scroll_factor = 0.8 } } })
-- Switch workspaces with a three-finger horizontal touchpad swipe.
hl.gesture({ fingers = 3, direction = "horizontal", action = "workspace" })
hl.device({ name = "epic-mouse-v1", sensitivity = -0.5 })
-- Practice the same editable bindings while the Welcome exercise has focus.
local function kanso_welcome_shortcut(action, practice)
    return function()
        local window = hl.get_active_window()
        if window and window.class == "org.kanso_os.Welcome" and window.title == "Feel the keys — Welcome to Kanso OS" then
            hl.dispatch(hl.dsp.exec_cmd("gapplication action org.kanso_os.Welcome practice-shortcut \"'" .. practice .. "'\""))
        end
        hl.dispatch(action)
    end
end
-- An occupied workspace stays on its display. Empty workspaces can be reused
-- from the currently focused output, even while visible on the other output.
local function kanso_focus_workspace(id)
    return function()
        local workspace = hl.get_workspace(id)
        local monitor = hl.get_active_monitor()
        if workspace and monitor and workspace.monitor and workspace.monitor.name ~= monitor.name
                and workspace.windows == 0 and not workspace.is_persistent then
            hl.dispatch(hl.dsp.workspace.move({ workspace = id, monitor = monitor.name }))
        end
        hl.dispatch(hl.dsp.focus({ workspace = id }))
    end
end

-- Wallpaper groups use `-- Shortcuts: Name`. Put new bindings under a group or Extra.
-- For a custom action, an optional trailing `-- Label` supplies its short wallpaper name.
-- Shortcuts: Open & find
hl.bind("SUPER + SUPER_L", kanso_welcome_shortcut(hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/app_launcher.sh"), "launcher"), { ["description"] = "kanso:fa8d364a6f0f0fc4", ["release"] = true })
hl.bind("SUPER + P", kanso_welcome_shortcut(hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/desktop_menu.sh --commands"), "shortcuts"), { ["description"] = "kanso:145c7aa426e98494" })
hl.bind("SUPER + RETURN", kanso_welcome_shortcut(hl.dsp.exec_cmd("kitty --start-as=normal"), "terminal"), { ["description"] = "kanso:ae5748e4cf49d2ef" })
hl.bind("SUPER + E", hl.dsp.exec_cmd("dolphin"), { ["description"] = "kanso:1d792d68a3503aed" })
hl.bind("SUPER + B", hl.dsp.exec_cmd("zen-browser"), { ["description"] = "kanso:3676c4f0b097e742" })
hl.bind("SUPER + comma", kanso_welcome_shortcut(hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/desktop_menu.sh"), "settings"), { ["description"] = "kanso:044d137eb4fd537d" })
hl.bind("SUPER + S", hl.dsp.exec_cmd("~/.local/share/kanso/source/scripts/theme_picker.sh"), { ["description"] = "kanso:4628eab5b8c34fcf" })
hl.bind("SUPER + W", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/switch_wallpaper.sh"), { ["description"] = "kanso:42d77103afa759d1" })
hl.bind("SUPER + C", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/clipboard_history.sh"), { ["description"] = "kanso:476eb83ee64d4a91" })
hl.bind("SUPER + SHIFT + RETURN", hl.dsp.workspace.toggle_special("scratchpad"), { ["description"] = "kanso:057fba97b3df888d" })
hl.bind("SUPER + SHIFT + RETURN", hl.dsp.exec_cmd("kitty --class kitty-scratchpad"), { ["description"] = "kanso:057fba97b3df888d" })

-- Shortcuts: Windows
hl.bind("SUPER + Q", hl.dsp.window.close(), { ["description"] = "kanso:05cd12a97dddbfb8" })
hl.bind("SUPER + V", hl.dsp.window.float({ action = "toggle" }), { ["description"] = "kanso:bde08cf5b15b523b" })
hl.bind("SUPER + F", hl.dsp.window.float({ action = "toggle" }), { ["description"] = "kanso:5b476b3674682607" })
hl.bind("ALT + F10", hl.dsp.window.fullscreen(), { ["description"] = "kanso:592bcbab3aec0a8e" })
hl.bind("SUPER + left", hl.dsp.focus({ direction = "left" }), { ["description"] = "kanso:895118e6d591901c" })
hl.bind("SUPER + right", hl.dsp.focus({ direction = "right" }), { ["description"] = "kanso:e1ac451e2263f2ef" })
hl.bind("SUPER + up", hl.dsp.focus({ direction = "up" }), { ["description"] = "kanso:3b5ae62f04f13693" })
hl.bind("SUPER + down", hl.dsp.focus({ direction = "down" }), { ["description"] = "kanso:32a84e21504f27c2" })
hl.bind("SUPER + SHIFT + left", hl.dsp.window.move({ direction = "left" }), { ["description"] = "kanso:48d8df4e402ca405" })
hl.bind("SUPER + SHIFT + right", hl.dsp.window.move({ direction = "right" }), { ["description"] = "kanso:f63a350bbd80b8bf" })
hl.bind("SUPER + SHIFT + up", hl.dsp.window.move({ direction = "up" }), { ["description"] = "kanso:ca439de0c2976f24" })
hl.bind("SUPER + SHIFT + down", hl.dsp.window.move({ direction = "down" }), { ["description"] = "kanso:31ec39cad399122b" })
hl.bind("SUPER + CTRL + left", hl.dsp.window.resize({ x = -40, y = 0, relative = true }), { ["description"] = "kanso:9a4e1c2b8f7d3011", ["repeating"] = true })
hl.bind("SUPER + CTRL + right", hl.dsp.window.resize({ x = 40, y = 0, relative = true }), { ["description"] = "kanso:9a4e1c2b8f7d3012", ["repeating"] = true })
hl.bind("SUPER + CTRL + up", hl.dsp.window.resize({ x = 0, y = -40, relative = true }), { ["description"] = "kanso:9a4e1c2b8f7d3013", ["repeating"] = true })
hl.bind("SUPER + CTRL + down", hl.dsp.window.resize({ x = 0, y = 40, relative = true }), { ["description"] = "kanso:9a4e1c2b8f7d3014", ["repeating"] = true })
hl.bind("SUPER + mouse:272", hl.dsp.window.drag(), { ["description"] = "kanso:e7927e835addaa83" })
hl.bind("SUPER + mouse:273", hl.dsp.window.resize(), { ["description"] = "kanso:d5887bd54ea2b07e" })

-- Shortcuts: Workspaces
hl.bind("SUPER + 1", kanso_focus_workspace(1), { ["description"] = "kanso:124238daa64914e1" })
hl.bind("SUPER + 2", kanso_focus_workspace(2), { ["description"] = "kanso:d94395a552bcfcc1" })
hl.bind("SUPER + 3", kanso_focus_workspace(3), { ["description"] = "kanso:54631d8bd12c670a" })
hl.bind("SUPER + 4", kanso_focus_workspace(4), { ["description"] = "kanso:d37bfe09ba384232" })
hl.bind("SUPER + 5", kanso_focus_workspace(5), { ["description"] = "kanso:5f737de19306456b" })
hl.bind("SUPER + 6", kanso_focus_workspace(6), { ["description"] = "kanso:248990e3f44cc473" })
hl.bind("SUPER + 7", kanso_focus_workspace(7), { ["description"] = "kanso:b174c6cc4d70fe16" })
hl.bind("SUPER + 8", kanso_focus_workspace(8), { ["description"] = "kanso:9178f7f142691bb2" })
hl.bind("SUPER + 9", kanso_focus_workspace(9), { ["description"] = "kanso:304b01b418d617ba" })
hl.bind("SUPER + 0", kanso_focus_workspace(10), { ["description"] = "kanso:7b6e453321e5f20a" })
hl.bind("SUPER + SHIFT + 1", hl.dsp.window.move({ workspace = 1 }), { ["description"] = "kanso:7f1767948304bedd" })
hl.bind("SUPER + SHIFT + 2", hl.dsp.window.move({ workspace = 2 }), { ["description"] = "kanso:ea91d5b41ded98bd" })
hl.bind("SUPER + SHIFT + 3", hl.dsp.window.move({ workspace = 3 }), { ["description"] = "kanso:1fdd748c4d679e6b" })
hl.bind("SUPER + SHIFT + 4", hl.dsp.window.move({ workspace = 4 }), { ["description"] = "kanso:4e917946a691b328" })
hl.bind("SUPER + SHIFT + 5", hl.dsp.window.move({ workspace = 5 }), { ["description"] = "kanso:e5d55f8a6fb1755d" })
hl.bind("SUPER + SHIFT + 6", hl.dsp.window.move({ workspace = 6 }), { ["description"] = "kanso:4b314fc69d99c2bc" })
hl.bind("SUPER + SHIFT + 7", hl.dsp.window.move({ workspace = 7 }), { ["description"] = "kanso:39e1a342976ec0e1" })
hl.bind("SUPER + SHIFT + 8", hl.dsp.window.move({ workspace = 8 }), { ["description"] = "kanso:d3f978e60f398f86" })
hl.bind("SUPER + SHIFT + 9", hl.dsp.window.move({ workspace = 9 }), { ["description"] = "kanso:f23dd88b659554f5" })
hl.bind("SUPER + SHIFT + 0", hl.dsp.window.move({ workspace = 10 }), { ["description"] = "kanso:89bb5025a52cb594" })
hl.bind("SUPER + mouse_down", hl.dsp.focus({ workspace = "e+1" }), { ["description"] = "kanso:2eb185d0712e61b3" })
hl.bind("SUPER + mouse_up", hl.dsp.focus({ workspace = "e-1" }), { ["description"] = "kanso:a99af08df29d1ab5" })

-- Shortcuts: Capture & write
hl.bind("PRINT", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell screenshot"), { ["description"] = "kanso:7f605c9aa19c0d49" })
hl.bind("SUPER + PRINT", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell screenshot-monitor"), { ["description"] = "kanso:ebb4bfdf0f7ffa26" })
hl.bind("SHIFT + PRINT", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell screenshot-annotate"), { ["description"] = "kanso:b8cd9fa347b5bc7b" })
hl.bind("SUPER + SPACE", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/speech_to_text.sh hold-start"), { ["description"] = "kanso:789798f7866bcf30" })
hl.bind("SUPER + SPACE", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/speech_to_text.sh hold-stop"), { ["description"] = "kanso:789798f7866bcf30", ["release"] = true })
hl.bind("SUPER + SHIFT + SPACE", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/speech_to_text.sh toggle"), { ["description"] = "kanso:2211b82a95c8f1c9" })
hl.bind("SUPER + J", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell companion"), { ["description"] = "kanso:e32c6a403dbf193e" })
hl.bind("SUPER + SHIFT + J", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell companion-voice"), { ["description"] = "kanso:f4f04c1f9f0405f5" })

-- Shortcuts: Sound & display
hl.bind("XF86AudioRaiseVolume", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" output up"), { ["description"] = "kanso:0d45c57588e1565c", ["repeating"] = true, ["locked"] = true })
hl.bind("XF86AudioLowerVolume", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" output down"), { ["description"] = "kanso:b22e950c8f07b8a0", ["repeating"] = true, ["locked"] = true })
hl.bind("XF86AudioMute", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" output mute"), { ["description"] = "kanso:f2f3040df1fddc77", ["repeating"] = true, ["locked"] = true })
hl.bind("XF86AudioMicMute", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" microphone mute"), { ["description"] = "kanso:870af941912d49c7", ["repeating"] = true, ["locked"] = true })
hl.bind("XF86MonBrightnessUp", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" brightness up"), { ["description"] = "kanso:586b3521a35e19bc", ["repeating"] = true, ["locked"] = true })
hl.bind("XF86MonBrightnessDown", hl.dsp.exec_cmd("sh \"$HOME/.local/share/kanso/source/scripts/shell_feedback.sh\" brightness down"), { ["description"] = "kanso:6b4c46f6de89fb1a", ["repeating"] = true, ["locked"] = true })
hl.bind("SUPER + F12", hl.dsp.exec_cmd("~/.local/share/kanso/source/scripts/monitor_toggle.sh"), { ["description"] = "kanso:dafee3ce2bc56fd0" })
hl.bind("XF86AudioNext", hl.dsp.exec_cmd("playerctl next"), { ["description"] = "kanso:024dd6098c06d485", ["locked"] = true })
hl.bind("XF86AudioPause", hl.dsp.exec_cmd("playerctl play-pause"), { ["description"] = "kanso:223b64e60cf81987", ["locked"] = true })
hl.bind("XF86AudioPlay", hl.dsp.exec_cmd("playerctl play-pause"), { ["description"] = "kanso:223b64e60cf81987-1", ["locked"] = true })
hl.bind("XF86AudioPrev", hl.dsp.exec_cmd("playerctl previous"), { ["description"] = "kanso:082a8bf3b62409d2", ["locked"] = true })

-- Shortcuts: Extra
hl.bind("SUPER + L", hl.dsp.exec_cmd("python $HOME/.local/share/kanso/source/scripts/render_hyprlock.py --lock"), { ["description"] = "kanso:60f95c2f57edce40" })
hl.bind("SUPER + X", hl.dsp.exec_cmd("$HOME/.local/share/kanso/source/scripts/power_menu.sh"), { ["description"] = "kanso:c02847d0dc2f576e" })
hl.bind("XF86RFKill", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell toggle-airplane"), { ["description"] = "kanso:airplane-rfkill", ["locked"] = true })
hl.bind("XF86WLAN", hl.dsp.exec_cmd("gapplication action org.kanso_os.Shell toggle-airplane"), { ["description"] = "kanso:airplane-wlan", ["locked"] = true })
-- Shortcuts:

-- Unnamed XWayland menus supply their own rounded surface and shadow margins.
-- Compositor decorations surround the larger buffer instead of the menu.
hl.window_rule({ name = "kanso-xwayland-unnamed-menu", match = { xwayland = true, float = true, class = "^$", title = "^$" }, no_blur = true, no_shadow = true, rounding = 0 })
hl.window_rule({ ["name"] = "kanso-base-355", ["match"] = { ["class"] = "^(kitty)$" }, ["tile"] = true })
hl.layer_rule({ ["name"] = "kanso-base-358", ["match"] = { ["namespace"] = "^waybar$" }, ["blur"] = true })
hl.layer_rule({ ["name"] = "kanso-base-359", ["match"] = { ["namespace"] = "^waybar$" }, ["ignore_alpha"] = 0.0 })
hl.layer_rule({ ["name"] = "kanso-base-362", ["match"] = { ["namespace"] = "^waybar-popover$" }, ["blur"] = true })
hl.layer_rule({ ["name"] = "kanso-base-363", ["match"] = { ["namespace"] = "^waybar-popover$" }, ["ignore_alpha"] = 0.0 })
hl.layer_rule({ ["name"] = "kanso-base-364", ["match"] = { ["namespace"] = "^waybar-popover$" }, ["animation"] = "fade" })
hl.layer_rule({ ["name"] = "kanso-base-367", ["match"] = { ["namespace"] = "^rofi$" }, ["blur"] = true })
hl.layer_rule({ ["name"] = "kanso-base-368", ["match"] = { ["namespace"] = "^rofi$" }, ["ignore_alpha"] = 0.0 })
hl.layer_rule({ ["name"] = "kanso-base-369", ["match"] = { ["namespace"] = "^rofi$" }, ["no_anim"] = true })
hl.layer_rule({ ["name"] = "kanso-base-373", ["match"] = { ["namespace"] = "^hyprshell_switch$" }, ["no_anim"] = true })
hl.layer_rule({ ["name"] = "kanso-base-377", ["match"] = { ["namespace"] = "^hyprshell_switch$" }, ["dim_around"] = false })
hl.layer_rule({ name = "kanso-ambient-desktop", match = { namespace = "^kanso-ambient-desktop$" }, blur = true, xray = false, animation = "fade" })
hl.layer_rule({ name = "kanso-window-switcher", match = { namespace = "^kanso-window-switcher$" }, no_anim = true })
hl.layer_rule({ name = "kanso-screenshot-overlay", match = { namespace = "^kanso-screenshot$" }, no_anim = true })
hl.layer_rule({ name = "kanso-screenshot-card", match = { namespace = "^kanso-screenshot-card$" }, no_anim = true })
hl.layer_rule({ name = "kanso-screenshot-countdown", match = { namespace = "^kanso-screenshot-countdown$" }, no_anim = true })
hl.window_rule({ ["name"] = "kanso-base-393", ["match"] = { ["class"] = "^(kitty-scratchpad)$" }, ["workspace"] = "special:scratchpad" })
hl.window_rule({ ["name"] = "kanso-base-394", ["match"] = { ["class"] = "^(kitty-scratchpad)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-395", ["match"] = { ["class"] = "^(kitty-scratchpad)$" }, ["size"] = { "60%", "35%" } })
hl.window_rule({ ["name"] = "kanso-base-396", ["match"] = { ["class"] = "^(kitty-scratchpad)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-399", ["match"] = { ["class"] = "^(org.gnome.Calculator)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-400", ["match"] = { ["class"] = "^(pavucontrol)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-401", ["match"] = { ["class"] = "^(blueman-manager)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-402", ["match"] = { ["class"] = "^(nm-connection-editor)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-403", ["match"] = { ["class"] = "^(org.kde.polkit-kde-authentication-agent-1)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-404", ["match"] = { ["class"] = "^(file-roller)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-405", ["match"] = { ["class"] = "^(org\\.kanso_os\\.WallpaperPicker)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-406", ["match"] = { ["class"] = "^(org\\.kanso_os\\.WallpaperPicker)$" }, ["size"] = { "72%", "78%" } })
hl.window_rule({ ["name"] = "kanso-base-407", ["match"] = { ["class"] = "^(org\\.kanso_os\\.WallpaperPicker)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-407b", ["match"] = { ["class"] = "^(org\\.kanso_os\\.WallpaperPicker)$" }, ["animation"] = "windowsIn, 1, 4.2, easeOutQuint, popin 100%" })
hl.window_rule({ ["name"] = "kanso-base-408", ["match"] = { ["class"] = "^(wallpaper_picker\\.py)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-409", ["match"] = { ["class"] = "^(wallpaper_picker\\.py)$" }, ["size"] = { "72%", "78%" } })
hl.window_rule({ ["name"] = "kanso-base-410", ["match"] = { ["class"] = "^(wallpaper_picker\\.py)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-411", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ClipboardPicker)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-412", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ClipboardPicker)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-412b", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ClipboardPicker)$" }, ["animation"] = "windowsIn, 1, 4.2, easeOutQuint, popin 100%" })
hl.window_rule({ ["name"] = "kanso-base-413", ["match"] = { ["class"] = "^(clipboard_picker\\.py)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-414", ["match"] = { ["class"] = "^(clipboard_picker\\.py)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-417", ["match"] = { ["title"] = "^(Clipboard)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-418", ["match"] = { ["title"] = "^(Clipboard)$" }, ["size"] = { 940, 636 } })
hl.window_rule({ ["name"] = "kanso-base-419", ["match"] = { ["title"] = "^(Clipboard)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-420", ["match"] = { ["class"] = "^(org\\.kanso_os\\.AppLauncher)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-421", ["match"] = { ["class"] = "^(org\\.kanso_os\\.AppLauncher)$" }, ["size"] = { 760, 620 } })
hl.window_rule({ ["name"] = "kanso-base-422", ["match"] = { ["class"] = "^(org\\.kanso_os\\.AppLauncher)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-422b", ["match"] = { ["class"] = "^(org\\.kanso_os\\.AppLauncher)$" }, ["animation"] = "windowsIn, 1, 4.2, easeOutQuint, popin 100%" })
hl.window_rule({ ["name"] = "kanso-base-423", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ThemePicker)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-424", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ThemePicker)$" }, ["size"] = { 800, 700 } })
hl.window_rule({ ["name"] = "kanso-base-425", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ThemePicker)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-425b", ["match"] = { ["class"] = "^(org\\.kanso_os\\.ThemePicker)$" }, ["animation"] = "windowsIn, 1, 4.2, easeOutQuint, popin 100%" })
hl.window_rule({ name = "kanso-command-palette", match = { class = "^(org\\.kanso_os\\.CommandPalette)$" }, float = true, center = true })
hl.window_rule({ ["name"] = "kanso-base-426", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Settings)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-427", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Settings)$" }, ["size"] = { 1080, 760 } })
hl.window_rule({ ["name"] = "kanso-base-428", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Settings)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-welcome-float", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Welcome)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-welcome-size", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Welcome)$" }, ["size"] = { 860, 620 } })
hl.window_rule({ ["name"] = "kanso-welcome-center", ["match"] = { ["class"] = "^(org\\.kanso_os\\.Welcome)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-429", ["match"] = { ["class"] = "^(org\\.kanso_os\\.PowerMenu)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-430", ["match"] = { ["class"] = "^(org\\.kanso_os\\.PowerMenu)$" }, ["size"] = { 456, 480 } })
hl.window_rule({ ["name"] = "kanso-base-431", ["match"] = { ["class"] = "^(org\\.kanso_os\\.PowerMenu)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-431b", ["match"] = { ["class"] = "^(org\\.kanso_os\\.PowerMenu)$" }, ["animation"] = "windowsIn, 1, 4.2, easeOutQuint, popin 100%" })
hl.window_rule({ ["name"] = "kanso-base-434", ["match"] = { ["class"] = "^(gtk_menu\\.py)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-435", ["match"] = { ["class"] = "^(gtk_menu\\.py)$" }, ["center"] = true })
hl.window_rule({ ["name"] = "kanso-base-436", ["match"] = { ["title"] = "^(Open File)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-437", ["match"] = { ["title"] = "^(Save File)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-438", ["match"] = { ["title"] = "^(Select a File)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-439", ["match"] = { ["title"] = "^(Confirm to replace files)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-440", ["match"] = { ["title"] = "^(File Operation Progress)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-441", ["match"] = { ["title"] = "^(Picture-in-Picture)$" }, ["float"] = true })
hl.window_rule({ ["name"] = "kanso-base-443", ["match"] = { ["class"] = "^(kitty)$" }, ["fullscreen_state"] = "0 0" })
dofile(home .. "/.local/state/kanso/hyprland-theme.lua")
-- Reuse the saved switcher chord so existing installations keep their shortcut.
do
    local modifiers = { alt = "Alt", ctrl = "Control", shift = "Shift", super = "Super" }
    local config = io.open(home .. "/.config/hypr/hyprshell.toml", "r")
    local modifier, key, in_switch = "alt", "Tab", false
    if config then
        for line in config:lines() do
            local section = line:match("^%s*%[([^%]]+)%]")
            if section then
                if in_switch then break end
                in_switch = section:gsub("%s+", "") == "windows.switch"
            elseif in_switch then
                local name, value = line:match("^%s*([%w_]+)%s*=%s*[\"']([%w_:]+)[\"']")
                if name == "modifier" and modifiers[value:lower()] then modifier = value:lower() end
                if name == "key" then key = value end
            end
        end
        config:close()
    end

    local function shortcut(action)
        return hl.dsp.global("org.kanso_os.WindowSwitcher:" .. action)
    end
    local prefix = modifier:upper() .. " + "
    local reverse = modifier ~= "shift" and prefix .. "SHIFT + " or nil
    local cycle = { auto_consuming = true, repeating = true }
    hl.bind(prefix .. key, shortcut("forward"), cycle)
    if reverse then hl.bind(reverse .. key, shortcut("backward"), cycle) end
    if key:lower() ~= "grave" then hl.bind(prefix .. "grave", shortcut("backward"), cycle) end

    -- New keybind managers remember the release of a global dispatch from
    -- key down. The explicit release bindings also cover older managers.
    local observe = { ignore_mods = true, non_consuming = true, transparent = true }
    local release = { release = true, ignore_mods = true, non_consuming = true, transparent = true }
    for _, side in ipairs({ "_L", "_R" }) do
        local key = modifiers[modifier] .. side
        hl.bind(key, shortcut("modifier"), observe)
        hl.bind(key, shortcut("finish"), release)
    end
    if key:lower() ~= "escape" then
        local cancel = { non_consuming = true, transparent = true }
        hl.bind(prefix .. "Escape", shortcut("cancel"), cancel)
        if reverse then hl.bind(reverse .. "Escape", shortcut("cancel"), cancel) end
    end
end

dofile(home .. "/.config/hypr/kanso-settings.lua")
-- Optional per-machine Hyprland overrides kept outside the repository.
do
    local local_hypr = home .. "/.config/hypr/hyprland-local.lua"
    local local_hypr_file = io.open(local_hypr, "r")
    if local_hypr_file then
        local_hypr_file:close()
        dofile(local_hypr)
    end
end
hl.on("hyprland.start", function()
    hl.exec_cmd("kanshi")
    hl.exec_cmd("$HOME/.local/share/kanso/source/scripts/thermal_watch.sh")
    hl.exec_cmd("hypridle")
    hl.exec_cmd("python $HOME/.local/share/kanso/source/scripts/desktop_session.py")
    hl.exec_cmd("python $HOME/.local/share/kanso/source/scripts/cua_access.py _session")
    hl.exec_cmd("/usr/lib/polkit-kde-authentication-agent-1")
    hl.exec_cmd("$HOME/.local/share/kanso/source/scripts/battery_mode_controller.sh")
    hl.exec_cmd("$HOME/.local/share/kanso/source/scripts/clipboard_history.sh --warm")
    hl.exec_cmd("$HOME/.local/share/kanso/source/scripts/appearance_scheduler.py --daemon")
end)
