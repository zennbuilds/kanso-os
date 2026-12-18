local have_cc = (vim.env.CC ~= nil and vim.env.CC ~= "")
  or vim.fn.executable("cc") == 1
  or vim.fn.executable("gcc") == 1
  or vim.fn.executable("clang") == 1

if have_cc then
  return {}
end

return {
  {
    "nvim-treesitter/nvim-treesitter",
    build = function() end,
    opts = function(_, opts)
      opts.ensure_installed = {}
    end,
  },
}
