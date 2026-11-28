#!/usr/bin/env bash
# Step: network – give the server a fixed IP address (STATIC_IP=yes).
#
# Works with ifupdown (Debian netinst), NetworkManager and netplan. The new
# setting takes effect at the next reboot – changing the address mid-install
# would cut the SSH session you're running this from.

NET_IFUPDOWN_FILE="${NET_IFUPDOWN_FILE:-/etc/network/interfaces}"
NET_IFUPDOWN_DIR="${NET_IFUPDOWN_DIR:-/etc/network/interfaces.d}"
NET_RESOLV="${NET_RESOLV:-/etc/resolv.conf}"

net_iface()   { ip -4 route show default 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1); exit}}'; }
net_gateway() { ip -4 route show default 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="via"){print $(i+1); exit}}'; }
net_cidr()    { ip -o -4 addr show dev "$1" 2>/dev/null | awk '{print $4; exit}'; }

# net_valid ADDRESS/PREFIX GATEWAY -> exit 0 when the gateway is inside the network
net_valid() {
  python3 - "$1" "$2" <<'PY' 2>/dev/null
import ipaddress, sys
iface = ipaddress.ip_interface(sys.argv[1])
gw = ipaddress.ip_address(sys.argv[2])
sys.exit(0 if iface.version == 4 and iface.network.prefixlen < 32 and gw in iface.network and gw != iface.ip else 1)
PY
}

# Rewrite ifupdown config: comment out the DHCP stanza for $iface in the main file and
# put the static one in interfaces.d. Refuses bridged/bonded interfaces.
net_write_ifupdown() {
  local iface=$1 addr=$2 gw=$3 main=$NET_IFUPDOWN_FILE
  if awk -v ifc="$iface" '$1=="iface" && $2==ifc {s=1; next} s && /^[ \t]/ && /(bridge|bond)[-_]/ {f=1} /^[^ \t]/ {s=0} END {exit !f}' "$main"; then
    warn "$iface is a bridge/bond in $main – set its fixed IP by hand"; return 1
  fi
  cp -a "$main" "$NEBULA_STATE/interfaces.bak.$(date +%Y%m%d%H%M%S)" 2>/dev/null || true
  local tmp; tmp="$(mktemp)"
  awk -v ifc="$iface" '
    /^# nebula:/ { print; next }
    ($1=="auto" || $1=="allow-hotplug") && NF==2 && $2==ifc { print "# nebula: " $0; next }
    $1=="iface" && $2==ifc && $3=="inet" { skip=1; print "# nebula: " $0 "   (fixed IP: interfaces.d/60-nebula)"; next }
    skip && /^[ \t]/ { print "# nebula: " $0; next }
    { skip=0; print }' "$main" >"$tmp"
  grep -qE '^\s*source(-directory)?\s+/etc/network/interfaces\.d' "$tmp" || printf '\nsource /etc/network/interfaces.d/*\n' >>"$tmp"
  cat "$tmp" >"$main"; rm -f "$tmp"
  mkdir -p "$NET_IFUPDOWN_DIR"
  cat >"$NET_IFUPDOWN_DIR/60-nebula" <<CONF
# Managed by nebula (STATIC_IP / STATIC_ADDRESS in /etc/nebula/nebula.conf)
auto $iface
iface $iface inet static
    address $addr
    gateway $gw
CONF
}

net_write_resolv() {
  local dns=$1 f=$NET_RESOLV keep=""
  [[ -L $f ]] && return 0            # managed by systemd-resolved / resolvconf
  [[ -f $f ]] && keep="$(grep -E '^(search|domain|options)\b' "$f" || true)"
  { echo "# Managed by nebula (STATIC_DNS)"; [[ -n $keep ]] && echo "$keep"; for d in $dns; do echo "nameserver $d"; done; } >"$f.new"
  mv "$f.new" "$f"
}

net_write_netplan() {
  local iface=$1 addr=$2 gw=$3 dns=$4 list
  # shellcheck disable=SC2086  # one entry per DNS server
  list="$(printf '%s, ' $dns)"; list="${list%, }"
  install -m 600 /dev/null /etc/netplan/90-nebula.yaml
  cat >/etc/netplan/90-nebula.yaml <<CONF
# Managed by nebula (STATIC_IP in /etc/nebula/nebula.conf)
network:
  version: 2
  ethernets:
    $iface:
      dhcp4: false
      addresses: [$addr]
      routes: [{to: default, via: $gw}]
      nameservers: {addresses: [$list]}
CONF
  netplan generate
}

net_write_nm() {
  local iface=$1 addr=$2 gw=$3 dns=$4 con
  con="$(nmcli -g GENERAL.CONNECTION device show "$iface" 2>/dev/null)"
  [[ -n $con ]] || { warn "No NetworkManager connection on $iface"; return 1; }
  nmcli connection modify "$con" ipv4.method manual ipv4.addresses "$addr" ipv4.gateway "$gw" ipv4.dns "${dns// /,}"
}

step_network() {
  is_yes "${STATIC_IP:-no}" || return 0
  step "Network"
  local iface cur addr gw dns backend
  iface="$(net_iface)"
  [[ -n $iface ]] || { warn "No default route – can't tell which interface to fix"; return 0; }
  if [[ -d /sys/class/net/$iface/bridge || -d /sys/class/net/$iface/bonding ]]; then
    warn "$iface is a bridge/bond – set its fixed IP by hand"; return 0
  fi
  cur="$(net_cidr "$iface")"
  addr="${STATIC_ADDRESS:-$cur}"; gw="${STATIC_GATEWAY:-$(net_gateway)}"; dns="${STATIC_DNS:-$gw}"
  net_valid "$addr" "$gw" || { warn "STATIC_ADDRESS $addr / STATIC_GATEWAY $gw don't fit together – skipped"; return 0; }

  if systemctl is-active --quiet NetworkManager 2>/dev/null; then backend=networkmanager
  elif compgen -G "/etc/netplan/*.yaml" >/dev/null; then backend=netplan
  elif [[ -f $NET_IFUPDOWN_FILE ]]; then backend=ifupdown
  else warn "Unknown network setup – set a fixed IP by hand"; return 0
  fi
  case $backend in
    ifupdown)       net_write_ifupdown "$iface" "$addr" "$gw" || return 0; net_write_resolv "$dns" ;;
    netplan)        net_write_netplan "$iface" "$addr" "$gw" "$dns" || return 0 ;;
    networkmanager) net_write_nm "$iface" "$addr" "$gw" "$dns" || return 0 ;;
  esac
  if [[ ${addr%/*} == "${cur%/*}" ]]; then
    ok "Fixed IP ${addr%/*} on $iface ($backend) – it's already the current address; DHCP stops at the next reboot"
  else
    touch "$NEBULA_STATE/reboot-needed"
    warn "The server moves from ${cur%/*} to ${addr%/*} at the next reboot – reconnect at ${addr%/*}"
  fi
  info "Make sure ${addr%/*} is outside your router's DHCP range (or reserved for this server) so nothing else gets it."
}
