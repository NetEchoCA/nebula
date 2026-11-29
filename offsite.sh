#!/usr/bin/env bash
# nebula offsite – keep other servers' restic backups on nova (TrueNAS + rest-server).
#
# Run it on any laptop that has SSH key access to nova. It asks for your sudo password
# on nova and needs nothing else on the laptop: the logins live on nova, root-only.
#
#   curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s -- add alex-server
#   curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s -- list
#   ... url NAME       copy NAME's offsite address (with its login) to the clipboard
#   ... remove NAME    turn NAME's login off (its backups are kept)
#
# add NAME [QUOTA_GB] (default 50) is safe to re-run. It creates NAME's dataset with
# that quota, then a login that can only reach NAME's own backups, and checks that
# the backup server accepts it before saying so. It sets up the backup app and the
# snapshot task too if nova doesn't have them yet. NAME is the server's hostname in
# lower case.
#
# Settings (env): NOVA_SSH (user@host; default netecho@192.168.1.2, then netecho@100.86.28.69),
# NOVA_PUBLIC (address the servers use, default 100.86.28.69:8000), NOVA_DATASET
# (default Storage/backup/nebula), NOVA_APP (default nebula-backups), OFFSITE_PASSWORD
# (with add: an existing login's password, to keep it instead of making a new one).
set -euo pipefail

NOVA_PUBLIC=${NOVA_PUBLIC:-100.86.28.69:8000}
NOVA_DATASET=${NOVA_DATASET:-Storage/backup/nebula}
NOVA_APP=${NOVA_APP:-nebula-backups}
SELF="curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s --"

die() { printf 'offsite: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<EOF
Usage: offsite.sh add NAME [QUOTA_GB] | list | url NAME | remove NAME
  e.g. $SELF add alex-server
EOF
  exit "${1:-2}"
}
mask_url() { sed -E 's#(://)[^@/]+@#\1***@#' <<<"$1"; }

copy_clip() {
  if [[ -n ${WAYLAND_DISPLAY:-} ]] && command -v wl-copy >/dev/null; then printf %s "$1" | wl-copy && return; fi
  if [[ -n ${DISPLAY:-} ]] && command -v xclip >/dev/null; then printf %s "$1" | xclip -selection clipboard && return; fi
  if [[ -n ${DISPLAY:-} ]] && command -v xsel >/dev/null; then printf %s "$1" | xsel -b -i && return; fi
  if command -v pbcopy >/dev/null; then printf %s "$1" | pbcopy && return; fi
  return 1
}

