#!/usr/bin/env bash
# Step: finish – the last part of a restore: the old server's own services (systemd units)
# and dockermgr-web's logins come back, and the restore is marked done.

step_finish() {
  restoring || return 0
  # shellcheck disable=SC1091
  source "$NEBULA_STATE/restore-pending"
  step "Finishing the restore"
  if [[ -f $RESTORE_MACHINE/profile.json ]]; then
    machine_py apply "$RESTORE_MACHINE" late || warn "Part of the old machine's services didn't come back (see above)"
  fi
  rm -f "$NEBULA_STATE/restore-pending"
  rm -rf "$RESTORE_MACHINE"
  # now that everything is back, the first backup of the rebuilt server
  if is_yes "${BACKUP:-no}" && systemctl is-enabled --quiet nebula-backup.timer 2>/dev/null; then
    systemctl start --no-block nebula-backup.service
    info "First backup of the rebuilt server started in the background – check it with: sudo nebula backup status"
  fi
  local where
  case ${RESTORE_KIND:-nas} in usb) where="the USB drive's" ;; offsite) where="nova's offsite" ;; *) where="the NAS" ;; esac
  ok "Restore of ${RESTORE_FROM:-this server} complete (from $where backup of ${RESTORE_SNAPSHOT_TIME:-latest})"
  /usr/local/sbin/nebula-notify -t white_check_mark "Restore complete" \
    "Rebuilt ${RESTORE_FROM:-this server} from $where backup of ${RESTORE_SNAPSHOT_TIME:-latest}." || true
  [[ ${RESTORE_KIND:-nas} == offsite ]] &&
    info "Restored from nova's copy: once the NAS is fine again, the next nightly backup goes there as usual."
  return 0
}
