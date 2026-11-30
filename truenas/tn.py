#!/usr/bin/env python3
"""nebula-tn – set up a TrueNAS server the nebula way (the runbook is truenas.md).

Runs ON the TrueNAS server as its admin user (a member of builtin_administrators):
TrueNAS's middleware gives that user full admin rights over its local socket, so
nothing here needs sudo. App configuration (API keys, download clients, Plex, Homepage,
NPM + certificates, doctor) is nebula's own engine, lib/nebula.py, with PLATFORM=truenas.

    tn.py admin-add NAME [POOL] --key=FILE   the admin nebula works as (home on POOL, SSH key)
    tn.py bootstrap POOL                  first run: put nebula in /mnt/POOL/nebula (+ nebula-tn)
    nebula-tn facts                       what's on this server (JSON, read-only)
    nebula-tn plan                        what `apply` would create or change (read-only)
    nebula-tn apply [--only s1,s2] [--yes]
        steps: docker datasets shares snapshots ui preseed apps wire tailscale doctor
    nebula-tn render APP                  the compose file nebula-tn installs for APP
    nebula-tn pool-create NAME LAYOUT DISK... --yes   (LAYOUT: stripe mirror raidz1 raidz2)
    nebula-tn user-add NAME               SMB user for family / friends (asks a password)
    nebula-tn login                       the app login and NPM's login (typed, hidden passwords)
    nebula-tn downloads                   usenet server + NZBgeek API key (typed by the owner)
    nebula-tn ts-login                    the Tailscale login link; waits until the server is in
    nebula-tn secret KEY                  store a secret typed at a hidden prompt
    nebula-tn retire-truenas-admin        lock truenas_admin once the new admin works
    nebula-tn up|down|restart APP         start / stop an app
    nebula-tn doctor | wire [app] | plex-login | homepage | summary | secrets
                                          nebula's engine, as on a Debian server

Layout (the defaults – see truenas.md):
    /mnt/<APPS_POOL>/<app>/config         each app's own dataset (owner PUID:PGID)
    /mnt/<APPS_POOL>/nebula/              nebula.conf, secrets.env, state/, src/ (mode 700)
    /mnt/<DATA_POOL>/media                movies/ tv/ downloads/ … mounted as /data in every app
"""
from __future__ import annotations

import getpass
import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent          # the nebula repo copy
HOME = Path(os.environ.get("NEBULA_HOME") or SRC.parent)  # /mnt/<APPS_POOL>/nebula
CONF = Path(os.environ.get("NEBULA_CONF") or HOME / "nebula.conf")
TEST = os.environ.get("NEBULA_TEST") == "1"            # tests: fake midclt, no prompts

STEPS = ["docker", "datasets", "shares", "snapshots", "ui", "preseed", "apps", "wire", "tailscale", "doctor"]
# Apps that keep their own network: several containers that talk to each other by name
BRIDGED = {"immich", "npm"}    # npm: its own API listens on 3000 inside – Homepage's port
# TrueNAS-only apps (no stack/compose.<app>.yml)
EXTRA_APPS = ["tailscale"]
PERMS_APP = "775"


def say(msg: str) -> None:
    print(f"\033[1;34m•\033[0m {msg}", flush=True)


def good(msg: str) -> None:
    print(f"\033[1;32m✓\033[0m {msg}", flush=True)


def bad(msg: str) -> None:
    print(f"\033[1;33m! {msg}\033[0m", file=sys.stderr, flush=True)


def die(msg: str) -> None:
    print(f"\033[1;31m✗ {msg}\033[0m", file=sys.stderr, flush=True)
    sys.exit(1)


def truthy(v) -> bool:
    return str(v).strip().lower() in {"1", "y", "yes", "true", "on"}


