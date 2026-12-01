#!/usr/bin/env bash
# Step: apps – an adopted server rebuilt from its backup: every app folder (compose file,
# .env and data) comes back from the backup, the Docker networks the apps expect are made,
# and the apps that were running on the old server are started again.

step_apps() {
  restoring && is_yes "${ADOPTED:-no}" || return 0
  step "Apps (from the backup)"
  command -v docker >/dev/null || die "Docker is not installed (run the docker step first)"
  # shellcheck disable=SC1091
  source "$NEBULA_STATE/restore-pending"
  apt_install restic
  local from_copy=()
  [[ ${RESTORE_KIND:-nas} == offsite ]] && from_copy=(--offsite)

  if [[ -n ${RESTORE_APPS_DONE:-} ]]; then
    info "App folders already restored"
  else
    mkdir -p "$STACK_DIR"
    info "Putting every app's folder and data back (backup of ${RESTORE_SNAPSHOT_TIME:-latest})..."
    bash "$NEBULA_SRC/bin/nebula-backup" restore "${RESTORE_FROM:-}" "${from_copy[@]}" \
      || die "Restoring the apps failed – fix the problem above, then run: sudo nebula deploy"
    ok "App folders restored"
    restore_mark RESTORE_APPS_DONE
  fi
  dockeradmin_members
  chown "${PUID}:dockeradmin" "$STACK_DIR"; chmod 2775 "$STACK_DIR"

  local -a run=()
  if [[ -f $RESTORE_MACHINE/profile.json ]]; then
    machine_py apply "$RESTORE_MACHINE" docker || true
    local M_RUNNING=""
    eval "$(python3 "$NEBULA_SRC/lib/machine.py" env "$RESTORE_MACHINE" | grep '^M_RUNNING=')"
    read -r -a run <<<"$M_RUNNING"
  else
    mapfile -t run < <(nebula_apps)    # no profile: start them all
  fi
  nebula_network

  # Start the apps that ran on the old server; ones that depend on another (a network it
  # creates, say) may need a second round
  local app pass left=() failed=()
  for app in "${run[@]}"; do [[ -n "$(nebula_compose_file "$STACK_DIR/$app")" ]] && left+=("$app"); done
  info "Starting ${#left[@]} apps (pulling their images first – a few GB on a new server)..."
  for pass in 1 2 3; do
    failed=()
    for app in "${left[@]}"; do
      if nebula_compose_app "$app" up -d --quiet-pull >>"$NEBULA_LOG" 2>&1; then
        ok "$app started"
      else
        failed+=("$app")
      fi
    done
    ((${#failed[@]})) || break
    left=("${failed[@]}")
    ((pass < 3)) && { info "Trying again: ${failed[*]}"; sleep 10; }
  done
  ((${#failed[@]})) && warn "Didn't start: ${failed[*]} – see $NEBULA_LOG, then start them in dockermgr-web"
  return 0
}
