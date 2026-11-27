#!/usr/bin/env bash
# Step: base system – packages, hostname, timezone, automatic security updates.

step_base() {
  step "Base system"

  export DEBIAN_FRONTEND=noninteractive
  info "Updating packages (this can take a minute on a fresh install)..."
  apt-get update -qq
  apt-get -y -qq -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade >/dev/null

  local pkgs=(sudo curl wget ca-certificates gnupg git jq openssl rsync nano less htop whiptail python3-venv
              python3 python3-yaml cifs-utils e2fsprogs util-linux iproute2 psmisc)
  is_yes "${UNATTENDED_UPGRADES:-yes}" && pkgs+=(unattended-upgrades)
  # shellcheck disable=SC2206
  [[ -n ${EXTRA_PACKAGES:-} ]] && pkgs+=($EXTRA_PACKAGES)
  apt_install "${pkgs[@]}"
  ok "Packages installed"

  if [[ -n ${SERVER_HOSTNAME:-} && $SERVER_HOSTNAME != "$(hostname -s)" ]]; then
    hostnamectl set-hostname "$SERVER_HOSTNAME"
    if grep -q '^127\.0\.1\.1' /etc/hosts; then
      sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$SERVER_HOSTNAME/" /etc/hosts
    else
      printf '127.0.1.1\t%s\n' "$SERVER_HOSTNAME" >>/etc/hosts
    fi
    ok "Hostname set to $SERVER_HOSTNAME"
  fi

  if [[ -n ${TIMEZONE:-} ]] && [[ "$(timedatectl show -p Timezone --value 2>/dev/null)" != "$TIMEZONE" ]]; then
    timedatectl set-timezone "$TIMEZONE"
    ok "Timezone set to $TIMEZONE"
  fi

  if is_yes "${UNATTENDED_UPGRADES:-yes}"; then
    cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
    systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true
    ok "Automatic security updates enabled"
  fi

  # The `nebula` management command
  ln -sf "$NEBULA_SRC/bin/nebula" /usr/local/bin/nebula
  chmod +x "$NEBULA_SRC/bin/nebula" "$NEBULA_SRC/install.sh" "$NEBULA_SRC/bin/nebula-mount-guard"
}
