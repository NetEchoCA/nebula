#!/usr/bin/env bash
# Shared helpers for nebula. Sourced by install.sh, bin/nebula and the steps.

NEBULA_ETC="${NEBULA_ETC:-/etc/nebula}"
NEBULA_CONF="${NEBULA_CONF:-$NEBULA_ETC/nebula.conf}"
NEBULA_SECRETS="${NEBULA_SECRETS:-$NEBULA_ETC/secrets.env}"
NEBULA_STATE="${NEBULA_STATE:-/var/lib/nebula}"
RESTORE_MACHINE="$NEBULA_STATE/restore/machine"   # the old machine's profile while restoring
NEBULA_LOG="${NEBULA_LOG:-/var/log/nebula-install.log}"

# Colours whenever a person is watching: the terminal, even when the output is also piped
# into a log (e.g. | tee). NO_COLOR=1 (or TERM=dumb) turns them off.
_nebula_color() {
  [[ -z ${NO_COLOR:-} && ${TERM:-dumb} != dumb ]] || return 1
  [[ -t 1 ]] || { : >/dev/tty; } 2>/dev/null
}
if _nebula_color; then
  C_RESET=$'\033[0m'; C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'
  C_RED=$'\033[1;31m'; C_GREEN=$'\033[1;32m'; C_YELLOW=$'\033[1;33m'; C_BLUE=$'\033[1;34m'
  C_MAGENTA=$'\033[1;35m'; C_CYAN=$'\033[1;36m'; C_GRAY=$'\033[90m'; C_DEF=$'\033[33m'; C_TITLE=$'\033[1;97m'
  export NEBULA_COLOR=1
else
  C_RESET=""; C_BOLD=""; C_DIM=""; C_RED=""; C_GREEN=""; C_YELLOW=""; C_BLUE=""
  C_MAGENTA=""; C_CYAN=""; C_GRAY=""; C_DEF=""; C_TITLE=""
fi
if [[ ${LC_ALL:-${LC_CTYPE:-${LANG:-}}} =~ [Uu][Tt][Ff]-?8 ]]; then
  S_OK="✓" S_WARN="!" S_FAIL="✗" S_INFO="•" S_RULE="━" S_STEP="▶"
else
  S_OK="ok" S_WARN="!" S_FAIL="x" S_INFO="-" S_RULE="=" S_STEP=">"
fi

_ts() { date '+%H:%M:%S'; }
_logfile() { [[ -w "$(dirname "$NEBULA_LOG")" ]] && printf '%s %s\n' "$(date -Is)" "$*" >>"$NEBULA_LOG" 2>/dev/null; return 0; }
step()  { printf '\n%s%s %s%s\n' "$C_BLUE" "$S_STEP" "$*" "$C_RESET"; _logfile "STEP $*"; }
# During the wizard, status lines go straight to the terminal like the questions do, so
# they stay in order even when the output is piped into a log.
_say() { if [[ ${NEBULA_IN_WIZARD:-0} == 1 ]] && { : >/dev/tty; } 2>/dev/null; then cat >/dev/tty; else cat >&"$1"; fi; }
info()  {   # in the wizard a bullet, during the install a (grey) time
  if [[ ${NEBULA_IN_WIZARD:-0} == 1 ]]; then printf '%s%s%s %s\n' "$C_BLUE" "$S_INFO" "$C_RESET" "$*" | _say 1
  else printf '%s%s%s %s\n' "$C_GRAY" "$(_ts)" "$C_RESET" "$*"; fi
  _logfile "INFO $*"
}
ok()    { printf '%s%s%s %s\n' "$C_GREEN" "$S_OK" "$C_RESET" "$*" | _say 1; _logfile "OK   $*"; }
warn()  { printf '%s%s %s%s\n' "$C_YELLOW" "$S_WARN" "$*" "$C_RESET" | _say 2; _logfile "WARN $*"; NEBULA_WARNINGS+=("$*"); }
die()   { printf '%s%s %s%s\n' "$C_RED" "$S_FAIL" "$*" "$C_RESET" >&2; _logfile "FAIL $*"; exit 1; }
declare -ga NEBULA_WARNINGS=()

