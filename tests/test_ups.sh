#!/usr/bin/env bash
# UPS config generation and event alerts, without NUT installed.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
export NEBULA_SRC="$PWD" NUT_DIR="$T/nut" NOTIFY_URL="https://ntfy.sh/x" NOTIFY_TOKEN=""
source lib/common.sh; source lib/steps/ups.sh
fail=0
has() { if grep -qF -- "$2" "$1"; then echo "ok   $3"; else echo "FAIL $3 ($1 lacks: $2)"; fail=1; fi; }
lacks() { if grep -qF -- "$2" "$1"; then echo "FAIL $3"; fail=1; else echo "ok   $3"; fi; }

scan='[nutdev1]
	driver = "usbhid-ups"
	port = "auto"
	vendorid = "0764"
	productid = "0501"
	bus = "001"

[nutdev2]
	driver = "blazer_usb"
	port = "auto"'
ups_write_usb_driver ups "$scan"
has "$NUT_DIR/ups.conf" "[ups]" "usb: section renamed"
has "$NUT_DIR/ups.conf" 'driver = "usbhid-ups"' "usb: first UPS's driver"
lacks "$NUT_DIR/ups.conf" "blazer_usb" "usb: only the first UPS"
ups_write_config usb ups localhost upsmon pw123 ""
has "$NUT_DIR/nut.conf" "MODE=standalone" "usb: standalone"
has "$NUT_DIR/upsmon.conf" "MONITOR ups@localhost 1 upsmon pw123 primary" "usb: primary monitor"
has "$NUT_DIR/upsd.users" "upsmon primary" "usb: upsd user"
has "$NUT_DIR/upsd.conf" "LISTEN 127.0.0.1 3493" "usb: upsd local only"
lacks "$NUT_DIR/upssched.conf" "shutdown-timer" "usb: no timer when blank (low battery only)"

ups_write_config nas ups 192.168.1.10 monuser secret 5
has "$NUT_DIR/nut.conf" "MODE=netclient" "nas: netclient"
has "$NUT_DIR/upsmon.conf" "MONITOR ups@192.168.1.10 1 monuser secret secondary" "nas: secondary monitor"
has "$NUT_DIR/upssched.conf" "AT ONBATT * START-TIMER shutdown-timer 300" "nas: 5-minute shutdown timer"
has "$NUT_DIR/upssched.conf" "AT ONLINE * CANCEL-TIMER shutdown-timer" "nas: timer cancelled on mains"
if [[ ! -e $NUT_DIR/upsd.users ]]; then echo "ok   nas: no local upsd"; else echo "FAIL nas: upsd.users left"; fail=1; fi
read -r n u p < <(ups_nas_defaults qnap)
if [[ "$n $u $p" == "qnapups admin 123456" ]]; then echo "ok   qnap defaults"; else echo "FAIL qnap defaults"; fail=1; fi

# event script: fake upsc + notifier
mkdir -p "$T/bin"
# shellcheck disable=SC2016  # $2 belongs to the fake script
printf '#!/bin/sh\ncase "$2" in battery.charge) echo 87;; battery.runtime) echo 1260;; esac\n' >"$T/bin/upsc"
printf '#!/bin/sh\nprintf "%%s|" "$@" >> %s/sent; echo >> %s/sent\n' "$T" "$T" >"$T/notify"
chmod +x "$T/bin/upsc" "$T/notify"
PATH="$T/bin:$PATH" NEBULA_UPS_ENV="$NUT_DIR/nebula.env" NEBULA_NOTIFY="$T/notify" bash bin/nebula-ups-event onbatt
has "$T/sent" "On UPS battery" "event: on-battery alert"
has "$T/sent" "battery 87%, about 21 min left" "event: charge + runtime"
has "$T/sent" "after 5 min on battery" "event: states the shutdown plan"
exit $fail
