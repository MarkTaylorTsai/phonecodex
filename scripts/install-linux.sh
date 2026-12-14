#!/usr/bin/env bash
# Install PhoneCodex and its system tools on Linux (or Ubuntu/Debian under WSL2).
# Run from anywhere: scripts/install-linux.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${PHONECODEX_INSTALL_MODE:-tailscale}"

warn() { echo "phonecodex install: $*" >&2; }

if command -v dnf >/dev/null 2>&1; then
  sudo dnf install -y python3 python3-pip tmux
  for optional in ttyd pipx tailscale cloudflared; do
    if dnf list --available "$optional" >/dev/null 2>&1 || rpm -q "$optional" >/dev/null 2>&1; then
      sudo dnf install -y "$optional"
    fi
  done
elif command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y python3 python3-pip python3-venv tmux
  for optional in ttyd pipx tailscale cloudflared; do
    if apt-cache show "$optional" >/dev/null 2>&1; then
      sudo apt-get install -y "$optional"
    fi
  done
elif command -v pacman >/dev/null 2>&1; then
  sudo pacman -S --needed --noconfirm python tmux ttyd python-pipx
  for optional in tailscale cloudflared; do
    if pacman -Si "$optional" >/dev/null 2>&1; then
      sudo pacman -S --needed --noconfirm "$optional"
    fi
  done
else
  warn "unknown package manager; install python3, tmux, ttyd, and optionally tailscale and cloudflared yourself."
fi

command -v ttyd >/dev/null 2>&1 || warn "ttyd is not installed; get it from https://github.com/tsl0922/ttyd before running sessions."
command -v tailscale >/dev/null 2>&1 || warn "tailscale is not installed; add Tailscale's package repository (https://tailscale.com/download/linux) for tailnet access."

# Many distributions mark the system Python as externally managed (PEP 668),
# so prefer pipx and fall back to a user install.
if command -v pipx >/dev/null 2>&1; then
  pipx install --force "$REPO_ROOT"
  pipx ensurepath >/dev/null 2>&1 || true
else
  python3 -m pip install --user "$REPO_ROOT"
fi

if ! command -v phonecodex >/dev/null 2>&1; then
  export PATH="$HOME/.local/bin:$PATH"
fi
if ! command -v phonecodex >/dev/null 2>&1; then
  warn "phonecodex is installed but not on PATH; add ~/.local/bin to PATH and rerun 'phonecodex doctor'."
  exit 1
fi

phonecodex doctor
phonecodex service install --mode "$MODE"
