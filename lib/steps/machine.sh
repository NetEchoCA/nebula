#!/usr/bin/env bash
# Step: machine – only while restoring a server from its backup. Puts the old machine back
# before anything else is set up: its users (same UIDs, groups, passwords, SSH keys), its SSH
# host keys, the NAS login files, Docker's settings, crontabs, and the software that was
# installed by hand (Webmin, Cockpit, GPU drivers...) with its package sources and ufw rules.
# The profile comes from the backup (lib/machine.py capture); see lib/restore.sh.

step_machine() {
  restoring || return 0
  local d=$RESTORE_MACHINE
  [[ -f $d/profile.json ]] || return 0
  # shellcheck disable=SC1091
  source "$NEBULA_STATE/restore-pending"
  step "The old server's machine (${RESTORE_FROM:-})"
  if [[ -n ${RESTORE_MACHINE_DONE:-} ]]; then info "Already done"; return 0; fi
  machine_py apply "$d" early || warn "Part of the old machine's setup didn't come back (see above)"
  restore_mark RESTORE_MACHINE_DONE
}
