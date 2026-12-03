#!/usr/bin/env bash
# Restore: rebuild a server on new hardware from its nebula backup, "as if nothing happened".
#
# The NAS copy comes first. If the NAS, its login, the backup password or the backup itself
# isn't usable, nova's offsite copy is used instead (over Tailscale). The wizard puts the old
# server's settings (/etc/nebula) and machine profile (lib/machine.py) in place and leaves
# $NEBULA_STATE/restore-pending; the install steps then rebuild the machine (users, SSH host
# keys, software, fixed IP, Tailscale), put every app's data back and start the apps.

RESTORE_WORK=/run/nebula-restore

# restic on the chosen backup (R_REPO, R_PASSWORD). --no-lock: the wizard only reads, and the
# NAS is mounted read-only (restic would otherwise retry its lock file forever)
rr() { RESTIC_PASSWORD="$R_PASSWORD" RESTIC_CACHE_DIR="$RESTORE_WORK/cache" restic --no-lock -r "$R_REPO" "$@" </dev/null; }

restore_tools() {
  local need=()
  command -v restic >/dev/null 2>&1 || need+=(restic)
  command -v mount.cifs >/dev/null 2>&1 || need+=(cifs-utils)
  command -v curl >/dev/null 2>&1 || need+=(curl ca-certificates)
  command -v ssh >/dev/null 2>&1 || need+=(openssh-client)
  if ((${#need[@]})); then
    info "Installing ${need[*]}..."
    apt_update
    apt_install "${need[@]}" || true
  fi
  command -v restic >/dev/null 2>&1 || die "Couldn't install restic"
}

wizard_restore() {
  section "Restore from a backup"
  restore_tools
  mkdir -p "$RESTORE_WORK"; chmod 700 "$RESTORE_WORK"
  R_REPO="" R_PASSWORD="" R_FROM="" R_WHEN="" R_KIND="" R_MNT=""
  local usb_n
  usb_n="$(nebula_py usb-disks 2>/dev/null | awk -F'\t' '$6 == "keep"' | wc -l)"
  if ((usb_n)); then
    tprintf '    1) on a USB drive plugged in here (%s found) – the local copy (first choice)\n' "$usb_n"
  else
    tprintf '    1) on the NAS – the local copy (first choice)\n'
  fi
  tprintf '    2) on nova – the offsite copy, over Tailscale (if the local copy is broken)\n'
  ((usb_n)) && tprintf '    3) on a NAS\n'
  local pick=1 go=yes local_ok=0
  ask pick "Where's the backup?" 1
  if [[ $pick == 2 ]]; then
    restore_from_nova || die "Couldn't use nova's copy – nothing was changed on this server"
    restore_apply; return 0
  fi
  if ((usb_n)) && [[ $pick != 3 ]]; then
    restore_from_usb && local_ok=1
  else
    restore_from_nas && local_ok=1
  fi
  if ((!local_ok)); then
    restore_unmount
    ask_yn go "Use nova's offsite copy instead?"
    [[ $go == yes ]] || die "Restore cancelled – nothing was changed on this server"
    restore_from_nova || die "Couldn't use nova's copy either – nothing was changed on this server"
  fi
  restore_apply
}

restore_unmount() {
  if [[ -n ${R_MNT:-} ]] && mountpoint -q "$R_MNT"; then umount "$R_MNT" 2>/dev/null || true; fi
  return 0
}

# ---- a USB drive's copy -------------------------------------------------------------
# Each USB drive with a filesystem is mounted read-only under /run/nebula-restore/usb in
# turn until one holds nebula backups; the install's usb step mounts the drives for good
# afterwards (the wizard's "keep its files" keeps them as they are).
restore_from_usb() {
  local r id dev size model serial state fstype uuid detail base="${BACKUP_PATH:-backups/nebula}" c
  R_MNT=$RESTORE_WORK/usb
  mkdir -p "$R_MNT"
  while IFS= read -r r; do
    IFS=$'\t' read -r id dev size model serial state fstype uuid detail <<<"$r"
    [[ $state == keep ]] || continue
    [[ $fstype == ntfs ]] && fstype=ntfs3
    mount -t "$fstype" -o ro "/dev/disk/by-uuid/$uuid" "$R_MNT" 2>>"$NEBULA_LOG" || continue
    for c in "$R_MNT/$base"/*/config; do
      if [[ -f $c ]]; then
        info "Backups found on the USB drive $model ($size)."
        restore_pick_server "$R_MNT" "the USB drive $model" || return 1
        R_KIND=usb      # the local copy: the restored config's BACKUP_SHARE is that drive's folder
        return 0
      fi
    done
    umount "$R_MNT" 2>/dev/null || true
  done < <(nebula_py usb-disks 2>/dev/null)
  warn "None of the USB drives has nebula backups in $base"
  return 1
}

# ---- the NAS copy -------------------------------------------------------------------
# 0 = a usable backup was found (R_*); 1 = it can't be used (the reason was shown)
restore_from_nas() {
  info "Connect to the NAS that holds the backups."
  _ensure_smbclient || { warn "Couldn't install smbclient to reach the NAS"; return 1; }
  local auth="" PROBE_OK=0 PROBE_ERROR="" PROBE_SHARES="" again
  while true; do
    ask NAS_HOST "NAS address"
    ask SMB_USERNAME "NAS username (blank = guest)"
    [[ -n $SMB_USERNAME ]] && ask_secret_once SMB_PASSWORD "NAS password for $SMB_USERNAME"
    [[ -n $auth && $auth != - ]] && rm -f "$auth"
    auth="$(_smb_authfile)"
    eval "$(nebula_py smb-shares "$NAS_HOST" "$auth")"
    [[ $PROBE_OK == 1 ]] && break
    warn "$PROBE_ERROR"
    again=yes; ask_yn again "Try again? (no = use nova's copy)"
    if [[ $again != yes ]]; then [[ -n $auth && $auth != - ]] && rm -f "$auth"; return 1; fi
  done
  [[ -n $auth && $auth != - ]] && rm -f "$auth"

  local -a shares=(); local i def=1 pick share
  mapfile -t shares <<<"$PROBE_SHARES"
  for i in "${!shares[@]}"; do
    tprintf '    %2d) %s\n' $((i + 1)) "${shares[$i]}"
    case ${shares[$i],,} in backup*|media|multimedia|storage) def=$((i + 1)) ;; esac
  done
  ask pick "Which share has the backups?" "$def"
  [[ $pick =~ ^[0-9]+$ ]] && ((pick >= 1 && pick <= ${#shares[@]})) || pick=$def
  share="${shares[$((pick - 1))]}"

  local creds=$RESTORE_WORK/creds
  R_MNT=$RESTORE_WORK/nas
  mkdir -p "$R_MNT"
  ( umask 077
    printf 'username=%s\npassword=%s\n' "${SMB_USERNAME:-guest}" "${SMB_PASSWORD:-}" >"$creds"
    if [[ -n ${SMB_DOMAIN:-} ]]; then printf 'domain=%s\n' "$SMB_DOMAIN" >>"$creds"; fi )
  if ! mountpoint -q "$R_MNT" && ! mount -t cifs "//$NAS_HOST/$share" "$R_MNT" -o "credentials=$creds,ro,vers=${SMB_VERSION:-3.0}"; then
    rm -f "$creds"; warn "Couldn't mount //$NAS_HOST/$share"; return 1
  fi
  rm -f "$creds"

  restore_pick_server "$R_MNT" "//$NAS_HOST/$share" || return 1
  R_KIND=nas
}

# Find the backed-up servers under DIR (a mounted share, or a USB drive),
# pick one, check its password and the backup itself. Sets R_FROM, R_REPO, R_PASSWORD, R_WHEN.
restore_pick_server() {
  local dir=$1 label=$2 base="${BACKUP_PATH:-backups/nebula}" r i def pick
  local -a servers=()
  while true; do
    servers=()
    for r in "$dir/$base"/*/config; do [[ -f $r ]] && servers+=("$(basename "$(dirname "$r")")"); done
    ((${#servers[@]})) && break
    warn "No nebula backups in $label/$base"
    ask base "Folder inside the share that holds them (blank = use nova's copy)" ""
    [[ -n $base ]] || return 1
  done
  def=1
  for i in "${!servers[@]}"; do
    tprintf '    %2d) %s\n' $((i + 1)) "${servers[$i]}"
    [[ ${servers[$i],,} == "$(hostname -s | tr '[:upper:]' '[:lower:]')" ]] && def=$((i + 1))
  done
  ask pick "Which server to restore?" "$def"
  [[ $pick =~ ^[0-9]+$ ]] && ((pick >= 1 && pick <= ${#servers[@]})) || pick=$def
  R_FROM="${servers[$((pick - 1))]}"
  R_REPO="$dir/$base/$R_FROM"
  restore_password || return 1
  restore_check || return 1
  local use=yes
  ask_yn use "Restore $R_FROM from this backup of $R_WHEN? (no = use nova's copy)"
  [[ $use == yes ]] || return 1
}

restore_password() {
  local tries=0
  while true; do
    ask_secret_once R_PASSWORD "Backup password for ${R_FROM:-this server}"
    rr cat config >/dev/null 2>&1 && return 0
    tries=$((tries + 1))
    tprintf '  %sThat password doesn'"'"'t open the backup – try again.%s\n' "$C_YELLOW" "$C_RESET"
    if ((tries >= 3)) || ! have_tty; then return 1; fi
  done
}

# Checks the backup's structure (not every byte – that would read it all) and finds the
# latest complete snapshot: R_WHEN, and R_FROM from it if it wasn't known.
restore_check() {
  info "Checking the backup..."
  if ! rr check >"$RESTORE_WORK/check.log" 2>&1; then
    warn "The backup is damaged: $(grep -iE 'error|fatal' "$RESTORE_WORK/check.log" | head -2 | tr '\n' ' ')"
    return 1
  fi
  local js
  js="$(rr snapshots --json 2>/dev/null)" || js="[]"
  R_WHEN="" R_APPS=""
  eval "$(python3 -c '
import datetime, json, re, shlex, sys
want = sys.argv[1].lower()
def local(t):   # restic: 2026-12-01T07:26:39.123456789Z or +01:00 -> local time
    t = re.sub(r"(\.\d{6})\d*", r"\1", t).replace("Z", "+00:00")
    try:
        return datetime.datetime.fromisoformat(t).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return t[:16].replace("T", " ")
snaps = json.load(sys.stdin) or []
mine = [s for s in snaps if "system" in (s.get("tags") or []) and (not want or s.get("hostname", "").lower() == want)]
if mine:
    last = max(mine, key=lambda s: s["time"])
    host = last.get("hostname", "")
    apps = sorted({t[4:] for s in snaps if s.get("hostname") == host for t in s.get("tags") or [] if t.startswith("app:")})
    print("R_FROM=" + shlex.quote(host))
    print("R_WHEN=" + shlex.quote(local(last["time"])))
    print("R_APPS=" + shlex.quote(" ".join(apps)))
' "${R_FROM:-}" <<<"$js" 2>/dev/null)"
  if [[ -z $R_WHEN ]]; then warn "No complete backup of ${R_FROM:-the server} in it"; return 1; fi
  ok "Backup of $R_FROM is sound – latest $R_WHEN, apps: ${R_APPS:-none}"
}

# ---- nova's offsite copy --------------------------------------------------------------
restore_from_nova() {
  section "nova's offsite copy"
  local nova=${NOVA_PUBLIC:-100.86.28.69:8000} name
  name=${R_FROM:-$(hostname -s)}; name=${name,,}
  ask name "The server's name on nova (its offsite folder, e.g. plexserver)" "$name"
  name=${name,,}
  restore_tailscale "$name" "$nova" || return 1
  R_REPO=""
  restore_nova_address "$name" "$nova" || return 1
  R_FROM=""
  restore_password || return 1
  restore_check || return 1
  local use=yes
  ask_yn use "Restore $R_FROM from nova's copy of $R_WHEN?"
  [[ $use == yes ]] || return 1
  R_KIND=offsite
}

restore_tailscale() {   # NAME NOVA – joined, and nova's backup server reachable
  local name=$1 nova=$2 ans
  ts_load
  if tcp_open "${nova%%:*}" "${nova##*:}"; then
    ok "nova's backup server ($nova) is reachable"; return 0      # e.g. on your own network
  elif ts_up; then
    ok "Tailscale is connected ($(tailscale ip -4 2>/dev/null | head -1))"
  else
    info "nova is reached over Tailscale. Sign this server in with the account the old server used"
    info "(your friend's, for their server), so it gets the same access to nova's backups."
    info "Delete the old $name in the admin console first (Machines), so this one gets its name."
    ( TAILSCALE=yes TS_HOSTNAME=$name TS_ADVERTISE_ROUTES="" TS_EXIT_NODE=no TS_SSH=no TS_AUTHKEY="" TS_API_KEY=""
      step_tailscale ) || true
    ts_up || { warn "This server isn't on Tailscale – it can't reach nova"; return 1; }
  fi
  while ! tcp_open "${nova%%:*}" "${nova##*:}"; do
    warn "This server can't reach nova's backup server ($nova)."
    tprintf '  The account it is signed in with needs access to nova. For a friend, on your laptop:\n'
    tprintf '    %s./tailnet.py add-friend <name> <their email> <their home network>%s\n' "$C_BOLD" "$C_RESET"
    have_tty || return 1
    ans=""; ask ans "Press Enter to check again (s = give up)" ""
    [[ ${ans,,} == s* ]] && return 1
  done
  ok "nova's backup server is reachable"
}

# The offsite address (with its login) – fetched from nova, or pasted. Sets R_REPO.
restore_nova_address() {
  local name=$1 nova=$2 pick=1
  tprintf '    1) fetch it from nova (you type nova'"'"'s SSH and sudo passwords)\n'
  tprintf '    2) paste it (on your laptop: offsite.sh url %s copies it)\n' "$name"
  ask pick "nova's address and login for $name" 1
  if [[ $pick != 2 ]] && restore_fetch_address "$name" "$nova"; then return 0; fi
  [[ $pick != 2 ]] && info "Then paste it: on your laptop run  offsite.sh url $name  (it copies it to the clipboard)."
  while true; do
    ask_secret_once R_REPO "nova's address for $name, rest:http://... (hidden)"
    [[ $R_REPO == rest:* ]] && return 0
    warn "That isn't a rest:http://... address."
    have_tty || return 1
  done
}

# offsite.sh url NAME on this server. A friend's server may not SSH to nova; with a
# Tailscale API access token (typed here, kept in memory only) nebula opens tcp:22 to nova
# for that friend for these few seconds and closes it again (tailnet.py nova-ssh).
restore_fetch_address() {
  local name=$1 nova=$2 ip tok="" opened=0 f i
  local tn=(python3 "$NEBULA_SRC/tailnet.py")
  ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1); exit}}')"
  if ! tcp_open "${nova%%:*}" 22; then
    info "This server can't reach nova's SSH (a friend's account only may while setting up)."
    info "With a Tailscale API access token, nebula opens it for this friend for a moment and closes it again."
    info "Make one at https://login.tailscale.com/admin/settings/keys (Generate access token, 1 day),"
    info "and revoke it once the restore is done. It isn't saved anywhere."
    ask_secret_once tok "Tailscale API access token (hidden; blank = paste the address instead)"
    [[ -n $tok ]] || return 1
    if ! TS_API_KEY=$tok NEBULA_TAILNET_BACKUPS=$RESTORE_WORK/tailnet "${tn[@]}" nova-ssh "$ip" on </dev/tty; then
      tok=""; warn "Couldn't open tcp:22 to nova"; return 1
    fi
    opened=1
    for i in $(seq 1 30); do tcp_open "${nova%%:*}" 22 && break; sleep 2; done
  fi
  f="$RESTORE_WORK/offsite-url"
  rm -f "$f"
  info "nova's SSH password (unless a key works), then its sudo password. Neither is saved."
  OFFSITE_URL_FILE=$f NOVA_PUBLIC=$nova bash "$NEBULA_SRC/offsite.sh" url "$name" </dev/tty || true
  R_REPO="$(head -1 "$f" 2>/dev/null || true)"; rm -f "$f"
  if ((opened)); then
    if TS_API_KEY=$tok NEBULA_TAILNET_BACKUPS=$RESTORE_WORK/tailnet "${tn[@]}" nova-ssh "$ip" off --yes </dev/tty; then
      ok "tcp:22 to nova closed again"
    else
      warn "Couldn't close tcp:22 to nova – on your laptop run: tailnet.py nova-ssh $ip off"
    fi
    rm -rf "${RESTORE_WORK:?}/tailnet"
    warn "Revoke the Tailscale API access token now: https://login.tailscale.com/admin/settings/keys"
  fi
  tok=""
  [[ $R_REPO == rest:* ]] || { R_REPO=""; warn "Didn't get the address from nova"; return 1; }
  ok "Got $name's address on nova: $(mask_url "$R_REPO")"
}

# ---- put the settings in place ----------------------------------------------------------
restore_apply() {
  info "Restoring $R_FROM's settings..."
  local work=$RESTORE_WORK/system staging=$NEBULA_STATE/backup-staging
  rm -rf "$work"
  if ! rr restore latest --host "$R_FROM" --tag system --target "$work" \
         --include "$NEBULA_ETC" --include "$staging/machine" --quiet >/dev/null; then
    restore_unmount; die "Couldn't restore the settings"
  fi
  [[ -f $work$NEBULA_CONF ]] || { restore_unmount; die "The backup has no nebula.conf"; }
  [[ -f $NEBULA_CONF ]] && cp -a "$NEBULA_CONF" "$NEBULA_CONF.before-restore"
  cp -a "$work$NEBULA_ETC/." "$NEBULA_ETC/"
  chmod 600 "$NEBULA_CONF" "$NEBULA_SECRETS" 2>/dev/null || true
  rm -rf "$RESTORE_MACHINE"
  if [[ -f $work$staging/machine/profile.json ]]; then
    mkdir -p "$(dirname "$RESTORE_MACHINE")"; chmod 700 "$(dirname "$RESTORE_MACHINE")"
    mv "$work$staging/machine" "$RESTORE_MACHINE"
  else
    warn "This backup is older than nebula's machine profile: users, software and network are set up from the settings only"
  fi
  rm -rf "$work" "$RESTORE_WORK/cache"
  restore_unmount

  # Things that may differ on the new machine
  local cur_nas=${NAS_HOST:-} cur_user=${SMB_USERNAME:-} cur_pass=${SMB_PASSWORD:-}
  # shellcheck disable=SC1090
  source "$NEBULA_CONF"
  local -a over=(BACKUP_PASSWORD="$R_PASSWORD")
  if [[ $R_KIND == nas && -n $cur_nas ]]; then
    over+=(NAS_HOST="$cur_nas")
    # an adopted server's NAS login file comes back with the machine profile
    is_yes "${ADOPTED:-no}" || over+=(SMB_USERNAME="$cur_user" SMB_PASSWORD="$cur_pass")
  elif [[ $R_KIND == offsite ]]; then
    over+=(BACKUP_SECONDARY="$R_REPO")
  fi
  # usb: nothing to change – the drives are found again by their UUIDs, and the backups stay
  # on the drive the config names (R_REPO was only the wizard's read-only mount of it)
  local M_STATIC=no M_ADDRESS="" M_GATEWAY="" M_DNS="" M_TS=no M_TS_HOSTNAME="" M_TS_ROUTES="" M_TS_EXIT=no M_TS_SSH=no
  if [[ -f $RESTORE_MACHINE/profile.json ]]; then
    eval "$(python3 "$NEBULA_SRC/lib/machine.py" env "$RESTORE_MACHINE")"
  fi
  # the old fixed IP (nebula's own setting, else the one the machine had)
  local addr="" gw="" dns=""
  if is_yes "${STATIC_IP:-no}" && [[ -n ${STATIC_ADDRESS:-} ]]; then
    addr=$STATIC_ADDRESS gw=${STATIC_GATEWAY:-} dns=${STATIC_DNS:-}
  elif [[ $M_STATIC == yes && -n $M_ADDRESS ]]; then
    addr=$M_ADDRESS gw=$M_GATEWAY dns=$M_DNS
  fi
  if [[ -n $addr ]]; then
    local keep=yes
    ask_yn keep "Use $R_FROM's fixed IP ${addr%/*}? (only if the old server is switched off)"
    if [[ $keep != yes ]]; then
      local cur; cur="$(ip -o -4 addr show dev "$(ip -4 route show default | awk '{print $5; exit}')" 2>/dev/null | awk '{print $4; exit}')"
      ask addr "Fixed address for this server" "$cur"
    fi
    over+=(STATIC_IP=yes STATIC_ADDRESS="$addr")
    [[ -n $gw ]] && over+=(STATIC_GATEWAY="$gw")
    [[ -n $dns ]] && over+=(STATIC_DNS="$dns")
  fi
  # Tailscale as the old machine had it (an adopted server's config leaves it alone)
  if [[ $M_TS == yes ]] && ! is_yes "${TAILSCALE:-no}"; then
    over+=(TAILSCALE=yes TS_HOSTNAME="$M_TS_HOSTNAME" TS_ADVERTISE_ROUTES="$M_TS_ROUTES" TS_EXIT_NODE="$M_TS_EXIT" TS_SSH="$M_TS_SSH")
  fi
  if { [[ $M_TS == yes ]] || is_yes "${TAILSCALE:-no}"; } && ! ts_up 2>/dev/null; then
    info "The install signs this server into Tailscale (a login link). Before that, delete the old"
    info "${M_TS_HOSTNAME:-$R_FROM} in the admin console (Machines) so this one gets its name, and sign in"
    info "with the account the old server used (your friend's, for their server)."
  fi
  {
    printf '\n# >>> nebula restore (%s, from %s backup of %s) >>>\n' "$(date -I)" "$R_KIND" "$R_WHEN"
    local kv
    for kv in "${over[@]}"; do printf '%s=%q\n' "${kv%%=*}" "${kv#*=}"; done
    printf '# <<< nebula restore <<<\n'
  } >>"$NEBULA_CONF"
  mkdir -p "$NEBULA_STATE"
  ( umask 077
    printf 'RESTORE_FROM=%q\nRESTORE_SNAPSHOT_TIME=%q\nRESTORE_KIND=%q\n' "$R_FROM" "$R_WHEN" "$R_KIND" >"$NEBULA_STATE/restore-pending" )
  R_PASSWORD="" R_REPO=""
  ok "Settings of $R_FROM restored – the install now rebuilds it and puts every app's data back"
}
