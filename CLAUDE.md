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

Everything on nova is done by [`offsite.sh`](offsite.sh), run **on the laptop**, not on the new
server. It SSHes to nova as `netecho` with the laptop's key and asks for the sudo password on
nova. The logins are kept on nova in a root-only file (`/mnt/Storage/backup/.nebula-offsite-logins`),
never in this repo, which is public.

The usual flow: the owner has SSHed from comet into the friend's server, is running the nebula
wizard there, and asks you to "enroll <server> in nova's backups".

1. **Name:** the server's hostname in lower case (`hostname -s` on it, e.g. `alex-server`). Check
   that it isn't already in use: `./offsite.sh list` (or the curl form below).
2. **Run `add` in a terminal tab the owner can type into**, because it prompts for the sudo password:
   `curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s -- add <name>`
   (or `./offsite.sh add <name>` from a clone of this repo). It's safe to re-run. It only
   reports success after the backup server has actually accepted the new login.
3. **The address:** `add` copies the full offsite address (`rest:http://<name>:<password>@100.86.28.69:8000/<name>/`)
   to the clipboard and prints it with the login hidden. **Don't print, read back or save the full
   address** yourself. If the clipboard isn't available, tell the owner to run the `url <name>`
   command themselves in a terminal. They paste it at the wizard's offsite question, which hides
   what's typed. If the wizard has already passed that question, re-running nebula with
   `--reconfigure` (fresh install) or `--adopt` (existing server) asks again.
4. **Tailscale ACL (manual, the owner does it):** `add` prints the two edits. Add
   `"<name>": "<its 100.x IP>"` to `"hosts"`, and add `"<name>"` to the `src` of the grant
   `{"dst": ["nova", "192.168.1.2"], "ip": ["tcp:8000"]}`. Nothing else should be widened.
5. **Check:** after the wizard finishes, run `sudo nebula-backup run` on the server (or wait for
   the nightly run at 04:00). Then `offsite.sh list` should show snapshots for `<name>`. On the
   server, `sudo nebula doctor` reports the offsite copy.

Other commands: `list` (space used, quota and last backup for each server), `url <name>`,
`remove <name>` (turns the login off and keeps the data; deleting the dataset is done by hand in
TrueNAS).

If `offsite.sh` can't reach nova with a key, this laptop's key isn't on nova yet. The owner runs
`ssh-copy-id netecho@192.168.1.2` **on the laptop** (not inside an SSH session to another
machine).

## Working on the code

- Tests: `tests/run_all.sh` (includes `tests/lint.sh`; shellcheck if installed).
- Commits use the GitHub noreply address set in the repo's git config, never a personal email.
- Never print secrets (backup passwords, offsite logins, API tokens) in output or logs; mask URLs
  with `mask_url`.
