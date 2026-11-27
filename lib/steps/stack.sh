#!/usr/bin/env bash
# Step: stack – render one folder per app in DOCKER_ROOT, pre-seed configs, start apps,
# wire them together.

_plex_claimed() {
  grep -qs 'PlexOnlineToken="[^"]' "$APPDATA/plex/Library/Application Support/Plex Media Server/Preferences.xml"
}

step_stack() {
  step "Apps"
  [[ -n ${APPS:-} ]] || { info "No apps selected"; return 0; }
  command -v docker >/dev/null || die "Docker is not installed (run the docker step first)"

  mkdir -p "$STACK_DIR" "$APPDATA"
  chown "$PUID:$PGID" "$STACK_DIR" "$APPDATA"

  nebula_py secrets
  load_config
  nebula_py render
  nebula_py preseed

  info "Pulling images (first run downloads a few GB)..."
  local tries
  for tries in 1 2 3; do
    nebula_compose pull --quiet && break
    ((tries == 3)) && die "docker compose pull failed 3 times"
    warn "Image pull failed, retrying in 10 s..."; sleep 10
  done
  ok "Images pulled"

  local recreate_plex=0
  if app_enabled plex && ! _plex_claimed; then
    if [[ -z ${PLEX_CLAIM:-} ]] && have_tty; then
      printf '\n%sPlex:%s open %shttps://plex.tv/claim%s, sign in and paste the claim token here.\n' \
        "$C_BOLD" "$C_RESET" "$C_CYAN" "$C_RESET" >/dev/tty
      printf '      (tokens expire after 4 minutes; leave blank to claim later in the Plex web UI)\n' >/dev/tty
      ask PLEX_CLAIM "Plex claim token" ""
    fi
    export PLEX_CLAIM
    [[ -n ${PLEX_CLAIM:-} ]] && docker inspect plex >/dev/null 2>&1 && recreate_plex=1
  fi

  info "Starting apps..."
  nebula_network
  nebula_compose up -d --remove-orphans
  ((recreate_plex)) && nebula_compose_app plex up -d --force-recreate
  ok "Containers started"

  info "Connecting apps to each other (API keys, download clients, libraries)..."
  nebula_py wire
  ok "Apps configured"
}