require_root() { [[ $EUID -eq 0 ]] || die "Run as root (sudo $0)."; }

# ---- prompting (works when the script itself is piped into sh) -------------
NONINTERACTIVE="${NONINTERACTIVE:-0}"
have_tty() { [[ $NONINTERACTIVE != 1 ]] && { : </dev/tty; } 2>/dev/null; }

# ask VAR "Question" [default]   – default falls back to the variable's current value
ask() {
  local __var=$1 __q=$2 __def=${3-${!1-}} __ans
  if ! have_tty; then printf -v "$__var" '%s' "$__def"; return 0; fi
  printf '%s?%s %s%s%s%s: ' "$C_CYAN" "$C_RESET" "$C_BOLD" "$__q" "$C_RESET" "${__def:+ ${C_DEF}[$__def]${C_RESET}}" >/dev/tty
  IFS= read -r __ans </dev/tty || true
  if [[ $__ans == - ]]; then printf -v "$__var" ''; return 0; fi    # "-" clears a value
  printf -v "$__var" '%s' "${__ans:-$__def}"
}

# ask_secret VAR "Question"  – hidden input, asks twice; empty keeps the current value
ask_secret() {
  local __var=$1 __q=$2 __a __b __cur=${!1-}
  if ! have_tty; then return 0; fi
  while true; do
    printf '%s?%s %s%s%s%s: ' "$C_CYAN" "$C_RESET" "$C_BOLD" "$__q" "$C_RESET" "${__cur:+ ${C_DEF}[keep current]${C_RESET}}" >/dev/tty
    IFS= read -rs __a </dev/tty || true; printf '\n' >/dev/tty
    if [[ -z $__a ]]; then printf -v "$__var" '%s' "$__cur"; return 0; fi
    printf '  confirm: ' >/dev/tty
    IFS= read -rs __b </dev/tty || true; printf '\n' >/dev/tty
    [[ $__a == "$__b" ]] && { printf -v "$__var" '%s' "$__a"; return 0; }
    printf '  %sdid not match, try again%s\n' "$C_YELLOW" "$C_RESET" >/dev/tty
  done
}

# ask_secret_once VAR "Question"  – hidden input asked once: for an existing password that is
# checked right away (the backup's, the NAS's), where typing it twice adds nothing
ask_secret_once() {
  local __var=$1 __q=$2 __a
  if ! have_tty; then return 0; fi
  printf '%s?%s %s%s%s: ' "$C_CYAN" "$C_RESET" "$C_BOLD" "$__q" "$C_RESET" >/dev/tty
  IFS= read -rs __a </dev/tty || true; printf '\n' >/dev/tty
  printf -v "$__var" '%s' "$__a"
}

# ask_yn VAR "Question"  – stores yes/no; default from the current value
ask_yn() {
  local __var=$1 __q=$2 __def=${!1-no} __ans __hint
  [[ $__def == yes ]] && __hint="Y/n" || __hint="y/N"
  if ! have_tty; then return 0; fi
  printf '%s?%s %s%s%s %s[%s]%s: ' "$C_CYAN" "$C_RESET" "$C_BOLD" "$__q" "$C_RESET" "$C_DEF" "$__hint" "$C_RESET" >/dev/tty
  IFS= read -r __ans </dev/tty || true
  case "${__ans,,}" in
    y|yes) printf -v "$__var" yes ;;
    n|no)  printf -v "$__var" no ;;
    *)     printf -v "$__var" '%s' "$__def" ;;
  esac
}

# printf to the terminal (prompts, menus), or stderr when there is none
# shellcheck disable=SC2059  # callers pass the format string
tprintf() {
  local __out
  # shellcheck disable=SC2059
  __out="$(printf "$@"; printf x)"; __out=${__out%x}
  # menu numbers ("  2) ...", "1) Synology   2) QNAP") in colour
  [[ -n $C_CYAN ]] && __out="$(printf '%s' "$__out" | sed -E "s/(^ +|   )([0-9]+\))/\1${C_CYAN}\2${C_RESET}/g"; printf x)" && __out=${__out%x}
  if have_tty; then printf '%s' "$__out" >/dev/tty; else printf '%s' "$__out" >&2; fi
}

