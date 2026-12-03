# nebula

Takes a freshly installed Debian server to a working home media server in one command:
admin users, protected NAS mounts or USB hard drives, Docker, the app stack, and the apps already wired to
each other. You don't have to copy API keys between browser tabs.

```bash
curl -fsSL https://nebula.netecho.ca/deploy.sh | sh
```

A fresh Debian netinst ships `wget` but not `curl`. If curl is missing, use:

```bash
wget -qO- https://nebula.netecho.ca/deploy.sh | sh
```

Run it as root. sudo isn't installed yet on a fresh Debian, so `su -` first.
The first run starts a short wizard and saves your answers to `/etc/nebula/nebula.conf`.
After that, every run is non-interactive and safe to repeat:

```bash
nebula deploy
```

## Existing servers: `--adopt`

For a Docker server that nebula didn't build:

```bash
wget -qO- https://nebula.netecho.ca/deploy.sh | sudo sh -s -- --adopt
```

**Detected and kept as is:** the apps folder and its owner (from dockermgr-web's settings, otherwise from
the running Compose projects), the apps themselves, users, Docker, Tailscale and network settings.
`--adopt` also skips the system upgrade.

**Taken over:**
* **NAS mounts.** nebula moves each fstab line into its own block, keeping the share's mount options and
  login file. It adds `nofail` and a timeout, and turns an on-demand (automount) share into a normal mount.
* **`media-stack-recover`** is switched off once nebula's guard is running. The guard does everything it
  did, and a copy of the old files is kept in `/var/lib/nebula/replaced`.
* **An old backup timer** (e.g. `docker-backup.timer`) keeps running until restic has 3 good nights, then
  it's switched off. You get an alert when that happens, and its last copy stays on the NAS.

**Added:**
* restic backups of each app folder, pausing one app at a time rather than the whole stack, plus the
  offsite copy
* ntfy alerts and the 15-minute monitor
* UPS support, log caps and the weekly cleanup
* `nebula doctor`, which checks every app folder's containers and the *arr apps' own health warnings

dockermgr-web is upgraded when its version changes. Re-running with `--adopt --reconfigure` asks the
questions again.

## What it does

