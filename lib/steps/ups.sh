#!/usr/bin/env bash
# Step: ups – Network UPS Tools: shut the server down cleanly when the power runs out.
#
#   UPS_MODE=usb  the UPS is plugged into this server: driver + upsd + upsmon (primary)
#   UPS_MODE=nas  a NAS (Synology/QNAP/TrueNAS/other) shares its UPS: upsmon (secondary)
#
# Shutdown: when the UPS reports low battery, or after UPS_SHUTDOWN_AFTER minutes on
# battery. Every UPS event (on battery, back on mains, low battery, lost contact,
# replace battery, shutting down) goes to ntfy through nebula-ups-event.

NUT_DIR="${NUT_DIR:-/etc/nut}"

# Defaults each NAS ships with for its network UPS server: "name user password" (- = none)
ups_nas_defaults() {
  case ${1:-other} in
    synology) echo "ups monuser secret" ;;
    qnap)     echo "qnapups admin 123456" ;;
    *)        echo "ups upsmon -" ;;
  esac
}

# How to turn on UPS sharing on the NAS. $1 = type, $2 = this server's IP
ups_nas_help() {
  local ip=${2:-this server}
  case ${1:-other} in
    synology)
      printf '  On the Synology: Control Panel -> Hardware & Power -> UPS\n'
      printf '    - tick "Enable UPS support" and "Enable network UPS server"\n'
      printf '    - "Permitted Synology NAS Devices" -> add %s -> Apply\n' "$ip" ;;
    qnap)
      printf '  On the QNAP: Control Panel -> System -> External Device -> UPS\n'
      printf '    - choose "Network UPS master" (enable network UPS master)\n'
      printf '    - "IP address of network UPS slave" -> add %s -> Apply\n' "$ip" ;;
    truenas)
      printf '  On TrueNAS: System Settings -> Services -> UPS (pencil icon)\n'
      printf '    - UPS Mode: Master, Identifier: ups (or note yours), set a Monitor User + Password\n'
      printf '    - tick "Remote Monitor", Save, then start the UPS service and tick "Start Automatically"\n' ;;
    *)
      printf '  On the machine with the UPS: run a NUT server that lets %s connect\n' "$ip"
      printf '  (LISTEN 0.0.0.0 in upsd.conf) with a monitor user in upsd.users. Note the UPS name, user and password.\n' ;;
  esac
}

