# Unlock the VPS key before herdr starts. herdr logs in to the VPS at once, so
# the passphrase prompt used to open in the terminal herdr was drawing in and
# timed out (pinentry-timeout 6). ssh-add -T makes a test signature: silent when
# the key is unlocked, a prompt when it isn't. The key then stays unlocked until
# shutdown (max-cache-ttl-ssh). Only the desktop has this key.
# A missed prompt (another login window took focus) asks again, as often as
# needed, and herdr waits: with the key locked, herdr's logins fail and the
# VPS's sshd blocks the desktop for a while (PerSourcePenalties). The old three
# quick retries failed at once after a timeout, without a prompt.
# The prompt is a KDE dialog with a 2-minute limit (pinentry-auto, while the
# flag file exists), so it doesn't depend on the terminal's focus. When it's
# over, the marker lets the Hermes and Zen autostarts go on (after-vps-unlock),
# so their windows don't take the focus from the dialog.
unlock_vps_key() {
    local pub=~/.ssh/hostinger_vps.pub key run=/run/user/$UID
    [[ -t 0 && -r $pub ]] || return 0
    local -x GPG_TTY=$TTY SSH_AUTH_SOCK=$(gpgconf --list-dirs agent-ssh-socket)
    {
        [[ -n $WAYLAND_DISPLAY$DISPLAY ]] && : > $run/pinentry-gui
        while true; do
            gpg-connect-agent updatestartuptty /bye &> /dev/null
            ssh-add -T $pub &> /dev/null && return 0
            read -sk1 "key?VPS key still locked. Enter: ask again, s: skip "
            print
            if [[ $key == [sS] ]]; then
                print "Unlock it later with: ssh vps true"
                return 0
            fi
        done
    } always {
        rm -f $run/pinentry-gui
        : > $run/vps-key-login-done
    }
}

# multiplexer init: herdr (launches or attaches its persistent session), tmux
# where herdr isn't installed. HERDR_ENV/TMUX keep panes from nesting; HC_TERMINAL_ID
# skips it in herdr-core (the herdr desktop app), which is a multiplexer itself.
# ZSH_EXECUTION_STRING skips it for `zsh -ic CMD` (e.g. `ssh -t host zsh -lic claude`),
# which would otherwise open herdr instead of running CMD.
if [ "$PS1" != "" ] && [[ ! "$TERM" =~ screen ]] && [[ ! "$TERM" =~ tmux ]] && [ "$TMUX" = "" ] && [ "$KUBECONFIG" = "" ] && [ "$HERDR_ENV" != "1" ] && [ -z "$HC_TERMINAL_ID" ] && [ -z "$ZSH_EXECUTION_STRING" ]; then
    if command -v herdr &> /dev/null; then
        unlock_vps_key
        herdr
    elif command -v tmux &> /dev/null; then
        sessions=$(tmux list-sessions 2>/dev/null)
        if [ "$sessions" = "" ]; then
            tmux new-session -A
        else
            tmux attach
        fi
    fi
fi

# Inside herdr, run claude in its own pane rather than in Claude's background
# service. The service hosts every session in shared workers, which carry the
# HERDR_* env of whichever pane first started the service — so herdr's
# integration, which works through per-pane env, ends up tracking a viewer: no
# resume after restart, no hfork, hooks reporting to a stale pane. Costs
# background jobs (claude agents, /background, --bg) in herdr panes.
if [ "$HERDR_ENV" = "1" ]; then
    export CLAUDE_CODE_DISABLE_AGENT_VIEW=1
fi

export GPG_TTY="$TTY"
# Tell the running agent which terminal to use for SSH passphrase prompts.
# systemd's gpg-agent.socket starts the agent on demand; --no-autostart because
# in abox that socket is hidden, and every boxed zsh left its own agent behind.
gpg-connect-agent --no-autostart updatestartuptty /bye >/dev/null 2>&1

# Enable Powerlevel10k instant prompt. Should stay close to the top of ~/.zshrc.
# Initialization code that may require console input (password prompts, [y/n]
# confirmations, etc.) must go above this block; everything else may go below.
if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi


# Set the directory we want to store zinit and plugins
# Download Zinit, if it's not there yet
ZINIT_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}/zinit/zinit.git"
if [ ! -d "$ZINIT_HOME" ]; then
   mkdir -p "$(dirname "$ZINIT_HOME")"
   git clone https://github.com/zdharma-continuum/zinit.git "$ZINIT_HOME"
fi
source "${ZINIT_HOME}/zinit.zsh"

