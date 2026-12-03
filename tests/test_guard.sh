#!/usr/bin/env bash
# nebula-mount-guard against fake docker/mount/findmnt (tests/fixtures/guard-bin).
# Covers everything media-stack-recover did, plus nebula's extras.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
has()   { if grep -qE -- "$3" "$2" 2>/dev/null; then echo "ok   $1"; else echo "FAIL $1 (no /$3/ in $(basename "$2"))"; fail=1; fi; }
hasnt() { if grep -qE -- "$3" "$2" 2>/dev/null; then echo "FAIL $1 (found /$3/)"; fail=1; else echo "ok   $1"; fi; }

# A tiny TCP listener stands in for the NAS's SMB port
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 -c "import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1',$PORT)); s.listen(50)
while True:
    c,_=s.accept(); c.close()" &
LISTENER=$!
trap 'kill $LISTENER 2>/dev/null' EXIT

setup() {   # fresh fake world
  FAKE="$(mktemp -d)"; export FAKE
  mkdir -p "$FAKE"/{c,proc,state,run,share}
  echo "11 1 0:1 / / rw - ext4 /dev/vda1 rw" >"$FAKE/mountinfo.stale"
  printf '11 1 0:1 / / rw - ext4 /dev/vda1 rw\n90 11 0:5 / /data rw - cifs //nas/media rw\n' >"$FAKE/mountinfo.good"
  cat >"$FAKE/nebula.conf" <<EOF
NAS_SHARES="media=$FAKE/share"
NAS_HOST=127.0.0.1
NOTIFY_URL=https://ntfy.example/test
NAS_STOP_APPS_WHEN_DOWN=yes
EOF
  : >"$FAKE/mounted"
}
container() {   # container NAME STATUS PID ERROR NETMODE HEALTH VIEW
  printf '%s|%s||%s|%s|%s|%s>/data;\n' "$2" "$3" "$4" "${5:-bridge}" "${6:-}" "$FAKE/share" >"$FAKE/c/$1"
  if [[ $3 != 0 ]]; then mkdir -p "$FAKE/proc/$3"; cp "$FAKE/mountinfo.${7:-good}" "$FAKE/proc/$3/mountinfo"; fi
}
guard() {
  PATH="$ROOT/tests/fixtures/guard-bin:$PATH" NEBULA_CONF="$FAKE/nebula.conf" NEBULA_STATE="$FAKE/state" \
    NEBULA_GUARD_RUN="$FAKE/run" NEBULA_PROC="$FAKE/proc" NEBULA_NOTIFY="$ROOT/tests/fixtures/guard-bin/notify" \
    GUARD_PORT="${PORTX:-$PORT}" GUARD_POLL_SECONDS=1 GUARD_SETTLE_SECONDS=0 GUARD_WAIT="${GW:-0}" \
    bash bin/nebula-mount-guard -v >>"$FAKE/out" 2>&1
}

echo "-- share online: stale view, failed start, stopped on purpose, VPN order"
setup; echo "$FAKE/share" >>"$FAKE/mounted"
container sonarr running 101 "" bridge "" stale
container radarr exited 0 "error mounting /data: no such file"
container lidarr exited 0 ""
container gluetun running 300 "" bridge healthy good
container qbittorrent running 201 "" container:gluetun "" stale
guard
has "stale view detected"            "$FAKE/out" "sonarr: /data is 'ext4', not the share"
has "stale container restarted"      "$FAKE/docker.log" "docker restart -t 30 sonarr"
has "...and re-checked OK"           "$FAKE/out" "sonarr: share OK after restart"
has "failed-to-start container started" "$FAKE/docker.log" "docker start radarr"
hasnt "stopped-on-purpose left alone" "$FAKE/docker.log" "docker start lidarr"
has "VPN child restarted"            "$FAKE/docker.log" "docker restart -t 30 qbittorrent"
check "everything now running"       "$(cut -d'|' -f1 "$FAKE/c/sonarr" "$FAKE/c/radarr" | sort -u | tr '\n' ' ')" "running "

