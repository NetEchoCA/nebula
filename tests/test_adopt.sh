#!/usr/bin/env bash
# nebula adopt: detection from Abhay's / Sarah's real setups, carried-over mount options,
# saved config, and a real restic backup of an app-folder layout.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
truth() { local what=$1; shift; if "$@"; then echo "ok   $what"; else echo "FAIL $what"; fail=1; fi; }
T="$(mktemp -d)"
# shellcheck disable=SC2329  # called by the trap
cleanup() { [[ -n $T && $T == /tmp/* ]] && rm -rf -- "$T"; }
trap cleanup EXIT
export NEBULA_SRC="$PWD" NEBULA_ETC="$T/etc" NEBULA_CONF="$T/etc/nebula.conf" NEBULA_STATE="$T/state" NONINTERACTIVE=1
mkdir -p "$T"/{etc,state,units,docker}
# shellcheck source=../lib/common.sh
source lib/common.sh
# shellcheck source=../lib/wizard.sh
source lib/wizard.sh
# shellcheck source=../lib/adopt.sh
source lib/adopt.sh
# shellcheck source=../lib/steps/nas.sh
source lib/steps/nas.sh

echo "-- Abhay (QNAP, on-demand mount, media-stack-recover)"
cat >"$T/fstab.abhay" <<'EOF'
UUID=792abe3e / ext4 errors=remount-ro 0 1
UUID=324acfd4 none swap sw 0 0
//192.168.20.3/Multimedia /mnt/media                        cifs    credentials=/home/abhay/.smbcredentials,uid=1000,gid=1000,rw,noperm,iocharset=utf8,file_mode=0777,dir_mode=0777,x-systemd.automount,x-systemd.idle-timeout=600 0 0
#//192.168.20.3/old /mnt/old cifs guest 0 0
EOF
printf 'MANAGED_USER=netecho\nDOCKER_ROOT=%s\n' "$T/docker" >"$T/wrapper.conf"
touch "$T/units/media-stack-recover.timer"
ADOPT_FSTAB="$T/fstab.abhay" ADOPT_WRAPPER_CONF="$T/wrapper.conf" ADOPT_UNIT_DIR="$T/units" adopt_detect
check "apps folder from dockermgr-web" "$DOCKER_ROOT" "$T/docker"
check "owner from dockermgr-web" "$ADMIN_USER" "netecho"
check "NAS host" "$NAS_HOST" "192.168.20.3"
check "share" "$NAS_SHARES" "Multimedia=/mnt/media"
check "login file kept" "$SMB_CREDENTIALS_FILE" "/home/abhay/.smbcredentials"
check "commented line ignored" "$(grep -c old <<<"$NAS_SHARES")" "0"
check "old watchdog found" "$OLD_WATCHDOG" "media-stack-recover"
check "no old backup job" "$OLD_BACKUP_TIMER" ""
opts="$(PUID=1000 PGID=1000 _mount_opts)"
check "mount options: own ones kept, on-demand dropped, boot safety added" "$opts" \
  "credentials=/home/abhay/.smbcredentials,uid=1000,gid=1000,rw,noperm,iocharset=utf8,file_mode=0777,dir_mode=0777,_netdev,nofail,x-systemd.after=network-online.target,x-systemd.mount-timeout=30"

echo "-- Sarah (Synology, docker-backup timer, no dockermgr settings readable)"
cat >"$T/fstab.sarah" <<'EOF'
//192.168.10.3/Storage /mnt/Storage cifs credentials=/root/.smb-storage,uid=1000,gid=1000,iocharset=utf8,vers=3.0,_netdev,nofail 0 0
EOF
rm -f "$T/units/media-stack-recover.timer"; touch "$T/units/docker-backup.timer"
mkdir -p "$T/sarahdocker"
ADOPT_FSTAB="$T/fstab.sarah" ADOPT_WRAPPER_CONF="$T/none" ADOPT_UNIT_DIR="$T/units" adopt_detect
check "share" "$NAS_SHARES" "Storage=/mnt/Storage"
check "old backup job found" "$OLD_BACKUP_TIMER" "docker-backup.timer"
check "no old watchdog" "$OLD_WATCHDOG" ""

echo "-- app folders + saved config"
mkdir -p "$T/docker"/{sonarr/config,plex/config,notanapp}
echo "services: {}" >"$T/docker/sonarr/compose.yml"; echo "services: {}" >"$T/docker/plex/docker-compose.yml"
DOCKER_ROOT="$T/docker"
check "apps = folders with a compose file" "$(adopt_apps | tr '\n' ' ')" "plex sonarr "
ADOPTED=yes ADMIN_USER=netecho NAS_SHARES="Multimedia=/mnt/media" BACKUP=yes BACKUP_PASSWORD="it's p@ss" APPS="" adopt_write_config >/dev/null
check "config: adopted, password with quote survives" "$(bash -c "source '$NEBULA_CONF'; echo \"\$ADOPTED|\$BACKUP_PASSWORD|\$DOCKER_ROOT\"")" "yes|it's p@ss|$T/docker"
STACK_DIR="$T/docker" ADOPTED=yes
check "nebula_apps on an adopted server" "$(nebula_apps | tr '\n' ' ')" "plex sonarr "

echo "-- backup of an app-folder layout (real restic)"
if command -v restic >/dev/null; then
  echo db >"$T/docker/sonarr/config/sonarr.db"; mkdir -p "$T/docker/sonarr/config/logs"; echo l >"$T/docker/sonarr/config/logs/x.txt"
  mkdir -p "$T/nas"
  cat >"$T/etc/nebula.conf" <<EOF
ADOPTED=yes
ADMIN_USER=netecho
DOCKER_ROOT="$T/docker"
NAS_SHARES="Multimedia=$T/nas"
MEDIA_ROOT="$T/nas"
BACKUP=yes
BACKUP_PASSWORD=pw
SERVER_HOSTNAME=PlexServer
EOF
  printf '#!/bin/sh\nexit 0\n' >"$T/notify"; chmod +x "$T/notify"
  NEBULA_NOTIFY="$T/notify" NEBULA_BACKUP_NO_MOUNTCHECK=1 RESTIC_CACHE_DIR="$T/cache" bash bin/nebula-backup run >"$T/run.log" 2>&1 \
    || { cat "$T/run.log"; echo "FAIL adopted backup run"; fail=1; }
  export RESTIC_REPOSITORY="$T/nas/backups/nebula/PlexServer" RESTIC_PASSWORD=pw RESTIC_CACHE_DIR="$T/cache"
  check "sonarr folder backed up whole, logs left out" \
    "$(restic ls latest --tag app:sonarr | grep "^$T/docker/sonarr" | sed "s#$T##" | sort | tr '\n' ' ')" \
    "/docker/sonarr /docker/sonarr/compose.yml /docker/sonarr/config /docker/sonarr/config/sonarr.db "
  check "system snapshot doesn't duplicate the app folders" "$(restic ls latest --tag system | grep -cE "^$T/docker/(sonarr|plex)" || true)" "0"
  truth "system snapshot keeps a folder that isn't an app" grep -q "^$T/docker/notanapp\$" <(restic ls latest --tag system)
else
  echo "restic not installed – backup part skipped"
fi
exit $fail
