#!/usr/bin/env bash
# nebula move-apps on an adopted-style server (fake docker): folder moved, paths rewritten,
# dockermgr-web and nebula.conf updated, running apps stopped and started again.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
fail=0
check() { if [[ $2 == "$3" ]]; then echo "ok   $1"; else echo "FAIL $1: got '$2' want '$3'"; fail=1; fi; }
T="$(mktemp -d)"
# shellcheck disable=SC2329  # called by the trap
cleanup() { [[ -n $T && $T == /tmp/* ]] && rm -rf -- "$T"; }
trap cleanup EXIT
OLD="$T/home/sarah/docker" NEW="$T/srv/docker"
mkdir -p "$OLD"/{sonarr/config,homepage/config,notes} "$T/etc" "$T/bin"
printf 'services:\n  sonarr:\n    volumes:\n      - %s/sonarr/config:/config\n' "$OLD" >"$OLD/sonarr/compose.yml"
printf 'services:\n  homepage:\n    volumes:\n      - %s/homepage/config:/app/config\n' "$OLD" >"$OLD/homepage/compose.yml"
echo db >"$OLD/sonarr/config/sonarr.db"
printf 'MANAGED_USER=sarah\nDOCKER_ROOT=%s\n' "$OLD" >"$T/etc/wrapper.conf"
printf 'ADOPTED=yes\nADMIN_USER=sarah\nDOCKER_ROOT=%q\n' "$OLD" >"$T/etc/nebula.conf"
# nebula runs docker with an empty environment, so the fake's log path is written into it
cat >"$T/bin/docker" <<D
#!/bin/bash
echo "docker \$*" >>"$T/docker.log"
[[ " \$* " == *" ps "* && " \$* " == *"/sonarr"* ]] && echo abc123    # sonarr is running, homepage isn't
exit 0
D
chmod +x "$T/bin/docker"
out="$(PATH="$T/bin:$PATH" DOCKER_LOG="$T/docker.log" NEBULA_TEST=1 NEBULA_SRC="$PWD" NEBULA_CONF="$T/etc/nebula.conf" \
  NEBULA_SECRETS="$T/etc/s.env" NEBULA_STATE="$T/state" NEBULA_LOG=/dev/null ADOPT_WRAPPER_CONF="$T/etc/wrapper.conf" \
  bash bin/nebula-move-apps --to "$NEW" --yes 2>&1)" || { echo "$out"; fail=1; }
check "folder moved, data intact" "$(cat "$NEW/sonarr/config/sonarr.db")" "db"
check "old path links to the new one" "$(readlink "$OLD")" "$NEW"
check "compose paths rewritten" "$(grep -c "$NEW/sonarr/config:/config" "$NEW/sonarr/compose.yml")" "1"
check "a copy of the old compose kept" "$(grep -c "$OLD" "$NEW/sonarr/compose.yml.before-srv")" "1"
check "dockermgr-web points at the new folder" "$(grep '^DOCKER_ROOT=' "$T/etc/wrapper.conf")" "DOCKER_ROOT=$NEW"
check "nebula.conf updated" "$(bash -c "source '$T/etc/nebula.conf'; echo \$DOCKER_ROOT")" "$NEW"
check "running app stopped from the old place" "$(grep -c "project-directory $OLD/sonarr.*down" "$T/docker.log")" "1"
check "...and started from the new one" "$(grep -c "project-directory $NEW/sonarr.*up -d" "$T/docker.log")" "1"
check "stopped app left stopped" "$(grep -c "homepage.*up -d" "$T/docker.log")" "0"
out2="$(PATH="$T/bin:$PATH" DOCKER_LOG="$T/docker.log" NEBULA_TEST=1 NEBULA_SRC="$PWD" NEBULA_CONF="$T/etc/nebula.conf" \
  NEBULA_SECRETS="$T/etc/s.env" NEBULA_STATE="$T/state" NEBULA_LOG=/dev/null ADOPT_WRAPPER_CONF="$T/etc/wrapper.conf" \
  bash bin/nebula-move-apps --to "$NEW" --yes 2>&1)"
check "second run: nothing to do" "$(grep -c "already in $NEW" <<<"$out2")" "1"
out3="$(NEBULA_TEST=1 NEBULA_SRC="$PWD" NEBULA_CONF="$T/etc/nebula.conf" NEBULA_SECRETS="$T/etc/s.env" NEBULA_STATE="$T/state" \
  NEBULA_LOG=/dev/null ADOPT_WRAPPER_CONF="$T/etc/wrapper.conf" bash bin/nebula-move-apps --to "$T/my apps" --yes 2>&1)"
check "a path with spaces is refused (dockermgr-web can't use it)" "$(grep -c "without spaces" <<<"$out3")" "1"
echo "-- a server without nebula (only dockermgr-web), like stellar"
OLD2="$T/home/netecho/docker" NEW2="$T/srv2/docker"
mkdir -p "$OLD2/uptime-kuma/data"
printf 'services:\n  kuma:\n    volumes:\n      - ./data:/app/data\n' >"$OLD2/uptime-kuma/compose.yml"
printf 'MANAGED_USER=netecho\nDOCKER_ROOT=%s\n' "$OLD2" >"$T/etc/wrapper2.conf"
out4="$(PATH="$T/bin:$PATH" NEBULA_TEST=1 NEBULA_SRC="$PWD" NEBULA_CONF="$T/etc/none.conf" NEBULA_SECRETS="$T/etc/s.env" \
  NEBULA_STATE="$T/state" NEBULA_LOG=/dev/null ADOPT_WRAPPER_CONF="$T/etc/wrapper2.conf" bash bin/nebula-move-apps --to "$NEW2" --yes 2>&1)" \
  || { echo "$out4"; fail=1; }
check "moved without nebula settings" "$(ls "$NEW2")" "uptime-kuma"
check "dockermgr-web updated" "$(grep '^DOCKER_ROOT=' "$T/etc/wrapper2.conf")" "DOCKER_ROOT=$NEW2"
check "no nebula.conf created" "$(test -e "$T/etc/none.conf" && echo yes || echo no)" "no"
exit $fail
