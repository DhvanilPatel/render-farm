#!/bin/sh
set -eu

REPO_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "$BIN_DIR"
chmod +x "${REPO_DIR}/render-farm"
ln -sfn "${REPO_DIR}/render-farm" "${BIN_DIR}/render-farm"

echo "Installed symlink: ${BIN_DIR}/render-farm -> ${REPO_DIR}/render-farm"
case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *) echo "Note: add ${BIN_DIR} to your PATH to invoke \`render-farm\` directly." ;;
esac
