---
id: CLAUDE
aliases: []
tags: []
---
# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository purpose

Personal dotfiles managed with **GNU Stow**. No build, no tests, no CI. Changes take effect on disk only after the relevant package is re-stowed (or the target file is already symlinked from a previous `stow`).

## Stow layout

Each top-level directory is a **stow package**: its subtree mirrors what should appear under `$HOME`. For example, `nvim/.config/nvim/init.lua` becomes `~/.config/nvim/init.lua` when `nvim` is stowed.

Packages: `nvim`, `shell` (contains `zsh` and `PowerShell` sub-packages), `term` (per-terminal sub-packages: `alacritty`, `ghostty`, `kitty`, `wezterm`, `windows_terminal`), `tools` (`agents`, `claude`, `devcontainer`, `herdr`, `hermes`, `hermes-desktop`, `opencode`, `pi`, `visidata`, `wsl` sub-packages), `scripts` (`~/.local/bin`), `arch` (Hyprland / waybar / greetd / qutebrowser), `gnupg`.

```sh
# from repo root
stow nvim              # link ~/.config/nvim → nvim/.config/nvim
stow -D nvim           # unlink
stow -R nvim           # restow (rebuild symlinks)
stow shell/zsh         # sub-packages need the subdir path
```

`.stow-local-ignore` keeps `README.md`, `installer.sh`, `docs`, `.git*` out of stowing. `.gitignore` excludes `lazy-lock.json`, `vfs.toml`, `settings.local.json`, and vendored tmux plugins — do not commit those even if regenerated locally.

## Neovim config (the bulk of this repo)

**The active config is `nvim/.config/nvim/`** — a kickstart.nvim fork. The siblings `nvim-dev/`, `nvim-lazy/`, `nvim-minimax/`, `nvim-scratchpad/` are experimental / scratch. Do not edit those unless the user names one explicitly; switch with `NVIM_APPNAME=nvim-dev nvim` (aliased as `vimdev` in `.zshrc`, or the `vv` fzf picker).

### Load order

**Leader is `<Space>`** and is set in `config/options.lua` _before_ `lazy-plugins` loads — preserve that ordering if you add setup steps.

### Plugin system

- Every file in `lua/plugins/*.lua` is auto-imported and must return a lazy.nvim spec; adding a plugin means adding a file there.
- `lua/plugins/inactive/` holds disabled specs — it is _not_ imported, so files there are inert until moved up one directory.
- Plugin versions pinned by `lazy-lock.json` (gitignored). Use `:Lazy sync` / `:Lazy update` inside Neovim rather than hand-editing specs.

### Formatting

Lua is formatted with **stylua** per `nvim/.config/nvim/.stylua.toml` (2-space indent, 160 col, single quotes, no call parens). Run `stylua <file>` before committing Lua changes.

### WSL specifics

`tools/wsl` (stow it on WSL only: on native Linux it would shadow the real tools) holds clipboard shims for `xclip`, `xsel`, `wl-paste`, `wl-copy` on top of win32yank, plus `wsl-clipboard-image` (PowerShell), so `xclip -t TARGETS` / `-t image/png -o` and `wl-paste -l` / `--type image/png` hand Windows clipboard images to tools such as Claude Code's Alt+V paste; non-text types they can't serve exit 1.

`config/options.lua` swaps in `win32yank.exe` for clipboard when `has('wsl')` is true — if clipboard breaks, confirm `win32yank.exe` is still on `$PATH`. `.zshrc` strips `/mnt/c` entries from `$PATH` on shell init, so Windows executables shelled out to from zsh must be referenced by absolute path.

## Shell (zsh)

`shell/zsh/.zshenv` puts `~/.local/bin` on PATH for every zsh, including non-interactive `ssh host cmd` (herdr saved machines, `--remote`), and sets `AGENT_BROWSER_IDLE_TIMEOUT_MS` (30 min): agent-browser 0.38 left its daemons, terminal-browser's included, running for days without it. `shell/zsh/.zshrc` launches or attaches herdr at login (tmux where herdr is missing), on the desktop after asking for the VPS key's passphrase when that key is locked (`unlock_vps_key`: herdr logs in to the VPS at once, and the prompt timed out behind its screen; the prompt is a KDE dialog with a 2-minute limit (`pinentry-auto`), and a missed one asks again in the terminal, Enter to retry or `s` to skip, since herdr's failed logins with a locked key failed by the dozen; then it writes `/run/user/UID/vps-key-login-done`, which the Hermes and Zen autostart entries wait for through `after-vps-unlock`, so their windows don't take the dialog's focus; the key then stays unlocked until shutdown), bootstraps **zinit**, loads **powerlevel10k** (config in `.p10k.zsh`), and turns on **vi-mode** bindings. Integrations wired via `eval`: `fzf`, `zoxide` (bound as `cd`), `direnv`. direnv stays off in agent shells, since `.envrc` files read secrets with `pass`: panes `ha` creates (`--env HERDR_AGENT_PANE=1`), panes herdr restored that have an agent (herdr keeps the agent but not the env; `herdr pane get` shows it as `agent` before the resume), and Claude's own shells (`CLAUDECODE`). `ha` also sets `AGENT_BROWSER_SESSION` to the agent's name in the panes it creates, so an agent that forgets agent-browser's `--session` doesn't land in the shared session `default`; `.zshrc` sets it again, from the pane label, in a pane herdr restored. Notable aliases: `vim`→`nvim`, `cat`→`bat`, `e`→`yazi-cwd` (cd-to-yazi helper), `lg`→`gpg-unlock-lazygit`.

## Scripts and agent tooling

The details live in path-scoped rules that load when you work with the matching files; read them first for any task about these areas, even before touching a file:

- `.claude/rules/scripts.md`: every script in `scripts/.local/bin` (tmux, herdr helpers, `lead`, `ht`, `hwt`, `hpr`, `sprint`, `abox-git`, `heavy-run`, runners, `vps-names`, misc).
- `.claude/rules/agents.md`: the Claude Code integration (`tools/claude`: settings, hooks, output styles, agents, skills, permission denies), agent definitions (`agents-gen`), and the agent setup (herdr, `ha`, `hp`, `hmail`, `dclaude`, `abox`, OpenCode, Codex, pi, Hermes).

When you change how a script or the agent tooling works, record it in the matching rules file, not here.

## Install / bootstrap

`installer.sh [--check] [--groups core,nvim,extra] [--nvim] [--yes]` installs the missing commands listed in `packages.tsv` (command, group, Arch package, apt package, note) with pacman or apt, prints the note for tools a distro doesn't package, and with `--nvim` runs Lazy sync and `MasonToolsInstallSync` headless. Groups: `core` (shell and scripts), `nvim` (Neovim, the cargo/go/node/tree-sitter its plugin builds and mason need), `extra` (opt-in desktop tools such as `pass`, which must stay off servers). When a config starts needing a new tool, add it to `packages.tsv`. Then `setup-agents` (see `.claude/rules/agents.md`) stows the configs and installs the agent tooling. The older README sections are manual notes.