# To customize prompt, run `p10k configure` or edit ~/.p10k.zsh.
[[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh

# Add in Powerlevel10k
zinit ice depth=1; zinit light romkatv/powerlevel10k

# Add in zsh plugins
zinit light jeffreytse/zsh-vi-mode
zinit light Aloxaf/fzf-tab
zinit ice wait lucid; zinit light zsh-users/zsh-syntax-highlighting
zinit ice wait lucid; zinit light zsh-users/zsh-completions
zinit ice wait lucid atload"_zsh_autosuggest_start"; zinit light zsh-users/zsh-autosuggestions

# Add in snippets
# zinit snippet OMZP::git
# zinit snippet OMZP::sudo
# zinit snippet OMZP::archlinux
zinit ice lucid wait
zinit snippet OMZP::fzf
# zinit snippet OMZP::aws
# zinit snippet OMZP::command-not-found

autoload -Uz compinit && compinit
zinit cdreplay -q

HISTSIZE=10000
HISTFILE=~/.zsh_history
SAVEHIST=$HISTSIZE
HISTDUP=erase
setopt appendhistory
setopt sharehistory
setopt hist_ignore_space
setopt hist_ignore_all_dups
setopt hist_save_no_dups
setopt hist_ignore_dups
setopt hist_find_no_dups
# "# ..." at the prompt is a comment, so pasted commands with trailing comments run.
setopt interactivecomments

zstyle ':completion:*' matcher-list 'm:{a-z}={A-Za-z}'
zstyle ':completion:*' list-colors "${(s.:.)LS_COLORS}"
zstyle ':completion:*' menu no
zstyle ':fzf-tab:complete:cd:*' fzf-preview 'ls $realpath'
zstyle ':fzf-tab:complete:__zoxide_z:*' fzf-preview 'ls $realpath'

bindkey -r '^L' #removes C-l for clear-console
bindkey -v
bindkey -M viins '^F' forward-char
bindkey '^p' history-search-backward
bindkey '^n' history-search-forward

# zle -N yazi-cwd # Widget breaks yazi on some machines ...

alias c="clear"
alias da='direnv allow'
alias dd='direnv deny'
alias e="yazi-cwd"
alias fd="fd --follow --hidden --exclude .git"
alias lg=gpg-unlock-lazygit
alias lt="eza --tree --level=2"
alias ll="eza --long --header --sort=type --icons --no-permissions --no-user"
alias la="eza --long --header --all --sort=type --icons --no-permissions --no-user" 
# translate-shell: Google first, Bing when Google fails. Google throttles by
# IP at times ("Rate limiting"), and since 2026-12 Bing answers 403, so no
# single engine works always. An explicit `-e ENGINE` runs only that one.
unalias trans 2>/dev/null
trans() {
    if (( ${@[(I)-e]} || ${@[(I)-engine]} || ${@[(I)-e=*]} || ${@[(I)-engine=*]} )); then
        command trans "$@"
    else
        command trans -e google "$@" || { print -u2 "trans: google failed, trying bing"; command trans -e bing "$@"; }
    fi
}
alias cat="bat"
alias vim="nvim"
alias vimdev='NVIM_APPNAME=nvim-dev nvim'
alias nvr="nvim --listen $HOME/.local/tmp/nvimsocket"

function gpg-unlock-lazygit() {
    git fetch
    lazygit
}

function vv() {
    local CONFIG_DIRS=$(find -L "$XDG_CONFIG_HOME" -type d -name "nvim*")
    selected_config=$(echo "$CONFIG_DIRS" | fzf --prompt "Nvim Config > ")

    [[ -z $selected_config ]] && echo "No config selected" && return

    echo "Config selected: $selected_config"
    NVIM_APPNAME=$(basename "$selected_config") nvim "$@"
}

function yazi-cwd() {
    local tmp="$(mktemp -t "yazi-cwd.XXXXXX")" cwd
    yazi "$@" --cwd-file="$tmp"
    IFS= read -r -d '' cwd < "$tmp"
    [ "$cwd" != "" ] && [ "$cwd" != "$PWD" ] && builtin cd -- "$cwd"
    rm -f -- "$tmp"
}

# timer 5m [message]: a desktop notification after the time (90s, 25m, 1h),
# kept until dismissed. A systemd user timer, so closing the shell is fine.
function timer() {
    [ -n "$1" ] || { echo "usage: timer 5m [message]" >&2; return 2; }
    systemd-run --user --quiet --on-active="$1" notify-send -u critical "Timer ($1)" "${2:-$1 are up}" &&
        echo "timer: $1 from $(date +%H:%M)"
}

function load-nvm() {
  if [ -n $NVM_DIR ]; then
    [ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
    [ -s "$NVM_DIR/bash_completion" ] && \. "$NVM_DIR/bash_completion"  # This loads nvm bash_completion
  else
    echo "NVM_DIR not defined."
  fi
}

# >>> Shell hooks >>>
if command -v kubectl &>/dev/null; then
    source <(kubectl completion zsh)
    zinit snippet OMZP::kubectl
    alias kk=k9s
    # zinit snippet OMZP::kubectx
fi

eval "$(fzf --zsh)"
eval "$(zoxide init zsh --cmd cd)"
# No direnv in agent panes: .envrc files read secrets with pass (iac's
# Snowflake admin passphrase, ops' webservice login), which would land in
# every agent's environment, and pinentry would block an unwatched pane
# (2026-11-20). ha marks the panes it creates with HERDR_AGENT_PANE=1. After a
# restart herdr restores a pane without that env, so a pane herdr knows an
# agent for counts too: `herdr pane get` has `agent` before the agent is
# resumed (it has no agent_name, which an earlier version of this check read,
# so it never matched). Claude's own shells (CLAUDECODE) as well.
_agent_shell() {
    [[ -n ${HERDR_AGENT_PANE:-} || -n ${CLAUDECODE:-} ]] && return 0
    [[ ${HERDR_ENV:-} == 1 && -n ${HERDR_PANE_ID:-} ]] || return 1
    local pane label
    pane=$(herdr pane get "$HERDR_PANE_ID" 2>/dev/null) || return 1
    [[ -n $(jq -r '.result.pane | .agent // .agent_session.agent // empty' <<<"$pane" 2>/dev/null) ]] || return 1
    export HERDR_AGENT_PANE=1
    # The browser session ha presets; ha labels the pane with the agent's name.
    label=$(jq -r '.result.pane.label // empty' <<<"$pane")
    [[ $label =~ '^[a-z][a-z0-9_-]{0,31}$' ]] && export AGENT_BROWSER_SESSION=$label
    return 0
}
if ! _agent_shell; then
eval "$(direnv hook zsh)"

# Replace direnv's precmd hook with one that drops its $ZSH_EVAL_CONTEXT guard.
#
# direnv's own _direnv_hook starts with:
#
#   [[ ! -o interactive || $ZSH_SUBSHELL -ne 0 || \
#      ( -n $ZSH_EVAL_CONTEXT && $ZSH_EVAL_CONTEXT != toplevel(:[a-z]#func|)# ) ]] && return
#
# In this shell $ZSH_EVAL_CONTEXT is plain "shfunc" at precmd time, not
# "toplevel:shfunc" — something in the startup chain (p10k's instant prompt,
# zinit or zsh-vi-mode, all of which sit in precmd_functions) runs the prompt
# cycle below top level. So the third clause matches, the hook returns
# immediately, and direnv never loads. It is registered and invoked every
# prompt, and silently does nothing — no load line, no error, nothing.
#
# Only the precmd path is affected; chpwd still gets a passing context, which
# is why `cd` into a directory worked while a shell STARTED there (what
# tmux-sessionizer does, `new-session -c "$selected"`) never loaded at all.
#
# The interactive and subshell checks are kept — those are the meaningful ones.
# chpwd_functions is left on direnv's own hook since it works there.
_direnv_precmd_hook() {
    [[ -o interactive && $ZSH_SUBSHELL -eq 0 ]] || return
    eval "$(direnv export zsh)"
}
precmd_functions=(_direnv_precmd_hook ${precmd_functions:#_direnv_hook})
fi

# yank: copy the previous command's full output, read back from herdr's copy
# of this pane. powerlevel10k's transient prompt leaves each finished prompt
# as one "❯ command" line, so the output is what lies between the last two.
function yank() {
    herdr pane read "$HERDR_PANE_ID" --source recent-unwrapped --lines 20000 |
        awk '/^❯ /{a = b; b = NR} {l[NR] = $0} END {for (i = a + 1; i < b; i++) print l[i]}' |
        clipboard-copy
}
# <<< Shell hooks <<<

# >>> Personal (untracked) interactive config >>>
# Loaded after compinit so compdef/zstyle/completions work.
# Env vars belong in $PERSONALCONFIG/* (sourced from .zprofile).
if [[ -d "$PERSONALCONFIG/zsh" ]]; then
  for f in "$PERSONALCONFIG"/zsh/*.zsh(N.); do
    source "$f"
  done
  unset f
fi
# <<< Personal (untracked) interactive config <<<
