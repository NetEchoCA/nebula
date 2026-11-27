#!/bin/sh
# Nebula bootstrap. On a fresh Debian server run ONE of:
#
#   curl -fsSL https://nebula.netecho.ca/deploy.sh | sh
#   wget -qO-  https://nebula.netecho.ca/deploy.sh | sh        (fresh Debian ships wget, not curl)
#
# Pass options to the installer after "sh -s --", e.g.
#   curl -fsSL https://nebula.netecho.ca/deploy.sh | sh -s -- --config https://example.com/my-nebula.conf
#
# This script is POSIX sh on purpose (it is piped into `sh`, which is dash on Debian).
# Everything is wrapped in main() so a half-downloaded script never runs.

main() {
  set -eu

  NEBULA_REPO="${NEBULA_REPO:-https://github.com/NetEchoCA/nebula.git}"
  NEBULA_BRANCH="${NEBULA_BRANCH:-main}"
  NEBULA_SRC="${NEBULA_SRC:-/opt/nebula/src}"

  say() { printf '\033[1;35m[nebula]\033[0m %s\n' "$*"; }
  die() { printf '\033[1;31m[nebula] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

  SUDO=""
  if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
      SUDO="sudo"
      say "Not running as root; using sudo."
    else
      die "Run this as root (sudo is not installed yet). Try:  su -   then run the same command again."
    fi
  fi

  if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case "${ID:-}" in
      debian) ;;
      *) say "WARNING: nebula targets Debian; detected '${ID:-unknown}'. Continuing anyway." ;;
    esac
  fi

  if ! command -v git >/dev/null 2>&1; then
    say "Installing git..."
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get update -qq
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git ca-certificates >/dev/null
  fi

  if [ -d "$NEBULA_SRC/.git" ]; then
    say "Updating $NEBULA_SRC ($NEBULA_BRANCH)..."
    $SUDO git -C "$NEBULA_SRC" fetch --quiet origin "$NEBULA_BRANCH"
    $SUDO git -C "$NEBULA_SRC" reset --quiet --hard "origin/$NEBULA_BRANCH"
  else
    say "Cloning $NEBULA_REPO into $NEBULA_SRC..."
    $SUDO mkdir -p "$(dirname "$NEBULA_SRC")"
    $SUDO git clone --quiet --branch "$NEBULA_BRANCH" "$NEBULA_REPO" "$NEBULA_SRC"
  fi

  say "Starting installer..."
  exec $SUDO bash "$NEBULA_SRC/install.sh" "$@"
}

main "$@"
