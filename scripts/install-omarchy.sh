#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="$HOME/.config/omarchy/plugins/jay.github-desktop"

mkdir -p "$PLUGIN_DIR" "$PLUGIN_DIR/i18n"

cp "$REPO_DIR/manifest.json" "$PLUGIN_DIR/"
cp "$REPO_DIR/Main.qml" "$PLUGIN_DIR/"
cp "$REPO_DIR/Panel.qml" "$PLUGIN_DIR/"
cp "$REPO_DIR/GitHubCardContent.qml" "$PLUGIN_DIR/"
cp "$REPO_DIR/fetch_github.py" "$PLUGIN_DIR/"
cp "$REPO_DIR/i18n/"*.json "$PLUGIN_DIR/i18n/"
chmod +x "$PLUGIN_DIR/fetch_github.py"

if command -v omarchy >/dev/null 2>&1; then
  omarchy plugin validate "$PLUGIN_DIR"
fi

if command -v omarchy-shell >/dev/null 2>&1; then
  omarchy-shell shell reloadPlugins >/dev/null 2>&1 || true
fi

echo "Installed Omarchy plugin to $PLUGIN_DIR"
