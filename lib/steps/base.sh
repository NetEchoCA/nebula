#!/usr/bin/env bash
# Step: base system – packages, hostname, timezone, automatic security updates.

# The status panel at SSH login (bin/nebula-motd), for members of the dockeradmin group and
# root: built as root at each login (it reads nebula's private settings) into a file only that
# group can read, then shown by a login script. Debian's own uname line is switched off (the
# panel shows it) and its standard licence notice in /etc/motd is cleared (a copy is kept).
# MOTD=no leaves the login message alone.
_login_panel() {
  local d=/etc/update-motd.d
  if ! is_yes "${MOTD:-yes}"; then
    rm -f "$d/60-nebula" /etc/profile.d/nebula-motd.sh /run/nebula-motd; return 0
  fi
  [[ -d $d ]] || return 0
  rm -f "$d/60-nebula"
  printf '#!/bin/sh\n# nebula: build the login panel (shown to dockeradmin members by /etc/profile.d/nebula-motd.sh)\nexec %s --render\n' \
    "$NEBULA_SRC/bin/nebula-motd" >"$d/60-nebula"
  chmod 755 "$d/60-nebula"
  cat >/etc/profile.d/nebula-motd.sh <<'EOF'
# nebula: the status panel at login – for members of the dockeradmin group (and root), once a session
case $- in *i*) ;; *) return 0 2>/dev/null || exit 0 ;; esac
if [ -z "${NEBULA_MOTD_SHOWN:-}" ] && [ -r /run/nebula-motd ]; then
  if [ "$(id -u)" = 0 ] || id -nG 2>/dev/null | tr ' ' '\n' | grep -qx dockeradmin; then
    cat /run/nebula-motd
  fi
  NEBULA_MOTD_SHOWN=1; export NEBULA_MOTD_SHOWN
fi
EOF
  chmod 644 /etc/profile.d/nebula-motd.sh
  [[ -x $d/10-uname ]] && chmod -x "$d/10-uname"
  if [[ -f /etc/motd ]] && grep -q "The programs included with the Debian GNU/Linux system" /etc/motd; then
    [[ -e /etc/motd.before-nebula ]] || cp -a /etc/motd /etc/motd.before-nebula
    : >/etc/motd
  fi
  ok "Status panel shown at SSH login to dockeradmin members and root (MOTD=no turns it off)"
}

step_base() {
  step "Base system"

  export DEBIAN_FRONTEND=noninteractive
  info "Updating packages (this can take a minute on a fresh install)..."
  apt_update
  if is_yes "${ADOPTED:-no}"; then
    info "Adopted server: no system upgrade (its own updates stay in charge); only installing what nebula needs"
  else
    apt-get -y -qq -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade >/dev/null
  fi

  local pkgs=(sudo curl wget ca-certificates gnupg git jq openssl rsync nano less htop whiptail python3-venv
              python3 python3-yaml cifs-utils e2fsprogs util-linux iproute2 psmisc smartmontools)
  is_yes "${UNATTENDED_UPGRADES:-yes}" && pkgs+=(unattended-upgrades)
  # shellcheck disable=SC2206
  [[ -n ${EXTRA_PACKAGES:-} ]] && pkgs+=($EXTRA_PACKAGES)
  apt_install "${pkgs[@]}"
  ok "Packages installed"

  if ! is_yes "${ADOPTED:-no}" && [[ -n ${SERVER_HOSTNAME:-} && $SERVER_HOSTNAME != "$(hostname -s)" ]]; then
    hostnamectl set-hostname "$SERVER_HOSTNAME"
    if grep -q '^127\.0\.1\.1' /etc/hosts; then
      sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$SERVER_HOSTNAME/" /etc/hosts
    else
      printf '127.0.1.1\t%s\n' "$SERVER_HOSTNAME" >>/etc/hosts
    fi
    ok "Hostname set to $SERVER_HOSTNAME"
  fi

  if ! is_yes "${ADOPTED:-no}" && [[ -n ${TIMEZONE:-} ]] && [[ "$(timedatectl show -p Timezone --value 2>/dev/null)" != "$TIMEZONE" ]]; then
    timedatectl set-timezone "$TIMEZONE"
    ok "Timezone set to $TIMEZONE"
  fi

  if is_yes "${UNATTENDED_UPGRADES:-yes}"; then
    cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
    # Don't let old kernels and orphaned packages pile up on a server that runs for years
    cat >/etc/apt/apt.conf.d/52nebula-unattended <<'EOF'
Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
Unattended-Upgrade::Remove-New-Unused-Dependencies "true";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
EOF
    systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true
    ok "Automatic security updates enabled"
  fi

  # Keep the system journal small (default can grow to 10% of the disk)
  mkdir -p /etc/systemd/journald.conf.d
  cat >/etc/systemd/journald.conf.d/50-nebula.conf <<EOF
# Managed by nebula
[Journal]
SystemMaxUse=${JOURNAL_MAX_SIZE:-500M}
SystemKeepFree=2G
MaxRetentionSec=1month
EOF
  systemctl restart systemd-journald 2>/dev/null || true
  ok "System logs capped at ${JOURNAL_MAX_SIZE:-500M}"

  # The `nebula` command and its helpers (symlinks, so `nebula update` refreshes them)
  chmod +x "$NEBULA_SRC"/bin/* "$NEBULA_SRC/install.sh"
  ln -sf "$NEBULA_SRC/bin/nebula" /usr/local/bin/nebula
  local h
  for h in nebula-cleanup nebula-notify nebula-monitor nebula-backup; do
    [[ -f $NEBULA_SRC/bin/$h ]] && ln -sf "$NEBULA_SRC/bin/$h" "/usr/local/sbin/$h"
  done
  install -m 644 "$NEBULA_SRC/systemd/nebula-cleanup.service" "$NEBULA_SRC/systemd/nebula-cleanup.timer" \
    "$NEBULA_SRC/systemd/nebula-monitor.service" "$NEBULA_SRC/systemd/nebula-monitor.timer" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now nebula-cleanup.timer nebula-monitor.timer >/dev/null 2>&1
  [[ -e $NEBULA_STATE/installed ]] || touch "$NEBULA_STATE/installed"
  ok "Weekly cleanup and the 15-minute health check scheduled"
  _login_panel
  if [[ -n ${NOTIFY_URL:-} ]]; then
    if /usr/local/sbin/nebula-notify -t rocket "nebula setup" "Alerts from this server will arrive here."; then
      ok "Test alert sent to $NOTIFY_URL"
    else
      warn "Could not send to $NOTIFY_URL – check the address (and NOTIFY_TOKEN for a protected server)"
    fi
  fi
}
