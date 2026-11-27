# Setting up the nebula and dockermgr-web repos

You end up with two GitHub repos. Fresh servers pull both:

```
GitHub
├── <you>/nebula          PUBLIC   served at https://nebula.netecho.ca (GitHub Pages)
└── <you>/dockermgr-web   public or private (private needs a read-only token in nebula.conf)

Regulus (this desktop) ── push ──► nebula
comet (laptop)         ── push ──► dockermgr-web   (and can clone nebula too)
new server             ── curl deploy.sh | sh ──► clones nebula, which clones dockermgr-web
```

Replace `<you>` below with your GitHub username.

---

## 1. One-time: install and log in to the GitHub CLI

Do this on **each** machine you push from (Regulus and comet).

```bash
sudo apt install gh          # Debian/Ubuntu. On macOS: brew install gh
gh auth login                # GitHub.com → HTTPS → "Login with a web browser"
gh auth setup-git            # lets plain `git push` use the gh login
```

If git has no identity on that machine yet (Regulus doesn't), set it:

```bash
git config --global user.name "netecho"
git config --global user.email "you@example.com"
```

You can use the private `<id>+<you>@users.noreply.github.com` address shown at
https://github.com/settings/emails.

---

## 2. nebula (on Regulus)

```bash
cd ~/projects/nebula
git branch -m master main                     # deploy.sh and GitHub Pages use "main"
sed -i 's#github.com/netecho/nebula.git#github.com/<you>/nebula.git#' deploy.sh
git commit -am "Point deploy.sh at the GitHub repo"
gh repo create nebula --public --source . --remote origin --push
```

The repo **must be public**. Fresh servers clone it without logging in, and GitHub Pages is
free only for public repos. Never commit a real `nebula.conf` or `secrets.env`; `.gitignore`
already blocks those names.

### Turn on GitHub Pages

Either use the web UI: **Settings → Pages →** Source "Deploy from a branch", `main`, `/ (root)`, then custom domain
`nebula.netecho.ca`.

Or use the CLI:

```bash
gh api -X POST repos/<you>/nebula/pages -f 'source[branch]=main' -f 'source[path]=/'
gh api -X PUT  repos/<you>/nebula/pages -f cname=nebula.netecho.ca
```

### Cloudflare DNS

In the Cloudflare dashboard, open **netecho.ca → DNS → Records → Add record**:

| Type | Name | Target | Proxy status |
|---|---|---|---|
| CNAME | `nebula` | `<you>.github.io` | **DNS only** (grey cloud) |

Leave it grey so GitHub can issue the HTTPS certificate. That takes a few minutes to an hour. When
**Settings → Pages** shows the certificate, tick **Enforce HTTPS**. You can switch the record to
Proxied later if you like; if you do, set SSL/TLS mode to **Full**.

Check it:

```bash
dig +short nebula.netecho.ca                       # → <you>.github.io + GitHub IPs
curl -fsSL https://nebula.netecho.ca/deploy.sh | head -5
```

---

## 3. dockermgr-web (on comet)

### 3a. See what's there

```bash
cd ~/path/to/dockermgr-web
git status            # "not a git repository"?  → run: git init -b main
git log --oneline -5  # already has history?    → keep it, it will be pushed as-is
```

### 3b. Keep secrets and junk out of the repo

Create or extend `.gitignore` with whatever applies:

```gitignore
.env
*.env
!.env.example
data/
*.db
*.sqlite*
node_modules/
__pycache__/
.venv/
*.log
```

Then check for anything sensitive before the first push:

```bash
git add -A && git status                         # look through the list
git grep -nIiE 'password|passwd|secret|token|api[_-]?key' -- ':!*.md'
```

If a real secret is already in old commits, rotate it. Deleting the file doesn't remove it from history.

### 3c. Give nebula an entry point

Nebula clones the repo to `/opt/nebula/dockermgr-web` and, **as root without a terminal**,
runs the first of these it finds in the repo root:

1. `install.sh`
2. `deploy.sh`
3. `compose.yml` / `docker-compose.yml`, using `docker compose up -d --build`

That script must run without asking questions and be safe to run again, because every `nebula deploy`
re-runs it. Docker is already installed by the time it runs. If dockermgr-web needs settings,
have it read an env file such as `/etc/dockermgr-web.env` rather than prompting.

### 3d. Push it

```bash
git add -A
git commit -m "Import dockermgr-web"
gh repo create dockermgr-web --private --source . --remote origin --push   # or --public
```

### 3e. If you made it private: a read-only token for servers

Go to https://github.com/settings/personal-access-tokens/new and create a **fine-grained token**:
- Repository access: **Only select repositories → dockermgr-web**
- Permissions: **Contents → Read-only** (nothing else)
- Expiration: up to you. Servers need it again on each `nebula deploy`, so note the date.

---

## 4. Point nebula at dockermgr-web

On a server, in `/etc/nebula/nebula.conf` (or answer the wizard's questions):

```bash
DOCKERMGR_WEB_REPO="https://github.com/<you>/dockermgr-web.git"
DOCKERMGR_WEB_REF="main"
DOCKERMGR_WEB_TOKEN=""        # the token from 3e, only if the repo is private
```

Then run `nebula deploy --only dockermgr`. The token is passed to git per command and never
written to the clone's `.git/config`.

---

## 5. Day to day

| You want to… | Do this |
|---|---|
| Work on nebula from comet too | `gh repo clone <you>/nebula ~/projects/nebula` |
| Ship a nebula change | commit + `git push` → on each server: `nebula update` |
| Ship a dockermgr-web change | commit + `git push` on comet → on each server: `nebula deploy --only dockermgr` |
| Build a new server | `curl -fsSL https://nebula.netecho.ca/deploy.sh \| sh` |
| Reuse one config for many servers | keep a `nebula.conf` somewhere private (not in the public repo), then `… \| sh -s -- --config /path/or/url` |