# section "Name" – a wizard section heading: a coloured bar with the name in it
section() {
  local name="$*"; local t=" $name " fill=$((58 - ${#name} - 5)) bar
  ((fill < 3)) && fill=3
  bar="$(printf "%${fill}s" "" | sed "s/ /$S_RULE/g")"
  tprintf '\n%s%s%s%s%s%s%s%s\n' "$C_MAGENTA" "$S_RULE$S_RULE$S_RULE" "$C_RESET" "$C_TITLE" "$t" "$C_RESET$C_MAGENTA" "$bar" "$C_RESET"
}

is_yes() { [[ ${1,,} =~ ^(1|y|yes|true|on)$ ]]; }

# ---- config ----------------------------------------------------------------
load_config() {
  [[ -r $NEBULA_CONF ]] || die "No config at $NEBULA_CONF"
  set -a
  # shellcheck disable=SC1090
  source "$NEBULA_CONF"
  # shellcheck disable=SC1090
  [[ -r $NEBULA_SECRETS ]] && source "$NEBULA_SECRETS"
  set +a
  derive_config
}

# conf_set VAR VALUE – change VAR in nebula.conf everywhere it is set (else add it)
conf_set() {
  local old_umask; old_umask="$(umask)"; umask 077
  NEBULA_LINE="$1=$(printf %q "$2")" awk -v var="$1" '
    BEGIN { l = ENVIRON["NEBULA_LINE"] }
    index($0, var "=") == 1 { print l; done = 1; next }
    { print }
    END { if (!done) print l }' "$NEBULA_CONF" >"$NEBULA_CONF.new"
  umask "$old_umask"
  chmod 600 "$NEBULA_CONF.new"; mv "$NEBULA_CONF.new" "$NEBULA_CONF"
}

# The "dockeradmin" group owns the apps folder (/srv/docker); its members can manage the apps.
# Members: the admin user nebula creates (ADMIN_USER, e.g. alex), the account made when Debian
# was installed (the first regular user, usually netecho), whoever ran sudo, any other admin
# logins (SUDO_USERS) and the user dockermgr-web runs Compose as. Takes effect at next login.
dockeradmin_members() {
  local u first managed=""
  getent group dockeradmin >/dev/null || groupadd dockeradmin
  first="$(getent passwd 1000 | cut -d: -f1)"
  [[ -r /etc/dockermgr-wrapper.conf ]] && managed="$(sed -nE 's#^MANAGED_USER=([a-z_][a-z0-9_-]*)$#\1#p' /etc/dockermgr-wrapper.conf | head -1)"
  for u in ${ADMIN_USER:-} $first ${SUDO_USER:-} ${SUDO_USERS:-} $managed; do
    [[ $u == root ]] && continue
    if id "$u" >/dev/null 2>&1 && ! id -nG "$u" | tr ' ' '\n' | grep -qx dockeradmin; then
      usermod -aG dockeradmin "$u" && info "$u is now in the dockeradmin group (manages the apps)"
    fi
  done
  return 0
}

# Values computed from the config, exported for the python engine.
derive_config() {
  set -a
  NEBULA_HOME="${NEBULA_HOME:-/opt/nebula}"
  # <app>.<SERVER_LABEL>.<BASE_DOMAIN> unless DOMAIN is given outright
  if [[ -z ${DOMAIN:-} && -n ${SERVER_LABEL:-} ]]; then DOMAIN="$SERVER_LABEL.${BASE_DOMAIN:-netecho.ca}"; fi
  # The admin account's real home (or where useradd will create it)
  ADMIN_HOME=""
  [[ -n ${ADMIN_USER:-} ]] && ADMIN_HOME="$(getent passwd "$ADMIN_USER" 2>/dev/null | cut -d: -f6 || true)"
  ADMIN_HOME="${ADMIN_HOME:-/home/${ADMIN_USER:-ADMIN_USER_NOT_SET}}"
  # One folder per app (compose.yml, .env and its data), owned by the server, not a person
  DOCKER_ROOT="${DOCKER_ROOT:-/srv/docker}"
  STACK_DIR="$DOCKER_ROOT"
  SMB_CREDENTIALS_FILE="${SMB_CREDENTIALS_FILE:-$ADMIN_HOME/.smbcredentials}"
  TZ="${TIMEZONE:-Etc/UTC}"
  if id "$ADMIN_USER" >/dev/null 2>&1; then
    PUID="$(id -u "$ADMIN_USER")"; PGID="$(id -g "$ADMIN_USER")"
  else
    PUID=1000; PGID=1000
  fi
  HOST_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1); exit}}')"
  HOST_IP="${HOST_IP:-127.0.0.1}"
  # A fixed address from the config wins (it may only take effect after a reboot)
  if [[ ${STATIC_IP:-no} =~ ^(1|y|yes|true|on)$ && -n ${STATIC_ADDRESS:-} ]]; then HOST_IP="${STATIC_ADDRESS%/*}"; fi
  HOST_CIDR="$(ip -o -4 addr show 2>/dev/null | awk -v ip="$HOST_IP" '{split($4,a,"/"); if (a[1]==ip) {print $4; exit}}')"
  if [[ -z $HOST_CIDR && ${STATIC_IP:-no} =~ ^(1|y|yes|true|on)$ ]]; then HOST_CIDR="${STATIC_ADDRESS:-}"; fi
  HOST_NAME="$(hostname -s 2>/dev/null || hostname)"
  HOST_FQDN="$(hostname -f 2>/dev/null || echo "$HOST_NAME")"
  set +a
}