# ---------------------------------------------------------------- runs on nova, as root
remote_script() {
  cat <<'REMOTE'
set -euo pipefail
DS=$1 APP=$2 PUBLIC=$3 CMD=$4; shift 4
DATA=/mnt/$DS
LOGINS=/mnt/${DS%/*}/.nebula-offsite-logins      # NAME=password, root-only, outside what rest-server serves
HTPASSWD=$DATA/.htpasswd
say() { printf '   %s\n' "$*"; }
die() { printf '!! %s\n' "$*"; exit 1; }
cid() { docker ps -q --filter "label=com.docker.compose.project=ix-$APP" --filter status=running | head -1; }
wait_container() {
  local i c
  for i in $(seq 1 45); do c=$(cid); [[ -n $c ]] && { echo "$c"; return 0; }; sleep 2; done
  return 1
}
ds_exists() { zfs list -H -o name "$1" >/dev/null 2>&1; }
login_of() { [[ -f $LOGINS ]] && sed -n "s/^$1=//p" "$LOGINS" | head -1; return 0; }
in_htpasswd() { [[ -f $HTPASSWD ]] && grep -q "^$1:" "$HTPASSWD"; }
http_code() { curl -s -o /dev/null -m 10 -w '%{http_code}' -u "$1:$2" "http://127.0.0.1:8000/$3/config" || true; }
login_ok() { case "$(http_code "$1" "$2" "$1")" in 200|404) return 0 ;; esac; return 1; }   # 404 = no backup yet

save_login() {   # NAME [PASSWORD]  (no password = forget NAME)
  local old_umask; old_umask=$(umask); umask 077
  { [[ -f $LOGINS ]] && grep -v "^$1=" "$LOGINS"; [[ -n ${2:-} ]] && printf '%s=%s\n' "$1" "$2"; } >"$LOGINS.new" || true
  umask "$old_umask"
  chown root:root "$LOGINS.new"; chmod 600 "$LOGINS.new"; mv "$LOGINS.new" "$LOGINS"
}

# rest-server reads its logins file again on SIGHUP; if it still hasn't after a while,
# restart the app (a few seconds; a backup running right then retries).
reload_logins() {   # predicate...: wait until it's true
  local i c
  c=$(cid); [[ -n $c ]] && docker kill -s HUP "$c" >/dev/null 2>&1 || true
  for i in $(seq 1 15); do "$@" && return 0; sleep 2; done
  say "Restarting the backup server so it reads the logins again..."
  midclt call -j app.stop "$APP" >/dev/null 2>&1 || true
  midclt call -j app.start "$APP" >/dev/null
  wait_container >/dev/null || return 1
  for i in $(seq 1 30); do "$@" && return 0; sleep 2; done
  return 1
}

ensure_base() {
  if ! ds_exists "$DS"; then
    midclt call pool.dataset.create "{\"name\":\"$DS\",\"comments\":\"nebula: offsite restic backups (app $APP)\"}" >/dev/null
    chown 568:568 "$DATA"
    say "Made dataset $DS"
  fi
  if ! midclt call app.query "[[\"name\",\"=\",\"$APP\"]]" '{"select":["name"]}' | grep -q "\"$APP\""; then
    say "Setting up the backup app $APP (rest-server, port 8000)..."
    midclt call -j app.create "$(python3 - "$APP" "$DATA" <<'PY'
import json, sys
app, data = sys.argv[1:]
compose = f'''services:
  rest-server:
    image: restic/rest-server:0.14.0
    restart: unless-stopped
    user: "568:568"
    ports:
      - "8000:8000"
    environment:
      OPTIONS: "--private-repos"
    volumes:
      - {data}:/data
'''
print(json.dumps({"custom_app": True, "app_name": app, "custom_compose_config_string": compose}))
PY
)" >/dev/null
  fi
  if ! midclt call pool.snapshottask.query "[[\"dataset\",\"=\",\"$DS\"]]" '{"select":["id"]}' | grep -q '"id"'; then
    midclt call pool.snapshottask.create "{\"dataset\":\"$DS\",\"recursive\":true,\"lifetime_value\":30,\"lifetime_unit\":\"DAY\",\"naming_schema\":\"nebula-%Y-%m-%d_%H-%M\",\"schedule\":{\"minute\":\"0\",\"hour\":\"7\",\"dom\":\"*\",\"month\":\"*\",\"dow\":\"*\"},\"enabled\":true}" >/dev/null
    say "Made the snapshot task (daily 07:00, kept 30 days; the servers can't delete these)"
  fi
}

valid_name() { [[ $1 =~ ^[a-z0-9][a-z0-9-]{0,40}$ ]] || die "'$1': use the server's hostname in lower case (letters, digits, -)"; }

cmd_add() {
  local name=$1 quota=${2:-50} pass c other code
  valid_name "$name"
  if ! [[ $quota =~ ^[1-9][0-9]*$ ]]; then die "quota is a number of GiB"; fi
  ensure_base
  c=$(wait_container) || die "The backup app $APP isn't running – check Apps in the TrueNAS UI"

  if ds_exists "$DS/$name"; then
    say "Dataset $DS/$name already there (quota $(zfs get -H -o value quota "$DS/$name"))"
  else
    midclt call pool.dataset.create "{\"name\":\"$DS/$name\",\"quota\":$((quota * 1024 * 1024 * 1024)),\"comments\":\"nebula: $name backups (${quota} GiB quota)\"}" >/dev/null
    say "Made dataset $DS/$name (quota ${quota} GiB)"
  fi
  chown 568:568 "$DATA/$name"

  pass=$(login_of "$name")
  if [[ -z $pass ]]; then
    if [[ -n ${OFFSITE_PASSWORD:-} ]]; then pass=$OFFSITE_PASSWORD
    elif in_htpasswd "$name"; then
      die "$name already has a login on nova that isn't recorded. Re-run with OFFSITE_PASSWORD=<its password> to keep it, or 'remove $name' first to make a new one (its server then needs the new address)."
    else pass=$(openssl rand -hex 24)
    fi
  fi
  if login_ok "$name" "$pass"; then
    say "Login $name already works"
  else
    docker exec "$c" create_user "$name" "$pass" >/dev/null 2>&1
    reload_logins login_ok "$name" "$pass" || die "The backup server still refuses the new login – check the $APP app on nova"
    say "Login $name made, and the backup server accepts it"
  fi
  save_login "$name" "$pass"

  other=$(sed -n 's/=.*//p' "$LOGINS" | grep -vx "$name" | head -1 || true)
  if [[ -n $other ]]; then
    code=$(http_code "$name" "$pass" "$other")
    case $code in 401|403) say "and it can't reach $other's backups (good)" ;;
      *) die "$name's login could read $other's backups (HTTP $code) – is --private-repos still set on $APP?" ;; esac
  fi
  printf '@@URL rest:http://%s:%s@%s/%s/\n' "$name" "$pass" "$PUBLIC" "$name"
}

