#!/bin/sh
set -eu

REPO_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
INSTALL_SKILL=0

for arg in "$@"; do
  case "$arg" in
    --with-skill) INSTALL_SKILL=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--with-skill]"
      echo "  Symlinks render-farm into ~/.local/bin/render-farm."
      echo "  --with-skill  Also symlinks skills/render-farm into ~/.agents/skills/ (and ~/.claude/skills/ if present)."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

mkdir -p "$BIN_DIR"
chmod +x "${REPO_DIR}/render-farm"
ln -sfn "${REPO_DIR}/render-farm" "${BIN_DIR}/render-farm"
echo "Installed CLI:   ${BIN_DIR}/render-farm -> ${REPO_DIR}/render-farm"

if [ "$INSTALL_SKILL" -eq 1 ]; then
  mkdir -p "${HOME}/.agents/skills"
  ln -sfn "${REPO_DIR}/skills/render-farm" "${HOME}/.agents/skills/render-farm"
  echo "Installed skill: ${HOME}/.agents/skills/render-farm -> ${REPO_DIR}/skills/render-farm"
  if [ -d "${HOME}/.claude/skills" ]; then
    ln -sfn "${REPO_DIR}/skills/render-farm" "${HOME}/.claude/skills/render-farm"
    echo "Installed skill: ${HOME}/.claude/skills/render-farm -> ${REPO_DIR}/skills/render-farm"
  fi
fi

if [ ! -f "${HOME}/.config/render-farm/config.json" ]; then
  echo "Next: create ~/.config/render-farm/config.json (see SETUP.md) or run \`render-farm doctor --host <alias>\`."
fi

case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *) echo "Note: add ${BIN_DIR} to your PATH to invoke \`render-farm\` directly." ;;
esac
