-- Every Kanso desktop theme renders through colors/kanso-generated.lua, which reads
-- ~/.local/state/kanso/nvim-palette.json (written by scripts/switch_theme.sh).
local handle = io.open(vim.env.HOME .. "/.local/state/kanso/appearance-mode", "r")
if handle then
  local mode = handle:read("*l")
  handle:close()
  if mode == "light" or mode == "dark" then
    vim.o.background = mode
  end
end

return {
  { "LazyVim/LazyVim", opts = { colorscheme = "kanso-generated" } },
}
