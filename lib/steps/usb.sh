#!/usr/bin/env bash
# Step: usb – USB hard drives (USB=yes) for media, downloads and backups.
#
# Each drive in USB_DISKS ("fstype:UUID") is mounted by its filesystem UUID on its own
# folder (USB_DISK_ROOT/usb-<uuid>, e.g. /mnt/disks/usb-1a2b3c4d), and mergerfs pools
# them into one folder, USB_ROOT (/mnt/usb): media and downloads live in /mnt/usb/data.
# New files go to the drive with the most free space; a hardlink or a move stays on the
# drive its file is on, so the *arr apps' hardlinks keep working.
#
#   * a drive keeps its files (ext4, XFS, btrfs, NTFS, exFAT) unless you chose to format
#     it; one with data on it is only formatted if you typed its name in the wizard
#     (USB_FORMAT). A formatted drive becomes one ext4 partition with the UUID the wizard
#     picked, so the config can name it before it exists.
#   * the backups go to one drive (BACKUP_SHARE = its folder), never across the pool: a
#     restic repository spread over drives would break when any of them dies
#   * USB power saving, which can put a drive to sleep for good, is switched off (udev)
#   * every drive's folder and the pool's are locked (chmod 000 + chattr +i) while
#     nothing is mounted on them, so an app can never fill the system disk
#   * fstab uses nofail and a short device timeout: a drive that's unplugged never stops
#     the boot. nebula-mount-guard stops the apps that use the pool while any drive is
#     missing, mounts it again when it's back and starts them again.

USB_UDEV_RULE=${USB_UDEV_RULE:-/etc/udev/rules.d/60-nebula-usb-power.rules}
USB_BYID=${USB_BYID:-/dev/disk/by-id}
USB_FSTAB_BEGIN="# >>> nebula USB drives (managed by nebula – edit /etc/nebula/nebula.conf instead) >>>"
USB_FSTAB_END="# <<< nebula USB drives <<<"

# Keep USB devices awake: autosuspend can drop a drive off the bus
_usb_power() {
  printf '%s\n' '# nebula: keep USB devices (the USB drives) awake – autosuspend can drop them' \
    'ACTION=="add|change", SUBSYSTEM=="usb", TEST=="power/control", ATTR{power/control}="on"' >"$USB_UDEV_RULE"
  udevadm control --reload 2>/dev/null || true
  udevadm trigger -s usb -c change 2>/dev/null || true
}

# Mount options per filesystem. NTFS and exFAT have no Linux owners, so everything on
# them belongs to the apps' user.
usb_mount_opts() {
  local base="nofail,noatime,x-systemd.device-timeout=10s"
  case $1 in
    ntfs|ntfs3) echo "$base,uid=$PUID,gid=$PGID,umask=002,windows_names" ;;
    exfat)      echo "$base,uid=$PUID,gid=$PGID,umask=002" ;;
    *)          echo "$base" ;;
  esac
}
usb_fstype() { [[ $1 == ntfs ]] && echo ntfs3 || echo "$1"; }   # the kernel's NTFS driver

