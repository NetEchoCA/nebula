#!/usr/bin/env bash
# End-to-end backup with the real restic (skipped if restic isn't installed): a fake
# server layout, nightly run, excludes, second copy, re-run and restore.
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

P="$T/appdata/plex/Library/Application Support/Plex Media Server"
mkdir -p "$T"/{etc,state,nas,second,home/docker/sonarr} "$T"/appdata/sonarr/{logs,MediaCover,Backups} \
         "$P"/{Cache,Metadata,"Plug-in Support/Databases"}
echo api >"$T/appdata/sonarr/config.xml"; echo db >"$T/appdata/sonarr/sonarr.db"
echo l >"$T/appdata/sonarr/logs/sonarr.txt"; echo i >"$T/appdata/sonarr/MediaCover/1.jpg"; echo z >"$T/appdata/sonarr/Backups/b.zip"
echo prefs >"$P/Preferences.xml"; echo plexdb >"$P/Plug-in Support/Databases/com.plexapp.plugins.library.db"
head -c 100000 /dev/urandom >"$P/Metadata/big"; echo c >"$P/Cache/x"
echo "services: {}" >"$T/home/docker/sonarr/compose.yml"
printf 'sonarr\nplex\n' >"$T/home/docker/enabled-apps"
cat >"$T/etc/nebula.conf" <<EOF
ADMIN_USER=netecho
NAS_SHARES="media=$T/nas"
MEDIA_ROOT="$T/nas"
APPS="sonarr plex"
NEBULA_HOME="$T"
APPDATA="$T/appdata"
DOCKER_ROOT="$T/home/docker"
BACKUP=yes
BACKUP_PASSWORD='Admin Pass 1!'
BACKUP_SECONDARY="$T/second/repo"
SERVER_HOSTNAME=nebula-test
EOF
printf '#!/bin/sh\necho "$*" >> "%s/sent"\n' "$T" >"$T/notify"; chmod +x "$T/notify"
# the machine profile is read from a fake root, not this computer
mkdir -p "$T/root/etc/ssh" "$T/root/home/netecho/.ssh"
printf 'netecho:x:1000:1000::/home/netecho:/bin/bash\n' >"$T/root/etc/passwd"
printf 'netecho:x:1000:\ndockeradmin:x:1003:netecho\n' >"$T/root/etc/group"
echo hostkey >"$T/root/etc/ssh/ssh_host_ed25519_key"; echo key >"$T/root/home/netecho/.ssh/authorized_keys"
export NEBULA_MACHINE_ROOT="$T/root"
export NEBULA_ETC="$T/etc" NEBULA_CONF="$T/etc/nebula.conf" NEBULA_SECRETS="$T/etc/secrets.env" \
       NEBULA_STATE="$T/state" NEBULA_LOG="$T/log" NEBULA_NOTIFY="$T/notify" \
       NEBULA_BACKUP_NO_MOUNTCHECK=1 RESTIC_CACHE_DIR="$T/cache"

bash bin/nebula-backup run >"$T/run1.log" 2>&1 || { cat "$T/run1.log"; echo "FAIL first run"; exit 1; }
echo "ok   first run"
bash bin/nebula-backup run >"$T/run2.log" 2>&1 || { cat "$T/run2.log"; echo "FAIL second run"; exit 1; }
echo "ok   second run"

