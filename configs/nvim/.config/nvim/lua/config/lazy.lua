local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
if not (vim.uv or vim.loop).fs_stat(lazypath) then
  local lazyrepo = "https://github.com/folke/lazy.nvim.git"
  local out = vim.fn.system({ "git", "clone", "--filter=blob:none", "--branch=stable", lazyrepo, lazypath })
  if vim.v.shell_error ~= 0 then
    vim.api.nvim_echo({
      { "Failed to clone lazy.nvim:\n", "ErrorMsg" },
      { out, "WarningMsg" },
      { "\nPress any key to exit..." },
    }, true, {})
    vim.fn.getchar()
    os.exit(1)
  end
end
vim.opt.rtp:prepend(lazypath)

-- Keep mutable LazyVim extras and plugin lockfile in stdpath("state") so
-- normal `:Lazy update` / `:LazyExtras` usage does not dirty the dotfiles repo.
local state_dir = vim.fn.stdpath("state")
local config_dir = vim.fn.stdpath("config")
local uv = vim.uv or vim.loop

local function seed_state_file(filename)
  local target = state_dir .. "/" .. filename
  if not uv.fs_stat(target) then
    vim.fn.mkdir(state_dir, "p")
    local src = io.open(config_dir .. "/" .. filename, "rb")
    if src then
      local data = src:read("*a")
      src:close()
      local dst = io.open(target, "wb")
      if dst then
        dst:write(data)
        dst:close()
      end
    end
  end
  return target
end

vim.g.lazyvim_json = vim.g.lazyvim_json or seed_state_file("lazyvim.json")
local lazy_lockfile = seed_state_file("lazy-lock.json")

require("lazy").setup({
  lockfile = lazy_lockfile,
  spec = {
    -- add LazyVim and import its plugins
    { "LazyVim/LazyVim", import = "lazyvim.plugins" },
    -- import/override with your plugins
    { import = "plugins" },
  },
  defaults = {
    -- By default, only LazyVim plugins will be lazy-loaded. Your custom plugins will load during startup.
    -- If you know what you're doing, you can set this to `true` to have all your custom plugins lazy-loaded by default.
    lazy = false,
    -- It's recommended to leave version=false for now, since a lot the plugin that support versioning,
    -- have outdated releases, which may break your Neovim install.
    version = false, -- always use the latest git commit
    -- version = "*", -- try installing the latest stable version for plugins that support semver
  },
  install = { colorscheme = { "tokyonight", "habamax" } },
  checker = {
    enabled = true, -- check for plugin updates periodically
    notify = false, -- notify on update
  }, -- automatically check for plugin updates
  performance = {
    rtp = {
      -- disable some rtp plugins
      disabled_plugins = {
        "gzip",
        -- "matchit",
        -- "matchparen",
        -- "netrwPlugin",
        "tarPlugin",
        "tohtml",
        "tutor",
        "zipPlugin",
      },
    },
  },
})
