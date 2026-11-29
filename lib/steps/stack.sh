#!/usr/bin/env bash
# Step: stack – render one folder per app in DOCKER_ROOT, pre-seed configs, start apps,
# wire them together.

_plex_claimed() {
  grep -qs 'PlexOnlineToken="[^"]' "$STACK_DIR/plex/config/Library/Application Support/Plex Media Server/Preferences.xml"
}

# Host-side pieces for hardware transcoding (Plex/Jellyfin get the devices in render).
_gpu_setup() {
  [[ ${PLEX_HW_TRANSCODE:-auto} =~ ^(off|no|false|0)$ ]] && return 0
  app_enabled plex || app_enabled jellyfin || return 0
  if grep -qsx 0x10de /sys/class/drm/card*/device/vendor || [[ -e /dev/nvidia0 ]]; then
    if ! nvidia-smi -L >/dev/null 2>&1; then
      warn "NVIDIA GPU found but its driver isn't installed – install it (apt install nvidia-driver firmware-misc-nonfree), reboot, then run: nebula deploy --only stack"
    elif ! docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q nvidia; then
      info "NVIDIA GPU found – installing the NVIDIA Container Toolkit so Plex can use NVENC..."
      if curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
           | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg \
         && curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
           | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
           >/etc/apt/sources.list.d/nvidia-container-toolkit.list \
         && apt_update && apt_install nvidia-container-toolkit \
         && nvidia-ctk runtime configure --runtime=docker >/dev/null && systemctl restart docker; then
        ok "NVIDIA Container Toolkit installed"
      else
        warn "Installing the NVIDIA Container Toolkit failed – Plex will use software transcoding"
      fi
    fi
  fi
  if grep -qsx 0x8086 /sys/class/drm/card*/device/vendor; then
    # GuC/HuC firmware for Intel low-power (Quick Sync) encoding
    apt_install firmware-misc-nonfree 2>/dev/null || info "firmware-misc-nonfree not available (non-free-firmware repo off?) – Quick Sync may be limited"
  fi
  local g; g="$(nebula_py gpu 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("label",""))' 2>/dev/null || true)"
  if [[ -n $g ]]; then ok "Hardware transcoding available: $g"; else info "No GPU for hardware transcoding – Plex will transcode in software"; fi
}

# The apps folder (/srv/docker): owned by the admin user and the "dockeradmin" group, which
# every admin login is in; new files get the group (setgid), so any admin can edit them.
apps_folder_setup() {
  local root=$1 u
  getent group dockeradmin >/dev/null || groupadd dockeradmin
  for u in ${ADMIN_USER:-} ${SUDO_USERS:-}; do
    id "$u" >/dev/null 2>&1 && usermod -aG dockeradmin "$u"
  done
  mkdir -p "$root"
  chown "${PUID}:dockeradmin" "$root"
  chmod 2775 "$root"
}

step_stack() {
  step "Apps"
  [[ -n ${APPS:-} ]] || { info "No apps selected"; return 0; }
  command -v docker >/dev/null || die "Docker is not installed (run the docker step first)"

  apps_folder_setup "$STACK_DIR"

  nebula_py secrets
  load_config
  _gpu_setup
  local restoring=0
  if [[ -f $NEBULA_STATE/restore-pending ]]; then
    restoring=1
    # shellcheck disable=SC1091
    source "$NEBULA_STATE/restore-pending"
    info "Restoring ${RESTORE_FROM:-this server}'s apps from its backup (${RESTORE_SNAPSHOT_TIME:-latest})..."
    if /usr/local/sbin/nebula-backup restore "${RESTORE_FROM:-}"; then
      ok "App data restored"
    else
      die "Restoring from the backup failed – fix the problem above, then run: nebula deploy"
    fi
  fi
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
    # Preferred: sign in with a plex.tv/link code; nebula then claims the server itself.
    if [[ -z ${PLEX_CLAIM:-} ]] && have_tty; then nebula_py plex-login || true; fi
    # Fallback for unattended runs: a PLEX_CLAIM token passed to the container at start.
    export PLEX_CLAIM
    [[ -n ${PLEX_CLAIM:-} ]] && docker inspect plex >/dev/null 2>&1 && recreate_plex=1
  fi

  info "Starting apps..."
  nebula_network
  if ((restoring)) && app_enabled immich && [[ -s $NEBULA_STATE/backup-staging/immich-db.sql ]]; then
    _restore_immich_db
  fi
  nebula_compose up -d --remove-orphans
  ((recreate_plex)) && nebula_compose_app plex up -d --force-recreate
  ok "Containers started"

  info "Connecting apps to each other (API keys, download clients, libraries)..."
  nebula_py wire
  ok "Apps configured"
  if ((restoring)); then
    rm -f "$NEBULA_STATE/restore-pending" "$NEBULA_STATE/backup-staging/immich-db.sql"
    ok "Restore of ${RESTORE_FROM:-this server} complete"
    /usr/local/sbin/nebula-notify -t white_check_mark "Restore complete" "Restored ${RESTORE_FROM:-this server} from its backup of ${RESTORE_SNAPSHOT_TIME:-latest}." || true
  fi
}

# Load the Immich database dump into a fresh Postgres before Immich starts
# (the way Immich's own restore docs do it).
_restore_immich_db() {
  local dump=$NEBULA_STATE/backup-staging/immich-db.sql i
  info "Restoring the Immich database..."
  nebula_compose_app immich up -d immich-database
  for i in $(seq 1 60); do
    docker exec immich_postgres pg_isready -U postgres >/dev/null 2>&1 && break
    sleep 2
  done
  if sed "s/SELECT pg_catalog.set_config('search_path', '', false);/SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', true);/g" "$dump" \
       | docker exec -i immich_postgres psql --quiet --dbname=postgres --username=postgres >/dev/null 2>"$NEBULA_STATE/immich-restore.err"; then
    ok "Immich database restored"
  else
    warn "Immich database restore reported errors – see $NEBULA_STATE/immich-restore.err"
  fi
}