echo "-- media spread over a share each, apps get their parent folder as /data"
setup; mkdir -p "$FAKE/nas/movies" "$FAKE/nas/tv"
sed -i "s#^NAS_SHARES=.*#NAS_SHARES=\"movies=$FAKE/nas/movies tv=$FAKE/nas/tv\"#" "$FAKE/nebula.conf"
printf '%s\n%s\n' "$FAKE/nas/movies" "$FAKE/nas/tv" >>"$FAKE/mounted"
printf '11 1 0:1 / / rw - ext4 /dev/vda1 rw\n90 11 0:5 / /data/movies rw - cifs //nas/movies rw\n91 11 0:6 / /data/tv rw - cifs //nas/tv rw\n' >"$FAKE/mountinfo.both"
printf '11 1 0:1 / / rw - ext4 /dev/vda1 rw\n90 11 0:5 / /data/movies rw - cifs //nas/movies rw\n' >"$FAKE/mountinfo.notv"
printf 'running|401|||bridge||%s>/data;\n' "$FAKE/nas" >"$FAKE/c/sonarr"; mkdir -p "$FAKE/proc/401"; cp "$FAKE/mountinfo.notv" "$FAKE/proc/401/mountinfo"
printf 'running|402|||bridge||%s>/data;\n' "$FAKE/nas" >"$FAKE/c/radarr"; mkdir -p "$FAKE/proc/402"; cp "$FAKE/mountinfo.both" "$FAKE/proc/402/mountinfo"
FIXED_VIEW=both guard
has "missing tv share seen through the parent folder" "$FAKE/out" "sonarr: /data/tv is 'ext4', not the share"
has "...so it's restarted"           "$FAKE/docker.log" "docker restart -t 30 sonarr"
hasnt "the one that sees both is left alone" "$FAKE/docker.log" "docker restart -t 30 radarr"

echo "-- restart doesn't help: alert once"
setup; echo "$FAKE/share" >>"$FAKE/mounted"; container sonarr running 101 "" bridge "" stale
FIXED_VIEW=stale guard; FIXED_VIEW=stale guard
has "still-wrong reported"           "$FAKE/out" "STILL not seeing the share"
check "one alert, not one per run"   "$(grep -c "can't see" "$FAKE/sent")" "1"

echo "-- share offline, NAS down: lock, stop apps, alert once"
setup; container sonarr running 101 ""; container homepage running 102 ""
printf 'running|102|false||bridge||%s>/data;\n' "$FAKE/share" >"$FAKE/c/homepage"
PORTX=1 guard; rc1=$?; PORTX=1 guard
has "empty folder under the share locked" "$FAKE/docker.log" "chattr \+i $FAKE/share"
has "app stopped while offline"      "$FAKE/docker.log" "docker stop -t 30 sonarr"
hasnt "nas-stop=false app kept running" "$FAKE/docker.log" "docker stop -t 30 homepage"
check "one offline alert"            "$(grep -c 'NAS share offline' "$FAKE/sent")" "1"
check "stopped list remembered"      "$(cat "$FAKE/state/guard-stopped")" "sonarr"
check "exit code says it's down"     "$rc1" "1"

echo "-- NAS comes back: waits for it, mounts, brings apps back, all-clear"
touch "$FAKE/mount-ok"; guard
has "mounted from fstab"             "$FAKE/out" "Mounted $FAKE/share"
has "stopped app started again"      "$FAKE/docker.log" "docker start sonarr"
has "all-clear sent"                 "$FAKE/sent" "back online"
check "stopped list emptied"         "$(cat "$FAKE/state/guard-stopped")" ""

echo "-- waits for a NAS that answers late (no time limit per media-stack-recover; GUARD_WAIT here)"
setup; touch "$FAKE/mount-ok"; container sonarr running 101 ""
LATE=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 -c "import socket,time; time.sleep(3); s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1',$LATE)); s.listen(50)
while True:
    c,_=s.accept(); c.close()" &
LATE_PID=$!
t0=$(date +%s); GW=1 PORTX=$LATE guard; t1=$(date +%s); kill $LATE_PID 2>/dev/null
has "waited for the NAS to answer"   "$FAKE/out" "Waiting for the NAS at 127.0.0.1:$LATE"
has "mounted once it answered"       "$FAKE/out" "Mounted $FAKE/share"
check "it really waited (>= 3 s)"    "$(( t1 - t0 >= 3 ))" "1"

echo "-- data hidden under an unmounted share: reported, never locked over"
setup; echo stray >"$FAKE/share/leftover.mkv"; PORTX=1 guard
has "hidden data reported"           "$FAKE/out" "data is hidden in the local folder under"
hasnt "not locked over"              "$FAKE/docker.log" "chattr \+i"
has "alert explains what to do"      "$FAKE/sent" "Data hidden under"

