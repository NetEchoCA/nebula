#!/usr/bin/env bash
# Step: NAS – credentials, fstab, locked mountpoints, folder layout, mount guard.
#
# How the protection works:
#   * Each mountpoint directory is chmod 000 + chattr +i (immutable) while
#     nothing is mounted on it. Writing into it fails, so an app can never fill
#     the local disk when the NAS is offline. Mounting on top of it still works,
#     and once mounted the NAS's own permissions apply.
#   * A parent folder that only holds nebula mountpoints (e.g. /mnt/nas) is made
#     immutable too, so nothing can be created next to the mountpoints.
#   * fstab uses nofail + a 30 s mount timeout so boot never hangs. Docker does
#     not wait for the NAS, so apps that don't use it start immediately.
#   * nebula-mount-guard runs whenever a share mounts, 45 s after boot and every
#     5 minutes: it remounts dead/missing shares and restarts (or stops/starts)
#     the containers that use them so they never sit on a stale or empty mount.

FSTAB_BEGIN="# >>> nebula NAS mounts (managed by nebula – edit /etc/nebula/nebula.conf instead) >>>"
FSTAB_END="# <<< nebula NAS mounts <<<"

_is_local_fs() { [[ "$(stat -f -c %T "$1" 2>/dev/null)" =~ ^(ext2/ext3|ext4|xfs|btrfs|tmpfs|f2fs|zfs)$ ]]; }

# Mountpoints sorted shallow -> deep
_mountpoints() { nas_shares | cut -f2 | awk '{print length, $0}' | sort -n | cut -d' ' -f2-; }

