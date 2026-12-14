#!/usr/bin/env bash
# Install PhoneCodex and its system tools on macOS with Homebrew.
# Run from anywhere: scripts/install-macos.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${PHONECODEX_INSTALL_MODE:-tailscale}"

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is required for this installer: https://brew.sh" >&2
  exit 1
fi

brew install python tmux ttyd pipx tailscale cloudflared

# Homebrew's Python is externally managed (PEP 668); pipx keeps PhoneCodex in its own venv.
pipx install --force "$REPO_ROOT"
pipx ensurepath >/dev/null 2>&1 || true
if ! command -v phonecodex >/dev/null 2>&1; then
  export PATH="$HOME/.local/bin:$PATH"
fi

phonecodex doctor
phonecodex service install --mode "$MODE"
