#!/usr/bin/env bash
# Sets up LocalForge on Linux or macOS: detects the GPU tier, writes a config from the matching
# preset, checks the runtimes and connects OpenCode. Existing files are kept or backed up.
# Usage: setup_localforge.sh [--preset NAME] [--skip-opencode]
set -euo pipefail

preset=""
opencode=1
while [ $# -gt 0 ]; do
  case "$1" in
    --preset) preset="${2:?--preset needs a name}"; shift 2 ;;
    --skip-opencode) opencode=0; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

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

config="${XDG_CONFIG_HOME:-$HOME/.config}/localforge/localforge.yaml"
if [ -n "$preset" ]; then
  "$localforge" doctor --write-config "$config" --preset "$preset"
else
  "$localforge" doctor --write-config "$config"
fi
"$localforge" doctor --config "$config"

if ! command -v llama-server >/dev/null 2>&1; then
  echo "note: llama-server is not on PATH. Install llama.cpp or set llama_server.binary in the config."
fi
if [ "$opencode" -eq 1 ]; then
  "$localforge" init-opencode --config "$config"
fi

echo
echo "Next: set the model paths in $config"
echo "Then: $localforge serve"
