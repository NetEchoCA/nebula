#!/usr/bin/env bash
# Step: docker – Docker Engine + compose plugin from Docker's official apt repo.

step_docker() {
  step "Docker"
  local changed=0
  # Docker from Docker's own repo: installed when missing, and replacing Debian's older
  # docker.io package (apps, images and data in /var/lib/docker are kept)
  local distro_pkg=0
  dpkg-query -W -f='${Status}' docker.io 2>/dev/null | grep -q "install ok installed" && distro_pkg=1
  if ((distro_pkg)) || ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    ((distro_pkg)) && info "Replacing Debian's Docker ($(docker --version 2>/dev/null | cut -d, -f1)) with Docker's own – apps and data are kept"
    # shellcheck disable=SC1091
    . /etc/os-release
    local distro=${ID:-debian} codename=${VERSION_CODENAME:-}
    [[ $distro == debian || $distro == ubuntu ]] || distro=debian
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/$distro/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    cat >/etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/$distro
Suites: $codename
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
    # Remove distro packages that conflict with docker-ce
    apt-get remove -y -qq docker.io docker-compose docker-doc podman-docker containerd runc >/dev/null 2>&1 || true
    apt_update
    apt_install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    changed=1
    ok "Docker installed: $(docker --version)"
  else
    ok "Docker already installed: $(docker --version)"
  fi

  if [[ ! -f /etc/docker/daemon.json ]]; then
    mkdir -p /etc/docker
    cat >/etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
EOF
    changed=1
    info "Container log rotation configured"
  fi

  local u
  groupadd -f docker
  for u in "$ADMIN_USER" ${SUDO_USERS:-}; do
    id "$u" >/dev/null 2>&1 && usermod -aG docker "$u"
  done

  systemctl daemon-reload
  systemctl enable docker >/dev/null 2>&1
  if ((changed)) || ! systemctl is-active --quiet docker; then systemctl restart docker; fi
  docker info >/dev/null 2>&1 || die "Docker is not running (systemctl status docker)"
  ok "Docker running"
}
