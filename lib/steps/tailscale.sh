#!/usr/bin/env bash
# Step: tailscale – optional. Installs Tailscale on the host and joins your tailnet,
# so every app is reachable at http://<tailscale-name>:<port> from your devices.

_ts_routes() {
  # "auto" -> this server's LAN subnet; otherwise the CIDRs as given
  local r=${TS_ADVERTISE_ROUTES:-}
  if [[ ${r,,} == auto ]]; then
    python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$HOST_CIDR" 2>/dev/null
  else
    printf '%s' "${r// /}"
  fi
}

_ts_running() {
  tailscale status --json 2>/dev/null | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("BackendState") != "Running")' 2>/dev/null
}

step_tailscale() {
  if ! is_yes "${TAILSCALE:-no}"; then
    return 0
  fi
  step "Tailscale"

  if ! command -v tailscale >/dev/null 2>&1; then
    # shellcheck disable=SC1091
    . /etc/os-release
    local distro=${ID:-debian} codename=${VERSION_CODENAME:-}
    curl -fsSL "https://pkgs.tailscale.com/stable/$distro/$codename.noarmor.gpg" \
      -o /usr/share/keyrings/tailscale-archive-keyring.gpg
    curl -fsSL "https://pkgs.tailscale.com/stable/$distro/$codename.tailscale-keyring.list" \
      -o /etc/apt/sources.list.d/tailscale.list
    apt-get update -qq
    apt_install tailscale
    ok "Tailscale installed"
  fi
  systemctl enable --now tailscaled >/dev/null 2>&1

  local routes args=()
  routes="$(_ts_routes)"
  args+=("--hostname=${TS_HOSTNAME:-$(hostname -s)}")
  [[ -n $routes ]] && args+=("--advertise-routes=$routes")
  is_yes "${TS_EXIT_NODE:-no}" && args+=("--advertise-exit-node")
  is_yes "${TS_SSH:-no}" && args+=("--ssh")
  # shellcheck disable=SC2206
  [[ -n ${TS_EXTRA_ARGS:-} ]] && args+=($TS_EXTRA_ARGS)

  if [[ -n $routes ]] || is_yes "${TS_EXIT_NODE:-no}"; then
    printf 'net.ipv4.ip_forward = 1\nnet.ipv6.conf.all.forwarding = 1\n' >/etc/sysctl.d/99-tailscale.conf
    sysctl -q -p /etc/sysctl.d/99-tailscale.conf
  fi

  if _ts_running; then
    # Already joined: apply settings without logging in again.
    local set_args=("--hostname=${TS_HOSTNAME:-$(hostname -s)}" "--advertise-routes=$routes"
                    "--advertise-exit-node=$(is_yes "${TS_EXIT_NODE:-no}" && echo true || echo false)"
                    "--ssh=$(is_yes "${TS_SSH:-no}" && echo true || echo false)")
    tailscale set "${set_args[@]}" || warn "tailscale set failed; check: tailscale status"
    ok "Tailscale already connected – settings updated"
  elif [[ -n ${TS_AUTHKEY:-} ]]; then
    tailscale up --auth-key="$TS_AUTHKEY" "${args[@]}" || { warn "tailscale up failed (expired auth key?)"; return 0; }
    ok "Joined the tailnet with the auth key"
  elif have_tty; then
    info "Open the login link Tailscale prints below to add this server to your tailnet (waits up to 10 minutes)..."
    timeout 600 tailscale up "${args[@]}" || { warn "Tailscale login did not finish – run: sudo tailscale up"; return 0; }
    ok "Joined the tailnet"
  else
    warn "TAILSCALE=yes but no TS_AUTHKEY and no terminal – run 'sudo tailscale up' to log in"
    return 0
  fi

  local ip
  ip="$(tailscale ip -4 2>/dev/null | head -1)"
  [[ -n $ip ]] && ok "Tailscale address: $ip ($(tailscale status --self --peers=false 2>/dev/null | awk 'NR==1{print $2}'))"
  local approve=()
  [[ -n $routes ]] && approve+=("subnet route $routes")
  is_yes "${TS_EXIT_NODE:-no}" && approve+=("exit node")
  if ((${#approve[@]})); then
    warn "Approve the $(IFS=/; echo "${approve[*]}") for this machine at https://login.tailscale.com/admin/machines"
  fi
  return 0
}