cmd_url() {
  local pass; valid_name "$1"; pass=$(login_of "$1")
  [[ -n $pass ]] || die "No login for $1 on nova (add it first)"
  printf '@@URL rest:http://%s:%s@%s/%s/\n' "$1" "$pass" "$PUBLIC" "$1"
}

cmd_list() {
  local n used quota s snaps count last login
  ds_exists "$DS" || die "$DS doesn't exist yet – nothing added"
  printf '   %-20s %8s %8s %-6s %9s  %s\n' SERVER USED QUOTA LOGIN SNAPSHOTS "LAST BACKUP"
  while read -r n used quota; do
    s=${n##*/}; snaps="$DATA/$s/snapshots"
    count=$(find "$snaps" -type f 2>/dev/null | wc -l)
    last=$(find "$snaps" -type f -printf '%T@ %TY-%Tm-%Td %TH:%TM\n' 2>/dev/null | sort -n | tail -1 | cut -d' ' -f2-)
    if in_htpasswd "$s"; then login=yes; else login=no; fi
    printf '   %-20s %8s %8s %-6s %9s  %s\n' "$s" "$used" "$quota" "$login" "$count" "${last:-never}"
  done < <(zfs list -H -o name,used,quota -r -d 1 "$DS" | tail -n +2)
  [[ -f $HTPASSWD ]] && while IFS=: read -r s _; do
    [[ -n $(login_of "$s") ]] || say "($s's login works but isn't recorded here – re-run add with OFFSITE_PASSWORD to record it)"
  done <"$HTPASSWD"
  return 0
}

cmd_remove() {
  local name=$1 c
  valid_name "$name"
  if in_htpasswd "$name"; then
    # rewrite in place so the file keeps rest-server's owner
    grep -v "^$name:" "$HTPASSWD" >"$HTPASSWD.tmp" || true
    cat "$HTPASSWD.tmp" >"$HTPASSWD"; rm -f "$HTPASSWD.tmp"
    gone() { [[ $(http_code "$name" x "$name") == 401 ]]; }
    reload_logins gone || true
    say "Login $name turned off"
  else
    say "$name has no login"
  fi
  save_login "$name"
  ds_exists "$DS/$name" && say "Its backups are kept in $DS/$name – delete that dataset in TrueNAS (Datasets) once you're sure."
  return 0
}

case $CMD in
  add) cmd_add "$@" ;;
  url) cmd_url "$@" ;;
  list) cmd_list ;;
  remove) cmd_remove "$@" ;;
  *) die "unknown command $CMD" ;;
