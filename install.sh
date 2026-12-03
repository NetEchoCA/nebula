#!/usr/bin/env bash
# Nebula installer: fresh Debian -> users, NAS mounts + guard, docker, apps, wiring.
#
#   install.sh [--config FILE|URL] [--reconfigure] [--non-interactive]
#              [--only step,step] [--skip step,step] [--adopt]
#
#   --preset FILE  KEY=VALUE defaults for the wizard (e.g. an offsite URL with its password);
#                  the file is deleted once read
#   --adopt   bring an existing (non-nebula) Docker server up to date: guard, backups,
#             alerts, UPS, cleanup, doctor – its apps, users, Docker and network stay as they are
#
# Steps (in order): machine base network users tailscale usb nas ups docker stack dockermgr backup finish
# (machine and finish only do something while restoring a server from its backup)
set -Eeuo pipefail

NEBULA_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export NEBULA_SRC
# shellcheck source=lib/common.sh
source "$NEBULA_SRC/lib/common.sh"
# shellcheck source=lib/wizard.sh
source "$NEBULA_SRC/lib/wizard.sh"
# shellcheck source=lib/adopt.sh
source "$NEBULA_SRC/lib/adopt.sh"
# shellcheck source=lib/restore.sh
source "$NEBULA_SRC/lib/restore.sh"

ALL_STEPS=(machine base network users tailscale usb nas ups docker stack dockermgr backup finish)
ADOPT_STEPS=(base usb nas ups dockermgr dashboard backup)
# An adopted server rebuilt on new hardware from its backup: the machine comes back first
# (users, SSH keys, software), then Docker, and its own app folders are restored and started
REBUILD_STEPS=(machine base network tailscale usb nas ups docker apps dockermgr dashboard backup finish)
ONLY="" SKIP="" CONFIG_SRC="" RECONFIGURE=0 ADOPT=0 PRESET=""

usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [[ $# -gt 0 ]]; do
  case $1 in
    --config) CONFIG_SRC=${2:?--config needs a file or URL}; shift 2 ;;
    --reconfigure) RECONFIGURE=1; shift ;;
    --adopt) ADOPT=1; shift ;;
    --preset) PRESET=${2:?--preset needs a file}; shift 2 ;;
    --non-interactive|-y) NONINTERACTIVE=1; shift ;;
    --only) ONLY=${2:?}; shift 2 ;;
    --skip) SKIP=${2:?}; shift 2 ;;
    -h|--help) usage 0 ;;
    *) warn "Unknown option: $1"; usage 1 ;;
  esac
done
export NONINTERACTIVE

require_root
mkdir -p "$NEBULA_ETC" "$NEBULA_STATE"
chmod 700 "$NEBULA_ETC"
touch "$NEBULA_LOG" && chmod 600 "$NEBULA_LOG"
trap 'die "Failed at line $LINENO: $BASH_COMMAND (log: $NEBULA_LOG)"' ERR

printf '%s' "$C_MAGENTA"
cat <<'EOF'
     _  _ ___ ___ _   _ _      _
    | \| | __| _ ) | | | |    /_\
    | .` | _|| _ \ |_| | |__ / _ \
    |_|\_|___|___/\___/|____/_/ \_\   server bootstrap
EOF
printf '%s\n' "$C_RESET"

# ---- configuration -----------------------------------------------------------
if [[ -n $CONFIG_SRC ]]; then
  if [[ $CONFIG_SRC =~ ^https?:// ]]; then
    command -v curl >/dev/null || { apt_update; apt_install curl ca-certificates; }
    curl -fsSL "$CONFIG_SRC" -o "$NEBULA_CONF.new" || die "Could not download $CONFIG_SRC"
  else
    cp "$CONFIG_SRC" "$NEBULA_CONF.new"
  fi
  [[ -f $NEBULA_CONF ]] && cp -a "$NEBULA_CONF" "$NEBULA_CONF.bak.$(date +%Y%m%d%H%M%S)"
  mv "$NEBULA_CONF.new" "$NEBULA_CONF"
  chmod 600 "$NEBULA_CONF"
  ok "Using config from $CONFIG_SRC"
elif [[ ! -f $NEBULA_CONF || $RECONFIGURE == 1 || ($ADOPT == 1 && ! -f $NEBULA_CONF) ]]; then
  have_tty || die "No $NEBULA_CONF and no terminal for the wizard. Use --config FILE|URL."
  if [[ -n $PRESET ]]; then
    [[ -r $PRESET ]] || die "Can't read --preset $PRESET"
    export NEBULA_PRESET="$PRESET"
  fi
  NEBULA_IN_WIZARD=1
  if ((ADOPT)); then wizard_adopt; else run_wizard; fi
  NEBULA_IN_WIZARD=0
  [[ -n $PRESET ]] && rm -f "$PRESET"
fi
load_config
validate_config
# An adopted server only gets the steps that don't touch its apps, Docker or network
if is_yes "${ADOPTED:-no}"; then
  if restoring; then ALL_STEPS=("${REBUILD_STEPS[@]}"); else ALL_STEPS=("${ADOPT_STEPS[@]}"); fi
fi

want_step() {
  local s=$1
  if [[ -n $ONLY ]]; then [[ ",$ONLY," == *",$s,"* ]] || return 1; fi
  [[ ",$SKIP," == *",$s,"* ]] && return 1
  return 0
}

for s in "${ALL_STEPS[@]}"; do
  if want_step "$s"; then
    # shellcheck source=/dev/null
    source "$NEBULA_SRC/lib/steps/$s.sh"
    "step_$s"
    # Steps can create users / change config-derived values; refresh them.
    load_config
  fi
done

# ---- summary ---------------------------------------------------------------
if is_yes "${ADOPTED:-no}"; then
  step "Done"
  info "Checking everything (nebula doctor)..."
  nebula_py doctor || warn "nebula doctor found problems (marked ✗ above) – fix them, then run: sudo nebula doctor"
elif want_step stack; then
  step "Done"
  nebula_py summary || true
  info "Checking everything (nebula doctor)..."
  nebula_py doctor || warn "nebula doctor found problems (marked ✗ above) – fix them, then run: sudo nebula doctor"
fi
if ((${#NEBULA_WARNINGS[@]})); then
  printf '\n%sThings that need a look:%s\n' "$C_YELLOW" "$C_RESET"
  printf '  - %s\n' "${NEBULA_WARNINGS[@]}"
fi
if [[ -f $NEBULA_STATE/reboot-needed ]]; then
  printf '\n%sReboot to finish:%s the fixed IP (and anything else marked above) applies after: sudo reboot\n' "$C_YELLOW" "$C_RESET"
fi
printf '\nConfig: %s   Secrets: %s   Log: %s\n' "$NEBULA_CONF" "$NEBULA_SECRETS" "$NEBULA_LOG"
printf 'Manage the server with: %snebula help%s\n' "$C_BOLD" "$C_RESET"
