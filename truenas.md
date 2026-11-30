# TrueNAS the nebula way – runbook for Claude Code

The owner starts a session on a laptop (comet or Regulus) with something like:

> I am setting up a new TrueNAS server using the nebula method, instructions are at
> ~/projects/nebula/truenas.md. The admin user is alex and the SSH address is 192.168.2.2.

("The admin user is alex" = the admin nebula creates and works as. On a fresh install
you connect as `truenas_admin` first – see step 1.)

Then you (Claude) follow this file: connect, interview the owner, show the plan, build
it, configure the apps and check everything, the way nebula's wizard does on Debian.
The tools are [`truenas/tn.py`](truenas/tn.py) (runs on the NAS) and nebula's own app
engine, [`lib/nebula.py`](lib/nebula.py), which runs there too with `PLATFORM=truenas`.

## Ground rules

- **Show the plan before changing anything** (`nebula-tn plan`) and wait for the owner's OK.
  Creating a pool erases its disks: name the disks and wait for a clear yes.
- **Only touch the server you were given.** Never run anything that changes nova
  (192.168.1.2), stellar or a friend's server unless the owner says it is the target.
- **Secrets never pass through the chat.** Passwords, API tokens and auth keys are typed
  by the owner at a hidden prompt in a terminal tab (`nebula-tn secret KEY`,
  `nebula-tn user-add NAME`). Don't print, read back or save them. This repo is public.
- **No sudo is needed.** An admin user (in `builtin_administrators`) has full rights over
  TrueNAS's middleware from its own shell: `midclt call …` and `nebula-tn` do everything.
  Docker's command line needs root on TrueNAS: use the TrueNAS app API instead.
- Prefer re-running a step (`nebula-tn apply --only <step>`) to fixing things by hand,
  so the server stays reproducible. Every step is safe to repeat.

## 0. What the owner has done before the session