esac
REMOTE
}

# ---------------------------------------------------------------- runs on the laptop
pick_host() {
  local h
  if [[ -n ${NOVA_SSH:-} ]]; then echo "$NOVA_SSH"; return; fi
  for h in netecho@192.168.1.2 netecho@100.86.28.69; do
    if ssh -o BatchMode=yes -o ConnectTimeout=6 "$h" true 2>/dev/null; then echo "$h"; return; fi
  done
  die "Can't reach nova with an SSH key (tried netecho@192.168.1.2 and netecho@100.86.28.69). Copy this laptop's key there first: ssh-copy-id netecho@192.168.1.2"
}

main() {
  local cmd=${1:-}; shift || true
  case $cmd in
    add | url | remove) [[ -n ${1:-} ]] || usage ;;
    list) ;;
    -h | --help | help) usage 0 ;;
    *) usage ;;
  esac
  local host pw="" url="" line rc=0 preset=""
  host=$(pick_host)
  if ! ssh -o BatchMode=yes "$host" 'sudo -n true' 2>/dev/null; then
    { exec 3</dev/tty; } 2>/dev/null || die "Needs your sudo password on nova: run this in a terminal (not from a script with no keyboard)."
    printf 'sudo password for %s on nova: ' "${host%@*}" >/dev/tty
    IFS= read -rs pw <&3; printf '\n' >/dev/tty; exec 3<&-
    printf '%s\n' "$pw" | ssh -o BatchMode=yes "$host" "sudo -k -S -p '' true" 2>/dev/null || die "nova didn't accept that sudo password"
  fi
  [[ -n ${OFFSITE_PASSWORD:-} ]] && preset="OFFSITE_PASSWORD=$(printf %q "$OFFSITE_PASSWORD")"
  local args; args=$(printf '%q ' "$NOVA_DATASET" "$NOVA_APP" "$NOVA_PUBLIC" "$cmd" "$@")
  local sudo_cmd="sudo -n bash -s -- $args"
  [[ -n $pw ]] && sudo_cmd="sudo -k -S -p '' bash -s -- $args"

  while IFS= read -r line; do
    if [[ $line == '@@URL '* ]]; then url=${line#@@URL }; else printf '%s\n' "$line"; fi
  done < <({ [[ -n $pw ]] && printf '%s\n' "$pw"; printf '%s\n' "$preset"; remote_script; } \
    | ssh -o BatchMode=yes "$host" "$sudo_cmd" 2>&1)
  wait $! || rc=$?
  pw=""
  ((rc == 0)) || exit "$rc"

  [[ -n $url ]] || exit 0
  local name=$1
  if copy_clip "$url"; then
    printf '\nOffsite address for %s copied to the clipboard:\n   %s\n' "$name" "$(mask_url "$url")"
    printf 'Paste it when the nebula wizard asks for the offsite copy (it is not shown as you paste).\n'
  elif [[ $cmd == url ]]; then
    printf '\nOffsite address for %s (keep it private):\n%s\n' "$name" "$url"
  else
    printf '\nOffsite address for %s: %s\n' "$name" "$(mask_url "$url")"
    printf 'To see it with its login, run in a terminal:  %s url %s\n' "$SELF" "$name"
  fi

  if [[ $cmd == add ]]; then
    local tip=""
    command -v tailscale >/dev/null && tip=$(tailscale ip -4 "$name" 2>/dev/null | head -1 || true)
    cat <<EOF

Tailscale: $name must be allowed to reach nova on port 8000 (and nothing else; skip what is already there).
In the Tailscale admin console > Access controls:
  - in "hosts", add:   "$name": "${tip:-<its Tailscale IP, from: tailscale ip -4 $name>}",
  - in the grant whose dst is ["nova", "192.168.1.2"] and ip ["tcp:8000"], add "$name" to "src".
EOF
  fi
}

main "$@"
