-- Kanso OS colorscheme glue on top of the stock LazyVim starter.
-- State files are written by scripts/switch_theme.sh under ~/.local/state/kanso/.
local state = vim.env.HOME .. "/.local/state/kanso/"

local function read(name)
  local handle = io.open(state .. name, "r")
  if not handle then
    return nil
  end
  local value = handle:read("*l")
  handle:close()
  return value
end

local mode = read("appearance-mode")
if mode == "light" or mode == "dark" then
  vim.o.background = mode
else
  mode = vim.o.background
end

local desktop_theme = read("active-theme") or ""
local flavour = "mocha"
if mode == "light" then
  flavour = "latte"
elseif desktop_theme == "catppuccin_macchiato" then
  flavour = "macchiato"
elseif desktop_theme == "catppuccin_frappe" then
  flavour = "frappe"
end

local nvim_theme = read("nvim-theme")
if nvim_theme == "kanso-generated" then
  -- Generated palette themes: colors/kanso-generated.lua reads nvim-palette.json.
  return {
    { "LazyVim/LazyVim", opts = { colorscheme = "kanso-generated" } },
  }
elseif nvim_theme == "catppuccin" then
  -- Built-in Catppuccin desktop themes use the upstream plugin.
  return {
    { "LazyVim/LazyVim", opts = { colorscheme = "catppuccin-" .. flavour } },
    { "catppuccin/nvim", name = "catppuccin", priority = 1000, opts = { flavour = flavour } },
  }
end

-- No Kanso theme state yet: keep stock LazyVim defaults.
return {}
