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

echo "-- Tailscale asked before the admin user exists"
out="$( (set -eo pipefail; ADMIN_USER="" TAILSCALE=yes TS_ADVERTISE_ROUTES="" DOCKER_ROOT="" SMB_CREDENTIALS_FILE=""; \
  wizard_tailscale >/dev/null 2>&1; echo "ran|${DOCKER_ROOT:-unset}|${SMB_CREDENTIALS_FILE:-unset}") 2>&1 )"
check "no crash, no paths filled in under a missing user" "$out" "ran|unset|unset"

echo "-- Tailscale admin-console checklist (fake tailscale)"
mkdir -p "$T/bin"
cat >"$T/bin/tailscale" <<'EOF'
#!/bin/sh
case "$1 $2" in
  "status --json") printf '{"BackendState":"Running","Health":["%s"],"Self":{"ID":"n1","KeyExpiry":"%s","PrimaryRoutes":[]}}\n' "${FAKE_HEALTH:-}" "${FAKE_EXPIRY:-}" ;;
  "ip -4") echo 100.101.102.103 ;;
esac
EOF
chmod +x "$T/bin/tailscale"
PATH="$T/bin:$PATH"
# shellcheck disable=SC2329  # replaces the real one, used by ts_checklist
tcp_open() { [[ " ${FAKE_OPEN:-} " == *" $2 "* ]]; }
cl() { SERVER_HOSTNAME=Alex-Server ts_checklist 2>&1 | tr -d '\033' ; }
out="$(FAKE_EXPIRY=2027-05-01T00:00:00Z BACKUP_OFFSITE=nova BACKUP_SECONDARY="" FAKE_OPEN="" cl)"
check "expiry on: asks to turn it off" "$(grep -q 'Still to do:.*turn off key expiry' <<<"$out" && echo yes)" "yes"
check "nova not reachable: port 22 and 8000 listed" "$(grep -q 'Still to do:.*tcp:22 (for the setup).*tcp:8000' <<<"$out" && echo yes)" "yes"
out="$(FAKE_EXPIRY="" BACKUP_OFFSITE=nova BACKUP_SECONDARY="rest:http://a:b@100.86.28.69:8000/alex-server/" FAKE_OPEN="8000" cl)"
check "all done: one ok line" "$(grep -c 'all set for alex-server (100.101.102.103)' <<<"$out")" "1"
out="$(FAKE_HEALTH="Tailscale SSH enabled, but access controls don't allow anyone to access this device." TS_SSH=yes FAKE_EXPIRY="" BACKUP_OFFSITE="" FAKE_OPEN="" cl)"
check "Tailscale SSH on but not allowed: listed" "$(grep -q 'Still to do:.*allow Tailscale SSH' <<<"$out" && echo yes)" "yes"
out="$(FAKE_EXPIRY="" BACKUP_OFFSITE="" BACKUP_SECONDARY="" FAKE_OPEN="" cl)"
check "no offsite copy: nova not checked" "$(grep -c 'all set' <<<"$out")" "1"

echo "-- offsite.sh"
bash offsite.sh >/dev/null 2>&1; check "no command: usage" "$?" "2"
bash offsite.sh add >/dev/null 2>&1; check "add without a name: usage" "$?" "2"
sed -n "/^  cat <<'REMOTE'/,/^REMOTE/p" offsite.sh | sed '1d;$d' >"$T/remote.sh"
bash -n "$T/remote.sh"; check "nova part parses" "$?" "0"
out="$(NOVA_SSH=netecho@192.0.2.1 bash offsite.sh list 2>&1 </dev/null)"
check "unreachable nova: explains the ACL" "$(grep -c 'tcp:22 in the ACL' <<<"$out")" "1"
exit $fail
