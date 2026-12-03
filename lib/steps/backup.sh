#!/usr/bin/env bash
# Step: backup – nightly restic backups to the NAS or a USB drive (+ optional second copy over SSH/Tailscale).
# The work is done by bin/nebula-backup; this installs restic, the timer and the SSH key,
# and (BACKUP_OFFSITE=nova) sets up this server's offsite space and login on nova.

step_backup() {
  if ! is_yes "${BACKUP:-no}"; then
    systemctl disable --now nebula-backup.timer >/dev/null 2>&1 || true
    return 0
  fi
  step "Backups"
  [[ -n ${NAS_SHARES:-} ]] || usb_on || { warn "BACKUP=yes but no NAS share or USB drive to keep them on"; return 0; }
  [[ -n ${BACKUP_PASSWORD:-} ]] || { warn "BACKUP=yes but BACKUP_PASSWORD is empty – set it, then: nebula deploy --only backup"; return 0; }
  apt_install restic openssh-client
  ln -sf "$NEBULA_SRC/bin/nebula-backup" /usr/local/sbin/nebula-backup

  install -m 644 "$NEBULA_SRC/systemd/nebula-backup.service" /etc/systemd/system/
  local at=${BACKUP_TIME:-04:00}
  [[ $at =~ ^[0-2][0-9]:[0-5][0-9]$ ]] || at=04:00
  cat >/etc/systemd/system/nebula-backup.timer <<UNIT
[Unit]
Description=Nightly nebula backup

[Timer]
OnCalendar=*-*-* $at:00
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now nebula-backup.timer >/dev/null 2>&1
  local where="the NAS"
  [[ ${BACKUP_SHARE:-} == "${USB_DISK_ROOT:-/mnt/disks}/"* ]] && where="the USB drive $BACKUP_SHARE"
  ok "Nightly backup at $at to $where (keep ${BACKUP_KEEP_DAILY:-7} daily, ${BACKUP_KEEP_WEEKLY:-4} weekly, ${BACKUP_KEEP_MONTHLY:-3} monthly; cap ${BACKUP_MAX_SIZE:-20G})"

  if [[ ${BACKUP_OFFSITE:-} == nova && -z ${BACKUP_SECONDARY:-} ]]; then backup_enroll_nova || true; fi
  if [[ ${BACKUP_SECONDARY:-} == sftp:* ]]; then
    # SFTP target: it has to accept this server's key once
    /usr/local/sbin/nebula-backup key
    warn "Second backup copy: run the receive-backups command shown above on ${BACKUP_SECONDARY#sftp:} once"
  elif [[ -n ${BACKUP_SECONDARY:-} ]]; then
    ok "Offsite copy after each nightly backup: $(mask_url "$BACKUP_SECONDARY")"
  fi
  if restoring; then
    # a rebuilt server's first backup waits until the restore is complete (the finish step),
    # or it would be a newest copy missing what that step still puts back
    info "First backup once the restore is finished"
  else
    systemctl start --no-block nebula-backup.service
    info "First backup started in the background – check it with: sudo nebula backup status"
  fi
}

# Offsite copy on nova, if the wizard couldn't set it up (Tailscale wasn't up yet).
backup_enroll_nova() {
  local again="then run: sudo nebula deploy --only backup"
  if ! have_tty; then
    warn "Offsite copy on nova not set up yet: it needs you to type nova's passwords – $again"; return 1
  fi
  if ! nova_enroll; then
    BACKUP_SECONDARY=""; warn "Offsite copy on nova not set up (see above) – fix that, $again"; return 1
  fi
  conf_set BACKUP_SECONDARY "$BACKUP_SECONDARY"
}
