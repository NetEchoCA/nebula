#!/usr/bin/env bash
# Prepare this machine to keep a second copy of a nebula server's backups.
# Works on any Linux box with OpenSSH (it doesn't need to be a nebula server).
#
#   curl -fsSL https://nebula.netecho.ca/receive-backups.sh | sudo bash -s -- "<ssh public key>" [/srv/nebula-backups]
#
# Creates the account "nebula-backup" that can only store files over SFTP in that folder
# (no shell, no port forwarding) and authorises the sending server's key. Run it again
# with another server's key to add it. The folder can be on a NAS mount.
set -euo pipefail
key=${1:-}; dir=${2:-/srv/nebula-backups}; user=nebula-backup
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
[[ $key =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+)\ [A-Za-z0-9+/=]+ ]] || { echo "First argument must be the SSH public key (from: sudo nebula backup key)." >&2; exit 1; }
[[ $dir == /* ]] || { echo "The folder must be an absolute path." >&2; exit 1; }

if ! id "$user" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "$dir" --shell /usr/sbin/nologin "$user"
  echo "Created account $user (home and backup folder: $dir)"
fi
home="$(getent passwd "$user" | cut -d: -f6)"
install -d -m 750 -o "$user" -g "$user" "$dir"
install -d -m 755 -o root -g root "$home" 2>/dev/null || true
chown "$user:$user" "$home"; chmod 750 "$home"
install -d -m 700 -o "$user" -g "$user" "$home/.ssh"
ak="$home/.ssh/authorized_keys"
touch "$ak"; chown "$user:$user" "$ak"; chmod 600 "$ak"
if grep -qF "${key#* }" "$ak"; then
  echo "That key is already authorised."
else
  printf 'restrict %s\n' "$key" >>"$ak"
  echo "Authorised: ${key##* }"
fi

conf=/etc/ssh/sshd_config.d/60-nebula-backup.conf
block="# Added by nebula receive-backups.sh: the backup account may only use SFTP
Match User $user
    ForceCommand internal-sftp
    AllowTcpForwarding no
    X11Forwarding no
    PermitTTY no
    PasswordAuthentication no"
if [[ -d /etc/ssh/sshd_config.d ]] && grep -qE '^\s*Include\s+/etc/ssh/sshd_config\.d' /etc/ssh/sshd_config; then
  printf '%s\n' "$block" >"$conf"
elif ! grep -q "Match User $user" /etc/ssh/sshd_config; then
  printf '\n%s\n' "$block" >>/etc/ssh/sshd_config
fi
sshd -t
systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || service ssh reload
host="$(tailscale status --self --peers=false 2>/dev/null | awk 'NR==1{print $2}')"
host=${host:-$(hostname -s)}
echo
echo "Ready. On the sending server set (or answer the wizard with) host $host:"
echo "  BACKUP_SECONDARY=\"sftp:$user@$host:$dir/<that server's name>\""