export RESTIC_REPOSITORY="$T/nas/backups/nebula/nebula-test" RESTIC_PASSWORD='Admin Pass 1!'
tags="$(restic snapshots --json | python3 -c 'import json,sys; print(" ".join(sorted({t for s in json.load(sys.stdin) for t in s["tags"] if t != "nebula"})))')"
check "snapshot per app + system" "$tags" "app:plex app:sonarr system"
count="$(restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"
# restic (0.17+) also keeps the oldest snapshot until 7 days of history exist, so two
# runs on day one leave 2 per tag; after a week extra same-day snapshots are pruned.
check "re-run kept within policy" "$count" "6"
files="$(restic ls latest --tag app:sonarr | grep "^$T/appdata" | sed "s#$T##" | sort | tr '\n' ' ')"
check "sonarr: settings + db, no logs/posters/zips" "$files" "/appdata /appdata/sonarr /appdata/sonarr/config.xml /appdata/sonarr/sonarr.db "
plex="$(restic ls latest --tag app:plex | grep -cE 'Metadata|/Cache' || true)"
check "plex: metadata + cache left out" "$plex" "0"
truth "plex: database kept" grep -q 'com.plexapp.plugins.library.db' <(restic ls latest --tag app:plex)
truth "system: config backed up" grep -q "$T/etc/nebula.conf" <(restic ls latest --tag system)
truth "system: machine profile backed up" grep -q "backup-staging/machine/profile.json" <(restic ls latest --tag system)
truth "system: SSH host key kept" grep -q "machine/files/etc/ssh/ssh_host_ed25519_key" <(restic ls latest --tag system)
second="$(RESTIC_REPOSITORY="$T/second/repo" restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"
check "second copy has the same snapshots" "$second" "6"
truth "success recorded" test -e "$T/state/backup-last-success"

touch "$T/state/restore-pending"
before="$(restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"
bash bin/nebula-backup run >"$T/run3.log" 2>&1
check "no backup while a restore is unfinished" "$(restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')" "$before"
rm -f "$T/state/restore-pending"
mkdir -p "$T/restore"
restic restore latest --tag app:sonarr --target "$T/restore" >/dev/null
check "restore brings the data back" "$(cat "$T/restore$T/appdata/sonarr/sonarr.db")" "db"

# restore onto a "new server": app data and app folders deleted, then put back in place
rm -rf -- "$T/appdata/sonarr" "$T/home/docker/sonarr" "$P/Preferences.xml"
unset RESTIC_REPOSITORY RESTIC_PASSWORD
bash bin/nebula-backup restore nebula-test >"$T/restore.log" 2>&1 || { cat "$T/restore.log"; echo "FAIL restore"; fail=1; }
check "restore: sonarr database back" "$(cat "$T/appdata/sonarr/sonarr.db" 2>/dev/null)" "db"
check "restore: plex settings back" "$(cat "$P/Preferences.xml" 2>/dev/null)" "prefs"
check "restore: app folder back" "$(cat "$T/home/docker/sonarr/compose.yml" 2>/dev/null)" "services: {}"
truth "restore: excluded logs not invented" test ! -e "$T/appdata/sonarr/logs/sonarr.txt"
# the NAS copy is unusable: the same from the second copy
rm -rf -- "$T/appdata/sonarr" "$T/home/docker/sonarr"
bash bin/nebula-backup restore nebula-test --offsite >"$T/restore2.log" 2>&1 || { cat "$T/restore2.log"; echo "FAIL offsite restore"; fail=1; }
check "offsite restore: sonarr database back" "$(cat "$T/appdata/sonarr/sonarr.db" 2>/dev/null)" "db"
check "offsite restore: app folder back" "$(cat "$T/home/docker/sonarr/compose.yml" 2>/dev/null)" "services: {}"
truth "offsite restore: said where from" grep -q "second copy" "$T/restore2.log"
export RESTIC_REPOSITORY="$T/nas/backups/nebula/nebula-test" RESTIC_PASSWORD='Admin Pass 1!'


