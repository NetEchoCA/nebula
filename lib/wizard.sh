#!/usr/bin/env bash
# shellcheck source=steps/ups.sh
source "${NEBULA_SRC:-$(dirname "${BASH_SOURCE[0]}")/..}/lib/steps/ups.sh"
# First-run wizard: asks the important questions and writes /etc/nebula/nebula.conf.

ALL_APPS=(homepage npm sonarr radarr lidarr prowlarr bazarr qbittorrent sabnzbd plex tautulli seerr jellyfin immich code-server)
declare -A APP_DESC=(
  [homepage]="Homepage dashboard (auto-configured)"
  [npm]="Nginx Proxy Manager (reverse proxy + SSL)"
  [sonarr]="Sonarr (TV)"            [radarr]="Radarr (movies)"
  [lidarr]="Lidarr (music)"         [prowlarr]="Prowlarr (indexers)"
  [bazarr]="Bazarr (subtitles)"     [qbittorrent]="qBittorrent (torrents)"
  [sabnzbd]="SABnzbd (usenet)"      [plex]="Plex Media Server"
  [jellyfin]="Jellyfin (media server)" [immich]="Immich (photos)"
  [code-server]="VS Code in the browser"
  [tautulli]="Tautulli (Plex stats & history)"
  [seerr]="Seerr (movie & show requests; replaces Overseerr)"
)

WIZARD_VARS=(
  SERVER_HOSTNAME TIMEZONE STATIC_IP STATIC_ADDRESS STATIC_GATEWAY STATIC_DNS ADMIN_USER ADMIN_PASSWORD_HASH SUDO_USERS SSH_GITHUB_KEYS
  NAS_HOST NAS_SHARES SMB_USERNAME SMB_PASSWORD SMB_DOMAIN SMB_VERSION
  USB USB_DISKS USB_FORMAT
  LIB_MOVIES LIB_TV LIB_MUSIC DL_TORRENTS DL_USENET
  MEDIA_ROOT PHOTOS_ROOT APPS APP_USERNAME APP_PASSWORD APP_EMAIL
  QBIT_VPN VPN_SERVICE_PROVIDER VPN_TYPE WIREGUARD_PRIVATE_KEY WIREGUARD_ADDRESSES
  OPENVPN_USER OPENVPN_PASSWORD SERVER_COUNTRIES
  USENET_HOST USENET_PORT USENET_SSL USENET_USERNAME USENET_PASSWORD USENET_CONNECTIONS
  NZBGEEK_API_KEY PROWLARR_INDEXERS
  BACKUP BACKUP_SHARE BACKUP_PASSWORD BACKUP_OFFSITE BACKUP_SECONDARY
  WEATHER_LABEL WEATHER_LAT WEATHER_LON PLEX_REMOTE
  UPS_MODE UPS_NAS_HOST UPS_NAS_TYPE UPS_NAME UPS_USER UPS_PASSWORD UPS_SHUTDOWN_AFTER
  NOTIFY_URL NOTIFY_TOKEN NPM_EMAIL NPM_PASSWORD DOCKERMGR_WEB_USER DOCKERMGR_WEB_PASSWORD SERVER_LABEL BASE_DOMAIN DOMAIN CLOUDFLARE_DNS_API_TOKEN DOCKERMGR_WEB DOCKERMGR_WEB_REPO DOCKERMGR_WEB_TOKEN
  TAILSCALE TS_AUTHKEY TS_ADVERTISE_ROUTES TS_API_KEY TS_SSH
)

cloudflare_token_help() {
  local b=$C_BOLD r=$C_RESET c=$C_CYAN
  cat >/dev/tty <<EOF

  ${b}How to create the Cloudflare API token${r} (takes about a minute)
    1. Open ${c}https://dash.cloudflare.com/profile/api-tokens${r}
       (Cloudflare dashboard -> profile icon, top right -> My Profile -> API Tokens)
    2. Click ${b}Create Token${r}, then ${b}Use template${r} next to ${b}"Edit zone DNS"${r}
    3. Permissions: leave it as  Zone | DNS | Edit
    4. Zone Resources: ${b}Include -> Specific zone -> $BASE_DOMAIN${r}
    5. Leave the rest as is, click ${b}Continue to summary${r}, then ${b}Create Token${r}
    6. Copy the token (Cloudflare shows it only once) and paste it below.
       Typing is hidden; you'll be asked to paste it twice.

  Use an API ${b}Token${r}, not the "Global API Key". nebula uses it to create the
  *.$SERVER_LABEL.$BASE_DOMAIN DNS record and to prove to Let's Encrypt that you own the domain.

EOF
}

# ---- NAS: log in, list the shares, look inside the media share -------------
_mp_for_share() {   # /mnt/nas/<share>, or the mountpoint already configured for it
  local share=$1 entry
  for entry in ${NAS_SHARES:-} ${NAS_SHARES_BEFORE:-}; do
    [[ ${entry%%=*} == "$share" ]] && { printf '%s' "${entry#*=}"; return 0; }
  done
  printf '/mnt/nas/%s' "$(tr '[:upper:]' '[:lower:]' <<<"$share" | tr -c 'a-z0-9._-' '-' | sed 's/-*$//')"
}

_show_share_lines() {   # "share<TAB>contents" lines from the probe, one per share
  local name what
  while IFS=$'\t' read -r name what; do
    [[ -n $name ]] && tprintf '  %s%-12s%s %s\n' "$C_BOLD" "$name" "$C_RESET" "$what"
  done <<<"$1"
}

_ensure_smbclient() {
  command -v smbclient >/dev/null 2>&1 && return 0
  info "Installing the SMB client so the wizard can look at your NAS (one moment)..."
  { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends smbclient; } >/dev/null 2>&1
  command -v smbclient >/dev/null 2>&1
}

_smb_authfile() {
  local f
  [[ -n ${SMB_USERNAME:-} ]] || { printf -- '-'; return 0; }
  f="$(mktemp "${NEBULA_ETC:-/tmp}/.smbprobe.XXXXXX")"
  chmod 600 "$f"
  {
    printf 'username = %s\npassword = %s\n' "$SMB_USERNAME" "${SMB_PASSWORD:-}"
    if [[ -n ${SMB_DOMAIN:-} ]]; then printf 'domain = %s\n' "$SMB_DOMAIN"; fi
  } >"$f"
  printf '%s' "$f"
}

_wizard_nas_manual() {
  ask NAS_SHARES "Shares as share=mountpoint, space separated"
  local first_mp="${NAS_SHARES%% *}"; first_mp="${first_mp#*=}"
  [[ -n $first_mp && $MEDIA_ROOT == /mnt/nas/media && " $NAS_SHARES " != *"=/mnt/nas/media "* ]] && MEDIA_ROOT="$first_mp"
  ask MEDIA_ROOT "Folder holding media + downloads (mounted as /data in apps)"
}

