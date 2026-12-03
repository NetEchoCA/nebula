#!/usr/bin/env bash
# Rebuild from a backup, with the real restic (skipped if restic isn't installed): an adopted
# server is backed up (machine profile included), then the restore wizard's pieces check the
# backup, refuse a damaged one, and put the settings + machine profile in place for both the
# NAS copy and nova's copy.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
command -v restic >/dev/null || { echo "restic not installed – skipped"; exit 0; }
T="$(mktemp -d)"
# shellcheck disable=SC2329  # called by the trap
cleanup() { [[ -n $T && $T == /tmp/* ]] && rm -rf -- "$T"; }
trap cleanup EXIT
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
truth() { local what=$1; shift; if "$@"; then echo "ok   $what"; else echo "FAIL $what"; fail=1; fi; }

# ---- the old server: adopted, apps in $T/srv/docker, a static IP, Tailscale with a route
mkdir -p "$T"/{etc,state,nas,second,bin} "$T/srv/docker/sonarr/config" "$T/srv/docker/vscode/config" \
         "$T/root/etc/ssh" "$T/root/etc/network" "$T/root/home/abhay"
echo db >"$T/srv/docker/sonarr/config/sonarr.db"
echo "services: {}" >"$T/srv/docker/sonarr/compose.yml"
echo settings >"$T/srv/docker/vscode/config/settings.json"     # not an app; code-server mounts it
printf 'abhay:x:1000:1000::/home/abhay:/bin/bash\n' >"$T/root/etc/passwd"
printf 'abhay:x:1000:\ndockeradmin:x:1003:abhay\n' >"$T/root/etc/group"
printf 'allow-hotplug enp1s0\niface enp1s0 inet static\n  address 192.168.20.4/24\n' >"$T/root/etc/network/interfaces"
echo key >"$T/root/etc/ssh/ssh_host_ed25519_key"
cat >"$T/bin/ip" <<'EOF'
#!/bin/sh
case "$*" in
  *"route show default"*) echo "default via 192.168.20.1 dev enp1s0" ;;
  *"addr show dev enp1s0"*) echo "2: enp1s0    inet 192.168.20.4/24 brd 192.168.20.255 scope global enp1s0" ;;
  *) exec /usr/bin/ip "$@" ;;
esac
EOF
cat >"$T/bin/tailscale" <<'EOF'
#!/bin/sh
case "$*" in "debug prefs") echo '{"Hostname":"plexserver","AdvertiseRoutes":["192.168.20.0/24"]}' ;; *) exit 1 ;; esac
EOF
chmod +x "$T/bin/ip" "$T/bin/tailscale"
cat >"$T/etc/nebula.conf" <<EOF
ADOPTED=yes
SERVER_HOSTNAME=PlexServer
ADMIN_USER=$(id -un)
DOCKER_ROOT="$T/srv/docker"
NAS_HOST=192.168.20.3
NAS_SHARES="Multimedia=$T/nas"
MEDIA_ROOT="$T/nas"
BACKUP=yes
BACKUP_SHARE="$T/nas"
BACKUP_PASSWORD='Old Pass 1!'
BACKUP_SECONDARY="$T/second/repo"
STATIC_IP=no
TAILSCALE=no
EOF
printf '#!/bin/sh\n' >"$T/notify"; chmod +x "$T/notify"
export NEBULA_ETC="$T/etc" NEBULA_CONF="$T/etc/nebula.conf" NEBULA_SECRETS="$T/etc/secrets.env" \
       NEBULA_STATE="$T/state" NEBULA_LOG="$T/log" NEBULA_NOTIFY="$T/notify" NEBULA_MACHINE_ROOT="$T/root" \
       NEBULA_BACKUP_NO_MOUNTCHECK=1 RESTIC_CACHE_DIR="$T/cache" NONINTERACTIVE=1 PATH="$T/bin:$PATH"
bash bin/nebula-backup run >"$T/run.log" 2>&1 || { cat "$T/run.log"; echo "FAIL backup"; exit 1; }
echo "ok   old server backed up"
truth "a folder that isn't an app is kept too" grep -q "srv/docker/vscode/config/settings.json" \
  <(RESTIC_PASSWORD='Old Pass 1!' restic -r "$T/nas/backups/nebula/PlexServer" ls latest --tag system)

# ---- the server dies: its settings and state are gone
rm -rf -- "${T:?}/etc/"* "${T:?}/state/"* "$T/srv/docker"

# shellcheck source=../lib/common.sh
source lib/common.sh
# shellcheck source=../lib/restore.sh
source lib/restore.sh
NEBULA_SRC="$PWD"
mkdir -p "$RESTORE_WORK" 2>/dev/null || RESTORE_WORK="$T/work"
RESTORE_WORK="$T/work"; mkdir -p "$RESTORE_WORK"

# a damaged NAS copy is refused (that's when the wizard offers nova's copy)
cp -a "$T/nas" "$T/broken"
rm -f "$(find "$T/broken/backups/nebula/PlexServer/data" -type f | head -1)"
R_REPO="$T/broken/backups/nebula/PlexServer" R_PASSWORD='Old Pass 1!' R_FROM=PlexServer
truth "damaged backup refused" bash -c "$(declare -f rr restore_check info ok warn _say _logfile _ts); RESTORE_WORK='$RESTORE_WORK' R_REPO='$R_REPO' R_PASSWORD='$R_PASSWORD' R_FROM=PlexServer; ! restore_check" 2>/dev/null

# the NAS copy: sound, settings back
R_REPO="$T/nas/backups/nebula/PlexServer" R_PASSWORD='Old Pass 1!' R_FROM=plexserver R_KIND=nas
NAS_HOST=192.168.20.3 SMB_USERNAME=abhay SMB_PASSWORD=x
chmod -R a-w "$T/nas"     # the wizard mounts the NAS read-only: restic must not need a lock
timeout 60 bash -c "$(declare -f rr restore_check info ok warn _say _logfile _ts); RESTORE_WORK='$RESTORE_WORK' R_REPO='$R_REPO' R_PASSWORD='$R_PASSWORD' R_FROM=plexserver; restore_check" >"$T/check-ro.log" 2>&1 \
  && echo "ok   read-only NAS copy can be checked" || { cat "$T/check-ro.log"; echo "FAIL read-only NAS copy"; fail=1; }
restore_check >"$T/check.log" 2>&1 || { cat "$T/check.log"; echo "FAIL check"; fail=1; }
check "latest snapshot found (name as backed up)" "$R_FROM" "PlexServer"
check "its apps listed" "$R_APPS" "sonarr"
restore_apply >"$T/apply.log" 2>&1 || { cat "$T/apply.log"; echo "FAIL apply"; fail=1; }
chmod -R u+w "$T/nas"
conf="$(cat "$NEBULA_CONF")"
truth "settings back" grep -q '^ADOPTED=yes' <<<"$conf"
truth "the old fixed IP" grep -q '^STATIC_ADDRESS=192.168.20.4/24' <<<"$conf"
truth "static IP on" grep -q '^STATIC_IP=yes' <<<"$conf"
truth "Tailscale as it was" grep -q '^TS_ADVERTISE_ROUTES=192.168.20.0/24' <<<"$conf"
truth "Tailscale name" grep -q '^TS_HOSTNAME=plexserver' <<<"$conf"
truth "adopted: NAS login file kept, not replaced" bash -c "! grep -q '^SMB_USERNAME=abhay' '$NEBULA_CONF'"
truth "machine profile in place" test -f "$RESTORE_MACHINE/profile.json"
truth "SSH host key in it" test -f "$RESTORE_MACHINE/files/etc/ssh/ssh_host_ed25519_key"
truth "restore pending (NAS)" grep -q '^RESTORE_KIND=nas' "$NEBULA_STATE/restore-pending"
truth "password not left in the shell" test -z "$R_PASSWORD"

# nova's copy instead: the address it came from becomes the second copy
rm -rf -- "${T:?}/etc/"* "${T:?}/state/"*
R_REPO="$T/second/repo" R_PASSWORD='Old Pass 1!' R_FROM="" R_KIND=offsite
restore_check >"$T/check2.log" 2>&1 || { cat "$T/check2.log"; echo "FAIL check (nova)"; fail=1; }
check "nova copy: server found by itself" "$R_FROM" "PlexServer"
restore_apply >"$T/apply2.log" 2>&1 || { cat "$T/apply2.log"; echo "FAIL apply (nova)"; fail=1; }
truth "nova copy: kept as the second copy" grep -q "^BACKUP_SECONDARY=$T/second/repo" "$NEBULA_CONF"
truth "restore pending (offsite)" grep -q '^RESTORE_KIND=offsite' "$NEBULA_STATE/restore-pending"

# a USB drive's copy (no NAS on the new machine): the config's own backup folder is kept and
# the wizard's read-only mount of the drive never becomes the second copy
rm -rf -- "${T:?}/etc/"* "${T:?}/state/"*
NAS_HOST="" SMB_USERNAME="" SMB_PASSWORD=""
R_REPO="$T/nas/backups/nebula/PlexServer" R_PASSWORD='Old Pass 1!' R_FROM="" R_KIND=usb
restore_check >"$T/check3.log" 2>&1 || { cat "$T/check3.log"; echo "FAIL check (usb)"; fail=1; }
restore_apply >"$T/apply3.log" 2>&1 || { cat "$T/apply3.log"; echo "FAIL apply (usb)"; fail=1; }
truth "usb copy: no second copy pointed at the wizard's mount" bash -c "! grep -q '^BACKUP_SECONDARY=$T/nas' '$NEBULA_CONF'"
truth "usb copy: the drive's backup folder kept" bash -c "! sed -n '/# >>> nebula restore/,/# <<< nebula restore/p' '$NEBULA_CONF' | grep -qE '^(BACKUP_SHARE|NAS_HOST)='"
truth "restore pending (usb)" grep -q '^RESTORE_KIND=usb' "$NEBULA_STATE/restore-pending"

# the apps step then restores the app folders from nova's copy
bash bin/nebula-backup restore PlexServer --offsite >"$T/restore.log" 2>&1 || { cat "$T/restore.log"; echo "FAIL restore"; fail=1; }
check "app data back from nova's copy" "$(cat "$T/srv/docker/sonarr/config/sonarr.db" 2>/dev/null)" "db"
check "non-app folder back" "$(cat "$T/srv/docker/vscode/config/settings.json" 2>/dev/null)" "settings"
truth "no password in any output" bash -c "! grep -rq 'Old Pass' '$T'/*.log"
exit $fail
