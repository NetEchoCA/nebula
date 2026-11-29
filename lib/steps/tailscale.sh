#!/usr/bin/env bash
# Step: tailscale – optional. Installs Tailscale on the host and joins your tailnet.
#
# Optionally (TS_ADVERTISE_ROUTES=auto or CIDRs) the server is also a SUBNET ROUTER for
# your LAN: from any tailnet device you use the normal LAN addresses – http://192.168.1.50:8989,
# the NAS, the printer – as if you were at home. Off by default: only one
# machine per LAN needs to advertise it (e.g. nova already does on the home LAN).
# Re-running with it turned off withdraws a previously advertised route.
#
# A subnet route only works once it is approved. nebula approves it for you when either
#   * TS_API_KEY is set (approved through the Tailscale API), or
#   * the auth key is tagged (TS_TAGS) and your tailnet policy auto-approves that tag
#     (see docs/tailscale.md); otherwise approve it once in the admin console.

_ts_routes() {
  # "auto" -> this server's LAN subnet; otherwise the CIDRs as given
  local r=${TS_ADVERTISE_ROUTES:-}
  if [[ ${r,,} == auto ]]; then
    python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$HOST_CIDR" 2>/dev/null
  else
    printf '%s' "${r// /}"
  fi
}

# _ts_self FIELD – read a field of this node from `tailscale status --json`
_ts_self() {
  tailscale status --json 2>/dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin); s = d.get("Self") or {}
f = sys.argv[1]
v = d.get("BackendState") if f == "BackendState" else s.get(f)
print(",".join(v) if isinstance(v, list) else (v or ""))' "$1" 2>/dev/null
}

_ts_running() { [[ "$(_ts_self BackendState)" == Running ]]; }

# Approve advertised routes through the Tailscale API (needs TS_API_KEY).
_ts_api_approve() {
  local want=$1 id
  id="$(_ts_self ID)"
  [[ -n $id ]] || { warn "Tailscale: could not read this node's ID to approve routes"; return 1; }
  python3 - "$id" "$want" <<'PY'
import json, os, sys, urllib.request
node, want = sys.argv[1], [r for r in sys.argv[2].split(",") if r]
key = os.environ["TS_API_KEY"]
base = f"https://api.tailscale.com/api/v2/device/{node}/routes"
def call(method, body=None):
    req = urllib.request.Request(base, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)
try:
    cur = call("GET")
    enabled = set(cur.get("enabledRoutes") or [])
    if set(want) <= enabled:
        sys.exit(0)
    call("POST", {"routes": sorted(enabled | set(want))})
    print("approved")
except Exception as e:
    print(f"Tailscale API: {e}", file=sys.stderr)
    sys.exit(1)
PY
}

