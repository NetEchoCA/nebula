#!/usr/bin/env bash
# nebula adopt – bring an existing Docker server (not built by nebula) up to date with
# nebula's guard, restic backups (+ offsite copy), alerts, UPS, cleanup and doctor,
# WITHOUT touching its apps, users, Docker, Tailscale or network setup.
#
# Detected: the apps folder + its owner (dockermgr-web's settings, else the running
# compose projects), the NAS mounts in fstab (kept with their own options and login
# file; on-demand mounting is replaced by a normal mount), and older jobs nebula
# takes over (media-stack-recover; an old backup timer is retired once restic has
# a few good nights).

ADOPT_FSTAB="${ADOPT_FSTAB:-/etc/fstab}"
ADOPT_WRAPPER_CONF="${ADOPT_WRAPPER_CONF:-/etc/dockermgr-wrapper.conf}"
ADOPT_UNIT_DIR="${ADOPT_UNIT_DIR:-/etc/systemd/system}"

# Fills DOCKER_ROOT, ADMIN_USER, NAS_HOST, NAS_SHARES, SMB_CREDENTIALS_FILE,
# SMB_MOUNT_OPTS, MEDIA_ROOT, OLD_WATCHDOG, OLD_BACKUP_TIMER from the running server.
adopt_detect() {
  DOCKER_ROOT="" ADMIN_USER="" NAS_HOST="" NAS_SHARES="" SMB_CREDENTIALS_FILE="" SMB_MOUNT_OPTS=""
  MEDIA_ROOT="" OLD_WATCHDOG="" OLD_BACKUP_TIMER=""
  if [[ -r $ADOPT_WRAPPER_CONF ]]; then
    DOCKER_ROOT="$(sed -nE 's#^DOCKER_ROOT=(/.*)$#\1#p' "$ADOPT_WRAPPER_CONF" | head -1)"
    ADMIN_USER="$(sed -nE 's#^MANAGED_USER=([a-z_][a-z0-9_-]*)$#\1#p' "$ADOPT_WRAPPER_CONF" | head -1)"
  fi
  if [[ -z $DOCKER_ROOT ]] && command -v docker >/dev/null 2>&1; then
    # the folder holding the running compose projects
    DOCKER_ROOT="$(docker ps -aq 2>/dev/null | xargs -r docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null \
      | grep -v '^$' | xargs -rn1 dirname | sort | uniq -c | sort -rn | awk 'NR==1{print $2}')"
  fi
  if [[ -n $DOCKER_ROOT && -z $ADMIN_USER && -d $DOCKER_ROOT ]]; then
    ADMIN_USER="$(stat -c %U "$DOCKER_ROOT")"
  fi

  local src mp fs opts _rest share host
  while read -r src mp fs opts _rest; do
    [[ $src == \#* || -z $src ]] && continue
    [[ $fs == cifs || $fs == smb3 ]] || continue
    [[ $src == //* ]] || continue
    host=${src#//}; host=${host%%/*}; share=${src#//"$host"/}
    if [[ $share == *'\040'* || $mp == *'\040'* ]]; then
      warn "Skipping $src: names with spaces aren't supported"; continue
    fi
    [[ -n $NAS_HOST ]] || NAS_HOST=$host
    NAS_SHARES+="${NAS_SHARES:+ }$share=$mp"
    [[ -n $MEDIA_ROOT ]] || MEDIA_ROOT=$mp
    if [[ -z $SMB_MOUNT_OPTS ]]; then
      SMB_MOUNT_OPTS=$opts
      SMB_CREDENTIALS_FILE="$(tr ',' '\n' <<<"$opts" | sed -n 's/^credentials=//p' | head -1)"
    fi
  done < <(sed 's/#.*//' "$ADOPT_FSTAB" 2>/dev/null)

  [[ -e $ADOPT_UNIT_DIR/media-stack-recover.timer ]] && OLD_WATCHDOG=media-stack-recover
  [[ -e $ADOPT_UNIT_DIR/docker-backup.timer ]] && OLD_BACKUP_TIMER=docker-backup.timer
  return 0
}

adopt_apps() {   # app folders under DOCKER_ROOT (those with a compose file)
  local d f
  for d in "$DOCKER_ROOT"/*/; do
    for f in compose.yml compose.yaml docker-compose.yml docker-compose.yaml; do
      if [[ -f $d$f ]]; then basename "$d"; break; fi
    done
  done
}

ADOPT_VARS=(ADOPTED SERVER_HOSTNAME TIMEZONE ADMIN_USER SUDO_USERS DOCKER_ROOT
  NAS_HOST NAS_SHARES SMB_CREDENTIALS_FILE SMB_MOUNT_OPTS MEDIA_ROOT
  APPS TAILSCALE STATIC_IP DOCKERMGR_WEB OLD_WATCHDOG OLD_BACKUP_TIMER OLD_BACKUP_RETIRE_AFTER
  BACKUP BACKUP_SHARE BACKUP_PASSWORD BACKUP_OFFSITE BACKUP_SECONDARY NOTIFY_URL NOTIFY_TOKEN
  UPS_MODE UPS_NAS_HOST UPS_NAS_TYPE UPS_NAME UPS_USER UPS_PASSWORD UPS_SHUTDOWN_AFTER
  ADOPT_HOMEPAGE_REFRESH)

wizard_adopt() {
  step "Adopt this server"
  info "nebula leaves the apps, users, Docker, Tailscale and network setup as they are."
  # shellcheck disable=SC1090,SC1091
  if [[ -f $NEBULA_CONF ]]; then source "$NEBULA_CONF"; else source "$NEBULA_SRC/nebula.conf.example"; fi
  # shellcheck disable=SC1090
  [[ -n ${NEBULA_PRESET:-} && -r $NEBULA_PRESET ]] && source "$NEBULA_PRESET"
  local keep_backup_pw=${BACKUP_PASSWORD:-} keep_secondary=${BACKUP_SECONDARY:-} keep_notify=${NOTIFY_URL:-}
  adopt_detect

  section "What nebula found"
  tprintf '  Apps folder:   %s (owner %s)\n' "${DOCKER_ROOT:-?}" "${ADMIN_USER:-?}"
  tprintf '  Apps:          %s\n' "$(adopt_apps | tr '\n' ' ')"
  tprintf '  NAS shares:    %s  (on %s)\n' "${NAS_SHARES:-none}" "${NAS_HOST:-–}"
  [[ -n $SMB_CREDENTIALS_FILE ]] && tprintf '  NAS login file: %s (kept)\n' "$SMB_CREDENTIALS_FILE"
  [[ $SMB_MOUNT_OPTS == *x-systemd.automount* ]] && tprintf '  The share mounts on demand – nebula makes it a normal mount the guard watches.\n'
  [[ -n $OLD_WATCHDOG ]] && tprintf '  %s: replaced by nebula'"'"'s mount guard (does everything it did, plus alerts).\n' "$OLD_WATCHDOG"
  [[ -n $OLD_BACKUP_TIMER ]] && tprintf '  %s: kept until restic has 3 good nightly backups, then turned off.\n' "$OLD_BACKUP_TIMER"

  ask DOCKER_ROOT "Apps folder" "$DOCKER_ROOT"
  ask ADMIN_USER "User that owns the apps" "$ADMIN_USER"
  id "$ADMIN_USER" >/dev/null 2>&1 || die "User $ADMIN_USER doesn't exist"
  [[ -d $DOCKER_ROOT ]] || die "$DOCKER_ROOT doesn't exist"

  SERVER_HOSTNAME="$(hostname -s)"
  TIMEZONE="$(timedatectl show -p Timezone --value 2>/dev/null || echo Etc/UTC)"
  ADOPTED=yes APPS="" SUDO_USERS="" TAILSCALE=no STATIC_IP=no DOCKERMGR_WEB=yes OLD_BACKUP_RETIRE_AFTER=3

  # Backups
  section "Backups"
  if [[ -z $NAS_SHARES ]]; then
    warn "No NAS share found – backups need one"; BACKUP=no
  else
    BACKUP=yes
    local -a mps=(); local e i pick
    for e in $NAS_SHARES; do mps+=("${e#*=}"); done
    BACKUP_SHARE="${mps[0]}"
    if ((${#mps[@]} > 1)); then
      local def=1
      for i in "${!mps[@]}"; do
        tprintf '    %d) %s\n' $((i + 1)) "${mps[$i]}"
        [[ $def == 1 && ${mps[$i],,} == *backup* ]] && def=$((i + 1))   # suggest a backup share, not media
      done
      ask pick "Which share keeps the backups?" "$def"
      [[ $pick =~ ^[0-9]+$ ]] && ((pick >= 1 && pick <= ${#mps[@]})) && BACKUP_SHARE="${mps[$((pick - 1))]}"
    fi
    info "Nightly to $BACKUP_SHARE/backups/nebula/$SERVER_HOSTNAME (each app paused a few seconds, not the whole stack)."
    BACKUP_PASSWORD=$keep_backup_pw
    while [[ -z $BACKUP_PASSWORD ]]; do
      ask_secret BACKUP_PASSWORD "Backup password (you'll need it to restore – e.g. the server owner's password)"
      have_tty || break
    done
    BACKUP_SECONDARY=$keep_secondary
    wizard_offsite
  fi

  # Its own Homepage dashboard, if it has one: nebula's background + readable icons
  ADOPT_HOMEPAGE_REFRESH=no
  if docker inspect homepage >/dev/null 2>&1; then
    section "Dashboard"
    info "This server has a Homepage dashboard. nebula can give it its nebula background and swap"
    info "icons that are invisible on the dark theme; the rest of it stays as it is (backups are kept)."
    ADOPT_HOMEPAGE_REFRESH=yes
    ask_yn ADOPT_HOMEPAGE_REFRESH "Refresh the dashboard's look?"
  fi

  NOTIFY_URL=$keep_notify
  section "Alerts"
  ask NOTIFY_URL "ntfy topic URL for this server's alerts (blank = none)" "$NOTIFY_URL"
  [[ -z $NOTIFY_URL || $NOTIFY_URL == *://* ]] || NOTIFY_URL="https://$NOTIFY_URL"
  wizard_ups

  adopt_write_config
}

adopt_write_config() {
  local old_umask v; old_umask="$(umask)"; umask 077
  {
    if [[ -f $NEBULA_CONF ]]; then
      sed '/^# >>> nebula adopt >>>/,/^# <<< nebula adopt <<</d' "$NEBULA_CONF"
    else
      cat "$NEBULA_SRC/nebula.conf.example"
    fi
    printf '\n# >>> nebula adopt >>> (%s; these override the values above)\n' "$(date -I)"
    for v in "${ADOPT_VARS[@]}"; do printf '%s=%q\n' "$v" "${!v-}"; done
    printf '# <<< nebula adopt <<<\n'
  } >"$NEBULA_CONF.new"
  umask "$old_umask"
  mv "$NEBULA_CONF.new" "$NEBULA_CONF"; chmod 600 "$NEBULA_CONF"
  ok "Saved $NEBULA_CONF"
}

# Turn off a replaced job, keeping a copy of its files in $NEBULA_STATE/replaced
adopt_retire_unit() {
  local name=$1 f
  systemctl disable --now "$name.timer" >/dev/null 2>&1 || true
  mkdir -p "$NEBULA_STATE/replaced"
  for f in "$ADOPT_UNIT_DIR/$name.service" "$ADOPT_UNIT_DIR/$name.timer" "/usr/local/sbin/$name.sh"; do
    [[ -e $f ]] && mv "$f" "$NEBULA_STATE/replaced/"
  done
  systemctl daemon-reload
}
