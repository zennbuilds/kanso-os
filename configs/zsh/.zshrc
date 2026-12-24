export PATH="$HOME/.local/bin:$PATH"

# Cache generated shell integrations so every new terminal does not need to
# invoke the prompt and command-line tools before the first prompt appears.
typeset -g _zsh_init_cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/kanso-zsh"
if [[ ! -d $_zsh_init_cache_dir ]]; then
  if command mkdir -p -- "$_zsh_init_cache_dir" 2>/dev/null; then
    :
  else
    _zsh_init_cache_dir=
  fi
fi

_zsh_source_cached_init() {
  local _cache=$1 _bin=$2 _dependency _temporary _stale=0
  shift 2

  while [[ $# -gt 0 && $1 != -- ]]; do
    _dependency=$1
    [[ -e $_dependency && ( ! -s $_cache || $_cache -ot $_dependency ) ]] && _stale=1
    shift
  done
  [[ $1 == -- ]] && shift

  [[ ! -s $_cache || $_cache -ot $_bin ]] && _stale=1
  if (( _stale )); then
    _temporary="${_cache}.$$"
    if "$_bin" "$@" >| "$_temporary" && [[ -s $_temporary ]]; then
      command mv -f -- "$_temporary" "$_cache"
    else
      command rm -f -- "$_temporary"
      return 1
    fi
  fi

  source "$_cache"
}

# Oh-My-Posh Prompt
if (( $+commands[oh-my-posh] )); then
  _omp_config="$HOME/.local/state/kanso/oh-my-posh.json"
  if [[ -n $_zsh_init_cache_dir && -r $_omp_config ]]; then
    _zsh_source_cached_init \
      "$_zsh_init_cache_dir/oh-my-posh.zsh" \
      "$commands[oh-my-posh]" \
      "$_omp_config" -- init zsh --config "$_omp_config" || \
      eval "$(oh-my-posh init zsh --config "$_omp_config")"
  else
    eval "$(oh-my-posh init zsh --config "$_omp_config")"
  fi
fi

# Zsh History Options
HISTFILE="$HOME/.zsh_history"
HISTSIZE=10000
SAVEHIST=10000
setopt HIST_IGNORE_DUPS
setopt HIST_IGNORE_ALL_DUPS
setopt SHARE_HISTORY
setopt AUTO_CD

# Native completion is initialized from a dump file. The first shell builds
# it; later shells skip the expensive security/function scan. fzf can still
# provide the interactive Tab UI on top of these completion definitions.
autoload -Uz compinit
typeset -g _zcompdump="${_zsh_init_cache_dir:-${XDG_CACHE_HOME:-$HOME/.cache}}/zcompdump-${ZSH_VERSION}"
compinit -C -d "$_zcompdump"
zstyle ':completion:*' menu select
zstyle ':completion:*' group-name ''
zstyle ':completion:*' matcher-list 'm:{a-zA-Z}={A-Za-z}' 'r:|=*'

refresh-completions() {
  command rm -f -- "$_zcompdump" "${_zcompdump}.zwc"
  compinit -d "$_zcompdump"
}

# Terminal Search & Navigation using fzf
if (( $+commands[fzf] )); then
  if [[ -n $_zsh_init_cache_dir ]]; then
    _zsh_source_cached_init \
      "$_zsh_init_cache_dir/fzf.zsh" \
      "$commands[fzf]" -- --zsh || \
      eval "$(fzf --zsh)"
  else
    eval "$(fzf --zsh)"
  fi
  export FZF_DEFAULT_OPTS="--bind 'ctrl-y:execute-silent(echo -n {} | wl-copy)' --height 40% --layout=reverse --border"
  bindkey '^F' fzf-history-widget
  bindkey '^f' fzf-history-widget
  bindkey '\ec' fzf-cd-widget
  bindkey '^T' fzf-file-widget
fi

# Zoxide (Smart cd)
if (( $+commands[zoxide] )); then
  if [[ -n $_zsh_init_cache_dir ]]; then
    _zsh_source_cached_init \
      "$_zsh_init_cache_dir/zoxide.zsh" \
      "$commands[zoxide]" -- init zsh || \
      eval "$(zoxide init zsh)"
  else
    eval "$(zoxide init zsh)"
  fi
fi

# Eza Aliases (Modern ls)
if command -v eza >/dev/null 2>&1; then
  alias ls="eza --icons"
  alias ll="eza -la --icons"
  alias tree="eza --tree --icons"
else
  alias ll="ls -la"
fi

# Zsh Plugins (Auto-load if installed)
if [[ -f /usr/share/zsh/plugins/zsh-autosuggestions/zsh-autosuggestions.zsh ]]; then
  source /usr/share/zsh/plugins/zsh-autosuggestions/zsh-autosuggestions.zsh
elif [[ -f /usr/share/zsh-autosuggestions/zsh-autosuggestions.zsh ]]; then
  source /usr/share/zsh-autosuggestions/zsh-autosuggestions.zsh
fi

# Custom Aliases
alias fsend="croc send"
alias fsendlocal="croc send --local"

# Use the active theme- and mode-aware Kanso fastfetch config when invoked without arguments.
# Automatically hide the side logo in narrow terminals (< 92 cols) so the spec card never wraps.
if (( $+commands[fastfetch] )); then
  fastfetch() {
    local _kanso_ff="${XDG_STATE_HOME:-$HOME/.local/state}/kanso/fastfetch.jsonc"
    if (( $# == 0 )) && [[ -r $_kanso_ff ]]; then
      local _cols="${COLUMNS:-$(tput cols 2>/dev/null || echo 120)}"
      if (( _cols < 92 )); then
        command fastfetch --config "$_kanso_ff" --logo-type none
      else
        command fastfetch --config "$_kanso_ff"
      fi
    else
      command fastfetch "$@"
    fi
  }
fi

# Zsh Syntax Highlighting (Must be sourced at the VERY end of .zshrc)
ZSH_HIGHLIGHT_HIGHLIGHTERS=(main brackets)
typeset -A ZSH_HIGHLIGHT_STYLES
ZSH_HIGHLIGHT_STYLES[command]='fg=#a6e3a1,bold'          # Valid command -> Bright Green
ZSH_HIGHLIGHT_STYLES[unknown-token]='fg=#f38ba8,bold'    # Invalid command -> Bright Red
ZSH_HIGHLIGHT_STYLES[alias]='fg=#89b4fa,bold'            # Alias -> Bright Blue/Cyan
ZSH_HIGHLIGHT_STYLES[builtin]='fg=#f9e2af,bold'          # Builtin -> Bright Yellow
ZSH_HIGHLIGHT_STYLES[path]='fg=#94e2d5,underline'        # Path -> Teal Underline

if [ -f /usr/share/zsh/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh ]; then
  source /usr/share/zsh/plugins/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh
elif [ -f /usr/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh ]; then
  source /usr/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh
fi

unset _omp_config _zsh_init_cache_dir
unfunction _zsh_source_cached_init 2>/dev/null

# Optional per-machine shell overrides kept outside the repository.
[[ -f "$HOME/.zshrc.local" ]] && source "$HOME/.zshrc.local"
