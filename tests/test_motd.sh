#!/usr/bin/env bash
# The SSH login panel, against a made-up server: rows appear, nothing errors, it's quick.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
T="$(mktemp -d)"
# shellcheck disable=SC2329  # called by the trap
cleanup() { [[ -n $T && $T == /tmp/* ]] && rm -rf -- "$T"; }
trap cleanup EXIT
mkdir -p "$T"/{state/alerts,apps/homepage,share}
printf 'services:\n  homepage:\n    environment:\n      - HOMEPAGE_ALLOWED_HOSTS=home.s.netecho.ca,192.168.10.2:3000\n' >"$T/apps/homepage/compose.yml"
cat >"$T/nebula.conf" <<C
DOCKER_ROOT=$T/apps
NAS_SHARES="media=$T/share"
BACKUP=yes
BACKUP_SECONDARY='rest:http://u:p@nova:8000/x/'
C
touch -d '3 hours ago' "$T/state/backup-last-success"
echo '{"time": "x", "seconds": 40, "bytes": 378000000, "errors": 0}' >"$T/state/backup-last.json"
run() { NO_COLOR=1 NEBULA_CONF="$T/nebula.conf" NEBULA_STATE="$T/state" bash bin/nebula-motd 2>"$T/err"; }
out="$(run)"
check "no errors" "$(cat "$T/err")" ""
check "system row" "$(grep -c '^  System ' <<<"$out")" "1"
check "share not mounted shows offline" "$(grep -c "NAS .* $T/share offline" <<<"$out")" "1"
check "dashboard name from Homepage's settings" "$(grep -c 'Dashboard https://home.s.netecho.ca' <<<"$out")" "1"
check "apps folder shown" "$(grep -c "^  Folder    $T/apps" <<<"$out")" "1"
check "backup age, size and offsite" "$(grep -c 'last OK 3 h ago · 361MB · offsite copy ✓' <<<"$out")" "1"
touch "$T/state/alerts/backup-secondary"
check "failing offsite copy shown" "$(run | grep -c 'offsite copy ✗ failing')" "1"
touch "$T/state/alerts/backup-failed"
check "failed backup shown" "$(run | grep -c 'last backup FAILED')" "1"
rm -f "$T/state/alerts/"*
NEBULA_MOTD_FILE="$T/motd" NO_COLOR=1 NEBULA_CONF="$T/nebula.conf" NEBULA_STATE="$T/state" bash bin/nebula-motd --render
check "--render writes the panel to a file, printing nothing" "$(grep -c '^  System ' "$T/motd")" "1"
check "...not readable by other users" "$(stat -c %a "$T/motd" | cut -c3)" "0"
exit $fail
