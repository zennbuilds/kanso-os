-- Golden is a Catppuccin-derived colorscheme with kanso overrides.
local flavour = vim.o.background == "light" and "latte" or "mocha"
require("catppuccin").load(flavour)
vim.g.colors_name = "golden"