# Faster forwarding for subnet routers / exit nodes (Tailscale's recommended UDP GRO setting).
_ts_gro_tuning() {
  local iface
  iface="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1); exit}}')"
  [[ -n $iface ]] || return 0
  apt_install ethtool
  cat >/etc/systemd/system/nebula-tailscale-gro.service <<EOF
[Unit]
Description=UDP GRO forwarding on $iface for Tailscale subnet routing (nebula)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=-/usr/sbin/ethtool -K $iface rx-udp-gro-forwarding on rx-gro-list off

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now nebula-tailscale-gro.service >/dev/null 2>&1 || true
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
    # the wizard joins Tailscale before the base step, so curl may not be there yet
    command -v curl >/dev/null 2>&1 || { apt_update; apt_install curl ca-certificates; }
    if ! curl -fsSL "https://pkgs.tailscale.com/stable/$distro/$codename.noarmor.gpg" \
           -o /usr/share/keyrings/tailscale-archive-keyring.gpg ||
       ! curl -fsSL "https://pkgs.tailscale.com/stable/$distro/$codename.tailscale-keyring.list" \
           -o /etc/apt/sources.list.d/tailscale.list; then
      warn "Couldn't download Tailscale's package source (no internet?) – then run: sudo nebula deploy --only tailscale"
      return 0
    fi
    apt_update
    apt_install tailscale || true
    if ! command -v tailscale >/dev/null 2>&1; then
      warn "Tailscale didn't install (see $NEBULA_LOG) – then run: sudo nebula deploy --only tailscale"
      return 0
    fi
    ok "Tailscale installed"
  fi
  systemctl enable --now tailscaled >/dev/null 2>&1

  local routes exit_node=false ssh=false name args=()
  routes="$(_ts_routes)"
  is_yes "${TS_EXIT_NODE:-no}" && exit_node=true
  is_yes "${TS_SSH:-no}" && ssh=true
  name="${TS_HOSTNAME:-${SERVER_HOSTNAME:-$(hostname -s)}}"; name=${name,,}

  if [[ -n $routes || $exit_node == true ]]; then
    printf 'net.ipv4.ip_forward = 1\nnet.ipv6.conf.all.forwarding = 1\n' >/etc/sysctl.d/99-tailscale.conf
    sysctl -q -p /etc/sysctl.d/99-tailscale.conf
    _ts_gro_tuning
  fi

  # The server must not accept other nodes' routes: if another router advertises this
  # same LAN, accepting it would send local traffic through the tunnel.
  args=("--hostname=$name" "--advertise-routes=$routes" "--advertise-exit-node=$exit_node"
        "--ssh=$ssh" "--accept-routes=false")

  if _ts_running; then
    # Already joined: apply settings without logging in again (tags only apply at login).
    tailscale set "${args[@]}" >/dev/null || warn "tailscale set failed; check: tailscale status"
    ok "Tailscale already connected – settings updated"
  else
    [[ -n ${TS_TAGS:-} ]] && args+=("--advertise-tags=${TS_TAGS// /}")
    # shellcheck disable=SC2206
    [[ -n ${TS_EXTRA_ARGS:-} ]] && args+=($TS_EXTRA_ARGS)
    if [[ -n ${TS_AUTHKEY:-} ]]; then
      tailscale up --auth-key="$TS_AUTHKEY" "${args[@]}" || { warn "tailscale up failed (expired auth key? tag not allowed?)"; return 0; }
      ok "Joined the tailnet with the auth key"
    elif have_tty; then
      info "Open the login link Tailscale prints below to add this server to your tailnet (waits up to 10 minutes)..."
      timeout 600 tailscale up "${args[@]}" || { warn "Tailscale login did not finish – run: sudo nebula deploy --only tailscale"; return 0; }
      ok "Joined the tailnet"
    else
      warn "TAILSCALE=yes but no TS_AUTHKEY and no terminal – run 'sudo nebula deploy --only tailscale' to log in"
      return 0
    fi
  fi

  local ip
  ip="$(tailscale ip -4 2>/dev/null | head -1)"
  [[ -n $ip ]] && ok "Tailscale address: $ip ($name)"

  # ---- route approval ---------------------------------------------------------
  local want=$routes
  [[ $exit_node == true ]] && want+="${want:+,}0.0.0.0/0,::/0"
  [[ -n $want ]] || return 0
  if [[ -n ${TS_API_KEY:-} ]]; then
    local res
    if res="$(TS_API_KEY=$TS_API_KEY _ts_api_approve "$want")"; then
      [[ $res == approved ]] && ok "Approved $want via the Tailscale API"
    else
      warn "Could not approve routes via the API (key expired or lacks devices:core write scope?)"
    fi
  fi
  sleep 3
  local active
  active="$(_ts_self PrimaryRoutes)"
  if [[ -n $routes && ",$active," == *",${routes%%,*},"* ]]; then
    ok "Subnet route $routes is live – LAN IPs work from any device on your tailnet"
    info "Linux clients need: sudo tailscale set --accept-routes   (phones, Windows and macOS accept routes by default)"
  elif [[ -n $routes ]]; then
    warn "Subnet route $routes is advertised but not approved yet: approve it at https://login.tailscale.com/admin/machines (or set TS_API_KEY / an autoApprover, see docs/tailscale.md)"
  fi
  return 0
}
