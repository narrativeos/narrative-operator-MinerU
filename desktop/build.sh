#!/usr/bin/env bash
# Prepare the desktop wheelhouse and (optionally) build the Tauri app.
#
# Usage:
#   bash desktop/build.sh              # wheelhouse + tauri build
#   SKIP_TAURI_BUILD=1 bash desktop/build.sh   # wheelhouse only
#
# Steps:
#   1. Build a DocVortex wheel from the pinned public commit.
#   2. Build a MinerU wheel from a temporary copy of the repository with the
#      docvortex git dependency patched to a plain registry name, so the
#      bundled docvortex wheel satisfies it via --find-links at install time.
set -euo pipefail

DOC_VORTEX_REF="${DOC_VORTEX_REF:-2e2f3a0edfa559c5a9a8420e36aecf9b2afadc8d}"

DESKTOP_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"
WHEELS_DIR="$DESKTOP_DIR/src-tauri/resources/wheels"
TMP="$(mktemp -d)"

cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

mkdir -p "$WHEELS_DIR"

# ── 1. DocVortex wheel (pinned commit, public repo) ───────────────────
echo "[build] cloning DocVortex @ $DOC_VORTEX_REF"
git clone --quiet https://github.com/narrativeos/DocVortex.git "$TMP/docvortex"
git -C "$TMP/docvortex" checkout --quiet "$DOC_VORTEX_REF"
echo "[build] building docvortex wheel"
uv build "$TMP/docvortex" --wheel -o "$WHEELS_DIR"

# ── 2. MinerU wheel (patched docvortex dependency) ────────────────────
SRC="$TMP/mineru-src"
mkdir -p "$SRC"
cp -R "$REPO_ROOT/mineru" "$SRC/mineru"
cp "$REPO_ROOT/pyproject.toml" "$SRC/pyproject.toml"
cp "$REPO_ROOT/README.md" "$SRC/README.md"
[ -f "$REPO_ROOT/LICENSE.md" ] && cp "$REPO_ROOT/LICENSE.md" "$SRC/LICENSE.md"

if ! grep -Eq '"docvortex @ git\+(ssh|https?)://' "$SRC/pyproject.toml"; then
  echo "[build] ERROR: docvortex git dependency not found in pyproject.toml" >&2
  exit 1
fi
sed -i.bak -E 's#"docvortex @ git\+(ssh|https?)://[^"]*"#"docvortex"#' "$SRC/pyproject.toml"
rm -f "$SRC/pyproject.toml.bak"

echo "[build] building mineru wheel"
uv build "$SRC" --wheel -o "$WHEELS_DIR"

echo "[build] wheelhouse ready:"
ls -1 "$WHEELS_DIR"

if [ "${SKIP_TAURI_BUILD:-0}" != "1" ]; then
  cd "$DESKTOP_DIR"
  npm install
  npx tauri build
fi
