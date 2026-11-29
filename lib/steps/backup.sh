#!/usr/bin/env bash
# Step: backup – nightly restic backups to the NAS (+ optional second copy over SSH/Tailscale).
# The work is done by bin/nebula-backup; this installs restic, the timer and the SSH key,
# and (BACKUP_OFFSITE=nova) sets up this server's offsite space and login on nova.

step_backup() {
  if ! is_yes "${BACKUP:-no}"; then
    systemctl disable --now nebula-backup.timer >/dev/null 2>&1 || true
    return 0
  fi
  step "Backups"
  [[ -n ${NAS_SHARES:-} ]] || { warn "BACKUP=yes but no NAS shares – backups need a NAS"; return 0; }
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
  ok "Nightly backup at $at to the NAS (keep ${BACKUP_KEEP_DAILY:-7} daily, ${BACKUP_KEEP_WEEKLY:-4} weekly, ${BACKUP_KEEP_MONTHLY:-3} monthly; cap ${BACKUP_MAX_SIZE:-20G})"

  if [[ ${BACKUP_OFFSITE:-} == nova && -z ${BACKUP_SECONDARY:-} ]]; then backup_enroll_nova || true; fi
  if [[ ${BACKUP_SECONDARY:-} == sftp:* ]]; then
    # SFTP target: it has to accept this server's key once
    /usr/local/sbin/nebula-backup key
    warn "Second backup copy: run the receive-backups command shown above on ${BACKUP_SECONDARY#sftp:} once"
  elif [[ -n ${BACKUP_SECONDARY:-} ]]; then
    ok "Offsite copy after each nightly backup: $(mask_url "$BACKUP_SECONDARY")"
  fi
  systemctl start --no-block nebula-backup.service
  info "First backup started in the background – check it with: sudo nebula backup status"
}

# Offsite copy on nova. Tailscale is up by now, so connect to nova (an SSH key if one works,
# else nova's SSH password), make this server's space and login there with offsite.sh, and
# save the address. Nothing typed is kept.
backup_enroll_nova() {
  local name=${SERVER_HOSTNAME:-$(hostname -s)} f code ip public=${NOVA_PUBLIC:-100.86.28.69:8000}
  name=${name,,}
  local again="then run: sudo nebula deploy --only backup"
  if ! have_tty; then
    warn "Offsite copy on nova not set up yet: it needs you to type nova's passwords – $again"; return 1
  fi
  info "Offsite copy: setting up $name on nova. You'll be asked for nova's SSH password (unless a key works) and its sudo password; neither is saved."
  f=$(mktemp)
  if ! OFFSITE_URL_FILE=$f NOVA_PUBLIC=$public bash "$NEBULA_SRC/offsite.sh" add "$name"; then
    rm -f "$f"; warn "Offsite copy on nova not set up (see above) – fix that, $again"; return 1
  fi
  BACKUP_SECONDARY=$(head -1 "$f"); rm -f "$f"
  [[ $BACKUP_SECONDARY == rest:* ]] || { BACKUP_SECONDARY=""; warn "offsite.sh gave no address – $again"; return 1; }
  conf_set BACKUP_SECONDARY "$BACKUP_SECONDARY"
  ok "Offsite copy on nova saved: $(mask_url "$BACKUP_SECONDARY")"

  code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' "http://$public/" 2>/dev/null || true)
  if [[ -z $code || $code == 000 ]]; then
    ip=$(tailscale ip -4 2>/dev/null | head -1 || true)
    warn "This server can't reach nova's backup server ($public) yet. In the Tailscale ACL: add \"$name\": \"${ip:-<its 100.x IP>}\" to \"hosts\" and \"$name\" to the src of nova's tcp:8000 grant. The nightly copy works once that's in."
  else
    ok "nova's backup server is reachable from here"
  fi
  info "If you opened tcp:22 to nova in the Tailscale ACL for this, you can take it out again."
}
