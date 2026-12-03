# nebula – notes for Claude Code

nebula sets up a Debian home server in one command (`deploy.sh` → `install.sh`). It covers the
admin user, protected NAS mounts and USB hard drives (pooled with mergerfs) with a guard, Docker apps wired together through their APIs,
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

**Normal way: the wizard does it.** The owner sits at the new server's wizard:
1. **Tailscale comes right after the hostname.** The wizard asks whether the server will keep an
   offsite copy on nova, joins the tailnet straight away, and shows a checklist for the admin console.
   It re-checks each time the owner presses Enter, or carries on when they type `skip`:
   - key expiry turned off (read from `tailscale status`)
   - the subnet route approved, if one is advertised
   - for an offsite copy on nova: the server can reach nova on tcp:22 (for setup only) and tcp:8000
     (kept). Servers on the owner's own Tailscale account already can. A friend's server: the
     owner runs [`tailnet.py`](tailnet.py) on the laptop – `add-friend <name> <email> <subnet>
     --setup-ssh` (the friend's devices reach their own network and nova's backups; tcp:22 to nova
     only until setup is done). Never edit the policy's `nebula:` sections by hand.
2. **At "Second (offsite) copy" in the backups section**, the owner picks **2) on nova**. Because
   Tailscale is already up, the wizard runs `offsite.sh add <hostname>` right there and keeps the
   address in `BACKUP_SECONDARY`. The owner types nova's SSH password and its sudo password once
   each. The wizard then reminds them to remove the temporary tcp:22 grant: `tailnet.py add-friend`
   again without `--setup-ssh`. Nothing else in the policy should be widened.

`--adopt` asks the same offsite menu (Tailscale is left as it is, but the checklist still runs).
If the wizard couldn't do it (Tailscale not up, `skip`), the backup step near the end of the install
tries again.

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

## Rebuilding a dead server from its backup

Debian on the new machine. During its install, create the same first user as before (e.g. `abhay`).
Then run the one-liner and answer **yes** to "Restore a server from its nebula backup?". The full flow
is in the README ("Rebuilding a server from its backup"); the code is in `lib/restore.sh`,
`lib/machine.py` and the steps `machine`, `apps` and `finish`.

1. **The NAS copy comes first.** The wizard falls back to nova's copy when the NAS, its login, the
   backup password or the backup itself fails.
2. **On nova**, the server joins Tailscale with the friend's account. Delete the old machine in the
   admin console first, so the new one keeps its name.
3. **nova's address.** Either fetch it (nova's SSH and sudo passwords), or paste it from
   `offsite.sh url <name>` on the laptop.
4. **A friend's server can't SSH to nova**, so fetching needs a Tailscale API token. The owner types it
   at the server's hidden prompt. It's kept in memory only, used for `tailnet.py nova-ssh <ip> on/off`
   and nothing else, and should be revoked afterwards. This is the one exception to "never put the
   token on a friend's server".

A server's backups only carry the machine profile once it runs a nebula version that has it. Check with
`sudo nebula backup snapshots`, then `restic ls latest --tag system | grep machine/profile.json`.

## Friends on the owner's tailnet

Friends are members of the owner's tailnet with their own accounts; their devices and servers
are signed in by them, and access is by person and network (groups, their subnet), never by
100.x address. [`tailnet.py`](tailnet.py) (run on the laptop; the owner types an API access
token at a hidden prompt – never put it on a friend's server) edits only the policy's
`nebula:begin/end` sections: `invite`, `add-friend`, `remove-friend`, `approve`, `show`,
`restore`, `nova-ssh` (used by a restore). Each change shows a diff, is validated by Tailscale with every test in the policy,
is saved only on the owner's yes with the version check, and the previous policy is kept in
`~/.local/share/nebula/tailnet-policy/` on that laptop.

## Working on the code

- Tests: `tests/run_all.sh` (includes `tests/lint.sh`; shellcheck if installed).
- Commits use the GitHub noreply address set in the repo's git config, never a personal email.
- Never print secrets (backup passwords, offsite logins, API tokens) in output or logs; mask URLs
  with `mask_url`.
