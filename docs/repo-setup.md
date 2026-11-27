# Setting up the nebula and dockermgr-web repos

You end up with two GitHub repos. Fresh servers pull both:

```
GitHub
├── NetEchoCA/nebula          PUBLIC   served at https://nebula.netecho.ca (GitHub Pages)
└── NetEchoCA/dockermgr-web   public or private (private needs a read-only token in nebula.conf)

Regulus (this desktop) ── push ──► nebula
comet (laptop)         ── push ──► dockermgr-web   (and can clone nebula too)
new server             ── curl deploy.sh | sh ──► clones nebula, which clones dockermgr-web
```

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

You can use the private `<id>+NetEchoCA@users.noreply.github.com` address shown at
https://github.com/settings/emails.

---

## 2. nebula (on Regulus)

```bash
cd ~/projects/nebula
git branch -m master main                     # deploy.sh and GitHub Pages use "main"
gh repo create NetEchoCA/nebula --public --source . --remote origin --push
```

The repo **must be public**. Fresh servers clone it without logging in, and GitHub Pages is
free only for public repos. Never commit a real `nebula.conf` or `secrets.env`; `.gitignore`
already blocks those names.

### Turn on GitHub Pages

Either use the web UI: **Settings → Pages →** Source "Deploy from a branch", `main`, `/ (root)`, then custom domain
`nebula.netecho.ca`.

Or use the CLI:

```bash
gh api -X POST repos/NetEchoCA/nebula/pages -f 'source[branch]=main' -f 'source[path]=/'
gh api -X PUT  repos/NetEchoCA/nebula/pages -f cname=nebula.netecho.ca
```

### Cloudflare DNS

In the Cloudflare dashboard, open **netecho.ca → DNS → Records → Add record**:

| Type | Name | Target | Proxy status |
|---|---|---|---|
| CNAME | `nebula` | `NetEchoCA.github.io` | **DNS only** (grey cloud) |

Leave it grey so GitHub can issue the HTTPS certificate. That takes a few minutes to an hour. When
**Settings → Pages** shows the certificate, tick **Enforce HTTPS**. You can switch the record to
Proxied later if you like; if you do, set SSL/TLS mode to **Full**.

Check it:

```bash
dig +short nebula.netecho.ca                       # → NetEchoCA.github.io + GitHub IPs
curl -fsSL https://nebula.netecho.ca/deploy.sh | head -5
```

---

## 3. dockermgr-web

Done: it lives at https://github.com/NetEchoCA/dockermgr-web (public), and nebula installs it by default:

```bash
DOCKERMGR_WEB="yes"
DOCKERMGR_WEB_REPO="https://github.com/NetEchoCA/dockermgr-web.git"
DOCKERMGR_WEB_REF="main"     # or a tag such as v2.5.0 to pin a version
```

Nebula clones it to `/opt/nebula/dockermgr-web-src` and writes `/etc/nebula/dockermgr-web.conf`:
the managed user is `ADMIN_USER`, the apps folder is `DOCKER_ROOT`, and the port is 5050. It then runs
`install.sh --deployment … --keep-login …` with your app login already hashed, so nothing prompts.
On later deploys it runs `upgrade.sh` only when the repo's `VERSION` changed.

If you ever make the repo private, add a fine-grained read-only token as `DOCKERMGR_WEB_TOKEN`:
https://github.com/settings/personal-access-tokens/new, only that repo, **Contents → Read-only**.

---

## 4. Day to day

| You want to… | Do this |
|---|---|
| Work on nebula from comet too | `gh repo clone NetEchoCA/nebula ~/projects/nebula` |
| Ship a nebula change | commit + `git push` → on each server: `nebula update` |
| Ship a dockermgr-web change | commit + `git push` on comet → on each server: `nebula deploy --only dockermgr` |
| Build a new server | `curl -fsSL https://nebula.netecho.ca/deploy.sh \| sh` |
| Reuse one config for many servers | keep a `nebula.conf` somewhere private (not in the public repo), then `… \| sh -s -- --config /path/or/url` |
