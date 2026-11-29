#!/usr/bin/env bash
# Offsite copy on nova: the wizard's choices, saving the address into nebula.conf,
# and offsite.sh's checks that don't need nova.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
T="$(mktemp -d)"
# shellcheck disable=SC2329  # called by the trap
cleanup() { [[ -n $T && $T == /tmp/* ]] && rm -rf -- "$T"; }
trap cleanup EXIT
export NEBULA_SRC="$PWD" NEBULA_ETC="$T/etc" NEBULA_CONF="$T/etc/nebula.conf" NEBULA_STATE="$T/state" NONINTERACTIVE=1
mkdir -p "$T"/{etc,state}
# shellcheck source=../lib/common.sh
source lib/common.sh
# shellcheck source=../lib/wizard.sh
source lib/wizard.sh
# shellcheck source=../lib/steps/backup.sh
source lib/steps/backup.sh
C_CYAN="" C_RESET="" C_DIM="" C_BOLD="" C_YELLOW=""

echo "-- conf_set"
printf 'A=1\nBACKUP_SECONDARY=""\n# >>> nebula adopt >>>\nBACKUP_SECONDARY=""\n# <<< nebula adopt <<<\n' >"$NEBULA_CONF"
conf_set BACKUP_SECONDARY "rest:http://alex:p'w@100.86.28.69:8000/alex/"
check "every assignment changed" "$(grep -c "^BACKUP_SECONDARY=rest" "$NEBULA_CONF")" "2"
check "value survives quoting" "$(bash -c "source '$NEBULA_CONF'; echo \"\$BACKUP_SECONDARY\"")" "rest:http://alex:p'w@100.86.28.69:8000/alex/"
conf_set NEW_VAR "x y"
check "missing variable added" "$(bash -c "source '$NEBULA_CONF'; echo \"\$NEW_VAR\"")" "x y"
check "file stays private" "$(stat -c %a "$NEBULA_CONF")" "600"

echo "-- wizard: which offsite choice is the default"
w() { BACKUP_OFFSITE=$1 BACKUP_SECONDARY=$2 SERVER_HOSTNAME=Alex-Server; wizard_offsite >/dev/null 2>&1; echo "$BACKUP_OFFSITE|$(mask_url "$BACKUP_SECONDARY")"; }
check "nothing yet" "$(w "" "")" "none|"
check "nova picked, not set up yet" "$(w nova "")" "nova|"
check "already on nova: kept" "$(w "" "rest:http://alex-server:pw@100.86.28.69:8000/alex-server/")" "nova|rest:http://***@100.86.28.69:8000/alex-server/"
check "sftp kept" "$(w "" "sftp:nebula-backup@nova:/srv/nebula-backups/Alex-Server")" "sftp|sftp:nebula-backup@nova:/srv/nebula-backups/Alex-Server"
check "other restic address kept" "$(w "" "rest:https://u:p@backup.example:8000/x/")" "url|rest:https://***@backup.example:8000/x/"

echo "-- backup step without a keyboard"
printf 'BACKUP_SECONDARY=""\n' >"$NEBULA_CONF"
out="$(SERVER_HOSTNAME=alex-server backup_enroll_nova 2>&1)"; rc=$?
check "not set up, says how to finish" "$rc|$(grep -c 'deploy --only backup' <<<"$out")" "1|1"
check "config untouched" "$(cat "$NEBULA_CONF")" 'BACKUP_SECONDARY=""'

echo "-- offsite.sh"
bash offsite.sh >/dev/null 2>&1; check "no command: usage" "$?" "2"
bash offsite.sh add >/dev/null 2>&1; check "add without a name: usage" "$?" "2"
sed -n "/^  cat <<'REMOTE'/,/^REMOTE/p" offsite.sh | sed '1d;$d' >"$T/remote.sh"
bash -n "$T/remote.sh"; check "nova part parses" "$?" "0"
out="$(NOVA_SSH=netecho@192.0.2.1 bash offsite.sh list 2>&1 </dev/null)"
check "unreachable nova: explains the ACL" "$(grep -c 'tcp:22 in the ACL' <<<"$out")" "1"
exit $fail