app_enabled() { [[ " ${APPS:-} " == *" $1 "* ]]; }

# Iterate NAS shares: prints "remote<TAB>mountpoint" lines
nas_shares() {
  local entry
  for entry in ${NAS_SHARES:-}; do
    [[ $entry == *=* ]] || { warn "Ignoring NAS_SHARES entry without '=': $entry"; continue; }
    printf '%s\t%s\n' "${entry%%=*}" "${entry#*=}"
  done
}

# USB hard drives (USB=yes): each drive in USB_DISKS ("fstype:UUID") is mounted on its own
# folder under USB_DISK_ROOT, and mergerfs pools them at USB_ROOT.
usb_on() { [[ ${USB:-no} =~ ^(1|y|yes|true|on)$ && -n ${USB_DISKS:-} ]]; }
usb_disk_mp() {   # usb_disk_mp UUID -> /mnt/disks/usb-1a2b3c4d
  local s=${1//[^A-Za-z0-9]/}; s=${s,,}
  printf '%s/usb-%s' "${USB_DISK_ROOT:-/mnt/disks}" "${s:0:8}"
}
# One line per drive: "fstype<TAB>UUID<TAB>mountpoint"
usb_disks() {
  usb_on || return 0
  local e
  for e in $USB_DISKS; do printf '%s\t%s\t%s\n' "${e%%:*}" "${e#*:}" "$(usb_disk_mp "${e#*:}")"; done
}

# The pool is only usable with every drive in it: while one is missing, its locked folder on
# the system disk is still a branch, and writes that land there fail
usb_pool_ok() {
  local fs uuid mp
  mountpoint -q "${USB_ROOT:-/mnt/usb}" || return 1
  while IFS=$'\t' read -r fs uuid mp; do mountpoint -q "$mp" || return 1; done < <(usb_disks)
  timeout 15 stat -t "${USB_ROOT:-/mnt/usb}" >/dev/null 2>&1
}

# Every storage mountpoint nebula looks after: NAS shares, the USB pool, then each USB drive
storage_mountpoints() {
  { nas_shares | cut -f2; usb_on && echo "${USB_ROOT:-/mnt/usb}"; usb_disks | cut -f3; } | sed '/^$/d'
}

# A URL with its login hidden: rest:http://user:pass@host/ -> rest:http://***@host/
mask_url() { sed -E 's#(://)[^@/]+@#\1***@#' <<<"$1"; }

# apt-get update that survives one broken third-party source (e.g. a dead vendor repo):
# warn, name the source, carry on – Debian's own lists still update.
apt_update() {
  local out rc=0
  out="$(apt-get update -qq 2>&1)" || rc=$?
  if ((rc)); then
    local bad
    bad="$(grep -oE "https?://[^ ']+" <<<"$out" | sort -u | head -3 | tr '\n' ' ')"
    warn "apt update had errors from: ${bad:-a package source} – continuing (fix or remove that source in /etc/apt/sources.list.d)"
  fi
  return 0
}

apt_install() {
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$@" >/dev/null
}

# Run the python engine with the current environment; its warnings join ours.
# shellcheck disable=SC2153  # NEBULA_SRC is set by the caller
nebula_py() {
  local wf rc=0 line
  wf="$(mktemp)"
  NEBULA_WARN_FILE="$wf" python3 "$NEBULA_SRC/lib/nebula.py" "$@" || rc=$?
  while IFS= read -r line; do [[ -n $line ]] && NEBULA_WARNINGS+=("$line"); done <"$wf"
  rm -f "$wf"
  return "$rc"
}

# A server being rebuilt from its backup (the restore wizard left this; the finish step clears it)
restoring() { [[ -f $NEBULA_STATE/restore-pending ]]; }

# restore_mark KEY – note that a part of the restore is done (a re-run doesn't redo it)
restore_mark() { restoring && printf '%s=1\n' "$1" >>"$NEBULA_STATE/restore-pending"; return 0; }

# lib/machine.py (the old machine's users, software, network...); its warnings join ours
machine_py() {
  local wf rc=0 line
  wf="$(mktemp)"
  NEBULA_WARN_FILE="$wf" python3 "$NEBULA_SRC/lib/machine.py" "$@" || rc=$?
  while IFS= read -r line; do [[ -n $line ]] && NEBULA_WARNINGS+=("$line"); done <"$wf"
  rm -f "$wf"
  return "$rc"
}

# ---- compose: one project per app folder in DOCKER_ROOT (dockermgr-web layout) ----
nebula_apps() {
  if [[ ${ADOPTED:-no} =~ ^(1|y|yes|true|on)$ ]]; then
    # every folder with a compose file, like dockermgr-web sees them
    local d
    for d in "$STACK_DIR"/*/; do [[ -n "$(nebula_compose_file "${d%/}")" ]] && basename "$d"; done
    return 0
  fi
  [[ -r $STACK_DIR/enabled-apps ]] || die "Apps not rendered yet; run: nebula deploy"
  grep -v '^$' "$STACK_DIR/enabled-apps"
}

nebula_compose_file() {   # the compose file in an app folder (the names dockermgr-web accepts)
  local f
  for f in compose.yml compose.yaml docker-compose.yml docker-compose.yaml; do
    [[ -f $1/$f ]] && { printf '%s' "$1/$f"; return 0; }
  done
  return 0
}

# The app folder that holds a service/container name (e.g. gluetun -> qbittorrent).
nebula_app_for() {
  local name=$1 d
  [[ -f $STACK_DIR/$name/compose.yml ]] && { printf '%s' "$name"; return 0; }
  for d in "$STACK_DIR"/*/; do
    if grep -qE "^  $name:\$|container_name: \"?$name\"?\$" "$d/compose.yml" 2>/dev/null; then
      basename "$d"; return 0
    fi
  done
  return 1
}

# nebula_compose_app APP ARGS... – run with a clean environment so only the app's
# .env applies, exactly as when dockermgr-web runs it (no drift, no surprise recreates).
nebula_compose_app() {
  local app=$1; shift
  env -i PATH="$PATH" HOME="${HOME:-/root}" ${PLEX_CLAIM:+PLEX_CLAIM="$PLEX_CLAIM"} \
    docker compose --project-directory "$STACK_DIR/$app" -f "$(nebula_compose_file "$STACK_DIR/$app")" "$@"
}

# nebula_compose ARGS... – the same compose command for every enabled app
nebula_compose() {
  local app
  while IFS= read -r app; do
    nebula_compose_app "$app" "$@"
  done < <(nebula_apps)
}

nebula_network() {
  docker network inspect nebula >/dev/null 2>&1 || docker network create nebula >/dev/null
}