| Step | What happens |
|---|---|
| `base` | apt upgrade, base packages, hostname, timezone, unattended security upgrades, installs the `nebula` command |
| `users` | creates the **stack admin** (`ADMIN_USER`, a name you choose during setup) and your personal admins (`SUDO_USERS`, e.g. `netecho`) with sudo + docker; optional SSH keys from GitHub |
| `tailscale` | optional (`TAILSCALE=yes`): installs Tailscale, joins your tailnet (auth key or a login link) early in the wizard, then walks you through the admin console (key expiry, route approval, ACL lines) and checks each one, and can optionally make the server a **subnet router** so your LAN IPs work from anywhere ([docs/tailscale.md](docs/tailscale.md)). It's off by default, since only one machine per LAN needs it. The route can be approved automatically. It can also be an exit node and enable Tailscale SSH. |
| `usb` | optional (`USB=yes`): formats the USB hard drives you chose to format, mounts each drive by its UUID on its own locked folder, pools them with mergerfs at `/mnt/usb`, keeps USB power saving off ([USB hard drives](#usb-hard-drives)) |
| `nas` | writes `~<admin>/.smbcredentials`, a managed block in `/etc/fstab`, **locks the mountpoints**, mounts the shares, creates the folder layout, installs the mount guard |
| `docker` | Docker Engine + compose plugin from Docker's apt repo, log rotation |
| `stack` | renders one folder per app in `DOCKER_ROOT` (`/srv/docker/<app>/`: `compose.yml`, `.env` and the app's data in `config/`, the layout dockermgr-web manages), pre-seeds app configs, pulls and starts the containers, wires the apps together, generates Homepage |
| `dockermgr` | installs the latest [dockermgr-web](https://github.com/NetEchoCA/dockermgr-web) without prompts, or upgrades it when its `VERSION` changes. nebula answers its installer for you: your admin account runs it, the apps folder is `DOCKER_ROOT`, the port is 5050, and the page login is the one you give the wizard (default: the app login). |

Run individual steps with `nebula deploy --only nas,stack` or skip some with `--skip dockermgr`.
To run it unattended, use `deploy.sh | sh -s -- --config https://…/my.conf` (a file path works too).

## Apps

`homepage`, `npm` (Nginx Proxy Manager), `sonarr`, `radarr`, `lidarr`, `prowlarr`, `bazarr`,
`qbittorrent` (optional **gluetun VPN sidecar** with `QBIT_VPN=yes`), `sabnzbd`, `plex`, `tautulli`, `seerr`,
`jellyfin` (off by default), `immich`, `code-server`. Pick them with `APPS=` in the config.

### What gets configured automatically

* **Single login.** `APP_USERNAME` / `APP_PASSWORD` is used everywhere. If you leave the password blank, one is generated; see `nebula secrets`.
* **Sonarr / Radarr / Lidarr / Prowlarr.** `config.xml` is pre-seeded with a known API key and forms login (by default, no login is needed on your LAN). Root folders are created, and qBittorrent and SABnzbd are added as download clients with categories. Plex gets an "update library" connection once Plex is claimed.
* **Prowlarr.** Sonarr, Radarr and Lidarr are added as applications (full sync). **NZBgeek** (`NZBGEEK_API_KEY`) and any other API-key indexer (`PROWLARR_INDEXERS="name=key ..."`) are added and pushed to all of them. Indexers you add later in Prowlarr sync the same way.
* **qBittorrent.** Login (PBKDF2 hash), save paths, and the tv/movies/music categories. With the VPN option, it runs inside gluetun's network, so the kill switch is built in.
* **SABnzbd.** API keys, login, folders, categories, a host whitelist, and your usenet server if you set `USENET_*`.
* **Bazarr.** Connected to Sonarr and Radarr, with login set.
* **Plex.**
  * **Sign-in:** the wizard shows a code to enter at **plex.tv/link**. This works with Google or Apple sign-in, and there's no password to type.
  * **Claiming:** nebula then claims the server for that (Plex Pass) account itself, with no 4-minute claim-token race.
  * **Libraries:** Movies, TV Shows and Music are created.
  * **Settings:** server name; **Empty trash automatically** turned off, so a NAS outage can't wipe the library; hourly library scans as a safety net (SMB has no file-change events).
  * **Hardware transcoding:** an Intel (Quick Sync), AMD (VAAPI) or NVIDIA (NVENC) GPU is detected, passed into the container, and turned on in Plex. For NVIDIA the container toolkit is installed; for Intel, the GuC/HuC firmware.
  * **Later:** `sudo nebula plex-login` signs in and claims the server at any time.
* **Tautulli.** Once Plex is claimed, it's connected to Plex (address, token and server ID), the first-run wizard is skipped, and your login and an API key are set. Homepage shows current streams.
* **Seerr** (successor of Overseerr). It signs in with your Plex account, which makes you its admin. Then it connects Plex and enables every library, connects Radarr and Sonarr with the `SEERR_QUALITY_PROFILE` profile (default `HD-1080p`) and the library folders, and finishes its setup wizard. Your Plex users can then sign in and request things.
* **Jellyfin.** The startup wizard is completed for you, an admin user is created, libraries are added, and an API key is made for Homepage.
* **Immich.** The admin account is created and an API key is made for Homepage. The database stays on the local disk.
* **Nginx Proxy Manager.** An admin account is set. The wizard asks for the `*` in `home.*.netecho.ca` (e.g. `nova`) and a Cloudflare API token. With those, nebula sets up:
  * the DNS record `*.nova.netecho.ca` in Cloudflare, pointing at the server's LAN IP, so the addresses work at home without Tailscale, and away from home over Tailscale when something routes that LAN (DNS only; see [docs/tailscale.md](docs/tailscale.md));
  * a wildcard Let's Encrypt certificate for `*.nova.netecho.ca` through the Cloudflare DNS challenge;
  * HTTPS proxy hosts for every app, e.g. `https://home.nova.netecho.ca` (Homepage) and `https://sonarr.nova.netecho.ca` (plain http redirects to https; addresses made earlier without a certificate are switched over).

  Homepage links switch to these addresses automatically.
* **Homepage.** Dark theme, one card per app with live widgets (queues, streams, stats), container status dots, CPU/RAM/disk widgets including the NAS shares, and a layout that collapses to one column on phones.

### Still manual (needs your accounts or taste)

* Indexers that need a username/password or cookies (most private torrent trackers), and your usenet provider if you didn't set it in the config.
* Bazarr subtitle languages and providers.
* Plex, if you skipped the sign-in: run `sudo nebula plex-login`.

## NAS setup in the wizard

You only give the wizard the NAS address and login. It then:

1. **Checks the login** right away, and explains failures (wrong password, wrong address, SMB turned off) before asking again.
2. **Lists the shares** on the NAS as a numbered list, and you pick the ones to mount. Each is mounted at `/mnt/nas/<share>`.
3. **Asks which share holds your media and downloads**, if you picked more than one.
4. **Looks inside that share**, one level deep (e.g. `Media/Movies`). It suggests your existing Movies, TV, Music and downloads folders (`TV Shows`, `Series`, `Films`, `Downloads/...` and so on), and you press Enter to accept or type another folder. Nothing on the NAS is changed during the wizard.

## NAS protection

This stops apps from filling the local disk when the NAS is offline.

1. **Locked mountpoints.** Every mountpoint, e.g. `/mnt/nas/media`, is an empty directory set to `chmod 000` and `chattr +i` (immutable) while nothing is mounted. Nothing can write into it, not even root inside a container. Mounting on top of it works normally. A parent that only holds mountpoints, such as `/mnt/nas`, is made immutable too.
2. **Boot never hangs, and Docker doesn't wait.** fstab entries use `nofail` and a 30 s mount timeout. Docker starts straight away whether or not the NAS is up, so apps that don't use it are never held back.
3. **The guard.** `nebula-mount-guard` runs 45 s after boot, the moment each share mounts, and 5 minutes
   after each check finishes (so checks never overlap). On each run it:
   * **locks the folder under each mountpoint,** even while the share is mounted (reached through a bind
     mount of the disk below). Data already hidden there is reported with its size and an alert; it's never
     locked over or deleted;
   * **checks every container that uses a share,** found fresh each run so new apps are covered. Each share
     folder in the container is checked in the container's own mount table. If a container sees the local
     folder, it's restarted and checked again; if it still can't see the share, you get an alert.
     Containers that **failed to start** (Docker recorded an error) are started, and ones you stopped on
     purpose are left alone;
   * **handles a frozen share** (mounted but not responding) by lazily unmounting it, then treating it as
     offline;
   * **handles an offline share** by stopping its apps (`NAS_STOP_APPS_WHEN_DOWN`), sending one alert,
     waiting for the NAS to answer on its SMB/NFS port (every 30 s, up to `GUARD_WAIT` = 30 min per check),
     mounting it from fstab (retrying every 15 s), then bringing the apps back and sending the all-clear;
   * **starts a container that uses another container's network** (qBittorrent behind gluetun) only once
     that container is running and healthy.

   This replaces the older `media-stack-recover` watchdog and covers everything it did, plus alerts,
   frozen shares, stopping apps during an outage, and runs triggered by mounts.

Run it by hand with `nebula mounts`, or see status with `nebula status`. Logs: `journalctl -t nebula-mount-guard`.

Folder layout inside `MEDIA_ROOT` follows the TRaSH guides, with downloads and library on one
share so the *arr apps can hardlink instead of copy:

```
/data/torrents/{tv,movies,music}
/data/usenet/{incomplete,complete/{tv,movies,music}}
/data/media/{tv,movies,music}
```

Hardlinks over SMB depend on the NAS. If yours doesn't support them, the *arr apps fall back to copying.

## USB hard drives

USB hard drives can hold the media, the downloads and the backups, instead of a NAS or alongside one.
The wizard lists the drives plugged in by USB (never the one the system runs from) and asks about each:

* **Keep its files.** A drive with ext4, XFS, btrfs, NTFS or exFAT on it is mounted as it is. Its files
  show up in the pool, so a drive full of movies from a Windows PC can be used straight away. On NTFS and
  exFAT everything belongs to the apps' user. exFAT has no hardlinks, so the *arr apps copy instead.
* **Format it as ext4.** An empty drive is formatted during the install. A drive with data on it is only
  formatted if you type its model name; anything else leaves it untouched.
* **Skip it.** A drive that's already mounted somewhere else is always left alone.

How it works:

* Each drive is mounted by its filesystem UUID on its own folder, `/mnt/disks/usb-<uuid>`, so it doesn't
  matter which USB port it's in. [mergerfs](https://github.com/trapexit/mergerfs) pools them into
  `/mnt/usb`, and the media and downloads live in `/mnt/usb/data` (the layout below).
* New files go to the drive with the most free space. A hardlink or a move stays on the drive its file is
  on, so the *arr apps' hardlinks work. Nothing is stored twice: if a drive dies, what was on it is gone,
  and the other drives are fine. The offsite backup on nova covers the server, not the media.
* **Backups** go to one drive you pick, in `backups/nebula/<server>` on it, never spread across the pool.
  A restic backup spread over several drives would break when any of them dies. The drive sits next to
  the server, so a fire or theft takes both: the second copy on nova is what covers that.
* Each drive's folder and `/mnt/usb` are locked while nothing is mounted on them, as for the NAS. fstab
  uses `nofail` and a 10 s device timeout, so a drive that's unplugged never stops the boot.
* **When a drive drops off** (a loose cable, a power blip), the guard stops the apps that use `/mnt/usb`
  and sends one alert. When the drive is back, it mounts it again by UUID and starts the apps. USB
  power saving, which can put a drive to sleep for good, is switched off.
* `sudo nebula doctor` checks each drive: connected and mounted, space, SMART health (when the USB
  enclosure passes it on) and a USB link that keeps resetting. `nebula status` lists them.

To add a drive later, plug it in and run `sudo nebula deploy --reconfigure`.

## Backups

Each night at `BACKUP_TIME` (04:00), [restic](https://restic.net) backs up the following to
`<share>/backups/nebula/<server>` on the NAS:

* `/etc/nebula` (config and secrets) and every app folder in `DOCKER_ROOT`;
* the machine itself: users, SSH host keys, network, software added by hand and more (see
  [Rebuilding a server](#rebuilding-a-server-from-its-backup));
* each app's settings and database. Each app is stopped for a few seconds so the copy is consistent;
* a dump of the Immich database.

Left out: caches, logs, the *arr apps' own backup zips and poster caches, and Plex's metadata and
thumbnail cache (rebuilt from your library; set `BACKUP_INCLUDE_PLEX_METADATA=yes` to include it). Photos
and media are already on the NAS.

**Space.** restic compresses the data and stores identical files only once. A first backup is typically
1–5 GB, and each night adds tens of MB. It keeps 7 daily, 4 weekly and 3 monthly copies. If the backups
grow past `BACKUP_MAX_SIZE` (20G), fewer old copies are kept and you get an alert.

**Safety.** It only runs when the share is mounted, so it never writes to the local disk. A failed or
missed backup sends an alert, and every Sunday it reads back a sample of the data to make sure it can be
restored.

**Password.** The wizard offers the admin account's password. The copy nebula keeps for the nightly runs is
readable only by root. You need it to restore, so keep it somewhere safe. Change it with
`sudo nebula backup password`.

**Second copy (optional).** `BACKUP_SECONDARY=sftp:nebula-backup@nova:/srv/nebula-backups/<server>` copies
each night's backup to another server over SSH, for example nova over Tailscale, with the same retention.
`sudo nebula backup key` prints a one-line command to run once on that server:

```bash
curl -fsSL https://nebula.netecho.ca/receive-backups.sh | sudo bash -s -- "<key>" /srv/nebula-backups
```

That command creates an SFTP-only account for the backups, with no shell. The receiving server doesn't
need to be a nebula server.

**Second copy on nova (rest-server).** Pick "on nova" at the wizard's offsite question. The wizard
joins Tailscale early and checks the admin console with you (key expiry, routes, the ACL lines for nova),
so by the backups section it can connect to nova from the new server right away. You type nova's SSH
password (unless a key works) and its sudo password; neither is kept. It then gives the server its own
dataset with a quota and a login that reaches only that server's backups, and saves the address. The
server must be allowed to reach nova on tcp:22 for that step, and on tcp:8000 from then on. Re-run just
that step with `sudo nebula deploy --only backup`.

The same tool works from a laptop:

```bash
curl -fsSL https://nebula.netecho.ca/offsite.sh | bash -s -- list
```

`add <name>`, `url <name>` and `remove <name>` do the rest. The logins are kept on nova, root-only.
[CLAUDE.md](CLAUDE.md) has the full steps, including the Tailscale ACL lines.

Commands: `sudo nebula backup status | run | snapshots | check | key | password`.

### Rebuilding a server from its backup

If a server dies, put Debian on the new machine, run the one-liner and answer **yes** to "Restore a
server from its nebula backup?". It comes back as it was: same name, fixed IP, logins and passwords,
SSH host key, Tailscale name and route, the software that had been added by hand, and every app with
its data and settings, including Plex as the same claimed server. This works for servers nebula built
and for adopted ones (`--adopt`).

During the Debian install, create the same first user the old server had (e.g. `abhay`), so it gets the
same user ID as the app files.

**Where the backup comes from.** The local copy comes first. If USB drives are plugged in, the wizard
looks on them first: each is mounted read-only in turn until one holds nebula backups. The install then
mounts the drives as before, with their files kept. Otherwise, the NAS:

1. The wizard asks for the NAS address and login, lists its shares, and finds the servers backed up there.
2. It asks for the backup password and checks the backup: its structure and that a complete backup is in
   it. It then shows the date of the latest one.

If any of that fails (the NAS is down, the login or password is wrong, or the backup is damaged), or you
answer no, it offers **nova's offsite copy** instead. You can also pick nova straight away:

1. The server joins Tailscale. Sign it in with the account the old server used (for a friend's server,
   the friend's account). Delete the old machine in the admin console first, so the new one gets its name.
2. It gets the server's address and login on nova:
   - **Fetch from nova.** You type nova's SSH and sudo passwords, as when the copy was set up.
   - **For a friend's server**, which may not SSH to nova, you also type a Tailscale API access token
     (generate one with a 1-day expiry). nebula opens tcp:22 to nova for that friend, fetches the
     address, and closes it again (`tailnet.py nova-ssh`). The token is kept in memory only. Revoke it
     afterwards.
   - **Paste it instead.** On your laptop, `offsite.sh url <name>` copies the address.

**What the machine brings back.** Each night's backup also records the machine itself: users with their
user and group IDs, password hashes and `authorized_keys`, the SSH host keys, the fixed IP, the
Tailscale name and routes, the NAS login files, the software installed by hand with its package sources
(Webmin, Cockpit, GPU drivers…), ufw's rules, Webmin's settings, crontabs, `daemon.json`, the Docker
networks the apps expect, which apps were running, the server's own systemd units and dockermgr-web's
logins.

The wizard then asks only whether to keep the old fixed IP (say yes only if the old server is off). The
normal install follows:

1. The old machine comes back first.
2. Then Docker.
3. Each app folder and its data is put back, and the apps that were running start again. On a nebula-built
   server they're then re-wired.
4. The Immich database is reloaded from its dump.

When it's done, an alert says so. If it stops partway, fix the cause and run `sudo nebula deploy`. It
carries on where it stopped and doesn't restore twice.

## UPS

The wizard asks how the UPS is connected:

* **Plugged into this server by USB.** NUT detects the UPS, runs locally and shuts the server down.
* **Shared by a NAS.** Choose Synology, QNAP, TrueNAS or another NUT server. The wizard shows where to turn on
  the NAS's network UPS server and fills in that brand's default UPS name and login. If the NAS reports a
  different UPS name, nebula uses that one.

The server shuts down cleanly when the battery is low, or after `UPS_SHUTDOWN_AFTER` minutes on battery.
Every UPS event goes to ntfy: on battery (with charge and minutes left), power back, low battery, lost
contact, replace battery, and shutting down.

## Health check

`sudo nebula doctor` (also run at the end of every install) checks everything read-only and marks each
line ✓, ! or ✗, with the fix where there is one:

* **System:** disk space, nebula's timers, reboot needed
* **Network:** fixed IP in use, `home.<name>` resolving to the right address, certificate days left,
  Tailscale and its subnet route
* **NAS:** each share online, and every container using it really sees the share, not the empty folder
  underneath
* **USB drives:** each one connected, mounted, its space and SMART health, the pool, USB link resets
* **Apps:** each one running and healthy, logins and API keys working, the *arr apps' own health warnings
  (e.g. "download client unavailable"), Prowlarr indexers, SABnzbd servers, Plex claimed and its libraries,
  Tautulli and Seerr connected, dockermgr-web answering
* **Backups:** last success, size against the cap, second copy
* **Power & alerts:** UPS status, whether alerts are set up

It exits non-zero if anything is ✗.

## Alerts (ntfy)

Set `NOTIFY_URL` to an [ntfy](https://ntfy.sh) topic (the wizard suggests a random one and sends a test)
and subscribe to it in the ntfy app. `nebula-monitor` checks every 15 minutes, and the NAS guard and UPS
watcher report their own events. Each problem is sent **once when it starts and once when it clears**:

| Alert | When |
|---|---|
| NAS share offline / back | the guard can't remount a share |
| USB drive offline / back | a USB drive is missing or won't mount; the apps using `/mnt/usb` are stopped until it's back |
| USB drive nearly full | a drive at `USB_WARN_PERCENT` (95%) |
| Disk nearly full | `/`, the apps folder or Docker's disk at `DISK_WARN_PERCENT` (90%) |
| App crashing / unhealthy | a container keeps restarting (3+ times in 15 min) or fails its health check |
| No backup | no successful backup for 48 hours |
| Certificate expiring | under 14 days left (it should renew at 30) |
| Disk failing | SMART says a disk is failing |
| UPS | on battery, low battery, back on mains, shutting down |
| Reboot needed | security updates installed a new kernel |

Send a test any time with `sudo nebula-notify "Test" "Hello"`, or see the checks with `sudo nebula-monitor -v`.

## Layout on the server

```
/etc/nebula/nebula.conf    your config (root only)
/etc/nebula/secrets.env    generated API keys / passwords (root only)
/opt/nebula/src            this repo
/srv/docker/<app>          one folder per app: compose.yml, .env and the app's data
                           (config/, …) – dockermgr-web and VS Code manage these; owned by
                           the admin user and the dockeradmin group (every admin login)
```

Servers set up with an older layout (apps in `~/docker`, data in `/opt/nebula/appdata`, or an adopted
server's `/home/<user>/docker`) move with `sudo nebula move-apps`: running apps stop for a minute,
the folder is moved, paths in the compose files are fixed (copies end in `.before-srv`), and
dockermgr-web and nebula's config follow. The old path is left as a link to `/srv/docker`.

## Hosting the one-liner (GitHub Pages + Cloudflare)

This repo is its own website. The `CNAME` file tells GitHub Pages to serve it at
`nebula.netecho.ca`.

1. Push the repo to GitHub (it must be **public**, both for free Pages and so fresh servers can `git clone` it without credentials). Never put a real `nebula.conf` in it.
2. GitHub, then **Settings → Pages**: Source "Deploy from a branch", branch `main`, folder `/ (root)`. Custom domain: `nebula.netecho.ca`.
3. Cloudflare, then **DNS → Add record**:
   * Type `CNAME`, Name `nebula`, Target `<your-github-user>.github.io`
   * Proxy status **DNS only** (grey cloud) so GitHub can issue its certificate. You can switch to Proxied later with SSL/TLS mode "Full".
4. Back in GitHub Pages, wait for the certificate, then tick **Enforce HTTPS**.
5. Set `NEBULA_REPO` at the top of `deploy.sh` to your repo's clone URL.

Test it with `curl -fsSL https://nebula.netecho.ca/deploy.sh | head`.

## Setting up the repos

See [docs/repo-setup.md](docs/repo-setup.md). It covers the GitHub repos for nebula and dockermgr-web, GitHub Pages,
the Cloudflare record, and pointing nebula at dockermgr-web.

## Development

```bash
python3 -m unittest discover -s tests -v   # engine tests (YAML, compose, preseed, homepage)
bash tests/lint.sh                          # bash -n + shellcheck (if installed)
bash tests/test_wizard_nas.sh               # wizard NAS probe against a fake smbclient
bash tests/test_ups.sh                      # UPS (NUT) config + alerts without NUT installed
bash tests/test_backup.sh                   # real restic backup, second copy, restore (needs restic)
bash tests/run_all.sh                       # everything
```