1. Installed TrueNAS (27 or newer) on the boot disk, set the `truenas_admin` password.
2. In the web UI: Credentials → Users → `truenas_admin` → **SSH password login** on, and
   System → Services → **SSH** on. Nothing else – no pools, no users yet: a fresh TrueNAS
   has no pool to hold a new user's home folder, so nebula makes the pools and the admin
   user itself (truenas_admin's home is on the boot disk, so it can log in already).

## 1. Connect

Already set up before (alex exists, key works)? Use alex throughout. Fresh install:

```bash
ssh -o BatchMode=yes truenas_admin@192.168.2.2 true || echo "no key yet"
```

No key yet: open a terminal tab for the owner (it asks truenas_admin's password once):
`ssh-copy-id truenas_admin@192.168.2.2`. Work as `truenas_admin` until the pools and the
admin user exist (step 3), then switch to alex. Check the admin rights:

```bash
ssh alex@192.168.2.2 'midclt call auth.me' | python3 -c 'import json,sys; print("FULL_ADMIN" in json.load(sys.stdin)["privilege"]["roles"]["$set"])'
```

`False`: that user isn't in `builtin_administrators` – the owner fixes that in the UI.

Copy nebula over (from this laptop's clone – `git pull` it first) and look around:

```bash
cd ~/projects/nebula && git pull --ff-only
tar czf - --exclude=.git --exclude=tests --exclude=docs . | ssh alex@192.168.2.2 'rm -rf ~/nebula-src && mkdir ~/nebula-src && tar xzf - -C ~/nebula-src'
ssh alex@192.168.2.2 'python3 ~/nebula-src/truenas/tn.py facts'
```

(On a fresh install that's `truenas_admin@…` in these commands until step 3.)

`facts` shows the version, IP, pools, unused disks (with sizes, SSD/HDD), users, apps,
SMB shares and GPUs. Use it to suggest answers in the interview.

## 2. Interview

Ask like the wizard: one topic at a time, a suggested answer each time (from `facts`
and the defaults below), short reasons. Write the answers down; nothing changes yet.

| Topic | Ask | Default / notes |
|---|---|---|
| Name | Server name, short label for web addresses | hostname from facts; label e.g. `alex` → `*.alex.netecho.ca` |
| Pools | Which disks make the **apps** pool and the **data** pool | apps: an SSD (`AppData`); data: the big disks, mirror (2) / raidz1 (3–5) / raidz2 (6+) (`Storage`). Existing pools: use them. |
| Apps owner | Which user the apps run as | the admin (`APPS_USER`, its uid/gid become PUID/PGID, like netecho 3000:3000 on nova) |
| Media layout | One `media` dataset, or nova-style separate datasets | **one** (`MEDIA_LAYOUT=single`): movies/ tv/ downloads/ in one dataset, mounted as `/data` everywhere → instant imports. `separate`: movies, tv, downloads datasets (imports copy). |
| Apps | Which apps | same list as nebula: homepage npm sonarr radarr lidarr prowlarr bazarr qbittorrent sabnzbd plex tautulli seerr jellyfin immich code-server. qBittorrent behind a VPN isn't supported on TrueNAS yet. |
| Logins | One username + password for every app; NPM's login e-mail + password | typed by the owner with `nebula-tn login` (step 3) before anything is built. NPM's e-mail must be **real** – Let's Encrypt refuses `.lan`/`example.com` addresses and sends its notices there. Changing the app password later and re-running `wire` moves every app over (logins, download clients). |
| Plex | Sign in now with a plex.tv/link code? Remote access? | Before Plex is installed remind: **forward TCP 32400 on the router to the NAS IP**; `PLEX_REMOTE=no` for home-only |
| Usenet / indexers | Their usenet provider (host, port, SSL, username, password, connections) and NZBgeek API key | typed by the owner with `nebula-tn downloads` (step 3). SABnzbd gets the server; Prowlarr gets NZBgeek and syncs it to Sonarr/Radarr. Ask every time – without them nothing downloads. |
| Web addresses | `*.label.netecho.ca` with HTTPS? | Needs NPM and a Cloudflare token (`nebula-tn secret CLOUDFLARE_DNS_API_TOKEN`). NPM takes ports 80/443, so **the TrueNAS web UI moves to 9080/9443** – tell the owner the new address. DNS points at the LAN IP: a router with DNS rebinding protection (the owner's own, 192.168.1.1, has it) drops that answer – the doctor then shows the name as not resolving; the fix is on the router (allow `netecho.ca`), or check with `curl --resolve`. |
| Tailscale | Join a tailnet? Whose? Whose account does the server belong to? **Advertise its network as a subnet route?** | Ask each one – don't assume. A friend's server goes on the **owner's tailnet under the friend's own account**: the friend is invited (`tailnet.py invite`), and signs the server in with their account via the login link `nebula-tn ts-login` shows. Access rules, route and key expiry are done **from the laptop** with `tailnet.py` – the owner's API token never goes on the friend's server. Subnet route: usually yes for a friend's server (their LAN, e.g. `192.168.2.0/24` – it must not be the owner's own range); not if another machine on that LAN already advertises it (at the owner's home nova does). `TS_ADVERTISE_ROUTES` empty = no route. |
| SMB users | Family/friends who use the shares | `nebula-tn user-add NAME` each (password prompt) |
| Snapshots | Daily snapshots of the apps pool | yes, 14 days (`APP_SNAPSHOTS`, `APP_SNAPSHOT_DAYS`) |
| Backup share | A `backup` SMB share for PCs | yes (`BACKUP_SHARE`) |
| Offsite copy | Copy of the app settings to nova | **not automated on TrueNAS yet** – note it for later (see the end) |

## 3. Settings, then bootstrap

Pools first, if they're missing (erases the named disks – only after the owner's yes):

```bash
ssh alex@NAS 'python3 ~/nebula-src/truenas/tn.py pool-create AppData stripe vdb --yes'
ssh alex@NAS 'python3 ~/nebula-src/truenas/tn.py pool-create Storage mirror vdc vdd --yes'
```

Then the admin user, if it doesn't exist yet (as truenas_admin; home = a dataset on the
apps pool like netecho's on nova, key-only SSH with this laptop's key; the owner types a
web UI password for it in a terminal tab):

```bash
scp ~/.ssh/id_ed25519.pub truenas_admin@NAS:/tmp/laptop.pub
ssh -t truenas_admin@NAS 'python3 ~/nebula-src/truenas/tn.py admin-add alex AppData --key=/tmp/laptop.pub'
ssh alex@NAS 'midclt call auth.me' >/dev/null && echo "alex works"
```

Create every admin the owner wants this way (e.g. the owner's own support user too). From
here on work as alex: copy nebula over again as alex (into alex's `~/nebula-src`).
`truenas_admin` is locked at the very end (step 5), once everything works.

Then put nebula on the apps pool (creates `AppData/nebula`, readable only by alex) and
write the settings – **no secrets in this file** (they go in with `nebula-tn secret`):

```bash
ssh alex@NAS 'python3 ~/nebula-src/truenas/tn.py bootstrap AppData'
ssh alex@NAS 'umask 077; cat > /mnt/AppData/nebula/nebula.conf' <<'EOF'
SERVER_HOSTNAME=alex-nas
APPS_POOL=AppData
DATA_POOL=Storage
APPS_USER=alex
MEDIA_LAYOUT=single
APPS="homepage npm sonarr radarr prowlarr sabnzbd plex tautulli seerr code-server"
APP_USERNAME=alex
SERVER_LABEL=alex
BASE_DOMAIN=netecho.ca
NPM_EMAIL=alex@example.com
TAILSCALE=yes
TS_ADVERTISE_ROUTES=192.168.2.0/24
PLEX_REMOTE=yes
EOF
```

From here the command is `/mnt/AppData/nebula/nebula-tn` (call it `nebula-tn` below).
Settings it reads, with their defaults: `APPS_POOL=AppData DATA_POOL=Storage
MEDIA_DATASET=media LIB_MOVIES=movies LIB_TV=tv LIB_MUSIC=music
DL_USENET=downloads/usenet DL_TORRENTS=downloads/torrents PHOTOS_DATASET=photos
BACKUP_SHARE=yes APP_SNAPSHOTS=yes APP_SNAPSHOT_DAYS=14 UI_PORT=9080 UI_HTTPS_PORT=9443`,
plus nebula's own (`APP_USERNAME`, `USENET_*`, `NZBGEEK_API_KEY`, `PROWLARR_INDEXERS`,
`SERVER_LABEL`/`DOMAIN`, `TAILSCALE`, `TS_ADVERTISE_ROUTES`, `PLEX_REMOTE`, …).

Logins and secrets: open **one terminal tab** and let the owner type them (hidden
prompts; nothing goes through the chat):

```bash
ssh -t alex@NAS '/mnt/AppData/nebula/nebula-tn login; /mnt/AppData/nebula/nebula-tn downloads; /mnt/AppData/nebula/nebula-tn secret CLOUDFLARE_DNS_API_TOKEN'
```

## 4. Plan, then build

```bash
ssh alex@NAS '/mnt/AppData/nebula/nebula-tn plan'
```

Show the owner the whole plan (it changes nothing). On their OK:

```bash
ssh alex@NAS '/mnt/AppData/nebula/nebula-tn apply --yes'
```

Run it in the background or a terminal tab: pulling the images takes a while. The steps,
in order (each can be re-run with `--only`):

| Step | Does |
|---|---|
| `docker` | apps run from the apps pool |
| `datasets` | one dataset per app (`AppData/<app>`, 775, PUID:PGID), `AppData/nebula` (700), the media dataset(s) as SMB datasets with nova's ACL (owner + group modify, admins full, users modify) and folders movies/ tv/ downloads/usenet …, photos, backup |
| `shares` | SMB shares `media` (or movies/tv/downloads), `backup`, SMB service on |
| `snapshots` | daily 03:00 snapshot of the apps pool, kept 14 days |
| `ui` | hostname and timezone; with NPM: TrueNAS web UI → 9080/9443 |
| `preseed` | nebula's engine writes API keys, logins and paths into each app's settings before its first start |
| `apps` | each app as a TrueNAS custom app, from nebula's own `stack/compose.<app>.yml` (or `truenas/apps/`), made TrueNAS-shaped: full paths, media as `/data`, **host networking** (TrueNAS runs every app as its own Compose project, so apps reach each other at the NAS IP). Immich and NPM keep their own network (NPM's own API listens on 3000 inside, Homepage's port). Waits for each to run; starts any that stopped. |
| `wire` | nebula's engine connects everything: download clients, root folders, Prowlarr sync, Plex/Tautulli/Seerr, NPM hosts + the `*.label` certificate + Cloudflare DNS, Homepage |
| `tailscale` | with TS_API_KEY: key expiry off, subnet route approved |
| `doctor` | nebula doctor: pools, apps pool, web UI ports, each app's API, DNS, certificate |

Because every app talks to qBittorrent from the NAS's own IP, nebula lets that IP in
without the qBittorrent login (one app with a stale password would otherwise get the IP
banned for an hour, and every app with it).

**Logs need root.** `docker logs` doesn't work without sudo on TrueNAS. The admin users
`admin-add` makes have sudo with their password (like netecho on nova): run
`sudo docker logs --tail 50 <app>` in a terminal tab where the owner types the password,
or look in TrueNAS → Apps → <app> → Logs. A stopped app has no container, so no logs –
start it first (`nebula-tn up <app>`) and catch it as it fails.

See a rendered app: `nebula-tn render sonarr`. Apps are in TrueNAS → Apps as usual (logs,
shell, stop/start); the YAML there is what nebula-tn installed, re-applied when it changes.

## 5. Plex, Tailscale, finishing

- **Plex**: remind about the port forward first (TCP 32400 → NAS IP). Then a terminal tab:
  `ssh -t alex@NAS '/mnt/AppData/nebula/nebula-tn plex-login'` (the owner enters the code at
  plex.tv/link), then `nebula-tn apply --only wire,doctor` claims and configures Plex.
- **Tailscale** – the server's own sign-in, then the owner's rules from the laptop:
  1. On the laptop (owner's token at a hidden prompt; a short-lived access token is fine):
     `./tailnet.py invite alex@their-mail` (a friend not yet in the tailnet – give them the
     link; they accept with their own account), then
     `./tailnet.py add-friend alex alex@their-mail 192.168.2.0/24` – their own devices,
     their network and nova's backups, nothing else; shows the diff, Tailscale validates it
     (every test), saved only on the owner's yes, previous version kept. Refuses a network
     that clashes with the owner's or another friend's.
  2. On the NAS (terminal tab – sudo asks for alex's password):
     `ssh -t alex@NAS '/mnt/AppData/nebula/nebula-tn ts-login'` shows the login link; the
     friend opens it, signs in with **their** account and picks the owner's tailnet. It
     waits until the server is in.
  3. On the laptop: `./tailnet.py approve <server-name>` – key expiry off (and the device,
     if device approval is on); the route is approved by the policy (`autoApprovers`).
  4. Once the friend has joined: run step 1's `add-friend` again – it adds the tests for
     their own devices. `./tailnet.py show` lists every friend, device and route and
     re-validates the policy. Never edit the `nebula:` sections by hand.
- **Doctor clean**: `nebula-tn doctor`. Fix every ✗ (re-run its step), explain any !.
- **Hand-off**: `nebula-tn summary` (URLs and logins – the password itself stays in
  `secrets.env`; `nebula-tn secrets` shows it to the owner in their terminal tab). Tell the
  owner the TrueNAS UI's new address if it moved, and what's left (indexers, …).
- When done: **lock truenas_admin** – as alex, after checking alex can sign in to the web UI:
  `nebula-tn retire-truenas-admin` (no web UI or SSH login for it; it refuses unless the
  user running it is a working admin with a password).

## Updating a server later

```bash
cd ~/projects/nebula && git pull --ff-only
tar czf - --exclude=.git --exclude=tests --exclude=docs . | ssh alex@NAS 'rm -rf ~/nebula-src && mkdir ~/nebula-src && tar xzf - -C ~/nebula-src && python3 ~/nebula-src/truenas/tn.py bootstrap AppData'
ssh alex@NAS '/mnt/AppData/nebula/nebula-tn plan'      # then apply on the owner's OK
```

## nova's standards (what "the nebula way" means on TrueNAS)

- Two pools: **AppData** (SSD: apps, their settings, databases) and **Storage** (HDD: media,
  photos, backups). Docker/apps live on AppData (`ix-apps`).
- **One dataset per app**, `AppData/<app>`, its settings in `config/` – easy snapshots,
  quotas and rollbacks per app. Immich's database and model cache are child datasets.
- Apps are **custom YAML apps** with linuxserver.io images where there is one, running as
  the owner's uid/gid (PUID/PGID), the server's timezone, `restart: unless-stopped`,
  **host networking**.
- Media datasets are SMB datasets (case-insensitive, NFSv4 ACL) shared over SMB; family
  members get their own SMB users in `builtin_users`.
- The web UI is moved off 80/443 when NPM gives the apps their `*.label.netecho.ca` names.
- Weekly scrubs (TrueNAS creates them with the pool) and daily app snapshots.
- Tailscale runs as an app with the LAN as a subnet route.
- What nebula on TrueNAS does **not** copy from nova: its leftovers (media owned by group
  1000 with no such group, folders 770 with stray ACL entries). New servers get clean owners.

## Not built yet

- **Offsite copy to nova** (only the app settings and databases, without caches – the
  same list as `bin/nebula-backup`): planned as a small restic app on the NAS sending to
  nova's backup server, enrolled with `offsite.sh`. Until then: note it for the owner.
- qBittorrent behind a VPN (gluetun) on TrueNAS.
- Alerts (`NOTIFY_URL`): TrueNAS has its own alert settings (System → Alerts) – set an
  e-mail or other alert service there.
