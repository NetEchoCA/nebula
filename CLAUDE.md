# nebula – notes for Claude Code

nebula sets up a Debian home server in one command (`deploy.sh` → `install.sh`). It covers the
admin user, protected NAS mounts with a guard, Docker apps wired together through their APIs,
dockermgr-web, Tailscale, restic backups, alerts and UPS. `install.sh --adopt` brings an existing
Docker server up to date without touching its apps. The README has the details.

The owner works on two machines: **Regulus** (desktop, development) and **comet** (laptop,
often on-site at a friend's place). Don't rely on files that exist on only one of them.

## Enrolling a server in nova's offsite backups

nova (TrueNAS, 192.168.1.2 on the LAN, 100.86.28.69 on Tailscale) keeps a second copy of other
servers' restic backups. The backup server there is the TrueNAS custom app `nebula-backups`
(rest-server with `--private-repos`, port 8000). Each server gets:
- its own dataset `Storage/backup/nebula/<name>` with a 50 GiB quota, covered by the daily
  07:00 snapshot task, kept 30 days
- its own login, which reaches only its own backups

Everything on nova is done by [`offsite.sh`](offsite.sh). It SSHes to nova as `netecho`,
using a key if one works and otherwise nova's SSH password typed once, then asks for the sudo
password on nova. Neither password is kept. The logins live on nova in a root-only file
(`/mnt/Storage/backup/.nebula-offsite-logins`), never in this repo, which is public.

**Normal way: the wizard does it.** The owner sits at the new server's wizard and, at
"Second (offsite) copy", picks **2) on nova**. Near the end of the install, after Tailscale is up,
the backup step runs `offsite.sh add <hostname>` on the server itself and saves the address in
`BACKUP_SECONDARY`. It then checks that the server can reach nova on tcp:8000. Adopted servers
(`--adopt`) get the same menu.

Before that step, the server needs these in the Tailscale ACL:
- **tcp:22 to nova**, for the setup only. Servers on the owner's own Tailscale account already have
  it; for a server on a friend's account, the owner opens it temporarily and closes it afterwards.
- **tcp:8000 to nova**, kept. Add `"<name>": "<its 100.x IP>"` to `"hosts"`, and add `"<name>"`
  to the `src` of the grant `{"dst": ["nova", "192.168.1.2"], "ip": ["tcp:8000"]}`. The backup step
  warns with the exact line if the server can't reach port 8000. Nothing else should be widened.

If the step couldn't finish (no keyboard, nova unreachable, wrong password), fix the cause and
re-run just that step on the server: `sudo nebula deploy --only backup`.

**From a laptop instead** (comet or Regulus), for example to check or tidy up. Run it in a terminal
tab the owner can type into, since it prompts for passwords:
`curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s -- list` (or `./offsite.sh …` from a clone).
- `list`: space used, quota and last backup for each server.
- `add <name> [quota GiB]`: safe to re-run. It reports success only after the backup server accepts
  the login. It copies the full address to the clipboard and prints it with the login hidden.
  **Don't print, read back or save the full address** yourself. The owner pastes it at the
  wizard's offsite question (choice 4), which hides what's typed.
- `url <name>`: copy an existing address again.
- `remove <name>`: turns the login off and keeps the data. Deleting the dataset is done by hand in
  TrueNAS.

Check a new server: after its first backup (`sudo nebula-backup run`, or the nightly run at 04:00),
`offsite.sh list` shows snapshots for it. On the server, `sudo nebula doctor` reports the offsite copy.

## Working on the code

- Tests: `tests/run_all.sh` (includes `tests/lint.sh`; shellcheck if installed).
- Commits use the GitHub noreply address set in the repo's git config, never a personal email.
- Never print secrets (backup passwords, offsite logins, API tokens) in output or logs; mask URLs
  with `mask_url`.