# damaged data on the NAS (Sarah's server, Dec 2026): the nightly cleanup can't read a pack,
# says so once, and `repair` saves the rest and backs up again
REAL_RESTIC=$(command -v restic)
mkdir -p "$T/fakebin"
printf '#!/bin/sh\ncase " $* " in *" forget "*) echo "Fatal: decrypting blob <data/0c735a62> from c32b56a5 failed: ciphertext verification failed" >&2; exit 1 ;; esac\nexec %s "$@"\n' "$REAL_RESTIC" >"$T/fakebin/restic"
chmod +x "$T/fakebin/restic"
: >"$T/sent"
PATH="$T/fakebin:$PATH" bash bin/nebula-backup run >"$T/damaged.log" 2>&1 || true
PATH="$T/fakebin:$PATH" bash bin/nebula-backup run >>"$T/damaged.log" 2>&1 || true
check "damaged data: one alert naming the fix" "$(grep -c 'nebula backup repair' "$T/sent")" "1"
pack=$(find "$RESTIC_REPOSITORY/data" -type f -printf '%s %p\n' | sort -n | tail -1 | cut -d' ' -f2)
chmod u+w "$pack"
python3 -c "import sys; f=open(sys.argv[1],'r+b'); f.seek(40); b=f.read(16); f.seek(40); f.write(bytes(x^0xff for x in b))" "$pack"
idx=$(find "$RESTIC_REPOSITORY/index" -type f | head -1)     # a damaged index hides the rest at first
chmod u+w "$idx"
python3 -c "import sys; f=open(sys.argv[1],'r+b'); f.seek(40); b=f.read(16); f.seek(40); f.write(bytes(x^0xff for x in b))" "$idx"
truth "the damage is seen" bash -c '! restic check --read-data >/dev/null 2>&1'
bash bin/nebula-backup repair >"$T/repair.log" 2>&1 || { cat "$T/repair.log"; echo "FAIL repair"; fail=1; }
truth "repaired: the backup checks clean" restic check --read-data -q
truth "repaired: damaged file kept aside" bash -c "ls '$T'/state/repair-*/* >/dev/null 2>&1"
truth "repaired: a fresh backup was taken" grep -q "sonarr backed up" "$T/repair.log"
truth "repaired: index rebuilt, then the data file" bash -c "grep -q 'rebuilding the index' '$T/repair.log' && grep -q 'damaged file' '$T/repair.log'"
check "repaired: sonarr restorable" "$(restic dump latest --tag app:sonarr "$T/appdata/sonarr/sonarr.db")" "db"
bash bin/nebula-backup run >/dev/null 2>&1 || true
check "repaired: 'readable again' sent once" "$(grep -c 'readable again' "$T/sent")" "1"

# offline share: nothing written, one alert
export NEBULA_BACKUP_NO_MOUNTCHECK=0
truth "refuses when the share isn't mounted" bash -c '! bash bin/nebula-backup run >/dev/null 2>&1' 
bash bin/nebula-backup run >/dev/null 2>&1 || true
check "one alert for the offline share" "$(grep -c 'NAS share offline' "$T/sent")" "1"
# the offsite login never shows up in output or alerts
# shellcheck source=../lib/common.sh
check "mask_url hides the login" "$(source lib/common.sh; mask_url 'rest:http://plexserver:s3cr3t@100.86.28.69:8000/plexserver/')" "rest:http://***@100.86.28.69:8000/plexserver/"
# a rest-server that refuses the login straight away (restic retries unreachable hosts for minutes)
RPORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 -c "
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def _no(self):
        self.send_response(401); self.send_header('WWW-Authenticate', 'Basic realm=restic'); self.send_header('Content-Length', '0'); self.end_headers()
    do_GET = do_HEAD = do_POST = do_DELETE = _no
    def log_message(self, *a): pass
http.server.HTTPServer(('127.0.0.1', $RPORT), H).serve_forever()" &
REST_PID=$!
sed -i "s#^BACKUP_SECONDARY=.*#BACKUP_SECONDARY='rest:http://u:s3cr3t-pw@127.0.0.1:$RPORT/repo/'#" "$T/etc/nebula.conf"
export NEBULA_BACKUP_NO_MOUNTCHECK=1
bash bin/nebula-backup run >"$T/rest.log" 2>&1 || true
bash bin/nebula-backup status >>"$T/rest.log" 2>&1 || true
truth "offsite password not in output" bash -c "! grep -q s3cr3t-pw '$T/rest.log'"
truth "offsite password not in alerts" bash -c "! grep -q s3cr3t-pw '$T/sent'"
truth "the refused offsite copy was reported" grep -q "Second backup copy failed" "$T/sent"
kill "$REST_PID" 2>/dev/null
exit $fail
