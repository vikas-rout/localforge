#!/usr/bin/env bash
# Sets up LocalForge on Linux or macOS without the desktop app: installs the engines that suit this
# computer, offers a model, writes the config and connects OpenCode.
# Usage: setup_localforge.sh [--yes] [--model FILE|none] [--no-opencode]   (see: localforge setup --help)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -x "$here/../.venv/bin/localforge" ]; then
  localforge="$here/../.venv/bin/localforge"
elif command -v localforge >/dev/null 2>&1; then
  localforge="$(command -v localforge)"
elif command -v uv >/dev/null 2>&1 && [ -f "$here/../pyproject.toml" ]; then
  (cd "$here/.." && uv sync)
  localforge="$here/../.venv/bin/localforge"
else
  echo "localforge was not found. Clone the repository, install uv, and run this script from scripts/." >&2
  exit 1
fi

"$localforge" setup "$@"
echo "Start it with: $localforge serve"