# Format the drives confirmed in the wizard: USB_FORMAT="<by-id name>=<UUID> ..."
usb_format() {
  local e id uuid dev part n=0 left=""
  for e in ${USB_FORMAT:-}; do
    id=${e%%=*} uuid=${e#*=} n=$((n + 1))
    if [[ -e /dev/disk/by-uuid/$uuid ]]; then continue; fi        # done on an earlier run
    dev=$USB_BYID/$id
    if [[ ! -e $dev ]]; then warn "$id isn't connected – it's formatted on the next: sudo nebula deploy --only usb"; left+=" $e"; continue; fi
    if lsblk -nro MOUNTPOINT "$dev" 2>/dev/null | grep -q .; then
      warn "$id is mounted – not formatting it"; left+=" $e"; continue
    fi
    info "Formatting $id as ext4 (confirmed in the wizard)..."
    lsblk -lnpo NAME "$dev" | tail -n +2 | while read -r part; do wipefs -aq "$part" 2>/dev/null || true; done
    wipefs -aq "$dev" 2>/dev/null || true
    printf 'label: gpt\n,,L\n' | sfdisk -q "$dev" >>"$NEBULA_LOG" 2>&1 || { warn "Couldn't partition $id (see $NEBULA_LOG)"; left+=" $e"; continue; }
    udevadm settle 2>/dev/null || true
    part=$dev-part1
    for _ in 1 2 3 4 5 6 7 8 9 10; do [[ -e $part ]] && break; sleep 1; done
    [[ -e $part ]] || { warn "$id's new partition didn't show up – try: sudo nebula deploy --only usb"; left+=" $e"; continue; }
    # -m 0: no space held back for root on a data drive
    if ! mkfs.ext4 -F -q -m 0 -U "$uuid" -L "nebula$n" "$part" >>"$NEBULA_LOG" 2>&1; then
      warn "Formatting $id failed (see $NEBULA_LOG)"; left+=" $e"; continue
    fi
    udevadm settle 2>/dev/null || true
    ok "$id formatted (ext4)"
  done
  conf_set USB_FORMAT "${left# }"
}

_usb_write_fstab() {
  local tmp fs uuid mp branches=""
  cp -a /etc/fstab "$NEBULA_STATE/fstab.bak.$(date +%Y%m%d%H%M%S)"
  tmp="$(mktemp)"
  local ours; ours="$(usb_on && { echo "${USB_ROOT:-/mnt/usb}"; usb_disks | cut -f3; } || true)"   # never the NAS block's
  awk -v b="$USB_FSTAB_BEGIN" -v e="$USB_FSTAB_END" -v mps="$ours" '
    BEGIN { n = split(mps, a, "\n"); for (i = 1; i <= n; i++) ours[a[i]] = 1 }
    $0 == b { skip = 1; next }
    $0 == e { skip = 0; next }
    skip { next }
    /^[[:space:]]*#/ || NF < 2 { print; next }
    ($2 in ours) { print "# disabled by nebula: " $0; next }
    { print }' /etc/fstab >"$tmp"
  if usb_on; then
    {
      printf '\n%s\n' "$USB_FSTAB_BEGIN"
      while IFS=$'\t' read -r fs uuid mp; do
        printf 'UUID=%s\t%s\t%s\t%s\t0 0\n' "$uuid" "$mp" "$(usb_fstype "$fs")" "$(usb_mount_opts "$fs")"
        branches+="${branches:+:}$mp"
      done < <(usb_disks)
      # mergerfs: new files on the drive with most free space (mfs), moved to another drive
      # if that one fills up; page cache on so apps that mmap (qBittorrent) work
      printf '%s\t%s\tfuse.mergerfs\t%s\t0 0\n' "$branches" "${USB_ROOT:-/mnt/usb}" \
        "allow_other,cache.files=partial,dropcacheonclose=true,category.create=mfs,moveonenospc=true,minfreespace=${USB_MIN_FREE:-4G},fsname=nebula-usb,nofail"
      printf '%s\n' "$USB_FSTAB_END"
    } >>"$tmp"
  fi
  cat -s "$tmp" >/etc/fstab; rm -f "$tmp"
  systemctl daemon-reload
}

# The pool is already mounted (apps are using it): give it the drives and settings from
# fstab through mergerfs's control file, without unmounting – a drive added later joins at once
_usb_pool_live_update() {
  local pool=$1 opts key val branches
  branches="$(awk -v p="$pool" '$2 == p && $3 == "fuse.mergerfs" {print $1; exit}' /etc/fstab)"
  opts="$(awk -v p="$pool" '$2 == p && $3 == "fuse.mergerfs" {print $4; exit}' /etc/fstab)"
  [[ -n $branches && -e $pool/.mergerfs ]] || return 0
  python3 - "$pool/.mergerfs" "$branches" "$opts" <<'PYX' 2>>"$NEBULA_LOG" || warn "Couldn't update the running pool – it gets the new settings at the next reboot"
import os, sys
ctl, branches, opts = sys.argv[1:4]
os.setxattr(ctl, "user.mergerfs.branches", branches.encode())
for o in opts.split(","):
    k, _, v = o.partition("=")
    if k in ("category.create", "minfreespace", "moveonenospc") and v:
        os.setxattr(ctl, "user.mergerfs." + k, v.encode())
PYX
}

step_usb() {
  is_yes "${USB:-no}" || return 0
  step "USB drives"
  apt_install mergerfs fuse3 exfatprogs ntfs-3g smartmontools
  _usb_power
  [[ -z ${USB_FORMAT:-} ]] || usb_format
  usb_on || { warn "USB=yes but USB_DISKS is empty – run the wizard again: sudo nebula deploy --reconfigure"; return 0; }

  declare -F nas_lock_mountpoint >/dev/null || source "$NEBULA_SRC/lib/steps/nas.sh"
  local droot=${USB_DISK_ROOT:-/mnt/disks} pool=${USB_ROOT:-/mnt/usb} fs uuid mp n=0 up=0
  chattr -i "$droot" 2>/dev/null || true
  mkdir -p "$droot"
  while IFS=$'\t' read -r fs uuid mp; do nas_lock_mountpoint "$mp"; done < <(usb_disks)
  nas_lock_mountpoint "$pool"
  _usb_write_fstab

  while IFS=$'\t' read -r fs uuid mp; do
    n=$((n + 1))
    if mountpoint -q "$mp"; then up=$((up + 1)); continue; fi
    if [[ ! -e /dev/disk/by-uuid/$uuid ]]; then
      warn "The $fs drive $uuid isn't connected – $mp stays locked until it is"; continue
    fi
    if timeout 60 mount "$mp" 2>>"$NEBULA_LOG" \
       || { [[ $fs == ntfs ]] && info "The NTFS drive $uuid is marked dirty (unplugged while in use?) – clearing that with ntfsfix" \
            && timeout 300 ntfsfix -d "/dev/disk/by-uuid/$uuid" >>"$NEBULA_LOG" 2>&1 && timeout 60 mount "$mp" 2>>"$NEBULA_LOG"; }; then
      up=$((up + 1))
      # a drive nebula formatted: its top folder belongs to the apps' user
      if [[ $fs == ext4 && "$(stat -c %U "$mp")" == root && -z "$(find "$mp" -mindepth 1 -maxdepth 1 ! -name lost+found -print -quit)" ]]; then
        chown "$PUID:$PGID" "$mp"
      fi
    elif [[ $fs == ntfs ]]; then
      warn "Couldn't mount the NTFS drive $uuid, even after ntfsfix – plug it into Windows and run chkdsk on it, then: sudo nebula deploy --only usb"
    else
      warn "Couldn't mount the $fs drive $uuid on $mp (see $NEBULA_LOG)"
    fi
  done < <(usb_disks)
  chmod 755 "$droot"; chattr +i "$droot" 2>/dev/null || true     # only the drives' folders live here

  if ((up == n)); then
    if mountpoint -q "$pool"; then
      _usb_pool_live_update "$pool"
    else
      timeout 60 mount "$pool" 2>>"$NEBULA_LOG" || warn "Couldn't mount the pool on $pool (see $NEBULA_LOG)"
    fi
  else
    warn "$((n - up)) of $n USB drive(s) aren't mounted, so $pool isn't either (the guard mounts it once they are)"
  fi
  if mountpoint -q "$pool"; then
    ok "USB drives: $n pooled at $pool – $(df -h --output=avail,size "$pool" | tail -1 | awk '{print $1" free of "$2}')"
  fi
}
