-- Options are automatically loaded before lazy.nvim startup
-- Default options that are always set: https://github.com/LazyVim/LazyVim/blob/main/lua/lazyvim/config/options.lua
-- Add any additional options here

-- Optional per-machine Neovim options kept outside the repository.
local local_options = vim.fn.stdpath("config") .. "/lua/config/local.lua"
if (vim.uv or vim.loop).fs_stat(local_options) then
  dofile(local_options)
end