# Is $1 inside another configured mountpoint?
_nested_in() {
  local mp=$1 other
  while IFS= read -r other; do
    [[ $other != "$mp" && $mp == "$other"/* ]] && { printf '%s' "$other"; return 0; }
  done < <(_mountpoints)
  return 1
}

nas_lock_mountpoint() {
  local mp=$1
  mountpoint -q "$mp" && return 0
  mkdir -p "$mp" 2>/dev/null || { chattr -i "$mp" 2>/dev/null; mkdir -p "$mp"; }
  _is_local_fs "$mp" || return 0          # nested inside another share: nothing to protect
  chattr -i "$mp" 2>/dev/null || true
  if [[ -n "$(ls -A "$mp" 2>/dev/null)" ]]; then
    warn "$mp is not empty while unmounted (data written to the local disk?) – left as is, please check it"
    return 0
  fi
  chown root:root "$mp"; chmod 000 "$mp"
  chattr +i "$mp" 2>/dev/null || warn "chattr +i not supported for $mp; relying on mode 000"
}

_lockable_parents() {
  # Parents (below /mnt or /srv etc.) whose only entries are nebula mountpoints.
  local mp parent all
  all="$(_mountpoints)"
  for mp in $all; do
    parent="$(dirname "$mp")"
    [[ $parent == / || $parent == /mnt || $parent == /media || $parent == /srv || $parent == /home ]] && continue
    _nested_in "$mp" >/dev/null && continue
    printf '%s\n' "$parent"
  done | sort -u | while IFS= read -r parent; do
    local e only=1
    while IFS= read -r e; do
      grep -qxF "$e" <<<"$all" || { only=0; break; }
    done < <(find "$parent" -mindepth 1 -maxdepth 1 2>/dev/null)
    if ((only)); then printf '%s\n' "$parent"; fi   # (a bare "((only)) &&" ends the loop with an error)
  done
  return 0
}

# A share that was mounted on demand (x-systemd.automount, e.g. on an adopted server):
# stop the automount so the share is mounted normally from nebula's fstab block. The
# guard then restarts the containers that were using it.
_drop_automount() {
  local mp unit
  while IFS= read -r mp; do
    [[ -n $mp ]] || continue
    findmnt -rn -o FSTYPE "$mp" 2>/dev/null | grep -qx autofs || continue
    unit="$(systemd-escape -p --suffix=automount "$mp")"
    info "$mp was mounted on demand – switching it to a normal mount"
    systemctl stop "$unit" 2>/dev/null || true
    if findmnt -rn -o FSTYPE "$mp" 2>/dev/null | grep -q .; then umount -l "$mp" 2>/dev/null || true; fi
  done < <(_mountpoints)
  systemctl daemon-reload
}

_write_credentials() {
  if [[ -n ${SMB_USERNAME:-} ]]; then
    local dir; dir="$(dirname "$SMB_CREDENTIALS_FILE")"
    install -d -m 700 -o "$ADMIN_USER" -g "$(id -gn "$ADMIN_USER")" "$dir" 2>/dev/null || mkdir -p "$dir"
    (
      umask 077
      printf 'username=%s\npassword=%s\n' "$SMB_USERNAME" "${SMB_PASSWORD:-}" >"$SMB_CREDENTIALS_FILE"
      if [[ -n ${SMB_DOMAIN:-} ]]; then printf 'domain=%s\n' "$SMB_DOMAIN" >>"$SMB_CREDENTIALS_FILE"; fi
    )
    chown "$ADMIN_USER:$(id -gn "$ADMIN_USER")" "$SMB_CREDENTIALS_FILE"
    chmod 600 "$SMB_CREDENTIALS_FILE"
    ok "SMB credentials saved to $SMB_CREDENTIALS_FILE"
  elif [[ ! -f $SMB_CREDENTIALS_FILE ]]; then
    warn "No SMB_USERNAME configured – mounting shares as guest"
  fi
}

# Mount options. SMB_MOUNT_OPTS (e.g. taken over from an existing server's fstab) is kept
# as is, minus on-demand mounting; nebula only adds what boot safety needs.
_mount_opts() {
  local opts o out=""
  if [[ -n ${SMB_MOUNT_OPTS:-} ]]; then
    IFS=',' read -ra parts <<<"$SMB_MOUNT_OPTS"
    for o in "${parts[@]}"; do
      case $o in ""|x-systemd.automount|x-systemd.idle-timeout=*|noauto|_netdev|nofail|x-systemd.after=*|x-systemd.mount-timeout=*) ;;
        *) out+="${out:+,}$o" ;; esac
    done
    opts=$out
    [[ ,$opts, == *,credentials=* || ,$opts, == *,guest,* || ,$opts, == *,username=* ]] || \
      { if [[ -f $SMB_CREDENTIALS_FILE ]]; then opts="credentials=$SMB_CREDENTIALS_FILE,$opts"; else opts="guest,$opts"; fi; }
  else
    if [[ -f $SMB_CREDENTIALS_FILE ]]; then opts="credentials=$SMB_CREDENTIALS_FILE"; else opts="guest"; fi
    opts+=",uid=$PUID,gid=$PGID,file_mode=0664,dir_mode=0775,iocharset=utf8,vers=${SMB_VERSION:-3.0}"
  fi
  opts+=",_netdev,nofail,x-systemd.after=network-online.target,x-systemd.mount-timeout=30"
  [[ -n ${SMB_EXTRA_OPTS:-} ]] && opts+=",$SMB_EXTRA_OPTS"
  printf '%s' "$opts"
}

_write_fstab() {
  local tmp remote mp mps
  mps="$(_mountpoints)"
  cp -a /etc/fstab "$NEBULA_STATE/fstab.bak.$(date +%Y%m%d%H%M%S)"
  tmp="$(mktemp)"
  # Drop our old block; comment out any other active entry for one of our mountpoints.
  awk -v b="$FSTAB_BEGIN" -v e="$FSTAB_END" -v mps="$mps" '
    BEGIN { n = split(mps, a, "\n"); for (i = 1; i <= n; i++) ours[a[i]] = 1 }
    $0 == b { skip = 1; next }
    $0 == e { skip = 0; next }
    skip { next }
    /^[[:space:]]*#/ || NF < 2 { print; next }
    ($2 in ours) { print "# disabled by nebula: " $0; next }
    { print }' /etc/fstab >"$tmp"
  if [[ -n $mps ]]; then
    {
      printf '\n%s\n' "$FSTAB_BEGIN"
      while IFS=$'\t' read -r remote mp; do
        printf '//%s/%s\t%s\tcifs\t%s\t0 0\n' "$NAS_HOST" "$remote" "$mp" "$(_mount_opts)"
      done < <(nas_shares)
      printf '%s\n' "$FSTAB_END"
    } >>"$tmp"
  fi
  # Collapse runs of blank lines left behind by previous runs
  cat -s "$tmp" >/etc/fstab; rm -f "$tmp"
  systemctl daemon-reload
  local nshares; nshares=$(grep -c . <<<"$mps" || true)
  if ((nshares > 0)); then ok "fstab updated ($nshares share(s)); backup in $NEBULA_STATE"; fi
}

# Docker does NOT wait for the NAS: apps that don't use it start right away.
# Instead each share's mount unit (and the USB pool's and drives') triggers the guard the moment it mounts, which
# restarts any container that came up before the share and still sees the empty,
# locked folder underneath.
_mount_triggers() {
  local mp unit units=()
  rm -f /etc/systemd/system/docker.service.d/10-nebula-nas.conf   # older nebula versions
  rmdir /etc/systemd/system/docker.service.d 2>/dev/null || true
  rm -f /etc/systemd/system/*.mount.wants/nebula-mount-guard.service
  while IFS= read -r mp; do
    [[ -n $mp ]] || continue
    unit="$(systemd-escape -p --suffix=mount "$mp")"
    units+=("$unit")
    mkdir -p "/etc/systemd/system/$unit.wants"
    ln -sf /etc/systemd/system/nebula-mount-guard.service "/etc/systemd/system/$unit.wants/nebula-mount-guard.service"
  done < <(storage_mountpoints)
  find /etc/systemd/system -maxdepth 1 -name '*.mount.wants' -type d -empty -delete 2>/dev/null || true
  mkdir -p /etc/systemd/system/nebula-mount-guard.service.d
  if ((${#units[@]})); then
    # Run after every share's mount attempt in the same boot transaction has finished.
    printf '# Managed by nebula\n[Unit]\nAfter=%s\n' "${units[*]}" \
      >/etc/systemd/system/nebula-mount-guard.service.d/10-nebula-mounts.conf
  else
    rm -f /etc/systemd/system/nebula-mount-guard.service.d/10-nebula-mounts.conf
  fi
}

nas_create_layout() {
  # Only create folders on a live share – never on the local disk underneath. $root may
  # be one share, or the folder holding several (media spread over a share each).
  local root=$1; shift
  local d; local -a made=()
  for d in "$@"; do
    if ! _path_is_live "$root/$d"; then
      warn "$root/$d: its share is offline – it's created on the next 'nebula deploy'"; continue
    fi
    mkdir -p "$root/$d" 2>/dev/null || { warn "Could not create $root/$d"; continue; }
    made+=("$root/$d")
  done
  mountpoint -q "$root" && made+=("$root")
  ((${#made[@]})) && chown "$PUID:$PGID" "${made[@]}" 2>/dev/null
  return 0
}

_path_is_live() {
  # true when $1 is on mounted storage (a NAS share, the USB pool or a USB drive), or is
  # not under any of them
  local p=$1 mp
  while IFS= read -r mp; do
    if [[ $p == "$mp" || $p == "$mp"/* ]]; then
      if usb_on && [[ $mp == "${USB_ROOT:-/mnt/usb}" ]]; then usb_pool_ok; return; fi
      mountpoint -q "$mp" && timeout 15 stat -t "$mp" >/dev/null 2>&1
      return
    fi
  done < <(storage_mountpoints | awk '{print length, $0}' | sort -rn | cut -d' ' -f2-)
  return 0
}

step_nas() {
  step "NAS mounts"
  apt_install cifs-utils e2fsprogs

  local mp parent
  # Unlock parents so new mountpoints can be created
  while IFS= read -r parent; do chattr -i "$parent" 2>/dev/null || true; done < <(_lockable_parents)

  if [[ -n ${NAS_SHARES:-} ]]; then
    _write_credentials
    while IFS= read -r mp; do
      [[ -n $mp ]] || continue
      local outer
      if outer="$(_nested_in "$mp")"; then
        # Lives inside another share: create it there once that share is mounted.
        mountpoint -q "$outer" || timeout 60 mount "$outer" 2>/dev/null || true
        if mountpoint -q "$outer"; then mkdir -p "$mp"; fi
      else
        nas_lock_mountpoint "$mp"
      fi
    done < <(_mountpoints)
    _write_fstab
    _drop_automount

    while IFS= read -r mp; do
      [[ -n $mp ]] || continue
      if mountpoint -q "$mp"; then
        ok "$mp already mounted"
      elif timeout 60 mount "$mp"; then
        ok "Mounted $mp"
      else
        warn "Could not mount $mp now – it stays locked and nebula-mount-guard will retry every 5 minutes"
      fi
    done < <(_mountpoints)
  else
    _write_fstab
    info "No NAS shares configured"
  fi

  # Lock parents that only contain mountpoints
  while IFS= read -r parent; do
    chmod 755 "$parent"
    if chattr +i "$parent" 2>/dev/null; then info "Locked $parent (only holds NAS mountpoints)"; fi
  done < <(_lockable_parents)

  # Folder layout (TRaSH-style: downloads and library on one share for hardlinks).
  # An adopted server keeps its own folders.
  if is_yes "${ADOPTED:-no}"; then
    :
  elif _path_is_live "$MEDIA_ROOT"; then
    [[ -d $MEDIA_ROOT ]] || mkdir -p "$MEDIA_ROOT"
    # folders left out in the wizard (empty, e.g. no music) aren't made
    local -a want=()
    [[ -n ${DL_TORRENTS:-} ]] && want+=("$DL_TORRENTS" "$DL_TORRENTS/tv" "$DL_TORRENTS/movies")
    [[ -n ${DL_TORRENTS:-} && -n ${LIB_MUSIC:-} ]] && want+=("$DL_TORRENTS/music")
    [[ -n ${DL_USENET:-} ]] && want+=("$DL_USENET" "$DL_USENET/incomplete" "$DL_USENET/complete"
                                      "$DL_USENET/complete/tv" "$DL_USENET/complete/movies")
    [[ -n ${DL_USENET:-} && -n ${LIB_MUSIC:-} ]] && want+=("$DL_USENET/complete/music")
    local v
    for v in LIB_MOVIES LIB_TV LIB_MUSIC; do [[ -n ${!v:-} ]] && want+=("${!v}"); done
    nas_create_layout "$MEDIA_ROOT" "${want[@]}"
    ok "Media folders ready under $MEDIA_ROOT"
  else
    warn "MEDIA_ROOT $MEDIA_ROOT is offline – folders will be created on the next 'nebula deploy'"
  fi
  if app_enabled immich && ! is_yes "${ADOPTED:-no}"; then
    if _path_is_live "$PHOTOS_ROOT"; then
      mkdir -p "$PHOTOS_ROOT" && chown "$PUID:$PGID" "$PHOTOS_ROOT" 2>/dev/null || true
    else
      warn "PHOTOS_ROOT $PHOTOS_ROOT is offline"
    fi
  fi

  # Guard: on every share mount, 45 s after boot, then every 5 minutes
  install -m 755 "$NEBULA_SRC/bin/nebula-mount-guard" /usr/local/sbin/nebula-mount-guard
  install -m 644 "$NEBULA_SRC/systemd/nebula-mount-guard.service" /etc/systemd/system/
  install -m 644 "$NEBULA_SRC/systemd/nebula-mount-guard.timer" /etc/systemd/system/
  _mount_triggers
  systemctl daemon-reload
  if [[ -n ${NAS_SHARES:-} ]] || usb_on; then
    systemctl enable --now nebula-mount-guard.timer >/dev/null 2>&1
    # An older watchdog doing the same job (media-stack-recover) is switched off now that the
    # guard covers it; its files are kept in $NEBULA_STATE/replaced
    if [[ -n ${OLD_WATCHDOG:-} ]] && declare -F adopt_retire_unit >/dev/null; then
      adopt_retire_unit "$OLD_WATCHDOG"
      ok "$OLD_WATCHDOG switched off – nebula-mount-guard does its job (copy kept in $NEBULA_STATE/replaced)"
    fi
    # first run now: locks the folders under mounted shares and checks every container
    systemctl start --no-block nebula-mount-guard.service
    ok "nebula-mount-guard active (when storage mounts, after boot, every 5 minutes)"
  else
    systemctl disable --now nebula-mount-guard.timer >/dev/null 2>&1 || true
  fi
}