echo "-- USB drives: one drops off, apps stopped, it comes back, remounted, apps back"
usb_setup() {
  setup
  mkdir -p "$FAKE/usb" "$FAKE/disks/usb-1111aaaa" "$FAKE/disks/usb-2222bbbb" "$FAKE/byuuid"
  cat >"$FAKE/nebula.conf" <<EOF2
USB=yes
USB_DISKS="ext4:1111aaaa-0000-4000-8000-000000000001 ntfs:2222BBBB33334444"
USB_ROOT=$FAKE/usb
USB_DISK_ROOT=$FAKE/disks
USB_BYUUID=$FAKE/byuuid
NOTIFY_URL=https://ntfy.example/test
EOF2
  touch "$FAKE/byuuid/1111aaaa-0000-4000-8000-000000000001"
  printf '%s\n' "$FAKE/usb" "$FAKE/disks/usb-1111aaaa" "$FAKE/disks/usb-2222bbbb" >>"$FAKE/mounted"
}
usb_container() {   # usb_container NAME STATUS PID [ERROR]
  printf '%s|%s||%s|||%s>/data;\n' "$2" "$3" "${4:-}" "$FAKE/usb/data" >"$FAKE/c/$1"
  if [[ $3 != 0 ]]; then mkdir -p "$FAKE/proc/$3"; cp "$FAKE/mountinfo.good" "$FAKE/proc/$3/mountinfo"; fi
}
usb_setup; usb_container sonarr running 101     # the NTFS drive's UUID is gone: it dropped off
guard; rc1=$?
has "apps stopped while a drive is gone" "$FAKE/docker.log" "docker stop -t 30 sonarr"
hasnt "the dead drive is unmounted" "$FAKE/mounted" "usb-2222bbbb\$"
has "the healthy drive is left"     "$FAKE/mounted" "usb-1111aaaa\$"
has "the pool stays mounted"        "$FAKE/mounted" "$FAKE/usb\$"
has "USB offline alert"             "$FAKE/sent" "USB drive offline"
has "waits for the drive"           "$FAKE/out" "Waiting for the USB drives"
check "exit code says it's down"    "$rc1" "1"
touch "$FAKE/byuuid/2222BBBB33334444" "$FAKE/mount-ok"
guard
has "drive mounted again"           "$FAKE/docker.log" "mount $FAKE/disks/usb-2222bbbb"
has "USB app started again"         "$FAKE/docker.log" "docker start sonarr"
has "USB all-clear"                 "$FAKE/sent" "USB drive back online"

echo "-- USB drives: after a boot with a drive late, the pool is mounted once they're all there"
usb_setup; touch "$FAKE/byuuid/2222BBBB33334444" "$FAKE/mount-ok"
grep -vxF "$FAKE/usb" "$FAKE/mounted" >"$FAKE/m2"; mv "$FAKE/m2" "$FAKE/mounted"
usb_container sonarr exited 0 "error mounting /data: no such file"
guard
has "pool mounted"                  "$FAKE/docker.log" "mount $FAKE/usb\$"
has "and the app started"           "$FAKE/docker.log" "docker start sonarr"

echo "-- USB drives: an NTFS drive unplugged while in use is marked dirty – ntfsfix, then mounted"
usb_setup; usb_container sonarr running 101
grep -v "usb-2222bbbb" "$FAKE/mounted" >"$FAKE/m2"; mv "$FAKE/m2" "$FAKE/mounted"
touch "$FAKE/byuuid/2222BBBB33334444"            # back, but it won't mount (no mount-ok) until ntfsfix ran
GW=1 guard
has "dirty flag cleared"            "$FAKE/docker.log" "ntfsfix -d $FAKE/byuuid/2222BBBB33334444"
has "then mounted"                  "$FAKE/mounted" "usb-2222bbbb\$"
has "app started again"             "$FAKE/docker.log" "docker start sonarr"

echo "-- USB drives: all fine, nothing touched"
usb_setup; touch "$FAKE/byuuid/2222BBBB33334444"; usb_container sonarr running 101
guard
hasnt "healthy drives: apps keep running" "$FAKE/docker.log" "docker stop"
check "healthy drives: nothing unmounted" "$(wc -l <"$FAKE/mounted")" "3"

exit $fail
