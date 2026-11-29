#!/usr/bin/env bash
# Step: users – stack admin account + personal admin accounts with sudo, SSH keys.

_set_password_if_missing() {
  # Only touch accounts that have no usable password yet.
  local user=$1 hash=${2:-} status pw
  status="$(passwd -S "$user" 2>/dev/null | awk '{print $2}')"
  [[ $status == P ]] && return 0
  if [[ -n $hash ]]; then
    usermod -p "$hash" "$user"
    ok "Password set for $user (from config hash)"
  elif have_tty; then
    pw=""
    ask_secret pw "Password for new user $user (blank = generate one)"
    if [[ -z $pw ]]; then pw="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"; _remember_password "$user" "$pw"; fi
    printf '%s:%s\n' "$user" "$pw" | chpasswd
    ok "Password set for $user"
  else
    pw="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
    printf '%s:%s\n' "$user" "$pw" | chpasswd
    _remember_password "$user" "$pw"
  fi
}

_remember_password() {
  local key
  key="USER_PASSWORD_$(tr 'a-z-' 'A-Z_' <<<"$1")"
  touch "$NEBULA_SECRETS"; chmod 600 "$NEBULA_SECRETS"
  sed -i "/^$key=/d" "$NEBULA_SECRETS"
  printf "%s='%s'\n" "$key" "$2" >>"$NEBULA_SECRETS"
  warn "Generated a password for $1 – see: nebula secrets"
}

_ensure_user() {
  local user=$1 hash=${2:-}
  if ! id "$user" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash --user-group "$user"
    ok "Created user $user"
  fi
  groupadd -f docker
  usermod -aG sudo,docker "$user"
  _set_password_if_missing "$user" "$hash"
}

_install_github_keys() {
  local gh=$1 keys user home ak
  keys="$(curl -fsSL -m 20 "https://github.com/$gh.keys" || true)"
  if [[ -z $keys ]]; then warn "No SSH keys found for GitHub user $gh"; return 1; fi
  shift
  for user in "$@"; do
    home="$(getent passwd "$user" | cut -d: -f6)"
    ak="$home/.ssh/authorized_keys"
    install -d -m 700 -o "$user" -g "$(id -gn "$user")" "$home/.ssh"
    touch "$ak"
    while IFS= read -r k; do
      if [[ -n $k ]] && ! grep -qxF "$k" "$ak"; then printf '%s\n' "$k" >>"$ak"; fi
    done <<<"$keys"
    chown "$user:$(id -gn "$user")" "$ak"; chmod 600 "$ak"
  done
  ok "Imported SSH keys from github.com/$gh for: $*"
}

step_users() {
  step "Users"
  _ensure_user "$ADMIN_USER" "${ADMIN_PASSWORD_HASH:-}"

  local u all=("$ADMIN_USER")
  for u in ${SUDO_USERS:-}; do
    [[ $u == "$ADMIN_USER" ]] && continue
    _ensure_user "$u"
    all+=("$u")
  done
  ok "Admin users with sudo + docker: ${all[*]}"
  dockeradmin_members      # they, and the account from the Debian install, manage the apps

  local keys_ok=0
  if [[ -n ${SSH_GITHUB_KEYS:-} ]]; then
    _install_github_keys "$SSH_GITHUB_KEYS" "${all[@]}" && keys_ok=1
  fi

  if is_yes "${SSH_DISABLE_PASSWORD:-no}"; then
    if ((keys_ok)) || ls /home/*/.ssh/authorized_keys >/dev/null 2>&1; then
      mkdir -p /etc/ssh/sshd_config.d
      printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n' \
        >/etc/ssh/sshd_config.d/50-nebula.conf
      systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
      ok "SSH password login disabled"
    else
      warn "SSH_DISABLE_PASSWORD=yes ignored: no authorized_keys installed (you would be locked out)"
    fi
  fi
}
