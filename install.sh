#!/bin/sh
set -eu

repo="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
bin="$HOME/.local/bin"
skill=0
for option in "$@"; do
  case "$option" in
    --with-skill) skill=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--with-skill]"
      echo "Link this checkout into ~/.local/bin and optionally agent skill directories."
      exit 0 ;;
    *) echo "Unknown option: $option" >&2; exit 1 ;;
  esac
done

check_link() {
  if [ -L "$2" ] && [ "$(readlink "$2")" = "$1" ]; then
    return
  fi
  if [ -e "$2" ] || [ -L "$2" ]; then
    echo "Keeping existing $2. Move it aside or use ./render-farm directly." >&2
    exit 1
  fi
}

make_link() {
  if [ ! -L "$2" ]; then
    mkdir -p "$(dirname "$2")"
    ln -s "$1" "$2"
  fi
  echo "$2 -> $1"
}

# Check every destination before creating any links. Never replace a file or
# accidentally install inside an existing directory with the same name.
for fn in check_link make_link; do
  "$fn" "$repo/render-farm" "$bin/render-farm"
  if [ "$skill" -eq 1 ]; then
    "$fn" "$repo/skills/render-farm" "$HOME/.agents/skills/render-farm"
    if [ -d "$HOME/.claude/skills" ]; then
      "$fn" "$repo/skills/render-farm" "$HOME/.claude/skills/render-farm"
    fi
  fi
done
case ":${PATH}:" in
  *":${bin}:"*) ;;
  *) echo "Add $bin to PATH to use render-farm outside this checkout." ;;
esac
echo "Check Blender with ./render-farm doctor --mode local"