# --------------------------------------------------------------------------- settings
def read_conf(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if not m:
            continue
        try:
            parts = shlex.split(m.group(2), comments=True)
            out[m.group(1)] = parts[0] if parts else ""
        except ValueError:
            out[m.group(1)] = m.group(2)
    return out


def conf_set(key: str, value: str) -> None:
    lines = CONF.read_text().splitlines() if CONF.exists() else []
    new = f"{key}={shlex.quote(value)}"
    for i, line in enumerate(lines):
        if re.match(rf"^\s*{key}=", line):
            lines[i] = new
            break
    else:
        lines.append(new)
    fd = os.open(CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("\n".join(lines) + "\n")


C: dict[str, str] = {}


def c(key: str, default: str = "") -> str:
    v = C.get(key)
    return default if v is None or v == "" else v


def apps() -> list[str]:
    return c("APPS").split()


def on(app: str) -> bool:
    return app in apps()


def apps_pool() -> str:
    return c("APPS_POOL", "AppData")


def data_pool() -> str:
    return c("DATA_POOL", "Storage")


def app_root(app: str) -> Path:
    return Path("/mnt") / apps_pool() / app


def media_folders() -> list[str]:
    """Top-level folders of the media dataset (or the datasets, MEDIA_LAYOUT=separate)."""
    names = [c("LIB_MOVIES", "movies"), c("LIB_TV", "tv")]
    if on("lidarr"):
        names.append(c("LIB_MUSIC", "music"))
    names.append("downloads")
    return names


def media_mounts() -> list[str]:
    """How the media shows up in every app: always /data/<folder>, so the paths nebula
    configures are the same on either layout (only the separate one can't hardlink)."""
    if c("MEDIA_LAYOUT", "single") == "separate":
        return [f"/mnt/{data_pool()}/{n}:/data/{n}" for n in media_folders()]
    return [f"/mnt/{data_pool()}/{c('MEDIA_DATASET', 'media')}:/data"]


def derived_env() -> dict[str, str]:
    """What nebula's engine expects in its environment, from nebula.conf + this server."""
    f = facts_basic()
    uid, gid = owner_ids()
    single = c("MEDIA_LAYOUT", "single") != "separate"
    env = {
        "PLATFORM": "truenas",
        "NEBULA_HOME": str(HOME),
        "NEBULA_CONF": str(CONF),
        "NEBULA_SECRETS": str(HOME / "secrets.env"),
        "NEBULA_STATE": str(HOME / "state"),
        "STACK_DIR": f"/mnt/{apps_pool()}",
        "DOCKER_ROOT": f"/mnt/{apps_pool()}",
        "MEDIA_ROOT": f"/mnt/{data_pool()}/{c('MEDIA_DATASET', 'media')}" if single else f"/mnt/{data_pool()}",
        "PHOTOS_ROOT": f"/mnt/{data_pool()}/{c('PHOTOS_DATASET', 'photos')}",
        "LIB_MOVIES": c("LIB_MOVIES", "movies"),
        "LIB_TV": c("LIB_TV", "tv"),
        "LIB_MUSIC": c("LIB_MUSIC", "music"),
        "DL_USENET": c("DL_USENET", "downloads/usenet"),
        "DL_TORRENTS": c("DL_TORRENTS", "downloads/torrents"),
        "HOST_IP": c("HOST_IP") or f.get("ip", "127.0.0.1"),
        "HOST_NAME": f.get("hostname", "truenas"),
        "HOST_FQDN": f.get("hostname", "truenas"),
        "TZ": c("TIMEZONE") or f.get("timezone", "Etc/UTC"),
        "PUID": str(uid),
        "PGID": str(gid),
        "NAS_SHARES": "",
        "ADOPTED": "no",
        "DOCKERMGR_WEB": "no",
    }
    if c("DOMAIN") == "" and c("SERVER_LABEL"):
        env["DOMAIN"] = f"{c('SERVER_LABEL')}.{c('BASE_DOMAIN', 'netecho.ca')}"
    return env


def load() -> None:
    global C
    if not CONF.exists():
        die(f"No settings yet: {CONF} (the runbook writes it after the interview)")
    C = read_conf(CONF)
    for k, v in read_conf(HOME / "secrets.env").items():   # tokens typed with `nebula-tn secret`
        os.environ.setdefault(k, v)
    os.environ.update({k: v for k, v in C.items()})
    os.environ.update(derived_env())


_ENGINE = None


def engine():
    """nebula's engine, imported with this server's settings in the environment."""
    global _ENGINE
    if _ENGINE is None:
        spec = importlib.util.spec_from_file_location("nebula", SRC / "lib" / "nebula.py")
        _ENGINE = importlib.util.module_from_spec(spec)
        sys.modules["nebula"] = _ENGINE
        spec.loader.exec_module(_ENGINE)
    return _ENGINE


def run_engine(*args: str) -> int:
    return subprocess.run([sys.executable, str(SRC / "lib" / "nebula.py"), *args]).returncode


# --------------------------------------------------------------------------- middleware
class MW:
    """TrueNAS middleware client. Uses truenas_api_client in-process (nothing on the
    command line, so passwords never show up in `ps`), or midclt as a fallback."""

    def __init__(self):
        self.client = None
        if not TEST:
            try:
                from truenas_api_client import Client  # type: ignore
                self.client = Client()
            except Exception:
                self.client = None

    def call(self, method: str, *params, job: bool = False):
        if self.client is not None:
            return self.client.call(method, *params, job=job)
        cmd = [os.environ.get("MIDCLT", "midclt"), "call", *(["-j"] if job else []), method,
               *(json.dumps(p) for p in params)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{method}: {(r.stderr or r.stdout).strip()[-400:]}")
        out = r.stdout.strip().splitlines()
        try:
            return json.loads(out[-1]) if out else None
        except ValueError:
            return out[-1]


_MW = None


def mw() -> MW:
    global _MW
    if _MW is None:
        _MW = MW()
    return _MW


def q(method: str, filters=None, **opts):
    return mw().call(method, filters or [], opts) if (filters or opts) else mw().call(method)


# --------------------------------------------------------------------------- facts
_FACTS: dict = {}


def facts_basic() -> dict:
    if _FACTS:
        return _FACTS
    info = mw().call("system.info")
    net = mw().call("network.configuration.config")
    gen = mw().call("system.general.config")
    ip = gw = ""
    try:
        r = subprocess.run(["ip", "-4", "route", "get", "1.1.1.1"], capture_output=True, text=True)
        m = re.search(r"\bsrc (\S+)", r.stdout)
        ip = m.group(1) if m else ""
        g = re.search(r"\bvia (\S+)", r.stdout)
        gw = g.group(1) if g else ""
    except FileNotFoundError:
        pass
    _FACTS.update({"version": info.get("version"), "hostname": net.get("hostname") or info.get("hostname"),
                   "timezone": gen.get("timezone"), "ip": ip, "gateway": net.get("ipv4gateway") or gw,
                   "ui_port": gen.get("ui_port"), "ui_httpsport": gen.get("ui_httpsport")})
    return _FACTS


def owner_ids() -> tuple[int, int]:
    """The apps run as APPS_USER (default: the admin running this) – its uid and gid."""
    name = c("APPS_USER") or getpass.getuser()
    rows = mw().call("user.query", [["username", "=", name]], {"select": ["uid", "group"]})
    if not rows:
        die(f"No user '{name}' on this server (APPS_USER)")
    return int(rows[0]["uid"]), int(rows[0]["group"]["bsdgrp_gid"])


def cmd_facts() -> int:
    f = dict(facts_basic())
    f["pools"] = [{"name": p["name"], "status": p["status"], "healthy": p["healthy"],
                   "size_gb": round((p.get("size") or 0) / 1e9), "free_gb": round((p.get("free") or 0) / 1e9),
                   "disks": [d.get("disk") for v in (p.get("topology") or {}).get("data", [])
                             for d in ([v] if v.get("type") == "DISK" else v.get("children", []))]}
                  for p in mw().call("pool.query")]
    unused = mw().call("disk.details", {}).get("unused", [])
    f["unused_disks"] = [{"name": d["name"], "size_gb": round(d["size"] / 1e9), "serial": d.get("serial"),
                          "type": d.get("type"), "model": d.get("model")} for d in unused]
    f["docker_pool"] = mw().call("docker.config").get("pool")
    admins = mw().call("group.query", [["group", "=", "builtin_administrators"]], {"select": ["id"]})
    admin_id = admins[0]["id"] if admins else None
    f["users"] = [{"username": u["username"], "uid": u["uid"], "admin": admin_id in (u.get("groups") or [])}
                  for u in mw().call("user.query", [["builtin", "=", False]], {"select": ["username", "uid", "groups"]})]
    f["apps"] = [{"name": a["name"], "state": a["state"]} for a in mw().call("app.query", [], {"select": ["name", "state"]})]
    f["smb_shares"] = [s["name"] for s in mw().call("sharing.smb.query")]
    f["gpu"] = sorted(p.name for p in Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").exists() else []
    print(json.dumps(f, indent=1))
    return 0


# --------------------------------------------------------------------------- what to build
def wanted_datasets() -> list[dict]:
    """(dataset, kind, owner) – kind: app (posix, 775) | media (SMB/nfsv4 ACL) | nebula (700)."""
    ap, dp = apps_pool(), data_pool()
    out = [{"name": f"{ap}/nebula", "kind": "nebula"}]
    for app in ordered_apps():
        out.append({"name": f"{ap}/{app}", "kind": "app"})
        if app == "immich":
            out += [{"name": f"{ap}/immich/postgres", "kind": "app"}, {"name": f"{ap}/immich/model-cache", "kind": "app"}]
    if any(on(a) for a in ("sonarr", "radarr", "lidarr", "plex", "jellyfin", "sabnzbd", "qbittorrent", "bazarr")):
        if c("MEDIA_LAYOUT", "single") == "separate":
            out += [{"name": f"{dp}/{n}", "kind": "media", "share": n} for n in media_folders()]
        else:
            out.append({"name": f"{dp}/{c('MEDIA_DATASET', 'media')}", "kind": "media",
                        "share": c("MEDIA_SHARE", c("MEDIA_DATASET", "media"))})
    if on("immich"):
        out.append({"name": f"{dp}/{c('PHOTOS_DATASET', 'photos')}", "kind": "media",
                    "share": c("PHOTOS_SHARE", "") or None})
    if truthy(c("BACKUP_SHARE", "yes")):
        out.append({"name": f"{dp}/{c('BACKUP_DATASET', 'backup')}", "kind": "media", "share": "backup"})
    return out


def media_subfolders(ds: dict) -> list[str]:
    """Folders created inside a media dataset (relative)."""
    base = ds["name"].split("/", 1)[1]
    dl = [c(k, d) for app, k, d in (("sabnzbd", "DL_USENET", "downloads/usenet"),
                                    ("qbittorrent", "DL_TORRENTS", "downloads/torrents")) if on(app)]
    cats = ["tv", "movies"] + (["music"] if on("lidarr") else [])
    # the apps' download categories (SABnzbd: finished ones in complete/<category>)
    dl = [f"{d}/complete/{cat}" if "usenet" in d else f"{d}/{cat}" for d in dl for cat in cats] + \
         [f"{d}/incomplete" for d in dl if "usenet" in d]
    if c("MEDIA_LAYOUT", "single") == "separate":       # /data/downloads is its own dataset
        return [d.split("/", 1)[1] for d in dl if d.startswith("downloads/")] if base == "downloads" else []
    if base != c("MEDIA_DATASET", "media"):
        return []
    return [f for f in media_folders() if f != "downloads"] + dl


def nfs4_acl(uid: int, gid: int) -> list[dict]:
    """nova's ACL on its media datasets: owner + group full/modify, admins full, users modify."""
    inh = {"BASIC": "INHERIT"}
    acl = [{"tag": "owner@", "id": -1, "type": "ALLOW", "perms": {"BASIC": "FULL_CONTROL"}, "flags": inh},
           {"tag": "group@", "id": -1, "type": "ALLOW", "perms": {"BASIC": "MODIFY"}, "flags": inh}]
    for name, perm in (("builtin_administrators", "FULL_CONTROL"), ("builtin_users", "MODIFY")):
        rows = mw().call("group.query", [["group", "=", name]], {"select": ["gid"]})
        if rows:
            acl.append({"tag": "GROUP", "id": rows[0]["gid"], "type": "ALLOW", "perms": {"BASIC": perm}, "flags": inh})
    return acl


# --------------------------------------------------------------------------- compose rendering
_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def template(app: str) -> Path:
    for p in (SRC / "truenas" / "apps" / f"{app}.yml", SRC / "stack" / f"compose.{app}.yml"):
        if p.exists():
            return p
    die(f"No compose template for {app}")


def render_compose(app: str, values: dict[str, str]) -> str:
    """nebula's compose file for APP, made into a TrueNAS custom app:
    full paths instead of ./ (the app's dataset), the media as /data, host networking
    (each TrueNAS app is its own Compose project, so apps reach each other at the
    server's IP), the GPU for Plex/Jellyfin, and code-server seeing each app's folder."""
    lines = template(app).read_text().splitlines()
    host = app not in BRIDGED
    dri = sorted(Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").exists() else []
    out: list[str] = []
    skip_from = None
    for raw in lines:
        stripped = raw.strip()
        ind = len(raw) - len(raw.lstrip())
        if stripped.startswith("#"):
            continue
        if skip_from is not None:
            if stripped and ind <= skip_from:
                skip_from = None
            else:
                continue
        if host and stripped == "ports:":
            skip_from = ind
            continue
        if host and stripped.startswith("network_mode:"):
            continue
        if stripped == "- ${MEDIA_ROOT}:/data":
            out += [f"{' ' * ind}- {m}" for m in media_mounts()]
            continue
        if app == "code-server" and stripped.startswith("- ${DOCKER_ROOT}"):
            if stripped.endswith(":/config/workspace/apps"):   # each app's folder, not nebula's own
                out += [f"{' ' * ind}- {app_root(a)}:/config/workspace/apps/{a}" for a in apps() if a != "code-server"]
                continue
        m = re.match(r"^(\s*- )\./(.*)$", raw)
        if m:
            raw = f"{m.group(1)}{app_root(app)}/{m.group(2)}"
        out.append(raw)
        if host and stripped.startswith("restart:") and ind == 4:
            out.append(" " * ind + "network_mode: host")
            if app in ("plex", "jellyfin") and dri:
                out.append(" " * ind + "devices:")
                out.append(" " * ind + "  - /dev/dri:/dev/dri")
                out.append(" " * ind + "group_add:")
                out.append(" " * ind + f"  - \"{dri[0].stat().st_gid}\"")
    text = "\n".join(out) + "\n"
    return _VAR.sub(lambda mt: str(values.get(mt.group(1)) or mt.group(2) or ""), text)


def compose_values() -> dict[str, str]:
    n = engine()
    vals = n.compose_env()
    vals.update({k: v for k, v in os.environ.items() if k.startswith("TS_")})
    vals["TS_HOSTNAME"] = (c("SERVER_HOSTNAME") or facts_basic().get("hostname") or "truenas").lower()
    vals["TS_ROUTES"] = c("TS_ADVERTISE_ROUTES")
    vals["TS_AUTHKEY"] = n.S.get("TS_AUTHKEY") or c("TS_AUTHKEY")
    return vals


# --------------------------------------------------------------------------- plan
def datasets_now() -> set[str]:
    if TEST:
        return set(json.loads(os.environ.get("FAKE_DATASETS", "[]")))
    r = subprocess.run(["zfs", "list", "-H", "-o", "name"], capture_output=True, text=True)
    return set(r.stdout.split())


def plan_items() -> list[tuple[str, str]]:
    """(step, description) for everything apply would do – nothing changes here."""
    items: list[tuple[str, str]] = []
    f = facts_basic()
    dc = mw().call("docker.config")
    if dc.get("pool") != apps_pool():
        items.append(("docker", f"Apps run from pool {apps_pool()} (now: {dc.get('pool') or 'not set'})"))
    have = datasets_now()
    uid, gid = owner_ids()
    for ds in wanted_datasets():
        verb = "keep" if ds["name"] in have else "create"
        owner = "700 admin" if ds["kind"] == "nebula" else (f"{PERMS_APP} {uid}:{gid}" if ds["kind"] == "app" else f"SMB dataset, ACL owner {uid}:{gid}")
        sub = media_subfolders(ds) if ds["kind"] == "media" else []
        items.append(("datasets", f"{verb} {ds['name']} ({owner})" + (f", folders: {' '.join(sub)}" if sub else "")))
    shares = {s["name"] for s in mw().call("sharing.smb.query")}
    for ds in wanted_datasets():
        if ds.get("share") and ds["share"] not in shares:
            items.append(("shares", f"SMB share '{ds['share']}' -> /mnt/{ds['name']}"))
    if truthy(c("APP_SNAPSHOTS", "yes")):
        items.append(("snapshots", f"Daily 03:00 snapshot of {apps_pool()} (recursive), kept {c('APP_SNAPSHOT_DAYS', '14')} days"))
    if c("SERVER_HOSTNAME") and c("SERVER_HOSTNAME") != f.get("hostname"):
        items.append(("ui", f"Hostname {c('SERVER_HOSTNAME')} (now {f.get('hostname')})"))
    if c("TIMEZONE") and c("TIMEZONE") != f.get("timezone"):
        items.append(("ui", f"Timezone {c('TIMEZONE')} (now {f.get('timezone')})"))
    if on("npm") and ({f.get("ui_port"), f.get("ui_httpsport")} & {80, 443}):
        items.append(("ui", f"Move the TrueNAS web UI to {c('UI_PORT', '9080')}/{c('UI_HTTPS_PORT', '9443')} "
                            f"(NPM needs 80/443) – new address http://{f.get('ip')}:{c('UI_PORT', '9080')}"))
    installed = {a["name"] for a in mw().call("app.query", [], {"select": ["name"]})}
    for app in ordered_apps():
        items.append(("apps", f"{'update' if app in installed else 'install'} app {app}" +
                      (" (own network)" if app in BRIDGED else " (host network)")))
    return items


def ordered_apps() -> list[str]:
    order = ["tailscale", "npm", "homepage", "qbittorrent", "sabnzbd", "prowlarr", "sonarr", "radarr", "lidarr",
             "bazarr", "plex", "jellyfin", "tautulli", "seerr", "immich", "code-server"]
    want = [a for a in apps()]
    if truthy(c("TAILSCALE", "no")) and "tailscale" not in want:
        want.insert(0, "tailscale")
    return [a for a in order if a in want] + [a for a in want if a not in order]


def cmd_plan() -> int:
    last = None
    for step, text in plan_items():
        if step != last:
            print(f"\n\033[1m{step}\033[0m")
            last = step
        print(f"  - {text}")
    print()
    return 0


# --------------------------------------------------------------------------- steps
def step_docker() -> None:
    dc = mw().call("docker.config")
    if dc.get("pool") == apps_pool():
        return good(f"Apps pool: {apps_pool()}")
    say(f"Setting the apps pool to {apps_pool()} (first time takes a minute)...")
    mw().call("docker.update", {"pool": apps_pool()}, job=True)
    good(f"Apps pool: {apps_pool()}")


def step_datasets() -> None:
    have = datasets_now()
    uid, gid = owner_ids()
    me = os.getuid()
    for ds in wanted_datasets():
        name, kind = ds["name"], ds["kind"]
        path = f"/mnt/{name}"
        if name not in have:
            spec = {"name": name, "create_ancestors": True}
            spec["share_type"] = "SMB" if kind == "media" else "GENERIC"
            mw().call("pool.dataset.create", spec)
            good(f"Created {name}")
        if kind == "nebula":
            mw().call("filesystem.setperm", {"path": path, "uid": me, "gid": os.getgid(), "mode": "700"}, job=True)
        elif kind == "app":
            mw().call("filesystem.setperm", {"path": path, "uid": uid, "gid": gid, "mode": PERMS_APP}, job=True)
        else:
            for sub in media_subfolders(ds):
                Path(path, sub).mkdir(parents=True, exist_ok=True)
            mw().call("filesystem.setacl", {"path": path, "dacl": nfs4_acl(uid, gid), "uid": uid, "gid": gid,
                                            "acltype": "NFS4", "options": {"recursive": True, "traverse": False}}, job=True)
    good("Datasets and permissions in place")


def step_shares() -> None:
    shares = {s["name"] for s in mw().call("sharing.smb.query")}
    wanted = [ds for ds in wanted_datasets() if ds.get("share")]
    for ds in wanted:
        if ds["share"] in shares:
            continue
        mw().call("sharing.smb.create", {"name": ds["share"], "path": f"/mnt/{ds['name']}", "purpose": "DEFAULT_SHARE"})
        good(f"SMB share '{ds['share']}'")
    if wanted:
        svc = mw().call("service.query", [["service", "=", "cifs"]])[0]
        if not svc.get("enable"):
            mw().call("service.update", svc["id"], {"enable": True})
        if svc.get("state") != "RUNNING":
            mw().call("service.control", "START", "cifs", {"silent": False}, job=True)
        good("SMB service on")


def step_snapshots() -> None:
    if not truthy(c("APP_SNAPSHOTS", "yes")):
        return
    tasks = mw().call("pool.snapshottask.query", [["dataset", "=", apps_pool()]])
    if tasks:
        return good(f"Snapshot task for {apps_pool()} already there")
    mw().call("pool.snapshottask.create", {
        "dataset": apps_pool(), "recursive": True, "exclude": [f"{apps_pool()}/ix-apps"],
        "lifetime_value": int(c("APP_SNAPSHOT_DAYS", "14")), "lifetime_unit": "DAY",
        "naming_schema": "nebula-%Y-%m-%d_%H-%M", "allow_empty": False,
        "schedule": {"minute": "0", "hour": "3", "dom": "*", "month": "*", "dow": "*"}})
    good(f"Daily snapshots of {apps_pool()}, kept {c('APP_SNAPSHOT_DAYS', '14')} days")


def step_ui() -> None:
    """System settings: the timezone, and with NPM the web UI moved off 80/443."""
    f = facts_basic()
    host = c("SERVER_HOSTNAME")
    if host and host != f.get("hostname"):
        mw().call("network.configuration.update", {"hostname": host})
        f["hostname"] = host
        good(f"Hostname {host}")
    tz = c("TIMEZONE")
    if tz and tz != f.get("timezone"):
        mw().call("system.general.update", {"timezone": tz})
        good(f"Timezone {tz}")
    if not on("npm"):
        return
    if not ({f.get("ui_port"), f.get("ui_httpsport")} & {80, 443}):
        return good(f"TrueNAS web UI on {f.get('ui_port')}/{f.get('ui_httpsport')}")
    port, sport = int(c("UI_PORT", "9080")), int(c("UI_HTTPS_PORT", "9443"))
    say(f"Moving the TrueNAS web UI to {port}/{sport} so NPM can have 80/443...")
    mw().call("system.general.update", {"ui_port": port, "ui_httpsport": sport, "ui_httpsredirect": False})
    try:
        mw().call("system.general.ui_restart", 3)
    except Exception:
        pass
    good(f"TrueNAS web UI now at http://{f.get('ip')}:{port}")


def step_preseed() -> None:
    rc = run_engine("secrets") or run_engine("preseed")
    if rc:
        die("Preparing the app settings failed (see above)")


def app_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def step_apps(only_apps: list[str] | None = None) -> None:
    state = HOME / "state" / "truenas-apps.json"
    seen = json.loads(state.read_text()) if state.exists() else {}
    vals = compose_values()
    installed = {a["name"]: a for a in mw().call("app.query", [], {"select": ["name", "state"]})}
    for app in ordered_apps():
        if only_apps and app not in only_apps:
            continue
        text = render_compose(app, vals)
        h = app_hash(text)
        if app in installed:
            if seen.get(app) == h:
                if installed[app].get("state") != "RUNNING":     # e.g. stopped after a port clash
                    say(f"Starting {app}...")
                    try:
                        mw().call("app.start", app, job=True)
                    except Exception as e:
                        bad(f"{app}: couldn't start ({e})")
                    wait_app(app)
                continue
            say(f"Updating {app}...")
            mw().call("app.update", app, {"custom_compose_config_string": text}, job=True)
        else:
            say(f"Installing {app}...")
            mw().call("app.create", {"app_name": app, "custom_app": True, "custom_compose_config_string": text}, job=True)
        seen[app] = h
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(seen, indent=1))
        wait_app(app)


def wait_app(app: str, timeout: int = 600) -> bool:
    deadline = time.time() + timeout
    st = ""
    retried = False
    while time.time() < deadline:
        rows = mw().call("app.query", [["name", "=", app]], {"select": ["state"]})
        st = rows[0]["state"] if rows else ""
        if st == "RUNNING":
            good(f"{app} running")
            return True
        if st in ("CRASHED", "STOPPED"):
            if retried or TEST:
                break
            # host networking: right after an update the old container can still hold the
            # port for a moment, so the new one exits – one more start fixes that
            retried = True
            try:
                mw().call("app.start", app, job=True)
            except Exception:
                break
        time.sleep(0 if TEST else 5)
    bad(f"{app}: {st or 'missing'} – look at it in TrueNAS > Apps > {app} > Logs")
    return False


def step_wire() -> None:
    run_engine("wire")


def step_tailscale() -> None:
    """With TS_API_KEY: key expiry off and the subnet route approved (the checklist)."""
    if not truthy(c("TAILSCALE", "no")):
        return
    n = engine()
    key = n.S.get("TS_API_KEY")
    if not key:
        return bad("No TS_API_KEY – do the Tailscale checklist in the admin console (truenas.md)")
    name = (c("SERVER_HOSTNAME") or facts_basic().get("hostname") or "").lower()
    st, body = ts_api("GET", "/tailnet/-/devices?fields=all", key)
    dev = next((d for d in (body or {}).get("devices", []) if d.get("hostname", "").lower() == name
                or d.get("name", "").split(".")[0].lower() == name), None)
    if not dev:
        return bad(f"Tailscale: no device named {name} on this tailnet yet")
    if not dev.get("keyExpiryDisabled"):
        ts_api("POST", f"/device/{dev['id']}/key", key, {"keyExpiryDisabled": True})
        good("Tailscale: key expiry turned off")
    routes = [r for r in c("TS_ADVERTISE_ROUTES").split(",") if r]
    if routes:
        st, body = ts_api("POST", f"/device/{dev['id']}/routes", key, {"routes": routes})
        (good if st == 200 else bad)(f"Tailscale: route {','.join(routes)} " + ("approved" if st == 200 else f"not approved ({st})"))


def ts_api(method: str, path: str, key: str, body=None):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(f"https://api.tailscale.com/api/v2{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        return e.code, {}
    except OSError:
        return 0, {}


def ts_authkey_from_api() -> None:
    """Make a one-time, pre-approved auth key for this server (needs TS_API_KEY)."""
    n = engine()
    if n.S.get("TS_AUTHKEY") or not n.S.get("TS_API_KEY"):
        return
    st, body = ts_api("POST", "/tailnet/-/keys", n.S.get("TS_API_KEY"), {
        "capabilities": {"devices": {"create": {"reusable": False, "ephemeral": False, "preauthorized": True}}},
        "expirySeconds": 3600, "description": "nebula-tn"})
    if st == 200 and body.get("key"):
        n.S.set("TS_AUTHKEY", body["key"])
        good("Tailscale: made a one-time auth key for this server")
    else:
        bad(f"Tailscale: couldn't make an auth key ({st}) – nebula-tn secret TS_AUTHKEY")


def cmd_apply(only: list[str], yes: bool) -> int:
    steps = [s for s in STEPS if not only or s in only]
    if not yes and not TEST:
        cmd_plan()
        if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 0
    for s in steps:
        print(f"\n\033[1;35m== {s}\033[0m", flush=True)
        if s == "docker":
            step_docker()
        elif s == "datasets":
            step_datasets()
        elif s == "shares":
            step_shares()
        elif s == "snapshots":
            step_snapshots()
        elif s == "ui":
            step_ui()
        elif s == "preseed":
            step_preseed()
        elif s == "apps":
            if truthy(c("TAILSCALE", "no")):
                ts_authkey_from_api()
            step_apps()
        elif s == "wire":
            step_wire()
        elif s == "tailscale":
            step_tailscale()
        elif s == "doctor":
            run_engine("doctor")
    return 0


# --------------------------------------------------------------------------- small commands
def cmd_pool_create(name: str, layout: str, disks: list[str], yes: bool) -> int:
    layout = layout.upper()
    if layout not in ("STRIPE", "MIRROR", "RAIDZ1", "RAIDZ2", "RAIDZ3"):
        die("LAYOUT: stripe mirror raidz1 raidz2 raidz3")
    unused = {d["name"] for d in mw().call("disk.details", {}).get("unused", [])}
    missing = [d for d in disks if d not in unused]
    if missing:
        die(f"Not unused disks: {' '.join(missing)} (nebula-tn facts lists them)")
    if not yes:
        die(f"This ERASES {' '.join(disks)} – add --yes once you're sure")
    say(f"Creating pool {name} ({layout.lower()} of {' '.join(disks)})...")
    mw().call("pool.create", {"name": name, "topology": {"data": [{"type": layout, "disks": disks}]}}, job=True)
    good(f"Pool {name} created")
    return 0


def cmd_user_add(name: str) -> int:
    if mw().call("user.query", [["username", "=", name]]):
        return good(f"{name} already exists") or 0
    pw = getpass.getpass(f"Password for {name} (typed, not shown): ")
    if not pw or pw != getpass.getpass("Again: "):
        die("Passwords didn't match")
    users = mw().call("group.query", [["group", "=", "builtin_users"]], {"select": ["id"]})
    mw().call("user.create", {"username": name, "full_name": name, "password": pw, "group_create": True,
                              "smb": True, "groups": [users[0]["id"]] if users else []})
    good(f"User {name} can now use the SMB shares")
    return 0


def cmd_admin_add(name: str, pool: str, pubkey_file: str | None) -> int:
    """The admin user nebula works as (e.g. alex): home on the apps pool (a dataset, like
    netecho's on nova), member of builtin_administrators, the laptop's SSH key, key-only
    SSH. A fresh TrueNAS has no pool for a home folder, so this runs as truenas_admin
    once the pools exist. The password is typed at a hidden prompt (for the web UI)."""
    if mw().call("user.query", [["username", "=", name]]):
        return good(f"{name} already exists") or 0
    home = f"/mnt/{pool}/{name}"
    if f"{pool}/{name}" not in datasets_now():
        mw().call("pool.dataset.create", {"name": f"{pool}/{name}", "share_type": "GENERIC"})
    key = Path(pubkey_file).read_text().strip() if pubkey_file else ""
    pw = "" if TEST else getpass.getpass(f"Web UI password for {name} (typed, not shown): ")
    if not TEST and (not pw or pw != getpass.getpass("Again: ")):
        die("Passwords didn't match")
    admins = mw().call("group.query", [["group", "=", "builtin_administrators"]], {"select": ["id"]})
    spec = {"username": name, "full_name": name, "password": pw or None, "password_disabled": not pw,
            "group_create": True, "home": home, "home_create": False, "home_mode": "700",
            "shell": "/usr/bin/zsh", "smb": True, "groups": [admins[0]["id"]] if admins else [],
            "sshpubkey": key or None, "ssh_password_enabled": False,
            "sudo_commands": ["ALL"]}          # sudo with its password, like netecho on nova
    mw().call("user.create", spec)
    uid = mw().call("user.query", [["username", "=", name]], {"select": ["uid", "group"]})[0]
    mw().call("filesystem.setperm", {"path": home, "uid": uid["uid"], "gid": uid["group"]["bsdgrp_gid"],
                                     "mode": "700"}, job=True)
    good(f"{name}: admin, home {home}, SSH with the laptop's key")
    return 0


def cmd_retire_truenas_admin() -> int:
    """Lock truenas_admin once another admin works (run as that admin, never as truenas_admin):
    no web UI or SSH login, its key removed. Unlock it in the web UI if ever needed."""
    me = getpass.getuser()
    if me == "truenas_admin":
        die("Run this as the new admin, not as truenas_admin")
    admins = mw().call("group.query", [["group", "=", "builtin_administrators"]], {"select": ["id"]})
    mine = mw().call("user.query", [["username", "=", me]], {"select": ["groups", "password_disabled", "locked"]})
    if not mine or not admins or admins[0]["id"] not in mine[0].get("groups", []) or mine[0].get("locked"):
        die(f"{me} isn't a working admin – fix that first")
    if mine[0].get("password_disabled"):
        die(f"{me} has no password, so nobody could sign in to the web UI – set one first")
    rows = mw().call("user.query", [["username", "=", "truenas_admin"]], {"select": ["id", "locked"]})
    if not rows:
        return good("No truenas_admin user") or 0
    if rows[0].get("locked"):
        return good("truenas_admin is already locked") or 0
    mw().call("user.update", rows[0]["id"], {"locked": True, "ssh_password_enabled": False, "sshpubkey": None})
    good(f"truenas_admin locked (no web UI or SSH login) – {me} is the admin now")
    return 0


def cmd_login() -> int:
    """The logins, typed by the owner (never through the chat): one username + password for
    every app, and NPM's own login – a real e-mail (Let's Encrypt sends its notices there)
    and a password. Usernames/e-mail go in nebula.conf, passwords in secrets.env.
    Blank keeps the current value."""
    n = engine()
    for key, label, hidden, where in (
            ("APP_USERNAME", "Username for every app", False, "conf"),
            ("APP_PASSWORD", "Password for every app (blank = keep / generate one)", True, "secret"),
            ("NPM_EMAIL", "Nginx Proxy Manager login e-mail (a real one – Let's Encrypt uses it)", False, "conf"),
            ("NPM_PASSWORD", "Nginx Proxy Manager password (blank = the app password)", True, "secret")):
        if key.startswith("NPM") and not on("npm"):
            continue
        cur = c(key) if where == "conf" else ""
        prompt = f"{label}{f' [{cur}]' if cur else ''}: "
        val = getpass.getpass(prompt) if hidden else input(prompt)
        val = val.strip()
        if hidden and val and val != getpass.getpass("Again: ").strip():
            die("They didn't match – nothing changed for " + key)
        if not val:
            continue
        if where == "conf":
            conf_set(key, val)
            C[key] = val
        else:
            n.S.set(key, val)
        good(f"{key} saved")
    return 0


def cmd_downloads() -> int:
    """Usenet provider and NZBgeek, typed by the owner: SABnzbd gets the server, Prowlarr
    gets NZBgeek and syncs it to Sonarr/Radarr (on the next `apply --only wire`).
    Blank keeps the current value; '-' at the host clears the usenet server."""
    n = engine()
    if on("prowlarr"):
        key = getpass.getpass("NZBgeek API key (nzbgeek.info > My Account > API; hidden, blank = skip): ").strip()
        if key:
            n.S.set("NZBGEEK_API_KEY", key)
            good("NZBGEEK_API_KEY saved")
    if not on("sabnzbd"):
        return 0
    host = input(f"Usenet server host, e.g. news.newshosting.com [{c('USENET_HOST') or 'none'}]: ").strip()
    if host == "-":
        conf_set("USENET_HOST", "")
        return good("Usenet server cleared") or 0
    if not host and not c("USENET_HOST"):
        return 0
    for key, label, default in (("USENET_HOST", "", host),
                                ("USENET_PORT", "Port", c("USENET_PORT", "563")),
                                ("USENET_SSL", "SSL (yes/no)", c("USENET_SSL", "yes")),
                                ("USENET_USERNAME", "Username", c("USENET_USERNAME")),
                                ("USENET_CONNECTIONS", "Connections (your plan's limit)", c("USENET_CONNECTIONS", "20"))):
        val = default if key == "USENET_HOST" else (input(f"{label} [{default}]: ").strip() or default)
        if val:
            conf_set(key, val)
            C[key] = val
    pw = getpass.getpass("Usenet password (hidden, blank = keep): ").strip()
    if pw:
        n.S.set("USENET_PASSWORD", pw)
    good("Usenet server saved – it's added by: nebula-tn apply --only wire,doctor")
    return 0


def cmd_ts_login(timeout: int = 900) -> int:
    """The Tailscale app waits for a sign-in: show its login link and wait until it's in.
    Whoever opens the link signs the server in with THEIR account (a friend: their own
    login, choosing the owner's tailnet) – nobody's API token is needed on this server.
    Reading the app's state needs root here: sudo asks for this admin's password."""
    deadline, shown = time.time() + timeout, ""
    while time.time() < deadline:
        r = subprocess.run(["sudo", "docker", "exec", "tailscale", "tailscale", "status", "--json"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            die(f"Can't read the Tailscale app's state: {(r.stderr or r.stdout).strip()[:200]} "
                "(is the app running? nebula-tn apply --only apps)")
        st = json.loads(r.stdout or "{}")
        if st.get("BackendState") == "Running":
            me = st.get("Self") or {}
            good(f"Tailscale: signed in as {me.get('HostName')} ({', '.join((me.get('TailscaleIPs') or [])[:1])})")
            say("On the laptop: tailnet.py approve " + str(me.get("HostName", "")).lower() +
                "   (key expiry off; the route is approved by the policy)")
            return 0
        url = st.get("AuthURL") or ""
        if url and url != shown:
            print(f"\n  Sign this server in to Tailscale: open\n    {url}\n"
                  "  sign in with the account it belongs to, and pick the tailnet to join.\n  Waiting...", flush=True)
            shown = url
        time.sleep(5)
    die("Not signed in yet – run nebula-tn ts-login again when ready")


def cmd_secret(key: str) -> int:
    n = engine()
    val = getpass.getpass(f"{key} (typed, not shown; blank = leave as is): ")
    if val:
        n.S.set(key, val.strip())
        good(f"{key} saved in {n.S.path}")
    return 0


def cmd_updown(verb: str, app: str) -> int:
    if verb in ("down", "restart"):
        mw().call("app.stop", app, job=True)
    if verb in ("up", "restart"):
        mw().call("app.start", app, job=True)
        wait_app(app)
    return 0


LAUNCHER = """#!/bin/sh
# nebula-tn – see src/truenas.md
exec python3 "$(dirname "$(readlink -f "$0")")/src/truenas/tn.py" "$@"
"""


def cmd_bootstrap(pool: str) -> int:
    """First run, from a copy in /tmp: make <pool>/nebula (only this admin can read it),
    put nebula there and add the nebula-tn command. Safe to repeat (updates the copy)."""
    import shutil
    if not any(p["name"] == pool for p in mw().call("pool.query", [], {"select": ["name"]})):
        die(f"No pool {pool} yet – create it first (nebula-tn pool-create)")
    home = Path("/mnt") / pool / "nebula"
    if f"{pool}/nebula" not in datasets_now():
        mw().call("pool.dataset.create", {"name": f"{pool}/nebula", "share_type": "GENERIC"})
    mw().call("filesystem.setperm", {"path": str(home), "uid": os.getuid(), "gid": os.getgid(), "mode": "700"}, job=True)
    dst = home / "src"
    if SRC.resolve() != dst.resolve():
        tmp = home / "src.new"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(SRC, tmp, ignore=shutil.ignore_patterns(".git", "__pycache__", "tests", "docs"))
        shutil.rmtree(dst, ignore_errors=True)
        tmp.rename(dst)
    (home / "state").mkdir(exist_ok=True)
    launcher = home / "nebula-tn"
    launcher.write_text(LAUNCHER)
    launcher.chmod(0o700)
    good(f"nebula is in {home} – run it as: {launcher}")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "facts":
        return cmd_facts()
    if cmd == "pool-create":
        yes = "--yes" in rest
        args = [a for a in rest if a != "--yes"]
        if len(args) < 3:
            die("usage: nebula-tn pool-create NAME LAYOUT DISK... --yes")
        return cmd_pool_create(args[0], args[1], args[2:], yes)
    if cmd == "user-add":
        return cmd_user_add(rest[0])
    if cmd == "admin-add":
        args = [a for a in rest if not a.startswith("--key=")]
        keyf = next((a.split("=", 1)[1] for a in rest if a.startswith("--key=")), None)
        return cmd_admin_add(args[0], args[1] if len(args) > 1 else "AppData", keyf)
    if cmd == "retire-truenas-admin":
        return cmd_retire_truenas_admin()
    if cmd == "bootstrap":
        return cmd_bootstrap(rest[0] if rest else "AppData")
    load()
    if cmd == "plan":
        return cmd_plan()
    if cmd == "apply":
        only: list[str] = []
        if "--only" in rest:
            only = rest[rest.index("--only") + 1].split(",")
            bad_steps = [s for s in only if s not in STEPS]
            if bad_steps:
                die(f"Unknown step(s): {' '.join(bad_steps)} (steps: {' '.join(STEPS)})")
        return cmd_apply(only, "--yes" in rest)
    if cmd == "render":
        sys.stdout.write(render_compose(rest[0], compose_values()))
        return 0
    if cmd == "secret":
        return cmd_secret(rest[0])
    if cmd == "login":
        return cmd_login()
    if cmd == "ts-login":
        return cmd_ts_login()
    if cmd == "downloads":
        return cmd_downloads()
    if cmd in ("up", "down", "restart"):
        return cmd_updown(cmd, rest[0])
    if cmd in ("doctor", "wire", "plex-login", "homepage", "summary", "secrets", "preseed"):
        return run_engine(cmd, *rest)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
