-- Desktop-generated themes share editor colors with the active desktop palette.
local state = vim.env.HOME .. '/.local/state/kanso/'
local function read(name)
  local file = io.open(state .. name, 'r')
  if not file then return nil end
  local content = file:read('*a')
  file:close()
  return content
end

local bytes = read('nvim-palette.json')
if not bytes then return end
local ok, p = pcall(vim.json.decode, bytes)
if not ok or type(p) ~= 'table' then return end
for _, key in ipairs({ 'bg', 'surface', 'elevated', 'fg', 'fg-muted', 'primary', 'red', 'yellow', 'green', 'blue' }) do
  if type(p[key]) ~= 'string' or not p[key]:match('^#%x%x%x%x%x%x$') then return end
end

if (p.mode == 'light' or p.mode == 'dark') and vim.o.background ~= p.mode then
  vim.g.colors_name = nil
  vim.o.background = p.mode
end
vim.cmd('highlight clear')
vim.g.colors_name = 'kanso-generated'

local muted = p['fg-muted']
local cloud = p.theme == 'cloud'
local light = vim.o.background == 'light'
local violet = cloud and (light and '#713ea1' or '#c1a4ff') or p.primary
local cyan = cloud and (light and '#126c7d' or '#84dce9') or p.blue
-- Y2K Air uses the terminal's default background so its opacity and blur apply.
local editor_background = p.theme ~= 'y2k_air' and p.bg or nil
local groups = {
  Normal = { fg = p.fg, bg = editor_background },
  NormalFloat = { fg = p.fg, bg = p.surface },
  FloatBorder = { fg = p.primary, bg = p.surface },
  FloatTitle = { fg = p.primary, bg = p.surface, bold = true },
  Comment = { fg = muted, italic = true },
  LineNr = { fg = muted },
  CursorLineNr = { fg = p.primary, bold = true },
  CursorLine = { bg = p.surface },
  Visual = { bg = p.elevated },
  Search = { fg = p.bg, bg = p.yellow },
  IncSearch = { fg = p.bg, bg = p.primary },
  Pmenu = { fg = p.fg, bg = p.surface },
  PmenuSel = { fg = p.bg, bg = p.primary, bold = true },
  PmenuThumb = { bg = p.primary },
  StatusLine = { fg = p.fg, bg = p.elevated },
  StatusLineNC = { fg = muted, bg = p.surface },
  WinSeparator = { fg = p.elevated },
  Directory = { fg = p.blue, bold = true },
  Title = { fg = p.primary, bold = true },
  String = { fg = p.green },
  Number = { fg = p.yellow },
  Constant = { fg = violet },
  Identifier = { fg = p.fg },
  Function = { fg = p.blue },
  Statement = { fg = p.primary, bold = cloud },
  Type = { fg = cyan },
  Special = { fg = violet },
  PreProc = { fg = violet },
  Operator = { fg = cyan },
  Error = { fg = p.red },
  DiagnosticError = { fg = p.red },
  DiagnosticWarn = { fg = p.yellow },
  DiagnosticInfo = { fg = p.blue },
  DiagnosticHint = { fg = p.green },
  DiffAdd = { fg = p.green, bg = p.surface },
  DiffDelete = { fg = p.red, bg = p.surface },
  DiffChange = { fg = p.yellow, bg = p.surface },
  DiffText = { fg = p.primary, bg = p.elevated },
}
for name, value in pairs(groups) do vim.api.nvim_set_hl(0, name, value) end

local links = {
  ['@boolean'] = 'Constant', ['@comment'] = 'Comment', ['@constant'] = 'Constant',
  ['@function'] = 'Function', ['@keyword'] = 'Statement', ['@number'] = 'Number',
  ['@operator'] = 'Operator', ['@string'] = 'String', ['@type'] = 'Type',
  ['@variable.builtin'] = 'Special', ['@property'] = 'Type',
  SnacksDashboardHeader = 'Title', SnacksDashboardKey = 'Special',
  SnacksDashboardDesc = 'Normal', SnacksDashboardFooter = 'Comment',
}
for name, target in pairs(links) do vim.api.nvim_set_hl(0, name, { link = target }) end

-- A running generated theme picks up a desktop appearance change when the editor is focused.
vim.api.nvim_create_autocmd({ 'FocusGained', 'VimResume' }, {
  group = vim.api.nvim_create_augroup('KansoDesktopPalette', { clear = true }),
  callback = function()
    if vim.g.colors_name ~= 'kanso-generated' or vim.trim(read('nvim-theme') or '') ~= 'kanso-generated' then return end
    local current = read('nvim-palette.json')
    if current and current ~= bytes then vim.cmd.colorscheme('kanso-generated') end
  end,
})
