#!/usr/bin/env bash
# Step: dockermgr – install dockermgr-web.
#
#   DOCKERMGR_WEB_IMAGE set -> runs as a service in the nebula stack (handled by the stack step)
#   DOCKERMGR_WEB_REPO set  -> (with DOCKERMGR_WEB_TOKEN for a private GitHub repo) cloned to $NEBULA_HOME/dockermgr-web, then the first of these runs:
#                              install.sh | deploy.sh | docker compose up -d --build

step_dockermgr() {
  step "dockermgr-web"
  if [[ -n ${DOCKERMGR_WEB_IMAGE:-} ]]; then
    if docker inspect dockermgr-web >/dev/null 2>&1; then
      ok "dockermgr-web running from image $DOCKERMGR_WEB_IMAGE (port ${DOCKERMGR_WEB_PORT:-8090})"
    else
      warn "dockermgr-web image $DOCKERMGR_WEB_IMAGE is configured but the container is not running"
    fi
    return 0
  fi
  if [[ -z ${DOCKERMGR_WEB_REPO:-} ]]; then
    warn "dockermgr-web skipped: set DOCKERMGR_WEB_REPO or DOCKERMGR_WEB_IMAGE in $NEBULA_CONF"
    return 0
  fi

  local dir="$NEBULA_HOME/dockermgr-web" ref="${DOCKERMGR_WEB_REF:-main}" auth=()
  if [[ -n ${DOCKERMGR_WEB_TOKEN:-} ]]; then
    # Token is passed per command only; it is never written to .git/config.
    auth=(-c "http.extraHeader=Authorization: Basic $(printf 'x-access-token:%s' "$DOCKERMGR_WEB_TOKEN" | base64 -w0)")
  fi
  if [[ -d $dir/.git ]]; then
    git "${auth[@]}" -C "$dir" fetch --quiet origin "$ref" || { warn "dockermgr-web: git fetch failed"; return 0; }
    git -C "$dir" checkout --quiet "$ref" 2>/dev/null || true
    git -C "$dir" reset --quiet --hard "origin/$ref"
  else
    git "${auth[@]}" clone --quiet --branch "$ref" "$DOCKERMGR_WEB_REPO" "$dir" \
      || { warn "dockermgr-web: cannot clone $DOCKERMGR_WEB_REPO (private repo? set DOCKERMGR_WEB_TOKEN)"; return 0; }
  fi
  chown -R "$PUID:$PGID" "$dir"

  local compose
  compose="$(find "$dir" -maxdepth 1 \( -name 'compose.y*ml' -o -name 'docker-compose.y*ml' \) | head -1)"
  if [[ -x $dir/install.sh || -f $dir/install.sh ]]; then
    (cd "$dir" && bash ./install.sh)
  elif [[ -f $dir/deploy.sh ]]; then
    (cd "$dir" && bash ./deploy.sh)
  elif [[ -n $compose ]]; then
    (cd "$dir" && docker compose -f "$compose" up -d --build)
  else
    warn "dockermgr-web: no install.sh, deploy.sh or compose file found in $dir"
    return 0
  fi
  ok "dockermgr-web installed from $DOCKERMGR_WEB_REPO ($ref)"
}
