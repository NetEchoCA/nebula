#!/usr/bin/env bash
# Every test nebula has. Exits non-zero if anything fails.
#   PYTHON=/path/to/python-with-pyyaml SHELLCHECK=/path/to/shellcheck bash tests/run_all.sh
set -uo pipefail
cd "$(dirname "$0")/.."
rc=0
run() { printf '== %s\n' "$*"; "$@" >/tmp/nebula-test.$$ 2>&1 || { cat /tmp/nebula-test.$$; rc=1; }; tail -n 2 /tmp/nebula-test.$$; }
run bash tests/lint.sh
run "${PYTHON:-python3}" -m unittest discover -s tests
run bash tests/test_wizard_nas.sh
run bash tests/test_ups.sh
run bash tests/test_backup.sh
run bash tests/test_restore.sh
run bash tests/test_guard.sh
run bash tests/test_adopt.sh
run bash tests/test_offsite.sh
run bash tests/test_move_apps.sh
run bash tests/test_motd.sh
rm -f /tmp/nebula-test.$$
((rc)) && echo "SOME TESTS FAILED" || echo "ALL TESTS PASSED"
exit $rc