wizard_nas() {
  section "NAS"
  ask NAS_HOST "NAS address (IP or hostname, blank = no NAS)"
  if [[ -z $NAS_HOST ]]; then
    NAS_SHARES=""
    if is_yes "${USB:-no}"; then MEDIA_ROOT="${USB_ROOT:-/mnt/usb}/data"; return 0; fi
    ask MEDIA_ROOT "Folder holding media + downloads (mounted as /data in apps)"
    return 0
  fi
  if ! _ensure_smbclient; then
    warn "Couldn't install smbclient to look at the NAS – enter the details by hand."
    ask SMB_USERNAME "NAS username"; ask_secret SMB_PASSWORD "NAS password"
    _wizard_nas_manual
    return 0
  fi

  # 1. Log in and list the shares (asks again until it works or you give up)
  local auth="" PROBE_OK=0 PROBE_ERROR="" PROBE_SHARES="" again
  while true; do
    ask SMB_USERNAME "NAS username (blank = guest)"
    [[ -n $SMB_USERNAME ]] && ask_secret SMB_PASSWORD "NAS password for $SMB_USERNAME"
    [[ -n $auth && $auth != - ]] && rm -f "$auth"
    auth="$(_smb_authfile)"
    info "Connecting to $NAS_HOST..."
    eval "$(nebula_py smb-shares "$NAS_HOST" "$auth")"
    [[ $PROBE_OK == 1 ]] && break
    warn "$PROBE_ERROR"
    if ! have_tty; then break; fi
    if [[ $PROBE_ERROR == *"reach"* || $PROBE_ERROR == *"find a NAS"* || $PROBE_ERROR == *"no file sharing"* ]]; then
      ask NAS_HOST "NAS address"
    fi
    again=yes; ask_yn again "Try again?"
    [[ $again == yes ]] || break
  done
  if [[ $PROBE_OK != 1 ]]; then
    [[ -n $auth && $auth != - ]] && rm -f "$auth"
    warn "Continuing without checking the NAS – enter the shares by hand."
    _wizard_nas_manual
    return 0
  fi
  ok "Logged in to $NAS_HOST"

  # 2. Pick the shares to mount
  local -a shares=() picked=()
  local i n def="" sh
  mapfile -t shares <<<"$PROBE_SHARES"
  NAS_SHARE_LIST="$PROBE_SHARES"     # all the NAS's shares, for the backups question
  tprintf '  Shares on %s:\n' "$NAS_HOST"
  for i in "${!shares[@]}"; do
    tprintf '    %2d) %s\n' $((i + 1)) "${shares[$i]}"
    if [[ " ${NAS_SHARES:-} " == *" ${shares[$i]}="* ]]; then def+="$((i + 1)) "; fi
  done
  if [[ -z $def ]]; then
    for i in "${!shares[@]}"; do [[ ${shares[$i],,} == media ]] && def="$((i + 1))"; done
    [[ -n $def ]] || def=1
  fi
  local pick=""
  while true; do
    ask pick "Shares to mount (numbers, space separated)" "${def% }"
    picked=()
    for n in $pick; do
      if [[ $n =~ ^[0-9]+$ ]] && ((n >= 1 && n <= ${#shares[@]})); then
        sh="${shares[$((n - 1))]}"
        if [[ $sh == *" "* ]]; then warn "Share '$sh' has a space in its name – not supported, skipped"; continue; fi
        picked+=("$sh")
      fi
    done
    ((${#picked[@]})) && break
    warn "Pick at least one share by its number."
    have_tty || { picked=("${shares[0]}"); break; }
  done
  local NAS_SHARES_BEFORE="${NAS_SHARES:-}"
  NAS_SHARES=""
  local mp; local -a mpicked=()
  for sh in "${picked[@]}"; do
    mp="$(_mp_for_share "$sh")"
    # a backup share is mounted apart from the media (/mnt/backup), out of the apps' sight
    if [[ ${sh,,} == *backup* ]]; then
      [[ " $NAS_SHARES_BEFORE " == *" $sh="* ]] || mp="$(_backup_mp "$sh")"
      info "$sh -> $mp (for backups, apart from the media the apps see)"
    else
      mpicked+=("$sh")
    fi
    NAS_SHARES+="$sh=$mp "
  done
  NAS_SHARES="${NAS_SHARES% }"
  ((${#mpicked[@]})) || mpicked=("${picked[@]}")

  # 3. Where are the movies/TV/downloads: in one share, or a share each?
  local media="${mpicked[0]}" spread=no
  local -a dirs=()
  if ((${#mpicked[@]} > 1)); then
    local mdef=1 hits=0 nparents
    tprintf '  Mounting:\n'
    for i in "${!mpicked[@]}"; do
      tprintf '    %2d) %s -> %s\n' $((i + 1)) "${mpicked[$i]}" "$(_mp_for_share "${mpicked[$i]}")"
      [[ ${mpicked[$i],,} == media ]] && mdef=$((i + 1))
      case ${mpicked[$i],,} in movies|movie|films|film|tv|tvshows|shows|series|television|music|downloads|download|torrents|usenet) hits=$((hits + 1)) ;; esac
    done
    nparents="$(for sh in "${mpicked[@]}"; do dirname "$(_mp_for_share "$sh")"; done | sort -u | wc -l)"
    tprintf '  Where are your movies, TV and downloads?\n'
    tprintf '    1) all in one of these shares\n'
    tprintf '    2) spread over them (e.g. a share each for movies, tv and downloads)\n'
    local where=1; ((hits >= 2)) && where=2
    ask where "Movies/TV/downloads" "$where"
    if [[ $where == 2 ]]; then
      if ((nparents > 1)); then
        warn "Those shares are mounted in different folders; used together they need one parent folder (like /mnt/nas). Using one share instead."
      else
        spread=yes
      fi
    fi
    if [[ $spread != yes ]]; then
      local mnum=""
      ask mnum "Which one holds your movies/TV/downloads? (number)" "$mdef"
      [[ $mnum =~ ^[0-9]+$ ]] && ((mnum >= 1 && mnum <= ${#mpicked[@]})) && media="${mpicked[$((mnum - 1))]}"
    fi
  fi

  # 4. Look inside and confirm the folders
  local PROBE_DIRS="" PROBE_MOVIES="" PROBE_TV="" PROBE_MUSIC="" PROBE_TORRENTS="" PROBE_USENET="" PROBE_PHOTOS=""
  local PROBE_MOVIES_FOUND=0 PROBE_TV_FOUND=0 PROBE_MUSIC_FOUND=0 PROBE_TORRENTS_FOUND=0 PROBE_USENET_FOUND=0 PROBE_PHOTOS_FOUND=0
  if [[ $spread == yes ]]; then
    # the apps get the shares' common parent as /data, so each share is a folder in it
    MEDIA_ROOT="$(dirname "$(_mp_for_share "${mpicked[0]}")")"
    local -a pairs=()
    for sh in "${mpicked[@]}"; do dirs+=("$(basename "$(_mp_for_share "$sh")")"); pairs+=("$sh=${dirs[-1]}"); done
    eval "$(nebula_py smb-layout-multi "$NAS_HOST" "$auth" "${pairs[@]}")"
    [[ -n $auth && $auth != - ]] && rm -f "$auth"
    tprintf '\n'; _show_share_lines "$PROBE_DIRS"
    info "With separate shares the apps can't hardlink a finished download into the library, so it's copied (double the space until the download is deleted)."
    tprintf '  Folders are relative to %s (the shares are %s).\n' "$MEDIA_ROOT" "$(printf '%s ' "${dirs[@]}" | sed 's/ $//')"
  else
    MEDIA_ROOT="$(_mp_for_share "$media")"
    eval "$(nebula_py smb-layout "$NAS_HOST" "$media" "$auth")"
    [[ -n $auth && $auth != - ]] && rm -f "$auth"
    tprintf '\n'; _show_share_lines "$PROBE_DIRS"
  fi
  tprintf '  Press Enter to accept each one, or type a different folder (it is created if missing):\n'
  local label var found
  for label in Movies:LIB_MOVIES:MOVIES TV:LIB_TV:TV Music:LIB_MUSIC:MUSIC \
               "Torrent downloads:DL_TORRENTS:TORRENTS" "Usenet downloads:DL_USENET:USENET"; do
    var="${label#*:}"; var="${var%%:*}"
    local pv="PROBE_${label##*:}" pf="PROBE_${label##*:}_FOUND"
    found="(will be created)"; [[ ${!pf} == 1 ]] && found="(found)"
    printf -v "$var" '%s' "${!pv}"
    printf -v "NAS_GUESS_$var" '%s' "${!pv}"          # offered again if an app needs it later
    local optional=0; [[ $var != LIB_MOVIES && $var != LIB_TV ]] && optional=1
    # music nobody has yet: leave it out unless asked for
    if ((optional)) && [[ $var == LIB_MUSIC && ${!pf} != 1 ]]; then printf -v "$var" none; found="(not found)"; fi
    ((optional)) && found+=" (none = leave out)"
    while true; do
      ask "$var" "  ${label%%:*} $found"
      if ((optional)) && [[ ${!var,,} == none || ${!var,,} == skip || ${!var} == - ]]; then printf -v "$var" ''; break; fi
      [[ $spread == yes ]] || break
      [[ " ${dirs[*]} " == *" ${!var%%/*} "* ]] && break
      warn "That isn't inside one of the shares ($(printf '%s ' "${dirs[@]}" | sed 's/ $//')) – start it with one of them."
      printf -v "$var" '%s' "${!pv}"
      have_tty || break
    done
  done
  NAS_PHOTOS_GUESS=""
  if [[ $PROBE_PHOTOS_FOUND == 1 ]]; then
    NAS_PHOTOS_GUESS="$MEDIA_ROOT/$PROBE_PHOTOS"
  else
    for sh in "${picked[@]}"; do
      case ${sh,,} in photo*|picture*|immich) NAS_PHOTOS_GUESS="$(_mp_for_share "$sh")" ;; esac
    done
  fi
  ok "NAS: ${NAS_SHARES// /, }  (media in $MEDIA_ROOT)"
}

# ---- USB hard drives, pooled into one folder -------------------------------------------
# Shows the USB drives and what's on them, and asks about each: keep its files (it's
# mounted as it is), format it as ext4 (a drive with data on it only if you type its
# name), or leave it out. A drive already in use somewhere else is left alone.
declare -A WIZ_USB_LABEL=()     # drive mountpoint -> "model size", for the backup question
wizard_usb() {
  section "USB hard drives"
  local -a rows=(); local ans i
  mapfile -t rows < <(nebula_py usb-disks 2>/dev/null)
  [[ -f $NEBULA_CONF ]] || { if ((${#rows[@]})); then USB=yes; else USB=no; fi; }
  if ((${#rows[@]})); then
    info "Found ${#rows[@]} USB drive(s). They can hold the media, downloads and backups – instead of, or as well as, a NAS."
  else
    info "No USB drives connected. USB hard drives can hold the media, downloads and backups instead of a NAS."
  fi
  ask_yn USB "Use USB hard drives for storage?"
  [[ $USB == yes ]] || { USB_DISKS="" USB_FORMAT=""; return 0; }
  while ((${#rows[@]} == 0)); do
    warn "No USB drives found – plug them in (and switch them on, if they have a switch)."
    have_tty || { USB=no; return 0; }
    ans=""; ask ans "Press Enter to look again (s = no USB drives)" ""
    [[ ${ans,,} == s* ]] && { USB=no; return 0; }
    mapfile -t rows < <(nebula_py usb-disks 2>/dev/null)
  done
  info "Several drives are pooled into one folder (${USB_ROOT:-/mnt/usb}). Nothing is copied twice: if a"
  info "drive dies, what was on it is gone (the backups on nova are not), the other drives are fine."

  local r id dev size model serial state fstype uuid detail what def new mp
  local had=" ${USB_DISKS:-} "
  USB_DISKS="" USB_FORMAT=""
  for r in "${rows[@]}"; do
    IFS=$'\t' read -r id dev size model serial state fstype uuid detail <<<"$r"
    tprintf '\n  %s%s%s  %s  (serial %s)\n' "$C_BOLD" "$model" "$C_RESET" "$size" "$serial"
    case $state in
      mounted) info "In use: $detail – left alone."; continue ;;
      empty)   tprintf '    empty\n' ;;
      *)       tprintf '    has: %s\n' "$detail" ;;
    esac
    if [[ $id == - ]]; then warn "It has no stable name in /dev/disk/by-id – left out"; continue; fi
    if [[ $state == keep ]]; then
      tprintf '    k) keep its files – used as it is (%s)\n    f) format it as ext4 – erases everything on it\n    s) skip it\n' "$fstype"
      def=k; [[ -f $NEBULA_CONF && $had != *":$uuid "* ]] && def=s
      what=""; ask what "This drive" "$def"
    elif [[ $state == empty ]]; then
      what=yes; ask_yn what "Use it? (formatted as ext4)"
      if [[ $what == yes ]]; then what=f; else what=s; fi
    else
      tprintf '    It has nothing nebula can use as it is: f) format it as ext4 (erases everything)  s) skip it\n'
      what=""; ask what "This drive" s
    fi
    case ${what,,} in
      k*)
        USB_DISKS+="${USB_DISKS:+ }$fstype:$uuid"
        mp="$(usb_disk_mp "$uuid")"; WIZ_USB_LABEL[$mp]="$model $size"
        [[ $fstype == exfat ]] && info "exFAT has no hardlinks: downloads on it are copied into the library, not linked."
        [[ $fstype == ntfs ]] && info "NTFS works, but ext4 is safer on Linux: if an NTFS drive is unplugged while in use, the last minute or so of downloads on it can be lost."
        ok "$model: kept as it is" ;;
      f*)
        if [[ $state != empty ]]; then
          warn "$model ($size, serial $serial) has data on it: $detail. Formatting erases everything on it."
          ans=""; ask ans "Type $model to erase it, or press Enter to skip it" ""
          if [[ $ans != "$model" ]]; then info "$model skipped – nothing on it is touched."; continue; fi
        fi
        new="$(cat /proc/sys/kernel/random/uuid)"
        USB_DISKS+="${USB_DISKS:+ }ext4:$new"; USB_FORMAT+="${USB_FORMAT:+ }$id=$new"
        mp="$(usb_disk_mp "$new")"; WIZ_USB_LABEL[$mp]="$model $size"
        ok "$model: formatted as ext4 during the install" ;;
      *) info "$model skipped." ;;
    esac
  done
  if [[ -z $USB_DISKS ]]; then warn "No drives chosen – no USB storage."; USB=no; return 0; fi
  ok "USB drives: $(wc -w <<<"$USB_DISKS") pooled at ${USB_ROOT:-/mnt/usb}${USB_FORMAT:+ (formatted during the install: $(wc -w <<<"$USB_FORMAT"))}"
}

# With both USB drives and a NAS: where the media lives
wizard_usb_media() {
  is_yes "${USB:-no}" || return 0
  local usb_data="${USB_ROOT:-/mnt/usb}/data" pick=1
  if [[ -z ${NAS_SHARES:-} ]]; then MEDIA_ROOT=$usb_data; return 0; fi
  tprintf '    1) on the USB drives (%s)\n    2) on the NAS (%s)\n' "$usb_data" "$MEDIA_ROOT"
  ask pick "Where should the media and downloads live?" 1
  [[ $pick == 2 ]] || MEDIA_ROOT=$usb_data
}

wizard_backup() {
  section "Backups"
  if [[ -z ${NAS_SHARES:-} ]] && ! is_yes "${USB:-no}"; then
    info "No NAS share or USB drive, so no backups (they need one of them)."; BACKUP=no; return 0
  fi
  info "Every night: this server's settings, every app's settings + database and the Immich database"
  info "(typically 1-5 GB, then tens of MB a night; old copies pruned; capped at ${BACKUP_MAX_SIZE:-20G})."
  [[ -f $NEBULA_CONF ]] || BACKUP=yes
  if [[ -n ${NAS_SHARES:-} ]]; then ask_yn BACKUP "Back up to the NAS every night?"
  else ask_yn BACKUP "Back up to a USB drive every night?"; fi
  [[ $BACKUP == yes ]] || return 0

  # The mounted shares, plus the NAS's other shares (e.g. a "backup" share), which get
  # mounted just for the backups, outside the folder the apps see. USB: one drive, never
  # the pool (a backup spread over drives breaks when any of them dies).
  local -a mps=() extra=(); local entry i def="" pick sh
  if is_yes "${USB:-no}"; then
    for entry in ${USB_DISKS:-}; do mps+=("$(usb_disk_mp "${entry#*:}")"); done
  fi
  for entry in ${NAS_SHARES:-}; do mps+=("${entry#*=}"); done
  while IFS= read -r sh; do
    [[ -n $sh && $sh != *" "* && " $NAS_SHARES " != *" $sh="* ]] && extra+=("$sh")
  done <<<"${NAS_SHARE_LIST:-}"
  # only offer shares named like backups, if the NAS has any (not tdarr_cache and the like)
  local -a bk=()
  for sh in "${extra[@]}"; do [[ ${sh,,} == *backup* ]] && bk+=("$sh"); done
  ((${#bk[@]})) && extra=("${bk[@]}")
  if ((${#mps[@]} + ${#extra[@]} > 1)); then
    for i in "${!mps[@]}"; do
      tprintf '    %d) %s%s\n' $((i + 1)) "${mps[$i]}" "${WIZ_USB_LABEL[${mps[$i]}]:+  (USB drive ${WIZ_USB_LABEL[${mps[$i]}]})}"
      [[ ${mps[$i]} == "${BACKUP_SHARE:-}" ]] && def=$((i + 1))
      [[ -z $def && -z ${BACKUP_SHARE:-} && ${mps[$i],,} == *backup* ]] && def=$((i + 1))
    done
    for i in "${!extra[@]}"; do
      tprintf '    %d) the NAS share "%s" (mounted just for backups at %s)\n' $((${#mps[@]} + i + 1)) "${extra[$i]}" "$(_backup_mp "${extra[$i]}")"
      [[ -z $def && ${extra[$i],,} == *backup* ]] && def=$((${#mps[@]} + i + 1))
    done
    ask pick "Where do the backups go?" "${def:-1}"
    if [[ $pick =~ ^[0-9]+$ ]] && ((pick >= 1 && pick <= ${#mps[@]})); then
      BACKUP_SHARE="${mps[$((pick - 1))]}"
    elif [[ $pick =~ ^[0-9]+$ ]] && ((pick > ${#mps[@]} && pick <= ${#mps[@]} + ${#extra[@]})); then
      sh="${extra[$((pick - ${#mps[@]} - 1))]}"
      BACKUP_SHARE="$(_backup_mp "$sh")"
      NAS_SHARES+=" $sh=$BACKUP_SHARE"
    else
      BACKUP_SHARE="${mps[0]}"
    fi
  else
    BACKUP_SHARE="${mps[0]}"
  fi
  if [[ "$BACKUP_SHARE/" == "${MEDIA_ROOT:-/nonexistent}/"* ]]; then
    warn "The backups go in a media share, where the apps can see them. A separate share (e.g. \"backup\" on the NAS) is safer."
  fi
  info "Stored in $BACKUP_SHARE/${BACKUP_PATH:-backups/nebula}/${SERVER_HOSTNAME:-$(hostname -s)}"
  if [[ $BACKUP_SHARE == "${USB_DISK_ROOT:-/mnt/disks}/"* ]]; then
    info "The drive sits next to the server, so a fire or theft takes both: the second copy (nova) is what covers that."
  fi

  if [[ -z ${BACKUP_PASSWORD:-} ]]; then
    local pw2=""
    if [[ -n ${WIZ_ADMIN_PW:-} ]]; then
      ask_secret pw2 "Backup password (blank = the same as $ADMIN_USER's password)"
      BACKUP_PASSWORD="${pw2:-$WIZ_ADMIN_PW}"
    else
      while [[ -z $pw2 ]]; do ask_secret pw2 "Backup password (you'll need it to restore on a new server)"; have_tty || break; done
      BACKUP_PASSWORD="$pw2"
    fi
  else
    ask_secret BACKUP_PASSWORD "Backup password"
  fi
  warn "Keep the backup password somewhere safe (e.g. your password manager): a restore asks for it, and it can't be recovered."

  wizard_offsite
}

# The second (offsite) copy: on nova, on another server over SFTP, or a restic address you have.
_backup_mp() {   # where a share used only for backups is mounted: /mnt/backup (or /mnt/backup-<share>)
  local entry
  for entry in ${NAS_SHARES:-}; do [[ ${entry%%=*} == "$1" ]] && { printf '%s' "${entry#*=}"; return 0; }; done
  case " ${NAS_SHARES:-} " in
    *"=/mnt/backup "*) printf '/mnt/backup-%s' "$(tr '[:upper:]' '[:lower:]' <<<"$1" | tr -c 'a-z0-9._-' '-' | sed 's/-*$//')" ;;
    *) printf '/mnt/backup' ;;
  esac
}

wizard_offsite() {
  local name=${SERVER_HOSTNAME:-$(hostname -s)} pick def=1 nova=${NOVA_PUBLIC:-100.86.28.69:8000}
  name=${name,,}
  case ${BACKUP_SECONDARY:-} in
    '') [[ ${BACKUP_OFFSITE:-} == nova ]] && def=2 ;;
    rest:*@"$nova"/*) def=2 ;;
    sftp:*) def=3 ;;
    *) def=4 ;;
  esac
  tprintf '    1) no second copy\n'
  tprintf '    2) on nova (you type nova'"'"'s SSH and sudo passwords once)\n'
  tprintf '    3) on another server over SSH (SFTP)\n'
  tprintf '    4) a restic repository address I already have\n'
  ask pick "Second (offsite) copy" "$def"
  case $pick in
    2)
      BACKUP_OFFSITE=nova
      if [[ ${BACKUP_SECONDARY:-} == rest:*@"$nova"/* ]]; then
        info "Keeping the copy on nova: $(mask_url "$BACKUP_SECONDARY")"
      else
        BACKUP_SECONDARY=""
        if have_tty && ts_up; then
          ts_checklist
          nova_enroll || info "Not done yet – nebula tries again near the end of the install."
        else
          info "Near the end, nebula connects to nova over Tailscale and makes $name's space and login there."
          info "This server must be able to reach nova on tcp:22 then (Tailscale ACL) and on tcp:8000 afterwards."
        fi
      fi ;;
    3)
      BACKUP_OFFSITE=sftp
      local host="" ruser="nebula-backup" rdir="/srv/nebula-backups"
      if [[ ${BACKUP_SECONDARY:-} == sftp:* ]]; then
        host="${BACKUP_SECONDARY#sftp:}"; host="${host#*@}"; host="${host%%:*}"
        ruser="${BACKUP_SECONDARY#sftp:}"; ruser="${ruser%%@*}"
        rdir="${BACKUP_SECONDARY#*:*:}"; rdir="${rdir%/*}"
      fi
      ask host "That server's name or address" "${host:-nova}"
      ask rdir "Folder on $host for the copies" "$rdir"
      BACKUP_SECONDARY="sftp:$ruser@$host:${rdir%/}/${SERVER_HOSTNAME:-$(hostname -s)}"
      info "After setup, \`sudo nebula backup key\` prints the one command to run on $host to accept the copies." ;;
    4)
      BACKUP_OFFSITE=url
      [[ ${BACKUP_SECONDARY:-} == sftp:* ]] && BACKUP_SECONDARY=""
      ask_secret BACKUP_SECONDARY "restic repository address, e.g. rest:http://user:pass@host:8000/name/ (hidden)" ;;
    *) BACKUP_OFFSITE=none BACKUP_SECONDARY="" ;;
  esac
}

# ---- Tailscale ----------------------------------------------------------------------
# Asked early and joined right away, so the admin console (key expiry, routes, ACLs) is
# finished, and checked, before the rest of the setup.
wizard_tailscale() {
  section "Tailscale"
  ask_yn TAILSCALE "Join this server to your Tailscale network?"
  [[ $TAILSCALE == yes ]] || return 0
  ask_secret TS_AUTHKEY "Tailscale auth key (blank = open a login link now)"
  # Only this server's LAN is needed here; derive_config itself waits until the admin user is
  # known (it fills in paths under that user's home).
  local lan
  HOST_CIDR="$( (derive_config >/dev/null 2>&1; printf '%s' "${HOST_CIDR:-}") )"
  lan="$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$HOST_CIDR" 2>/dev/null || true)"
  local share=no
  [[ -n $TS_ADVERTISE_ROUTES ]] && share=yes
  info "Only one machine needs to advertise a LAN. Say no if another server (e.g. nova) already does."
  ask_yn share "Make this server a subnet router for your LAN${lan:+ ($lan)}?"
  if [[ $share == yes ]]; then
    [[ -n $TS_ADVERTISE_ROUTES ]] || TS_ADVERTISE_ROUTES=auto
    ask TS_ADVERTISE_ROUTES "Subnets to advertise (auto = $lan, or CIDRs comma separated)"
  else
    TS_ADVERTISE_ROUTES=""
  fi
  if [[ -n $TS_ADVERTISE_ROUTES ]]; then
    ask_secret TS_API_KEY "Tailscale API access token to approve the route automatically (blank = approve in admin console)"
  fi
  ask_yn TS_SSH "Enable Tailscale SSH?"
  local nova=yes
  [[ -f $NEBULA_CONF && ${BACKUP_OFFSITE:-} != nova ]] && nova=no
  ask_yn nova "Will this server keep an offsite copy of its backups on nova?"
  if [[ $nova == yes ]]; then BACKUP_OFFSITE=nova
  elif [[ ${BACKUP_OFFSITE:-} == nova ]]; then BACKUP_OFFSITE="" BACKUP_SECONDARY=""; fi

  have_tty || return 0     # unattended: the tailscale step joins later
  info "Joining Tailscale now, so the admin console can be finished before the rest of the setup."
  ts_load
  step_tailscale || true
  if ts_up; then ts_checklist; else warn "Not on Tailscale yet – the install tries again later"; fi
  return 0
}

ts_load() { declare -F step_tailscale >/dev/null || source "$NEBULA_SRC/lib/steps/tailscale.sh"; }
ts_up() { command -v tailscale >/dev/null 2>&1 && ts_load && _ts_running; }
tcp_open() { timeout 5 bash -c ": </dev/tcp/$1/$2" 2>/dev/null; }

# What this server needs in the Tailscale admin console, checked live until it's done
# (or skipped): key expiry off, the subnet route approved, and with an offsite copy on
# nova, the ACL letting it reach nova (port 8000 for good, port 22 while it's set up).
ts_checklist() {
  local name=${SERVER_HOSTNAME:-$(hostname -s)} ip routes nova=${NOVA_PUBLIC:-100.86.28.69:8000} ans shown=""
  name=${name,,}
  local nova_ip=${nova%%:*} nova_port=${nova##*:}
  ts_load
  routes="$(_ts_routes 2>/dev/null || true)"
  ip="$(tailscale ip -4 2>/dev/null | head -1)"
  while true; do
    local todo=()
    [[ -z "$(_ts_self KeyExpiry)" ]] || todo+=("turn off key expiry")
    if is_yes "${TS_SSH:-no}" && [[ "$(_ts_self Health)" == *"Tailscale SSH enabled, but access controls"* ]]; then
      todo+=("allow Tailscale SSH to it in the ACL")
    fi
    if [[ -n $routes ]] && [[ ",$(_ts_self PrimaryRoutes)," != *",${routes%%,*},"* ]]; then todo+=("approve the route $routes"); fi
    if [[ ${BACKUP_OFFSITE:-} == nova ]]; then
      [[ -n ${BACKUP_SECONDARY:-} ]] || tcp_open "$nova_ip" 22 || todo+=("let it reach nova on tcp:22 (for the setup)")
      tcp_open "$nova_ip" "$nova_port" || todo+=("let it reach nova on tcp:$nova_port")
    fi
    if ((${#todo[@]} == 0)); then ok "Tailscale admin console: all set for $name (${ip:-?})"; return 0; fi
    # how-to for what's still missing (again only when that list changed)
    if [[ "${todo[*]}" != "$shown" ]]; then ts_checklist_help "$name" "$ip" "$routes" "$nova_port" "${todo[@]}"; shown="${todo[*]}"; fi
    tprintf '  %sStill to do:%s %s\n' "$C_YELLOW" "$C_RESET" "$(printf '%s; ' "${todo[@]}" | sed 's/; $//')"
    have_tty || { warn "Tailscale admin console still needs: ${todo[*]}"; return 0; }
    ans=""; ask ans "Press Enter to check again once that's done (s = skip)" ""
    if [[ ${ans,,} == s || ${ans,,} == skip ]]; then
      warn "Tailscale admin console not finished (${todo[*]}) – carrying on"; return 0
    fi
  done
}

ts_checklist_help() {   # NAME IP ROUTES NOVA_PORT TODO... – how to do each item still to do
  local b=$C_BOLD r=$C_RESET c=$C_CYAN name=$1 ip=$2 routes=$3 port=$4 todo
  shift 4; todo=" $* "
  {
    printf '\n  %sIn the Tailscale admin console%s  %shttps://login.tailscale.com/admin%s\n' "$b" "$r" "$c" "$r"
    [[ $todo == *"key expiry"* ]] &&
      printf '  - Machines > %s (%s) > ... > %sDisable key expiry%s, so the server never drops off the tailnet.\n' "$name" "${ip:-?}" "$b" "$r"
    [[ $todo == *"approve the route"* ]] &&
      printf '  - Machines > %s > ... > Edit route settings > turn on %s%s%s.\n' "$name" "$b" "$routes" "$r"
    if [[ $todo == *"Tailscale SSH"* ]]; then
      printf '  - Tailscale SSH is on: the ACL'"'"'s "ssh" section must allow it, or nobody can use it.\n'
      printf '    How: %shttps://tailscale.com/s/ssh-policy%s (plain SSH with your key or password works either way).\n' "$c" "$r"
    fi
    if [[ $todo == *"reach nova"* ]]; then
      printf '  - Access controls, so it can reach nova (it'"'"'s signed in with an account your grants don'"'"'t cover):\n'
      if [[ $todo == *"tcp:$port"* ]]; then
        printf '      in "hosts" add:         %s"%s": "%s",%s\n' "$b" "$name" "${ip:-<its 100.x IP>}" "$r"
        printf '      in the grant with "dst": ["nova", "192.168.1.2"], "ip": ["tcp:%s"], add %s"%s"%s to "src"\n' "$port" "$b" "$name" "$r"
      fi
      if [[ $todo == *"tcp:22"* ]]; then
        printf '      for this setup only (remove it afterwards), add the grant:\n'
        printf '        %s{"src": ["%s"], "dst": ["nova"], "ip": ["tcp:22"]}%s\n' "$b" "$name" "$r"
      fi
    fi
    printf '\n'
  } >/dev/tty 2>/dev/null || true
}

# Make this server's offsite space and login on nova (offsite.sh, over Tailscale) and put
# the address in BACKUP_SECONDARY. nova's SSH password (unless a key works) and sudo
# password are typed here and not kept.
nova_enroll() {
  local name=${SERVER_HOSTNAME:-$(hostname -s)} f public=${NOVA_PUBLIC:-100.86.28.69:8000}
  name=${name,,}
  have_tty || return 1
  command -v ssh >/dev/null 2>&1 || apt_install openssh-client
  info "Setting up $name's offsite space on nova: nova's SSH password (unless a key works), then its sudo password. Neither is saved."
  f="$(mktemp)"
  if ! OFFSITE_URL_FILE=$f NOVA_PUBLIC=$public bash "$NEBULA_SRC/offsite.sh" add "$name"; then rm -f "$f"; return 1; fi
  BACKUP_SECONDARY="$(head -1 "$f")"; rm -f "$f"
  [[ $BACKUP_SECONDARY == rest:* ]] || { BACKUP_SECONDARY=""; return 1; }
  ok "Offsite copy on nova: $(mask_url "$BACKUP_SECONDARY")"
  if tcp_open "${public%%:*}" "${public##*:}"; then
    ok "nova's backup server is reachable from here"
  else
    local ip; ip="$(tailscale ip -4 2>/dev/null | head -1 || true)"
    warn "This server can't reach nova's backup server ($public) yet. In the Tailscale ACL: add \"$name\": \"${ip:-<its 100.x IP>}\" to \"hosts\" and \"$name\" to the src of nova's tcp:8000 grant. The nightly copy works once that's in."
  fi
  info "If you opened tcp:22 to nova in the Tailscale ACL for this, take it out again now."
  return 0
}

# A media folder left out at the NAS questions that a chosen app needs: ask for it now.
wizard_needed_folders() {
  [[ -n ${MEDIA_ROOT:-} ]] || return 0
  local var app label
  for var in LIB_MUSIC:lidarr:Music DL_TORRENTS:qbittorrent:"Torrent downloads" DL_USENET:sabnzbd:"Usenet downloads"; do
    app=${var#*:}; label=${app#*:}; app=${app%%:*}; var=${var%%:*}
    app_enabled "$app" || continue
    [[ -n ${!var:-} ]] && continue
    local g="NAS_GUESS_$var"
    printf -v "$var" '%s' "${!g:-}"
    while [[ -z ${!var} ]] || [[ ${!var,,} == none ]]; do
      printf -v "$var" ''
      ask "$var" "$label folder for $app (relative to $MEDIA_ROOT)"
      have_tty || break
    done
  done
  return 0
}

# Weather on the dashboard: look the town up with Open-Meteo and keep its lat/lon.
wizard_weather() {
  section "Weather"
  info "The dashboard can show the local weather (Open-Meteo, no account needed)."
  local q="${WEATHER_LABEL:-}" pick i n GEO_N=0
  while true; do
    ask q "Town for the weather, e.g. London or London, Ontario (blank = no weather)" "$q"
    if [[ -z $q ]]; then WEATHER_LABEL="" WEATHER_LAT="" WEATHER_LON=""; return 0; fi
    [[ $q == "${WEATHER_LABEL:-}" && -n ${WEATHER_LAT:-} ]] && return 0      # unchanged
    GEO_N=0; eval "$(nebula_py geocode "$q" 2>/dev/null)" || GEO_N=0
    ((GEO_N > 0)) && break
    warn "Couldn't find \"$q\" (Open-Meteo knows towns, not postal codes – or there's no internet yet)."
    if ! have_tty; then WEATHER_LABEL="" WEATHER_LAT="" WEATHER_LON=""; return 0; fi
    q=""
  done
  pick=1
  if ((GEO_N > 1)); then
    for ((i = 1; i <= GEO_N; i++)); do n="GEO_${i}_DESC"; tprintf '    %d) %s\n' "$i" "${!n}"; done
    ask pick "Which one?" 1
    [[ $pick =~ ^[0-9]+$ ]] && ((pick >= 1 && pick <= GEO_N)) || pick=1
  fi
  n="GEO_${pick}_NAME"; WEATHER_LABEL="${!n}"
  n="GEO_${pick}_LAT"; WEATHER_LAT="${!n}"
  n="GEO_${pick}_LON"; WEATHER_LON="${!n}"
  n="GEO_${pick}_DESC"; ok "Weather for ${!n} ($WEATHER_LAT, $WEATHER_LON)"
}

wizard_ups() {
  section "UPS (battery backup)"
  tprintf '    1) no UPS\n    2) plugged into this server by USB\n    3) plugged into a NAS that shares it over the network\n'
  local pick def=1
  case ${UPS_MODE:-none} in usb) def=2 ;; nas) def=3 ;; esac
  ask pick "UPS" "$def"
  case $pick in 2|usb) UPS_MODE=usb ;; 3|nas) UPS_MODE=nas ;; *) UPS_MODE=none; return 0 ;; esac
  if [[ $UPS_MODE == nas ]]; then
    tprintf '    1) Synology   2) QNAP   3) TrueNAS   4) other NUT server\n'
    local t tdef=1
    case ${UPS_NAS_TYPE:-synology} in qnap) tdef=2 ;; truenas) tdef=3 ;; other) tdef=4 ;; esac
    ask t "Which NAS has the UPS?" "$tdef"
    case $t in 2) UPS_NAS_TYPE=qnap ;; 3) UPS_NAS_TYPE=truenas ;; 4) UPS_NAS_TYPE=other ;; *) UPS_NAS_TYPE=synology ;; esac
    ask UPS_NAS_HOST "Its address" "${UPS_NAS_HOST:-${NAS_HOST:-}}"
    local d_name d_user d_pass ip
    read -r d_name d_user d_pass < <(ups_nas_defaults "$UPS_NAS_TYPE")
    ip="${STATIC_ADDRESS%/*}"; [[ -n $ip ]] || ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1); exit}}')"
    ups_nas_help "$UPS_NAS_TYPE" "$ip" >/dev/tty 2>/dev/null || ups_nas_help "$UPS_NAS_TYPE" "$ip" >&2
    ask UPS_NAME "UPS name on the NAS" "${UPS_NAME:-$d_name}"
    ask UPS_USER "UPS monitor user" "${UPS_USER:-$d_user}"
    if [[ $d_pass == - ]]; then
      ask_secret UPS_PASSWORD "UPS monitor password (the one set on the NAS)"
    else
      [[ -n $UPS_PASSWORD ]] || UPS_PASSWORD=$d_pass
      ask UPS_PASSWORD "UPS monitor password (${UPS_NAS_TYPE}'s default is $d_pass)" "$UPS_PASSWORD"
    fi
  else
    info "The UPS is detected over USB during setup (keep it plugged in)."
  fi
  ask UPS_SHUTDOWN_AFTER "Shut down after how many minutes on battery? (blank = only when the battery is low)"
  while [[ -n $UPS_SHUTDOWN_AFTER && ! $UPS_SHUTDOWN_AFTER =~ ^[0-9]+$ ]]; do
    warn "A number of minutes, or blank."; UPS_SHUTDOWN_AFTER=""
    ask UPS_SHUTDOWN_AFTER "Shut down after how many minutes on battery? (blank = at low battery)"
  done
}

run_wizard() {
  step "Setup wizard"
  info "Press Enter to accept the [default], or type - to leave a value empty. Everything can be changed later in $NEBULA_CONF."

  if [[ ! -f $NEBULA_CONF ]]; then
    local restore=no
    ask_yn restore "Restore a server from its nebula backup? (no = set up a new server)"
    if [[ $restore == yes ]]; then wizard_restore; return 0; fi
  fi

  # Defaults: the existing config if there is one, otherwise the example.
  # shellcheck disable=SC1090,SC1091
  if [[ -f $NEBULA_CONF ]]; then source "$NEBULA_CONF"; else source "$NEBULA_SRC/nebula.conf.example"; fi
  [[ -n ${SERVER_HOSTNAME:-} ]] || SERVER_HOSTNAME="$(hostname -s)"
  local cur_tz
  cur_tz="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)"
  [[ -f $NEBULA_CONF || -z $cur_tz || $cur_tz == Etc/UTC ]] || TIMEZONE="$cur_tz"

  section "Server"
  ask SERVER_HOSTNAME "Hostname"
  ask TIMEZONE "Timezone (e.g. America/Toronto)"
  SERVER_HOSTNAME=${SERVER_HOSTNAME%%.*}

  wizard_tailscale

  local net_if net_cur net_gw
  net_if="$(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1); exit}}')"
  net_cur="$(ip -o -4 addr show dev "${net_if:-lo}" 2>/dev/null | awk '{print $4; exit}')"
  net_gw="$(ip -4 route show default 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="via"){print $(i+1); exit}}')"
  [[ -f $NEBULA_CONF ]] || STATIC_IP=yes
  ask_yn STATIC_IP "Give this server a fixed IP address? (recommended; now ${net_cur:-unknown} via DHCP)"
  if [[ $STATIC_IP == yes ]]; then
    while true; do
      ask STATIC_ADDRESS "Fixed address with prefix" "${STATIC_ADDRESS:-$net_cur}"
      ask STATIC_GATEWAY "Gateway (router)" "${STATIC_GATEWAY:-$net_gw}"
      if python3 -c 'import ipaddress,sys; i=ipaddress.ip_interface(sys.argv[1]); g=ipaddress.ip_address(sys.argv[2]); sys.exit(0 if i.version==4 and g in i.network and g!=i.ip else 1)' "$STATIC_ADDRESS" "$STATIC_GATEWAY" 2>/dev/null; then break; fi
      warn "Use the form 192.168.1.20/24, with the gateway inside that network."
      STATIC_ADDRESS=""; have_tty || break
    done
    ask STATIC_DNS "DNS server(s), space separated" "${STATIC_DNS:-$STATIC_GATEWAY}"
    info "Pick an address outside your router's DHCP range (or reserve it in the router). It takes effect at the next reboot."
  fi

  section "Users"
  ask ADMIN_USER "Name of the admin account to create (owns the apps in /srv/docker + NAS credentials)"
  while [[ ! $ADMIN_USER =~ ^[a-z_][a-z0-9_-]*$ || $ADMIN_USER == root ]]; do
    warn "Use lowercase letters, digits, - or _ (and not root)."
    ADMIN_USER=""
    ask ADMIN_USER "Name of the admin account to create"
  done
  if ! id "$ADMIN_USER" >/dev/null 2>&1 && [[ -z $ADMIN_PASSWORD_HASH ]]; then
    local pw=""
    ask_secret pw "Password for $ADMIN_USER (blank = generate one)"
    [[ -n $pw ]] && ADMIN_PASSWORD_HASH="$(openssl passwd -6 -stdin <<<"$pw")"
    WIZ_ADMIN_PW="$pw"          # offered as the backup password below
  fi
  ask SUDO_USERS "Any other admin logins to create, space separated (blank = none)"
  local u others=()
  for u in $SUDO_USERS; do [[ $u != "$ADMIN_USER" ]] && others+=("$u"); done
  SUDO_USERS="${others[*]}"
  ask SSH_GITHUB_KEYS "Import SSH keys from GitHub user (blank = skip)"

  wizard_usb
  wizard_nas
  wizard_usb_media
  wizard_backup

  section "Apps"
  local a sel=() v
  for a in "${ALL_APPS[@]}"; do
    if [[ " $APPS " == *" $a "* ]]; then v=yes; else v=no; fi
    ask_yn v "Install ${APP_DESC[$a]}?"
    [[ $v == yes ]] && sel+=("$a")
  done
  APPS="${sel[*]}"
  wizard_needed_folders
  app_enabled homepage && wizard_weather

  if app_enabled plex && command -v python3 >/dev/null 2>&1; then
    section "Plex"
    wizard_plex_remote
    local plex_now=yes
    info "Signing in now lets nebula claim the server for your (Plex Pass) account and finish Plex unattended."
    ask_yn plex_now "Sign in to Plex now with a plex.tv/link code?"
    [[ $plex_now == yes ]] && { nebula_py plex-login || true; }
  fi

  if app_enabled immich; then
    [[ -n ${NAS_PHOTOS_GUESS:-} ]] && PHOTOS_ROOT="$NAS_PHOTOS_GUESS"
    [[ $PHOTOS_ROOT == /mnt/nas/media/photos && $MEDIA_ROOT != /mnt/nas/media ]] && PHOTOS_ROOT="$MEDIA_ROOT/photos"
    ask PHOTOS_ROOT "Immich photo library folder"
  fi

  ask APP_USERNAME "Login username for all apps"
  ask_secret APP_PASSWORD "Login password for all apps (blank = generate one)"
  while [[ $APP_PASSWORD == *"'"* ]]; do
    warn "Single quotes are not supported in the app password."; APP_PASSWORD=""
    ask_secret APP_PASSWORD "Login password for all apps (blank = generate one)"
  done
  if app_enabled npm || app_enabled immich; then
    ask APP_EMAIL "Email (NPM/Immich login, Let's Encrypt contact)"
  fi

  if app_enabled qbittorrent; then
    ask_yn QBIT_VPN "Route qBittorrent through a VPN (gluetun)?"
    if [[ $QBIT_VPN == yes ]]; then
      ask VPN_SERVICE_PROVIDER "VPN provider (gluetun name, e.g. mullvad, protonvpn, airvpn)"
      ask VPN_TYPE "VPN type (wireguard/openvpn)"
      if [[ $VPN_TYPE == wireguard ]]; then
        ask_secret WIREGUARD_PRIVATE_KEY "WireGuard private key"
        ask WIREGUARD_ADDRESSES "WireGuard address (e.g. 10.64.0.2/32)"
      else
        ask OPENVPN_USER "OpenVPN username"
        ask_secret OPENVPN_PASSWORD "OpenVPN password"
      fi
      ask SERVER_COUNTRIES "Server countries (blank = any)"
    fi
  fi

  if app_enabled sabnzbd; then
    ask USENET_HOST "Usenet server host (blank = set up later in SABnzbd)"
    if [[ -n $USENET_HOST ]]; then
      ask USENET_PORT "Usenet port"
      ask USENET_USERNAME "Usenet username"
      ask_secret USENET_PASSWORD "Usenet password"
      ask USENET_CONNECTIONS "Usenet connections"
    fi
  fi

  if app_enabled prowlarr; then
    ask_secret NZBGEEK_API_KEY "NZBgeek API key (blank = skip)"
    ask PROWLARR_INDEXERS "Other API-key indexers as name=key, space separated (blank = none)"
  fi

  if app_enabled npm; then
    section "Nginx Proxy Manager"
    info "NPM's admin page (http://<server>:81) logs in with an email address and a password."
    ask NPM_EMAIL "NPM login email (blank = ${APP_EMAIL:-the app email})"
    while true; do
      ask_secret NPM_PASSWORD "NPM login password, 8+ characters (blank = the app password)"
      [[ -z $NPM_PASSWORD || ${#NPM_PASSWORD} -ge 8 ]] && [[ $NPM_PASSWORD != *"'"* ]] && break
      warn "NPM needs at least 8 characters (and no single quotes)."; NPM_PASSWORD=""
    done
    if [[ -z $NPM_EMAIL && -z $APP_EMAIL ]]; then
      while [[ -z $NPM_EMAIL ]]; do ask NPM_EMAIL "NPM login email (required)"; done
    fi

    section "Web addresses (Let's Encrypt)"
    info "Apps can get addresses like https://home.<name>.${BASE_DOMAIN:-netecho.ca} with a real certificate (needs a Cloudflare API token)."
    local web=no; [[ -n ${SERVER_LABEL:-} ]] && web=yes
    ask_yn web "Give this server's apps web addresses? (no = reach them by IP and port)"
    if [[ $web != yes ]]; then
      SERVER_LABEL="" DOMAIN="" CLOUDFLARE_DNS_API_TOKEN=""
    else
      [[ -n ${SERVER_LABEL:-} ]] || SERVER_LABEL="${SERVER_HOSTNAME:-$(hostname -s)}"; SERVER_LABEL="${SERVER_LABEL,,}"
      ask SERVER_LABEL "Name for this server, the * in home.*.${BASE_DOMAIN:-netecho.ca}"
      SERVER_LABEL="${SERVER_LABEL,,}"
      while [[ ! $SERVER_LABEL =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]]; do
        warn "Use letters, digits and dashes only (e.g. nova, media-box)."
        SERVER_LABEL=""
        ask SERVER_LABEL "Name for this server"
        have_tty || break
      done
    fi
    if [[ -n $SERVER_LABEL ]]; then
      ask BASE_DOMAIN "Base domain (its DNS must be on Cloudflare)"
      DOMAIN=""
      info "Homepage: https://home.$SERVER_LABEL.$BASE_DOMAIN   Sonarr: https://sonarr.$SERVER_LABEL.$BASE_DOMAIN  ..."
      [[ -z ${CLOUDFLARE_DNS_API_TOKEN:-} ]] && cloudflare_token_help
      ask_secret CLOUDFLARE_DNS_API_TOKEN "Cloudflare API token (blank = plain http, no certificate)"
      while [[ -n $CLOUDFLARE_DNS_API_TOKEN && -z $APP_EMAIL && -z $NPM_EMAIL ]]; do
        ask APP_EMAIL "Email for Let's Encrypt expiry notices (also the NPM login)"
      done
    fi
  fi

  wizard_ups

  section "Alerts"
  info "ntfy can push this server's alerts to your phone: NAS offline, disk filling up, an app crashing,"
  info "failed backups, certificate expiry, failing disks, UPS on battery, reboot needed."
  local want_alerts=yes
  [[ -f $NEBULA_CONF && -z ${NOTIFY_URL:-} ]] && want_alerts=no
  ask_yn want_alerts "Send alerts with ntfy?"
  if [[ $want_alerts == yes ]]; then
    local topic_default="${NOTIFY_URL:-https://ntfy.sh/nebula-$(hostname -s | tr '[:upper:]' '[:lower:]')-$(openssl rand -hex 4)}"
    tprintf '  On ntfy.sh anyone who knows a topic name can read it, so keep the random part.\n'
    tprintf '  Self-hosted ntfy? Use its address instead, e.g. https://ntfy.example.com/alerts\n'
    ask NOTIFY_URL "ntfy topic URL" "$topic_default"
    [[ $NOTIFY_URL == *://* ]] || NOTIFY_URL="https://$NOTIFY_URL"
    [[ $NOTIFY_URL == https://ntfy.sh/* ]] || ask_secret NOTIFY_TOKEN "Access token for that server (blank = none)"
    tprintf '  In the ntfy app: + (subscribe) -> topic %s%s%s' "$C_BOLD" "${NOTIFY_URL##*/}" "$C_RESET"
    [[ $NOTIFY_URL == https://ntfy.sh/* ]] || tprintf ', server %s' "${NOTIFY_URL%/*}"
    tprintf '\n'
    if curl -fsS -m 10 -H "Title: $(hostname -s): nebula setup" -H "Tags: wave" \
         ${NOTIFY_TOKEN:+-H "Authorization: Bearer $NOTIFY_TOKEN"} -d "Test alert – if you see this, alerts work." "$NOTIFY_URL" >/dev/null 2>&1; then
      ok "Test alert sent – check your phone"
    else
      warn "Couldn't send a test alert to $NOTIFY_URL (no internet yet, or a typo) – setup will try again"
    fi
  else
    NOTIFY_URL=""
  fi

  section "dockermgr-web"
  ask_yn DOCKERMGR_WEB "Install dockermgr-web (start/stop/update page for the apps)?"
  if [[ $DOCKERMGR_WEB == yes ]]; then
    ask DOCKERMGR_WEB_REPO "dockermgr-web git repo"
    info "It manages the apps in ${DOCKER_ROOT:-/srv/docker} as $ADMIN_USER, on port ${DOCKERMGR_WEB_PORT:-5050}."
    ask DOCKERMGR_WEB_USER "dockermgr-web login name (blank = ${APP_USERNAME:-admin})"
    while [[ -n $DOCKERMGR_WEB_USER && ! $DOCKERMGR_WEB_USER =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]]; do
      warn "Use 1-32 letters, numbers, dots, dashes or underscores."
      DOCKERMGR_WEB_USER=""; ask DOCKERMGR_WEB_USER "dockermgr-web login name"
    done
    local dm_need=0
    # dockermgr-web wants 10+ characters; a shorter shared app password can't be reused
    [[ -n $APP_PASSWORD && ${#APP_PASSWORD} -lt 10 ]] && dm_need=1
    while true; do
      if ((dm_need)); then
        ask_secret DOCKERMGR_WEB_PASSWORD "dockermgr-web password, 10+ characters (your app password is too short)"
      else
        ask_secret DOCKERMGR_WEB_PASSWORD "dockermgr-web password, 10+ characters (blank = the app password)"
      fi
      if [[ -z $DOCKERMGR_WEB_PASSWORD ]] && ! ((dm_need)); then break; fi
      if [[ ${#DOCKERMGR_WEB_PASSWORD} -ge 10 ]]; then break; fi
      warn "dockermgr-web needs at least 10 characters."; DOCKERMGR_WEB_PASSWORD=""
      have_tty || break
    done
  fi

  write_config
}

write_config() {
  local old_umask; old_umask="$(umask)"; umask 077
  {
    if [[ -f $NEBULA_CONF ]]; then
      # keep the user's file, drop any previous wizard block
      sed '/^# >>> nebula wizard >>>/,/^# <<< nebula wizard <<</d' "$NEBULA_CONF"
    else
      cat "$NEBULA_SRC/nebula.conf.example"
    fi
    printf '\n# >>> nebula wizard >>> (answers from %s; these override the values above)\n' "$(date -I)"
    local v
    for v in "${WIZARD_VARS[@]}"; do printf '%s=%q\n' "$v" "${!v-}"; done
    printf '# <<< nebula wizard <<<\n'
  } >"$NEBULA_CONF.new"
  umask "$old_umask"
  mv "$NEBULA_CONF.new" "$NEBULA_CONF"
  chmod 600 "$NEBULA_CONF"
  ok "Saved $NEBULA_CONF"
}

validate_config() {
  local errs=() a
  if [[ -z ${ADMIN_USER:-} ]]; then
    errs+=("ADMIN_USER is required: the name of the admin account to create")
  elif [[ ! $ADMIN_USER =~ ^[a-z_][a-z0-9_-]*$ || $ADMIN_USER == root ]]; then
    errs+=("ADMIN_USER '$ADMIN_USER' is not a valid user name")
  fi
  for a in $APPS; do
    [[ " ${ALL_APPS[*]} " == *" $a "* ]] || errs+=("Unknown app in APPS: $a")
  done
  [[ ${APP_PASSWORD:-} == *"'"* ]] && errs+=("APP_PASSWORD must not contain single quotes")
  if app_enabled tautulli && ! app_enabled plex; then errs+=("tautulli needs plex in APPS"); fi
  if app_enabled seerr && ! app_enabled plex; then errs+=("seerr needs plex in APPS (it signs in with your Plex account)"); fi
  [[ ${NPM_PASSWORD:-} == *"'"* ]] && errs+=("NPM_PASSWORD must not contain single quotes")
  if [[ -n ${NPM_PASSWORD:-} && ${#NPM_PASSWORD} -lt 8 ]]; then errs+=("NPM_PASSWORD must be at least 8 characters"); fi
  if [[ -n ${DOCKERMGR_WEB_PASSWORD:-} && ${#DOCKERMGR_WEB_PASSWORD} -lt 10 ]]; then errs+=("DOCKERMGR_WEB_PASSWORD must be at least 10 characters"); fi
  if [[ -n ${DOCKERMGR_WEB_USER:-} && ! $DOCKERMGR_WEB_USER =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]]; then errs+=("DOCKERMGR_WEB_USER '$DOCKERMGR_WEB_USER' is not a valid dockermgr-web account name"); fi
  if [[ -n ${NAS_SHARES:-} && -z ${NAS_HOST:-} ]]; then errs+=("NAS_SHARES is set but NAS_HOST is empty"); fi
  if is_yes "${USB:-no}"; then
    [[ -n ${USB_DISKS:-} ]] || errs+=("USB=yes needs USB_DISKS (each drive as fstype:UUID)")
    for a in ${USB_DISKS:-}; do
      [[ $a =~ ^(ext4|xfs|btrfs|ntfs|exfat):[A-Za-z0-9-]+$ ]] || errs+=("USB_DISKS: '$a' should be fstype:UUID (ext4, xfs, btrfs, ntfs or exfat)")
    done
    for a in ${USB_FORMAT:-}; do
      [[ " ${USB_DISKS:-} " == *" ext4:${a#*=} "* ]] || errs+=("USB_FORMAT names $a, whose UUID isn't an ext4 drive in USB_DISKS")
    done
  fi
  if [[ -n ${CLOUDFLARE_DNS_API_TOKEN:-} && -n ${DOMAIN:-} && -z ${APP_EMAIL:-} && -z ${NPM_EMAIL:-} ]] && app_enabled npm; then
    errs+=("APP_EMAIL is required for the Let's Encrypt certificate (it's the expiry-notice contact)")
  fi
  if is_yes "${QBIT_VPN:-no}" && [[ -z ${VPN_SERVICE_PROVIDER:-} ]]; then errs+=("QBIT_VPN=yes needs VPN_SERVICE_PROVIDER"); fi
  [[ -d /usr/share/zoneinfo/${TIMEZONE:-x} ]] || [[ -f /usr/share/zoneinfo/${TIMEZONE:-x} ]] || errs+=("Unknown TIMEZONE '${TIMEZONE:-}'")
  if ((${#errs[@]})); then
    for a in "${errs[@]}"; do printf '%s%s %s%s\n' "$C_RED" "$S_FAIL" "$a" "$C_RESET" >&2; done
    die "Fix $NEBULA_CONF (or run: nebula deploy --reconfigure)"
  fi
}

# Plex remote access (watching away from home) needs TCP 32400 forwarded on the router.
# Shown before Plex is set up, so the forward is in place when Plex first checks it.
wizard_plex_remote() {
  local ip gw ans
  ip=${STATIC_ADDRESS%/*}
  [[ -n $ip ]] || ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src"){print $(i+1); exit}}')"
  gw=${STATIC_GATEWAY:-$(ip -4 route show default 2>/dev/null | awk '{print $3; exit}')}
  [[ ${PLEX_REMOTE:-yes} == no ]] && return 0
  tprintf '  Plex remote access (watching away from home) needs a port forward on the router:\n'
  tprintf '    TCP %s32400%s  ->  %s%s:32400%s\n' "$C_BOLD" "$C_RESET" "$C_BOLD" "${ip:-this server}" "$C_RESET"
  [[ -n $gw ]] && tprintf '    Router admin page: %shttp://%s%s (usually under Port Forwarding / NAT / Virtual Server)\n' "$C_BOLD" "$gw" "$C_RESET"
  [[ -z ${STATIC_ADDRESS:-} ]] && tprintf '    Give the server a fixed IP (or a DHCP reservation) so the forward keeps pointing at it.\n'
  ans=""
  ask ans "Press Enter once it's forwarded (l = later, n = no remote access)" ""
  case ${ans,,} in
    n|no) PLEX_REMOTE=no; info "OK – Plex stays home-only (set PLEX_REMOTE=yes later to get the reminder back)" ;;
    l|later) PLEX_REMOTE=yes; info "OK – nebula doctor reminds you until Plex reports remote access working" ;;
    *) PLEX_REMOTE=yes; ok "Plex checks the forward itself once it's set up – nebula doctor shows the result" ;;
  esac
}
