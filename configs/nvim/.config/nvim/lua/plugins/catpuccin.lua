local active_theme = "catppuccin"
local theme_file = vim.env.HOME .. "/.local/state/kanso/nvim-theme"
local desktop_theme_file = vim.env.HOME .. "/.local/state/kanso/active-theme"
local desktop_theme = ""
local appearance_mode = "dark"
local appearance_file = vim.env.HOME .. "/.local/state/kanso/appearance-mode"

local appearance_handle = io.open(appearance_file, "r")
if appearance_handle then
  local value = appearance_handle:read("*l")
  appearance_handle:close()
  if value == "light" or value == "dark" then
    appearance_mode = value
  end
end

local desktop_handle = io.open(desktop_theme_file, "r")
if desktop_handle then
  local value = desktop_handle:read("*l")
  desktop_handle:close()
  if type(value) == "string" then
    desktop_theme = value
  end
end

vim.o.background = appearance_mode

local catppuccin_dark_flavour = "mocha"
if desktop_theme == "catppuccin_macchiato" then
  catppuccin_dark_flavour = "macchiato"
elseif desktop_theme == "catppuccin_frappe" then
  catppuccin_dark_flavour = "frappe"
end
local catppuccin_flavour = appearance_mode == "light" and "latte" or catppuccin_dark_flavour

local handle = io.open(theme_file, "r")
if handle then
  local value = handle:read("*l")
  handle:close()
  if value == "zenbones" or value == "catppuccin" or value == "golden" or value == "kanso-generated" then
    active_theme = value
  end
end

-- Den exakten Colorscheme-Namen für Neovim ermitteln
local colorscheme_name = ""

if active_theme == "kanso-generated" then
  colorscheme_name = "kanso-generated"
  -- Ensure kanso-generated.lua is discoverable even if Stow was run before it existed.
  if vim.fn.globpath(vim.o.rtp, "colors/kanso-generated.lua") == "" then
    local candidates = {
      vim.env.HOME .. "/.local/share/kanso/source/nvim/.config/nvim",
    }
    local info = debug.getinfo(1, "S")
    if info and type(info.source) == "string" and info.source:sub(1, 1) == "@" then
      local real = vim.uv.fs_realpath(info.source:sub(2))
      if real then
        local root = vim.fn.fnamemodify(real, ":h:h:h")
        table.insert(candidates, root)
      end
    end
    for _, dir in ipairs(candidates) do
      if vim.fn.filereadable(dir .. "/colors/kanso-generated.lua") == 1 then
        vim.opt.rtp:append(dir)
        break
      end
    end
  end
elseif active_theme == "catppuccin" then
  colorscheme_name = "catppuccin-" .. catppuccin_flavour
elseif active_theme == "golden" then
  colorscheme_name = "golden"
elseif active_theme == "zenbones" then
  colorscheme_name = appearance_mode == "light" and "zenbones" or "duckbones"
else
  -- Fallback, falls die Datei mal leer ist oder ein unbekannter Wert drinsteht
  colorscheme_name = "catppuccin-mocha"
end

local golden_lualine_theme = nil
if active_theme == "golden" then
  local palette = appearance_mode == "light" and {
    base = "#f4eedf",
    mantle = "#eee5d2",
    surface = "#d9caa6",
    text = "#30291e",
    muted = "#665b47",
    accent = "#8a641f",
    green = "#567347",
    mauve = "#765b72",
    red = "#a5443e",
  } or {
    base = "#0c0b09",
    mantle = "#090806",
    surface = "#332b1e",
    text = "#ece3cc",
    muted = "#a99b7e",
    accent = "#d6b565",
    green = "#83a66d",
    mauve = "#b79a66",
    red = "#c96f65",
  }

  local function active_mode(accent)
    return {
      a = { bg = accent, fg = palette.base, gui = "bold" },
      b = { bg = palette.surface, fg = accent },
      c = { bg = palette.mantle, fg = palette.text },
    }
  end

  golden_lualine_theme = {
    normal = active_mode(palette.accent),
    insert = active_mode(palette.green),
    terminal = active_mode(palette.green),
    command = active_mode(palette.accent),
    visual = active_mode(palette.mauve),
    replace = active_mode(palette.red),
    inactive = {
      a = { bg = palette.mantle, fg = palette.muted },
      b = { bg = palette.mantle, fg = palette.muted },
      c = { bg = palette.mantle, fg = palette.muted },
    },
  }
end

return {
  -- 1. LazyVim Haupt-Konfiguration
  {
    "LazyVim/LazyVim",
    opts = {
      colorscheme = colorscheme_name,
    },
  },

  -- 2. Catppuccin Plugin (wird nur geladen, wenn aktiv)
  {
    "catppuccin/nvim",
    name = "catppuccin",
    lazy = active_theme ~= "catppuccin" and active_theme ~= "golden",
    priority = 1000,
    opts = {
      flavour = active_theme == "golden" and (appearance_mode == "light" and "latte" or "mocha") or catppuccin_flavour,
      transparent_background = false,
      color_overrides = active_theme == "golden" and {
        mocha = {
          rosewater = "#ead9a1",
          flamingo = "#d99b7b",
          pink = "#c29db9",
          mauve = "#b79a66",
          red = "#c96f65",
          maroon = "#b65f58",
          peach = "#d39a58",
          yellow = "#d6b565",
          green = "#83a66d",
          teal = "#6f9f99",
          sky = "#8eabc1",
          sapphire = "#7191aa",
          blue = "#7191aa",
          lavender = "#b9aa89",
          text = "#ece3cc",
          subtext1 = "#c9bea5",
          subtext0 = "#b9aa89",
          overlay2 = "#a99b7e",
          overlay1 = "#8c8068",
          overlay0 = "#746955",
          surface2 = "#5f5543",
          surface1 = "#493f30",
          surface0 = "#332b1e",
          base = "#0c0b09",
          mantle = "#090806",
          crust = "#050403",
        },
        latte = {
          rosewater = "#8a641f",
          flamingo = "#a45f48",
          pink = "#765b72",
          mauve = "#765214",
          red = "#a5443e",
          maroon = "#93403b",
          peach = "#a96b2c",
          yellow = "#8a641f",
          green = "#567347",
          teal = "#477873",
          sky = "#5b8198",
          sapphire = "#486b82",
          blue = "#486b82",
          lavender = "#7d6b4b",
          text = "#30291e",
          subtext1 = "#514838",
          subtext0 = "#665b47",
          overlay2 = "#746955",
          overlay1 = "#897d67",
          overlay0 = "#9d927c",
          surface2 = "#cbbd9d",
          surface1 = "#d9caa6",
          surface0 = "#e9dfc8",
          base = "#f4eedf",
          mantle = "#eee5d2",
          crust = "#e5dac1",
        },
      } or nil,
    },
  },

  -- Golden keeps Catppuccin's syntax language but gives the entire statusline
  -- its own warm neutral and brass palette instead of Mocha's default blue.
  {
    "nvim-lualine/lualine.nvim",
    opts = function(_, opts)
      if golden_lualine_theme then
        opts.options = opts.options or {}
        opts.options.theme = golden_lualine_theme
      end
    end,
  },

  -- 3. Zenbones Plugin (wird nur geladen, wenn aktiv)
  {
    "mcchrish/zenbones.nvim",
    dependencies = "rktjmp/lush.nvim",
    lazy = active_theme ~= "zenbones",
    priority = 1000,
  },
}
