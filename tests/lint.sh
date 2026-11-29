#!/usr/bin/env bash
# Syntax-check every shell script; run shellcheck when it is available.
set -euo pipefail
cd "$(dirname "$0")/.."
sh_files=(deploy.sh)
bash_files=(install.sh offsite.sh bin/nebula bin/nebula-move-apps bin/nebula-motd bin/nebula-mount-guard bin/nebula-cleanup bin/nebula-notify bin/nebula-monitor bin/nebula-ups-event bin/nebula-backup receive-backups.sh lib/common.sh lib/wizard.sh lib/adopt.sh lib/steps/*.sh tests/test_wizard_nas.sh tests/test_ups.sh tests/test_backup.sh tests/test_guard.sh tests/test_adopt.sh tests/test_offsite.sh tests/test_move_apps.sh tests/test_motd.sh tests/fixtures/guard-bin/docker tests/fixtures/guard-bin/mount tests/fixtures/guard-bin/findmnt tests/fixtures/fake-smbclient)
for f in "${sh_files[@]}"; do sh -n "$f"; done
for f in "${bash_files[@]}"; do bash -n "$f"; done
echo "syntax ok"
SC=${SHELLCHECK:-shellcheck}
if command -v "$SC" >/dev/null 2>&1; then
  "$SC" -x -s sh "${sh_files[@]}"
  "$SC" -x -s bash -e SC2034,SC1091 "${bash_files[@]}"
  echo "shellcheck ok"
else
  echo "shellcheck not installed – skipped"
fi