# Write the NUT config into $NUT_DIR. Args: mode ups_name host user password shutdown_minutes
ups_write_config() {
  local mode=$1 name=$2 host=$3 user=$4 pass=$5 after=$6 role nut_mode upssched
  mkdir -p "$NUT_DIR"
  if [[ $mode == usb ]]; then nut_mode=standalone; role=primary; else nut_mode=netclient; role=secondary; fi
  printf '# Managed by nebula\nMODE=%s\n' "$nut_mode" >"$NUT_DIR/nut.conf"
  upssched="$(command -v upssched || echo /usr/sbin/upssched)"
  {
    echo "# Managed by nebula (UPS_* in /etc/nebula/nebula.conf)"
    echo "MONITOR $name@$host 1 $user $pass $role"
    echo "MINSUPPLIES 1"
    echo 'SHUTDOWNCMD "/sbin/shutdown -h +0"'
    echo "NOTIFYCMD $upssched"
    echo "POLLFREQ 5"
    echo "POLLFREQALERT 5"
    echo "HOSTSYNC 15"
    echo "DEADTIME 15"
    echo "POWERDOWNFLAG /etc/killpower"
    echo "RBWARNTIME 43200"
    echo "NOCOMMWARNTIME 300"
    echo "FINALDELAY 5"
    local ev
    for ev in ONLINE ONBATT LOWBATT FSD COMMOK COMMBAD SHUTDOWN REPLBATT NOCOMM; do
      echo "NOTIFYFLAG $ev SYSLOG+EXEC"
    done
  } >"$NUT_DIR/upsmon.conf"
  {
    echo "# Managed by nebula – turns UPS events into ntfy alerts and the shutdown timer"
    echo "CMDSCRIPT /usr/local/sbin/nebula-ups-event"
    echo "PIPEFN /run/nut/upssched.pipe"
    echo "LOCKFN /run/nut/upssched.lock"
    echo "AT ONBATT * EXECUTE onbatt"
    echo "AT ONLINE * EXECUTE online"
    echo "AT LOWBATT * EXECUTE lowbatt"
    echo "AT FSD * EXECUTE fsd"
    echo "AT SHUTDOWN * EXECUTE shutdown"
    echo "AT REPLBATT * EXECUTE replbatt"
    echo "AT NOCOMM * EXECUTE nocomm"
    echo "AT COMMBAD * START-TIMER commbad 60"
    echo "AT COMMOK * CANCEL-TIMER commbad commok"
    if [[ -n $after ]]; then
      echo "AT ONBATT * START-TIMER shutdown-timer $((after * 60))"
      echo "AT ONLINE * CANCEL-TIMER shutdown-timer"
    fi
  } >"$NUT_DIR/upssched.conf"
  # What the event script needs (it runs as the nut user, which can't read nebula.conf)
  {
    printf 'UPS_TARGET=%q\n' "$name@$host"
    printf 'UPS_SHUTDOWN_AFTER=%q\n' "$after"
    printf 'NOTIFY_URL=%q\n' "${NOTIFY_URL:-}"
    printf 'NOTIFY_TOKEN=%q\n' "${NOTIFY_TOKEN:-}"
  } >"$NUT_DIR/nebula.env"

  if [[ $mode == usb ]]; then
    printf '# Managed by nebula\nLISTEN 127.0.0.1 3493\nLISTEN ::1 3493\n' >"$NUT_DIR/upsd.conf"
    printf '# Managed by nebula\n[%s]\n  password = %s\n  upsmon primary\n' "$user" "$pass" >"$NUT_DIR/upsd.users"
  else
    rm -f "$NUT_DIR/upsd.users" "$NUT_DIR/upsd.conf"
  fi
  local f
  for f in "$NUT_DIR"/*.conf "$NUT_DIR/nebula.env" "$NUT_DIR/upsd.users"; do
    [[ -e $f ]] || continue
    chmod 640 "$f"; chgrp nut "$f" 2>/dev/null || true
  done
}

# ups.conf for a USB UPS found by nut-scanner (first one found, section renamed to $1)
ups_write_usb_driver() {
  local name=$1 scan=${2:-}
  [[ -n $scan ]] || scan="$(nut-scanner -U -q 2>/dev/null)"
  [[ $scan == *"driver"* ]] || return 1
  mkdir -p "$NUT_DIR"
  {
    echo "# Managed by nebula – detected with: nut-scanner -U"
    awk -v n="$name" '/^\[/ { if (seen) exit; print "[" n "]"; seen=1; next } seen && NF { print }' <<<"$scan"
  } >"$NUT_DIR/ups.conf"
  chmod 640 "$NUT_DIR/ups.conf"; chgrp nut "$NUT_DIR/ups.conf" 2>/dev/null || true
}

step_ups() {
  local mode=${UPS_MODE:-none}
  [[ $mode == usb || $mode == nas ]] || return 0
  step "UPS"
  apt_install nut-client
  if [[ $mode == usb ]]; then apt_install nut-server; fi
  install -m 755 "$NEBULA_SRC/bin/nebula-ups-event" /usr/local/sbin/nebula-ups-event

  local name user pass host after=${UPS_SHUTDOWN_AFTER:-} d_name d_user d_pass found
  if [[ $mode == usb ]]; then
    name=${UPS_NAME:-ups}; host=localhost; user=upsmon
    pass="$(grep -s '^UPS_LOCAL_PASSWORD=' "$NEBULA_SECRETS" | cut -d= -f2- | tr -d "'")"
    if [[ -z $pass ]]; then
      pass="$(openssl rand -hex 12)"
      printf "UPS_LOCAL_PASSWORD='%s'\n" "$pass" >>"$NEBULA_SECRETS"
    fi
    if ! ups_write_usb_driver "$name"; then
      warn "No USB UPS found (plugged in? needs a USB data cable) – plug it in, then: nebula deploy --only ups"
      return 0
    fi
    ok "USB UPS found ($(awk -F= '/driver/ {gsub(/[ "]/, "", $2); print $2; exit}' "$NUT_DIR/ups.conf"))"
  else
    read -r d_name d_user d_pass < <(ups_nas_defaults "${UPS_NAS_TYPE:-other}")
    host=${UPS_NAS_HOST:-${NAS_HOST:-}}
    [[ -n $host ]] || { warn "UPS_MODE=nas needs UPS_NAS_HOST"; return 0; }
    name=${UPS_NAME:-$d_name}; user=${UPS_USER:-$d_user}; pass=${UPS_PASSWORD:-$d_pass}
    if [[ $pass == - ]]; then warn "UPS_PASSWORD is needed for ${UPS_NAS_TYPE:-this NAS}'s UPS server"; return 0; fi
    # Use the NAS's real UPS name if it serves exactly one and ours doesn't match
    found="$(timeout 10 upsc -l "$host" 2>/dev/null || true)"
    if [[ -n $found && $(wc -l <<<"$found") -eq 1 && $found != "$name" ]]; then
      info "The NAS calls its UPS '$found' – using that"; name=$found
    fi
  fi
  ups_write_config "$mode" "$name" "$host" "$user" "$pass" "$after"

  if [[ $mode == usb ]]; then
    systemctl restart nut-driver-enumerator.service 2>/dev/null || true
    systemctl restart nut-driver.target 2>/dev/null || upsdrvctl start >/dev/null 2>&1 || true
    systemctl enable nut-server.service >/dev/null 2>&1; systemctl restart nut-server.service || true
  else
    systemctl disable --now nut-server.service >/dev/null 2>&1 || true
  fi
  systemctl enable nut-monitor.service >/dev/null 2>&1; systemctl restart nut-monitor.service || true

  local status charge when="at low battery"
  [[ -n $after ]] && when="after $after min on battery"
  sleep 3
  status="$(timeout 10 upsc "$name@$host" ups.status 2>/dev/null || true)"
  charge="$(timeout 10 upsc "$name@$host" battery.charge 2>/dev/null || true)"
  if [[ -n $status ]]; then
    ok "UPS $name@$host: status $status${charge:+, battery $charge%} – shuts the server down $when"
  elif [[ $mode == nas ]]; then
    warn "Can't read UPS '$name' on $host yet – turn on the NAS's network UPS server and allow ${HOST_IP:-this server}, then: nebula deploy --only ups"
    ups_nas_help "${UPS_NAS_TYPE:-other}" "${HOST_IP:-}" >&2
  else
    warn "The UPS driver didn't start – unplug and replug the USB cable, then: nebula deploy --only ups"
  fi
  return 0
}
