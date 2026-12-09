#!/usr/bin/env python3
"""Nebula app engine: secrets, compose rendering, config pre-seeding, API wiring, Homepage.

Called by install.sh / `nebula` with the server config exported in the environment:

    nebula.py secrets            create missing API keys / passwords in secrets.env
    nebula.py render             write the compose stack (.env, fragments, overrides)
    nebula.py preseed            write first-boot app configs (API keys, logins, paths)
    nebula.py wire [app ...]     connect running apps to each other over their APIs
    nebula.py homepage           generate the Homepage dashboard config
    nebula.py summary            print URLs + login info

Only the python standard library is needed, plus PyYAML for Bazarr (python3-yaml).
"""
from __future__ import annotations

import base64
import hashlib
from http.cookiejar import CookieJar
import ipaddress
import json
import os
import re
import secrets as pysecrets
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
E = os.environ


def env(key: str, default: str = "") -> str:
    val = E.get(key)
    return default if val is None or val == "" else val


def truthy(val) -> bool:
    return str(val).strip().lower() in {"1", "y", "yes", "true", "on"}


# --------------------------------------------------------------------------- output
WARNINGS: list[str] = []
# colours when stdout is a terminal, or when the shell side found one (NEBULA_COLOR=1, e.g. | tee)
_TTY = not os.environ.get("NO_COLOR") and (sys.stdout.isatty() or os.environ.get("NEBULA_COLOR") == "1")
_UTF = "utf" in (os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE") or os.environ.get("LANG") or "").lower()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _TTY else text


def info(msg: str) -> None:
    print(f"{_c('1;34', '•' if _UTF else '-')} {msg}", flush=True)


def ok(msg: str) -> None:
    print(f"{_c('1;32', '✓' if _UTF else 'ok')} {msg}", flush=True)


def warn(msg: str) -> None:
    if E.get("PLATFORM") == "truenas":
        msg = msg.replace("sudo nebula ", "nebula-tn ")
    print(_c("1;33", f"! {msg}"), file=sys.stderr, flush=True)
    WARNINGS.append(msg)


# --------------------------------------------------------------------------- catalog
# port = host port, cport = port other containers use, sub = subdomain for NPM
# Light versions (selfh.st) of icons that are dark circles and vanish on nebula's dark background.
LIGHT_ICON = "https://cdn.jsdelivr.net/gh/selfhst/icons/png/{}-light.png"

CATALOG: dict[str, dict] = {
    "homepage":    dict(port=3000, cport=3000, sub="home", title="Homepage"),
    "plex":        dict(port=32400, cport=32400, sub="plex", title="Plex", group="Media",
                        icon="plex.png", desc="Movies, TV & music", path="/web"),
    "jellyfin":    dict(port=8096, cport=8096, sub="jellyfin", title="Jellyfin", group="Media",
                        icon="jellyfin.png", desc="Movies, TV & music"),
    "seerr":       dict(port=5055, cport=5055, sub="requests", title="Seerr", group="Media",
                        icon="seerr.png", desc="Request movies & shows"),
    "tautulli":    dict(port=8181, cport=8181, sub="tautulli", title="Tautulli", group="Media",
                        icon=LIGHT_ICON.format("tautulli"), desc="Plex stats & history"),
    "immich":      dict(port=2283, cport=2283, sub="photos", title="Immich", group="Media",
                        icon="immich.png", desc="Photos & videos", host="immich-server",
                        container="immich_server"),
    "sonarr":      dict(port=8989, cport=8989, sub="sonarr", title="Sonarr", group="Library",
                        icon="sonarr.png", desc="TV shows", arr="v3", cat_field="tvCategory",
                        cat="tv", lib="LIB_TV"),
    "radarr":      dict(port=7878, cport=7878, sub="radarr", title="Radarr", group="Library",
                        icon=LIGHT_ICON.format("radarr"), desc="Movies", arr="v3", cat_field="movieCategory",
                        cat="movies", lib="LIB_MOVIES"),
    "lidarr":      dict(port=8686, cport=8686, sub="lidarr", title="Lidarr", group="Library",
                        icon="lidarr.png", desc="Music", arr="v1", cat_field="musicCategory",
                        cat="music", lib="LIB_MUSIC"),
    "bazarr":      dict(port=6767, cport=6767, sub="bazarr", title="Bazarr", group="Library",
                        icon="bazarr.png", desc="Subtitles"),
    "prowlarr":    dict(port=9696, cport=9696, sub="prowlarr", title="Prowlarr", group="Library",
                        icon="prowlarr.png", desc="Indexers", arr="v1"),
    "qbittorrent": dict(port=8080, cport=8080, sub="qbittorrent", title="qBittorrent",
                        group="Downloads", icon="qbittorrent.png", desc="Torrents"),
    "sabnzbd":     dict(port=8081, cport=8080, sub="sabnzbd", title="SABnzbd", group="Downloads",
                        icon="sabnzbd.png", desc="Usenet"),
    "npm":         dict(port=81, cport=81, sub="npm", title="Nginx Proxy Manager",
                        group="Infrastructure", icon="nginx-proxy-manager.png",
                        desc="Reverse proxy & SSL"),
    "code-server": dict(port=8443, cport=8443, sub="code", title="VS Code", group="Infrastructure",
                        icon="vscode.png", desc="Edit the stack in your browser"),
}
ORDER = list(CATALOG)
GROUPS = ["Media", "Library", "Downloads", "Infrastructure"]
ARR_APPS = ["sonarr", "radarr", "lidarr", "prowlarr"]


def enabled() -> list[str]:
    wanted = env("APPS").split()
    return [a for a in ORDER if a in wanted]


def is_on(app: str) -> bool:
    return app in env("APPS").split()


def vpn_on() -> bool:
    return is_on("qbittorrent") and truthy(env("QBIT_VPN", "no"))


def truenas() -> bool:
    """Running on a TrueNAS server: apps are TrueNAS custom apps, managed through midclt."""
    return env("PLATFORM") == "truenas"


def host_net() -> bool:
    """Apps use the host's network (TrueNAS: each app is its own Compose project, so they
    can't reach each other by name) – they talk to each other at the server's IP and port."""
    return truenas() or env("APP_NETWORK") == "host"


def internal_host(app: str) -> str:
    """Hostname other containers use to reach an app."""
    if app == "plex" or host_net():
        return env("HOST_IP", "127.0.0.1")
    if app == "qbittorrent" and vpn_on():
        return "gluetun"
    return CATALOG[app].get("host", app)


def internal_port(app: str) -> int:
    """Port other containers use: the container's own port, or the host port on host networking."""
    return CATALOG[app]["port"] if host_net() else CATALOG[app]["cport"]


def internal_url(app: str) -> str:
    return f"http://{internal_host(app)}:{internal_port(app)}"


def local_url(app: str) -> str:
    """URL the installer (running on the host) uses."""
    return f"http://127.0.0.1:{CATALOG[app]['port']}"


def paths() -> dict[str, Path]:
    """home: nebula itself; stack: the apps folder – one folder per app holding its
    compose.yml, .env and its data (./config, …), e.g. /srv/docker/sonarr/config."""
    home = Path(env("NEBULA_HOME", "/opt/nebula"))
    return {
        "home": home,
        "stack": Path(env("STACK_DIR", env("DOCKER_ROOT", "/srv/docker"))),
    }


def app_dir(app: str) -> Path:
    return paths()["stack"] / app


def app_data(app: str) -> Path:
    """An app's own data folder: <apps>/<app>/config (mounted as ./config in its compose.yml)."""
    return app_dir(app) / "config"


def ids() -> tuple[int, int]:
    return int(env("PUID", "1000")), int(env("PGID", "1000"))


def admin_gid(default: int) -> int:
    """The "dockeradmin" group every admin login is in (owns the apps folder), if it exists."""
    import grp
    try:
        return grp.getgrnam("dockeradmin").gr_gid
    except KeyError:
        return default


def chown_tree(path: Path) -> None:
    if os.geteuid() != 0:
        return
    uid, gid = ids()
    for root, dirs, files in os.walk(path):
        for name in [root, *[os.path.join(root, d) for d in dirs], *[os.path.join(root, f) for f in files]]:
            try:
                os.chown(name, uid, gid)
            except OSError:
                pass


def mountpoints() -> list[str]:
    out = []
    for entry in env("NAS_SHARES").split():
        if "=" in entry:
            out.append(entry.split("=", 1)[1])
    return out


def usb_on() -> bool:
    return env("USB", "no").lower() in ("1", "y", "yes", "true", "on") and bool(env("USB_DISKS").split())


def usb_disk_mp(uuid: str) -> str:
    short = re.sub(r"[^A-Za-z0-9]", "", uuid).lower()[:8]
    return f"{env('USB_DISK_ROOT', '/mnt/disks').rstrip('/')}/usb-{short}"


def usb_config() -> list[tuple[str, str, str]]:
    """(fstype, UUID, mountpoint) for each drive in USB_DISKS ("fstype:UUID")."""
    if not usb_on():
        return []
    return [(e.split(":", 1)[0], e.split(":", 1)[1], usb_disk_mp(e.split(":", 1)[1]))
            for e in env("USB_DISKS").split() if ":" in e]


def _tb(n: int) -> str:
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB"


KEEPABLE_FS = ("ext4", "xfs", "btrfs", "ntfs", "exfat")


def usb_disks() -> list[dict]:
    """Drives attached over USB (the system disk excluded), each with its /dev/disk/by-id
    name and what's on it:
      empty    nothing: no partitions, no filesystem
      keep     a filesystem nebula can mount as it is (fstype + uuid: the biggest one)
      data     something else (other filesystems, LVM, RAID, encrypted, a ZFS member):
               only usable by formatting it
      mounted  mounted somewhere outside nebula's folders (in use: left alone)"""
    src = env("NEBULA_LSBLK_JSON")
    if src:
        raw = Path(src).read_text()
    else:
        _, raw = _run("lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,TRAN,SIZE,MODEL,SERIAL,FSTYPE,LABEL,UUID,MOUNTPOINT")
    try:
        devs = json.loads(raw or "{}").get("blockdevices") or []
    except ValueError:
        return []
    byid_dir = Path(env("NEBULA_BYID_DIR", "/dev/disk/by-id"))
    ids: dict[str, list[str]] = {}
    if byid_dir.is_dir():
        for link in byid_dir.iterdir():
            if "-part" in link.name:
                continue
            try:
                target = os.path.realpath(link) if not src else "/dev/" + os.readlink(link).split("/")[-1]
            except OSError:
                continue
            ids.setdefault(target, []).append(link.name)
    rank = lambda n: next((i for i, p in enumerate(("ata-", "usb-", "scsi-", "wwn-")) if n.startswith(p)), 9)
    ours = [env("USB_DISK_ROOT", "/mnt/disks").rstrip("/") + "/", env("USB_ROOT", "/mnt/usb")]

    def walk(d):
        yield d
        for c in d.get("children") or []:
            yield from walk(c)

    out = []
    for d in devs:
        if d.get("type") != "disk" or (d.get("tran") or "").lower() != "usb":
            continue
        parts = list(walk(d))
        mps = [p.get("mountpoint") for p in parts if p.get("mountpoint")]
        if any(m in ("/", "/boot", "/boot/efi") or m.startswith("[SWAP]") for m in mps):
            continue                                   # the system itself runs from it
        path = d.get("path") or f"/dev/{d.get('name')}"
        names = sorted(ids.get(path, []), key=lambda n: (rank(n), n))
        fss = [p for p in parts if p.get("fstype")]
        desc = ", ".join(f"{p['fstype']}{' ' + repr(p['label']) if p.get('label') else ''}" for p in fss)
        keep = sorted((p for p in fss if p["fstype"] in KEEPABLE_FS and p.get("uuid")),
                      key=lambda p: int(p.get("size") or 0), reverse=True)
        fstype = uuid = ""
        foreign = [m for m in mps if not any(m == o.rstrip("/") or m.startswith(o) for o in ours)]
        if foreign:
            state, detail = "mounted", f"mounted at {', '.join(foreign)}"
        elif keep:
            state, fstype, uuid = "keep", keep[0]["fstype"], keep[0]["uuid"]
            detail = desc
        elif fss:
            state, detail = "data", desc
        elif d.get("children"):
            state, detail = "data", f"{len(d['children'])} partition(s), no filesystem"
        else:
            state, detail = "empty", ""
        out.append({"id": names[0] if names else "", "dev": path, "size": int(d.get("size") or 0),
                    "model": (d.get("model") or "").strip() or "USB drive", "serial": (d.get("serial") or "").strip(),
                    "state": state, "fstype": fstype, "uuid": uuid, "detail": detail})
    return out


def cmd_usb_disks() -> None:
    """One tab-separated line per USB drive: id dev size model serial state fstype uuid detail."""
    for x in usb_disks():
        print("\t".join([x["id"] or "-", x["dev"], _tb(x["size"]), x["model"].replace("\t", " "), x["serial"] or "-",
                         x["state"], x["fstype"] or "-", x["uuid"] or "-", x["detail"] or "-"]))


# --------------------------------------------------------------------------- secrets
class Secrets:
    """KEY='value' file shared with bash (it is `source`d by the shell scripts)."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, str] = {}
        if path.exists():
            for line in path.read_text().splitlines():
                m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line.strip())
                if m:
                    try:
                        parts = shlex.split(m.group(2))
                        self.data[m.group(1)] = parts[0] if parts else ""
                    except ValueError:
                        self.data[m.group(1)] = m.group(2)

    def get(self, key: str, default: str = "") -> str:
        return self.data.get(key) or default

    def set(self, key: str, value: str) -> None:
        if value is None or self.data.get(key) == value:
            return
        self.data[key] = value
        self.save()

    def ensure(self, key: str, factory) -> str:
        if not self.data.get(key):
            self.set(key, factory())
        return self.data[key]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        body = "# Generated by nebula – API keys and passwords for this server. Keep private.\n"
        body += "".join(f"{k}={shlex.quote(v)}\n" for k, v in sorted(self.data.items()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        os.replace(tmp, self.path)


S = Secrets(Path(env("NEBULA_SECRETS", "/etc/nebula/secrets.env")))


def hexkey() -> str:
    return pysecrets.token_hex(16)


def password() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "".join(pysecrets.choice(alphabet) for _ in range(20))


def app_password() -> str:
    return env("APP_PASSWORD") or S.get("APP_PASSWORD_GENERATED")


def nebula_cmd() -> str:
    """How the owner runs nebula on this server (for hints)."""
    return "nebula-tn" if truenas() else "sudo nebula"


def app_password_changed() -> bool:
    """The app password was changed since the apps were last wired (APP_PASSWORD_LAST is the
    one they have); wiring then moves each app over to the new one."""
    last = previous_app_password()
    return bool(last) and last != app_password()


def previous_app_password() -> str:
    """The password the apps were given last time (servers wired before APP_PASSWORD_LAST
    existed: the generated one, if a password has been typed since)."""
    return S.get("APP_PASSWORD_LAST") or (S.get("APP_PASSWORD_GENERATED") if env("APP_PASSWORD") else "")


def app_user() -> str:
    return env("APP_USERNAME", "admin")


def app_email() -> str:
    return env("APP_EMAIL") or f"{app_user()}@{env('HOST_NAME', 'nebula')}.lan"


def api_key_name(app: str) -> str:
    return f"{app.upper().replace('-', '_')}_API_KEY"


def cmd_secrets() -> None:
    for app in ARR_APPS:
        S.ensure(api_key_name(app), hexkey)
    S.ensure("SABNZBD_API_KEY", hexkey)
    S.ensure("SABNZBD_NZB_KEY", hexkey)
    S.ensure("IMMICH_DB_PASSWORD", hexkey)       # immich: letters/digits only
    S.ensure("GLUETUN_API_KEY", hexkey)
    S.ensure("TAUTULLI_API_KEY", hexkey)
    if not env("APP_PASSWORD"):
        S.ensure("APP_PASSWORD_GENERATED", password)
    if not env("APP_EMAIL") and (is_on("npm") or is_on("immich")):
        warn(f"APP_EMAIL not set – using {app_email()} as the NPM/Immich login")
    ok(f"Secrets ready in {S.path}")


# --------------------------------------------------------------------------- tiny YAML writer
_PLAIN_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ .()/-]*$")


def _yaml_scalar(v) -> str:
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, dict)) and not v:
        return "[]" if isinstance(v, list) else "{}"
    return json.dumps(str(v), ensure_ascii=False)   # JSON strings are valid YAML


def _yaml_key(k) -> str:
    k = str(k)
    return k if _PLAIN_KEY.match(k) and not k.endswith(" ") else json.dumps(k)


def to_yaml(obj, indent: int = 0) -> str:
    pad = "  " * indent
    out: list[str] = []
    if isinstance(obj, dict):
        if not obj:
            return pad + "{}\n"
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                out.append(f"{pad}{_yaml_key(k)}:\n{to_yaml(v, indent + 1)}")
            else:
                out.append(f"{pad}{_yaml_key(k)}: {_yaml_scalar(v)}\n")
    elif isinstance(obj, list):
        if not obj:
            return pad + "[]\n"
        inner = "  " * (indent + 1)
        for item in obj:
            if isinstance(item, (dict, list)) and item:
                sub = to_yaml(item, indent + 1)
                out.append(pad + "- " + sub[len(inner):])
            else:
                out.append(f"{pad}- {_yaml_scalar(item)}\n")
    else:
        out.append(pad + _yaml_scalar(obj) + "\n")
    return "".join(out)


def write_if_changed(path: Path, content: str, mode: int = 0o644) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text() == content:
        return False
    path.write_text(content)
    os.chmod(path, mode)
    return True


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def write_generated(path: Path, content: str, mode: int = 0o644, owner: tuple[int, int] | None = None) -> bool:
    """Write a file nebula generates, unless it was changed by hand since nebula last wrote
    it (e.g. in VS Code): then the edit is kept and nebula's version is put next to it as
    <name>.nebula-new. Delete the edited file to get nebula's version back."""
    idx_path = Path(env("NEBULA_STATE", "/var/lib/nebula")) / "generated.json"
    try:
        idx = json.loads(idx_path.read_text())
    except (OSError, ValueError):
        idx = {}
    key, new = str(path), _sha(content)

    def chown(p: Path) -> None:
        if owner and os.geteuid() == 0:
            os.chown(p, *owner)

    def save() -> None:
        try:
            idx_path.parent.mkdir(parents=True, exist_ok=True)
            idx_path.write_text(json.dumps(idx, indent=1, sort_keys=True))
        except OSError:
            pass            # can't keep track (not root): files are simply regenerated

    if path.exists():
        cur = path.read_text(errors="replace")
        if cur == content:
            if idx.get(key) != new:
                idx[key] = new
                save()
            return False
        if key in idx and _sha(cur) != idx[key]:          # edited by hand: keep it
            if idx[key] == new:
                return False         # nebula has nothing new for this file: just keep the edit
            side = path.with_name(path.name + ".nebula-new")
            if write_if_changed(side, content, mode):
                chown(side)
                warn(f"{path} was changed by hand – kept; nebula's new version is in {side.name} "
                     "(delete your file to go back to nebula's)")
            return False
    write_if_changed(path, content, mode)
    chown(path)
    side = path.with_name(path.name + ".nebula-new")
    if side.exists():
        side.unlink()
    idx[key] = new
    save()
    return True


# --------------------------------------------------------------------------- render
def _envq(v: str) -> str:
    v = str(v)
    if "'" in v:
        raise SystemExit(f"value contains a single quote, which compose .env files can't hold: {v[:3]}...")
    return f"'{v}'"


def lan_subnet() -> str:
    if env("LAN_SUBNET"):
        return env("LAN_SUBNET")
    try:
        return str(ipaddress.ip_interface(env("HOST_CIDR")).network)
    except ValueError:
        return "192.168.0.0/16"


def allowed_hosts() -> str:
    hosts = []
    for h in [env("HOST_IP"), env("HOST_NAME"), env("HOST_FQDN"), "localhost", "127.0.0.1"]:
        if h and f"{h}:3000" not in hosts:
            hosts.append(f"{h}:3000")
    if env("DOMAIN"):
        hosts.append(f"{CATALOG['homepage']['sub']}.{env('DOMAIN')}")
    return ",".join(hosts)


def service_extras() -> dict[str, dict]:
    """Per-host additions merged into the app compose files."""
    extras: dict[str, dict] = {}
    if is_on("homepage") and mountpoints():
        extras["homepage"] = {"volumes": [f"{mp}:{mp}:ro" for mp in mountpoints()]}
    g = gpu_info() if hw_transcode_on() else {}
    for app in ("plex", "jellyfin"):
        if not is_on(app):
            continue
        add: dict = {}
        if g.get("vaapi"):
            add["devices"] = ["/dev/dri:/dev/dri"]
        if g.get("nvidia"):
            add["environment"] = ["NVIDIA_VISIBLE_DEVICES=all", "NVIDIA_DRIVER_CAPABILITIES=compute,video,utility"]
            add["deploy"] = {"resources": {"reservations": {"devices": [
                {"driver": "nvidia", "count": "all", "capabilities": ["gpu"]}]}}}
        if add:
            extras[app] = add
    return extras


def _merge(base: dict, add: dict) -> None:
    for k, v in add.items():
        if isinstance(v, list) and isinstance(base.get(k), list):
            base[k] = base[k] + [x for x in v if x not in base[k]]
        elif isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v


def app_fragment(app: str) -> str:
    return "compose.qbittorrent-vpn.yml" if app == "qbittorrent" and vpn_on() else f"compose.{app}.yml"


MANAGED_MARK = ".nebula-managed"


def compose_env() -> dict[str, str]:
    p = paths()
    uid, gid = ids()
    return {
        "PUID": str(uid),
        "PGID": str(gid),
        "TZ": env("TZ", "Etc/UTC"),
        "NEBULA_HOME": str(p["home"]),
        "DOCKER_ROOT": str(p["stack"]),
        "MEDIA_ROOT": env("MEDIA_ROOT", "/mnt/nas/media"),
        "PHOTOS_ROOT": env("PHOTOS_ROOT", "/mnt/nas/media/photos"),
        "APP_USERNAME": app_user(),
        "APP_PASSWORD": app_password(),
        "APP_EMAIL": app_email(),
        "NPM_EMAIL": npm_email(),
        "NPM_PASSWORD": npm_password(),
        "IMMICH_VERSION": env("IMMICH_VERSION", "v2"),
        "IMMICH_DB_PASSWORD": S.get("IMMICH_DB_PASSWORD"),
        "HOMEPAGE_ALLOWED_HOSTS": allowed_hosts(),
    }


def gluetun_env() -> dict[str, str]:
    g = {
        "TZ": env("TZ", "Etc/UTC"),
        "VPN_SERVICE_PROVIDER": env("VPN_SERVICE_PROVIDER"),
        "VPN_TYPE": env("VPN_TYPE", "wireguard"),
        "WIREGUARD_PRIVATE_KEY": env("WIREGUARD_PRIVATE_KEY"),
        "WIREGUARD_ADDRESSES": env("WIREGUARD_ADDRESSES"),
        "OPENVPN_USER": env("OPENVPN_USER"),
        "OPENVPN_PASSWORD": env("OPENVPN_PASSWORD"),
        "SERVER_COUNTRIES": env("SERVER_COUNTRIES"),
        "VPN_PORT_FORWARDING": env("VPN_PORT_FORWARDING", "off"),
        "FIREWALL_OUTBOUND_SUBNETS": lan_subnet(),
        "HTTP_CONTROL_SERVER_ADDRESS": ":8000",
        "HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE": json.dumps(
            {"auth": "apikey", "apikey": S.get("GLUETUN_API_KEY")}, separators=(",", ":")),
    }
    for pair in env("GLUETUN_EXTRA_ENV").split():
        if "=" in pair:
            k, v = pair.split("=", 1)
            g[k] = v
    return {k: v for k, v in g.items() if v}


def cmd_render() -> None:
    """One folder per app under DOCKER_ROOT, each a complete compose project
    (compose.yml + .env), all joined to the external "nebula" network. This is the
    layout dockermgr-web manages: it runs `docker compose -f <app>/compose.yml`."""
    try:
        import yaml  # type: ignore
    except ImportError:
        raise SystemExit("python3-yaml is required (apt install python3-yaml)")
    p = paths()
    root = p["stack"]
    root.mkdir(parents=True, exist_ok=True)
    uid, gid = ids()
    extras = service_extras()
    env_body = ("# Generated by nebula – change /etc/nebula/nebula.conf, then `nebula deploy`.\n"
                + "".join(f"{k}={_envq(v)}\n" for k, v in compose_env().items()))

    apps = enabled()
    for app in apps:
        src = (SRC / "stack" / app_fragment(app)).read_text()
        header = "".join(line + "\n" for line in src.splitlines() if line.startswith("#"))
        doc = yaml.safe_load(src)
        for name, svc in doc.get("services", {}).items():
            if name in extras:
                _merge(svc, extras[name])
        doc["networks"] = {"default": {"name": "nebula", "external": True}}
        d = root / app
        d.mkdir(exist_ok=True)
        write_generated(d / "compose.yml",
                        "# Generated by nebula. You can edit it (e.g. in VS Code): nebula then leaves it\n"
                        "# alone and puts its own new version in compose.yml.nebula-new.\n"
                        + header + to_yaml(doc), 0o664, owner=(uid, admin_gid(gid)))
        write_if_changed(d / ".env", env_body, 0o600)
        (d / MANAGED_MARK).write_text("This folder is managed by nebula.\n")
        if app == "qbittorrent":
            if vpn_on():
                write_if_changed(d / "gluetun.env",
                                 "# Generated by nebula from /etc/nebula/nebula.conf\n"
                                 + "".join(f"{k}={_envq(v)}\n" for k, v in gluetun_env().items()), 0o600)
            elif (d / "gluetun.env").exists():
                (d / "gluetun.env").unlink()
        if os.geteuid() == 0:            # the folder and nebula's files – not the data inside
            for f in [d, *(x for x in d.iterdir() if x.is_file())]:
                os.chown(f, uid, admin_gid(gid))

    # Apps that were switched off: stop them and drop nebula's files (the app's data is kept).
    for d in sorted(root.iterdir()):
        if d.is_dir() and (d / MANAGED_MARK).exists() and d.name not in apps:
            if shutil.which("docker") and (d / "compose.yml").exists():
                subprocess.run(["docker", "compose", "--project-directory", str(d), "-f", str(d / "compose.yml"),
                                "down"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for f in ("compose.yml", ".env", "gluetun.env", MANAGED_MARK):
                (d / f).unlink(missing_ok=True)
            try:
                d.rmdir()
            except OSError:
                pass
            info(f"{d.name}: disabled – containers removed (its data is kept)")

    (root / "enabled-apps").write_text("\n".join(apps) + "\n")
    if os.geteuid() == 0:
        os.chown(root, uid, admin_gid(gid))
        os.chown(root / "enabled-apps", uid, admin_gid(gid))
    ok(f"{len(apps)} app folder(s) rendered in {root}")


# --------------------------------------------------------------------------- preseed
ARR_XML = """<Config>
  <BindAddress>*</BindAddress>
  <Port>{port}</Port>
  <SslPort>{ssl_port}</SslPort>
  <EnableSsl>False</EnableSsl>
  <LaunchBrowser>False</LaunchBrowser>
  <ApiKey>{key}</ApiKey>
  <AuthenticationMethod>Forms</AuthenticationMethod>
  <AuthenticationRequired>{auth_required}</AuthenticationRequired>
  <Branch>{branch}</Branch>
  <LogLevel>info</LogLevel>
  <UrlBase></UrlBase>
  <InstanceName>{title}</InstanceName>
  <UpdateMechanism>Docker</UpdateMechanism>
  <AnalyticsEnabled>False</AnalyticsEnabled>
</Config>
"""
ARR_BRANCH = {"sonarr": "main", "radarr": "master", "lidarr": "master", "prowlarr": "master"}


def arr_auth_required() -> str:
    return "DisabledForLocalAddresses" if truthy(env("ARR_AUTH_LOCAL_BYPASS", "no")) else "Enabled"


def arr_allowed_hosts(app: str) -> str:
    """Host names the app answers to. Needed by newer *arr versions when the login is
    skipped on the LAN (ARR_AUTH_LOCAL_BYPASS=yes)."""
    names = [app, "localhost", "127.0.0.1", env("HOST_IP"), env("HOST_NAME"), env("HOST_FQDN")]
    if env("DOMAIN"):
        names.append(f"{CATALOG[app]['sub']}.{env('DOMAIN')}")
    return ",".join(dict.fromkeys(n for n in names if n))


def preseed_arr(app: str) -> None:
    cfg = app_data(app) / "config.xml"
    keyname = api_key_name(app)
    if cfg.exists():
        try:
            existing = ET.parse(cfg).getroot().findtext("ApiKey")
        except ET.ParseError:
            existing = None
        if existing and existing != S.get(keyname):
            S.set(keyname, existing)       # the app's own file wins (re-used appdata)
            info(f"{app}: kept existing API key from config.xml")
        return
    c = CATALOG[app]
    write_if_changed(cfg, ARR_XML.format(port=c["port"], ssl_port=c["port"] + 1000, key=S.get(keyname),
                                         auth_required=arr_auth_required(), branch=ARR_BRANCH[app],
                                         title=c["title"]))
    chown_tree(cfg.parent)
    ok(f"{app}: config.xml pre-seeded with API key")


def qbit_password_hash(pw: str, salt: bytes | None = None) -> str:
    """qBittorrent WebUI\\Password_PBKDF2 value (PBKDF2-HMAC-SHA512, 100k rounds)."""
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha512", pw.encode(), salt, 100_000, dklen=64)
    return f"@ByteArray({base64.b64encode(salt).decode()}:{base64.b64encode(dk).decode()})"


def preseed_qbit() -> None:
    conf = app_data("qbittorrent") / "qBittorrent" / "qBittorrent.conf"
    if conf.exists():
        return
    dl = env("DL_TORRENTS", "torrents")
    body = f"""[BitTorrent]
Session\\DefaultSavePath=/data/{dl}
Session\\TempPathEnabled=false
Session\\Port=6881
Session\\QueueingSystemEnabled=true
Session\\GlobalMaxRatio=2
Session\\AddExtensionToIncompleteFiles=true

[LegalNotice]
Accepted=true

[Preferences]
Connection\\PortRangeMin=6881
Downloads\\SavePath=/data/{dl}/
Downloads\\TempPathEnabled=false
General\\Locale=en
WebUI\\Address=*
WebUI\\Port=8080
WebUI\\Username={app_user()}
WebUI\\Password_PBKDF2="{qbit_password_hash(app_password())}"
WebUI\\HostHeaderValidation=false
WebUI\\LocalHostAuth=true
"""
    write_if_changed(conf, body)
    chown_tree(conf.parent.parent)
    ok("qbittorrent: login and download paths pre-seeded")


def preseed_sab() -> None:
    ini = app_data("sabnzbd") / "sabnzbd.ini"
    if ini.exists():
        text = ini.read_text(errors="replace")
        for opt, key in (("api_key", "SABNZBD_API_KEY"), ("nzb_key", "SABNZBD_NZB_KEY")):
            m = re.search(rf"^{opt}\s*=\s*(\S+)", text, re.M)
            if m and m.group(1) != S.get(key):
                S.set(key, m.group(1))
        return
    usenet = env("DL_USENET", "usenet")
    whitelist = ["sabnzbd", env("HOST_NAME"), env("HOST_FQDN"), env("HOST_IP")]
    if env("DOMAIN"):
        whitelist.append(f"{CATALOG['sabnzbd']['sub']}.{env('DOMAIN')}")
    cats = "".join(f"""[[{c}]]
name = {c}
order = {i}
pp = ""
script = Default
dir = {c}
newzbin = ""
priority = -100
""" for i, c in enumerate(["tv", "movies", "music", "prowlarr"], start=1))
    server = ""
    if env("USENET_HOST"):
        h = env("USENET_HOST")
        server = f"""[[{h}]]
name = {h}
displayname = {h}
host = {h}
port = {env('USENET_PORT', '563')}
timeout = 60
username = {env('USENET_USERNAME')}
password = {env('USENET_PASSWORD')}
connections = {env('USENET_CONNECTIONS', '20')}
ssl = {1 if truthy(env('USENET_SSL', 'yes')) else 0}
ssl_verify = 2
enable = 1
priority = 0
"""
    body = f"""__version__ = 19
__encoding__ = utf-8
[misc]
host = 0.0.0.0
port = {internal_port('sabnzbd')}
api_key = {S.get('SABNZBD_API_KEY')}
nzb_key = {S.get('SABNZBD_NZB_KEY')}
username = {app_user()}
password = {app_password()}
host_whitelist = {', '.join(h for h in whitelist if h)}
download_dir = /data/{usenet}/incomplete
complete_dir = /data/{usenet}/complete
permissions = 775
check_new_rel = 0
auto_browser = 0
[servers]
{server}[categories]
[[*]]
name = *
order = 0
pp = 3
script = None
dir = ""
newzbin = ""
priority = 0
{cats}"""
    write_if_changed(ini, body, 0o600)
    chown_tree(ini.parent)
    ok("sabnzbd: API key, login, folders and categories pre-seeded"
       + (" (+ usenet server)" if server else ""))


def cmd_preseed() -> None:
    for app in ARR_APPS:
        if is_on(app):
            preseed_arr(app)
    if is_on("qbittorrent"):
        preseed_qbit()
    if is_on("sabnzbd"):
        preseed_sab()
    if is_on("seerr"):
        d = app_data("seerr")
        d.mkdir(parents=True, exist_ok=True)
        chown_tree(d)            # the container runs as PUID:PGID
    if is_on("homepage"):
        app_data("homepage").mkdir(parents=True, exist_ok=True)
        cmd_homepage(restart=False)


# --------------------------------------------------------------------------- http helpers
def http(method: str, url: str, *, json_body=None, form=None, headers=None, timeout: int = 30,
         opener=None):
    """Returns (status, parsed body). status 0 = connection error."""
    h = dict(headers or {})
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        h.setdefault("Content-Type", "application/json")
    elif form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    h.setdefault("Accept", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)
    text = raw.decode("utf-8", "replace")
    try:
        return status, (json.loads(text) if text.strip() else None)
    except ValueError:
        return status, text


def wait_for(url: str, *, headers=None, timeout: int = 300, accept=(200,), what: str = "") -> bool:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, _ = http("GET", url, headers=headers, timeout=10)
        if status in accept:
            return True
        last = status
        time.sleep(3)
    warn(f"{what or url} did not come up within {timeout}s (last status {last})")
    return False


# TrueNAS: the docker command needs root there, so apps are stopped/started through the
# middleware instead. An app's containers are named after it (immich: immich_server, ...).
TRUENAS_APP_OF = {"immich_server": "immich"}


def midclt(method: str, *params, job: bool = False, timeout: int = 600):
    """Call the TrueNAS middleware as the logged-in admin (no sudo needed). None on failure."""
    cmd = ["midclt", "call", *(["-j"] if job else []), method, *(json.dumps(p) for p in params)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    out = r.stdout.strip().splitlines()
    try:
        val = json.loads(out[-1]) if out else True
    except ValueError:
        return True
    return True if val is None else val      # jobs like app.stop answer null: that's success


def truenas_app_state(app: str) -> str:
    """RUNNING / STOPPED / DEPLOYING / CRASHED / '' (no such app)."""
    rows = midclt("app.query", [["name", "=", app]], {"select": ["name", "state"]})
    return rows[0].get("state", "") if isinstance(rows, list) and rows else ""


def docker(*args: str) -> bool:
    if truenas() and args and args[0] in ("stop", "start", "restart"):
        app = TRUENAS_APP_OF.get(args[-1], args[-1])
        if args[0] in ("stop", "restart") and midclt("app.stop", app, job=True) is None:
            return False
        if args[0] in ("start", "restart"):
            return midclt("app.start", app, job=True) is not None
        return True
    try:
        return subprocess.run(["docker", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except FileNotFoundError:
        return False


def container_running(name: str) -> bool:
    if truenas():
        return truenas_app_state(TRUENAS_APP_OF.get(name, name)) == "RUNNING"
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "true"


def set_fields(item: dict, values: dict) -> dict:
    for f in item.get("fields", []):
        if f.get("name") in values:
            f["value"] = values[f["name"]]
    return item


# --------------------------------------------------------------------------- *arr
class Arr:
    def __init__(self, app: str):
        self.app = app
        c = CATALOG[app]
        self.base = f"{local_url(app)}/api/{c['arr']}"
        self.headers = {"X-Api-Key": S.get(api_key_name(app))}

    def call(self, method: str, path: str, body=None, timeout: int = 60):
        return http(method, self.base + path, json_body=body, headers=self.headers, timeout=timeout)

    def wait(self) -> bool:
        return wait_for(self.base + "/system/status", headers=self.headers, what=self.app)

    def ensure_auth(self) -> None:
        st, host = self.call("GET", "/config/host")
        if st != 200 or not isinstance(host, dict):
            return warn(f"{self.app}: could not read host config ({st})")
        bypass = truthy(env("ARR_AUTH_LOCAL_BYPASS", "no"))
        want_req = "disabledForLocalAddresses" if bypass else "enabled"
        if (host.get("username") == app_user() and str(host.get("authenticationMethod")).lower() == "forms"
                and host.get("authenticationRequired") == want_req and not app_password_changed()):
            return
        host.update(authenticationMethod="forms", authenticationRequired=want_req,
                    username=app_user(), password=app_password(), passwordConfirmation=app_password())
        if bypass and not host.get("allowedHosts"):
            host["allowedHosts"] = arr_allowed_hosts(self.app)
        st, body = self.call("PUT", f"/config/host/{host.get('id', 1)}", host)
        if st in (200, 202):
            ok(f"{self.app}: login set ({app_user()})")
        else:
            warn(f"{self.app}: setting login failed ({st}): {str(body)[:200]}")

    def ensure_root_folder(self) -> None:
        rel = env(CATALOG[self.app]["lib"])
        path = f"/data/{rel}".rstrip("/")
        st, folders = self.call("GET", "/rootfolder")
        if st == 200 and any(f.get("path", "").rstrip("/") == path for f in folders):
            return
        body: dict = {"path": path}
        if self.app == "lidarr":
            _, qps = self.call("GET", "/qualityprofile")
            _, mps = self.call("GET", "/metadataprofile")
            body.update(name="Music", defaultQualityProfileId=(qps or [{}])[0].get("id", 1),
                        defaultMetadataProfileId=(mps or [{}])[0].get("id", 1),
                        defaultMonitorOption="all", defaultNewItemMonitorOption="all", defaultTags=[])
        st, resp = self.call("POST", "/rootfolder", body)
        if st in (200, 201):
            ok(f"{self.app}: root folder {path}")
        else:
            warn(f"{self.app}: adding root folder {path} failed ({st}): {str(resp)[:200]}")

    def ensure_from_schema(self, resource: str, implementation: str, name: str, fields: dict,
                           extra: dict | None = None, refresh: tuple[str, ...] = ()) -> None:
        """Add it once. `refresh`: fields brought up to date on an existing one (e.g. the
        password after the app password changed)."""
        st, existing = self.call("GET", f"/{resource}")
        cur = next((x for x in existing or [] if x.get("name") == name), None) if st == 200 else None
        if cur:
            want = {k: fields[k] for k in refresh if k in fields}
            if want:
                cur = set_fields(cur, want)
                st, _ = self.call("PUT", f"/{resource}/{cur['id']}?forceSave=true", cur, timeout=90)
                (ok if st in (200, 202) else warn)(f"{self.app}: {name} " + ("updated" if st in (200, 202) else f"not updated ({st})"))
            return
        st, schema = self.call("GET", f"/{resource}/schema")
        item = next((s for s in (schema or []) if s.get("implementation") == implementation), None)
        if not item:
            return warn(f"{self.app}: no {implementation} in {resource} schema ({st})")
        item = set_fields(dict(item), fields)
        item["name"] = name
        if "enable" in item:
            item["enable"] = True
        if resource == "notification":
            for k in list(item):
                if k.startswith("on") and isinstance(item[k], bool):
                    item[k] = bool(item.get("supports" + k[0].upper() + k[1:], True))
        item.update(extra or {})
        st, resp = self.call("POST", f"/{resource}", item, timeout=90)
        if st not in (200, 201):
            st2, resp2 = self.call("POST", f"/{resource}?forceSave=true", item, timeout=90)
            if st2 in (200, 201):
                warn(f"{self.app}: saved {name} but its connection test failed – check it in the UI")
                return
            return warn(f"{self.app}: adding {name} failed ({st}): {str(resp)[:300]}")
        ok(f"{self.app}: added {resource} '{name}'")


def wire_arr(app: str) -> None:
    a = Arr(app)
    if not a.wait():
        return
    a.ensure_auth()
    c = CATALOG[app]
    if app != "prowlarr":
        a.ensure_root_folder()
    cat_field = c.get("cat_field", "category")
    cat = c.get("cat", "prowlarr")
    if is_on("qbittorrent"):
        a.ensure_from_schema("downloadclient", "QBittorrent", "qBittorrent", {
            "host": internal_host("qbittorrent"), "port": internal_port("qbittorrent"), "useSsl": False,
            "username": app_user(), "password": app_password(), cat_field: cat},
            refresh=("username", "password") if app_password_changed() else ())
    if is_on("sabnzbd"):
        a.ensure_from_schema("downloadclient", "Sabnzbd", "SABnzbd", {
            "host": internal_host("sabnzbd"), "port": internal_port("sabnzbd"), "useSsl": False,
            "apiKey": S.get("SABNZBD_API_KEY"), cat_field: cat})
    if app == "prowlarr":
        for target in ("sonarr", "radarr", "lidarr"):
            if is_on(target):
                a.ensure_from_schema("applications", target.capitalize(), CATALOG[target]["title"], {
                    "prowlarrUrl": internal_url("prowlarr"), "baseUrl": internal_url(target),
                    "apiKey": S.get(api_key_name(target))}, {"syncLevel": "fullSync"})
        wire_prowlarr_indexers(a)
    elif is_on("plex") and S.get("PLEX_TOKEN"):
        a.ensure_from_schema("notification", "PlexServer", "Plex", {
            "host": env("HOST_IP"), "port": 32400, "useSsl": False,
            "authToken": S.get("PLEX_TOKEN"), "updateLibrary": True})


def prowlarr_indexer_specs() -> list[tuple[str, str]]:
    """PROWLARR_INDEXERS="nzbgeek=KEY drunkenslug=KEY" plus NZBGEEK_API_KEY as a shortcut."""
    specs: dict[str, str] = {}
    if env("NZBGEEK_API_KEY"):
        specs["nzbgeek"] = env("NZBGEEK_API_KEY")
    for item in env("PROWLARR_INDEXERS").split():
        if "=" in item:
            name, key = item.split("=", 1)
            specs[name.strip().lower()] = key.strip()
    return list(specs.items())


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def wire_prowlarr_indexers(a: "Arr") -> None:
    """Add API-key indexers (NZBgeek, ...) to Prowlarr; its full sync pushes them to the *arrs."""
    specs = prowlarr_indexer_specs()
    if not specs:
        return
    st, existing = a.call("GET", "/indexer")
    have = {_norm(x.get("definitionName")) for x in existing or []} | {_norm(x.get("name")) for x in existing or []}
    todo = [(n, k) for n, k in specs if _norm(n) not in have]
    if not todo:
        return
    st, schema = a.call("GET", "/indexer/schema", timeout=120)
    if st != 200 or not isinstance(schema, list):
        return warn(f"prowlarr: could not read the indexer list ({st})")
    _, profiles = a.call("GET", "/appprofile")
    profile_id = (profiles or [{}])[0].get("id", 1) if isinstance(profiles, list) else 1
    added = False
    for name, key in todo:
        item = next((s for s in schema if _norm(s.get("definitionName")) == _norm(name)), None) \
            or next((s for s in schema if _norm(s.get("name")) == _norm(name)), None)
        if not item:
            warn(f"prowlarr: no indexer called '{name}' (use the name shown in Prowlarr's Add Indexer list)")
            continue
        item = dict(item)
        if not any(f.get("name") == "apiKey" for f in item.get("fields", [])):
            warn(f"prowlarr: {item.get('name', name)} doesn't use an API key – add it in the Prowlarr UI")
            continue
        set_fields(item, {"apiKey": key})
        item.update(enable=True, appProfileId=profile_id, priority=item.get("priority") or 25)
        st, resp = a.call("POST", "/indexer", item, timeout=120)
        if st in (200, 201):
            ok(f"prowlarr: indexer {item.get('name', name)} added")
            added = True
        else:
            msg = resp[0].get("errorMessage") if isinstance(resp, list) and resp and isinstance(resp[0], dict) else str(resp)[:200]
            warn(f"prowlarr: adding {item.get('name', name)} failed ({st}): {msg} – check the API key")
    if added:
        a.call("POST", "/command", {"name": "ApplicationIndexerSync"})
        ok("prowlarr: indexers synced to " + ", ".join(t for t in ("sonarr", "radarr", "lidarr") if is_on(t)))


# --------------------------------------------------------------------------- qBittorrent / SABnzbd
def qbit_login_ok(st: int, body) -> bool:
    """qBittorrent 4.x answers a good login with 200 "Ok.", 5.x with 204 and no body."""
    return (st == 200 and str(body).strip() == "Ok.") or st == 204


def wire_qbit() -> None:
    base = local_url("qbittorrent")
    if not wait_for(base + "/api/v2/app/version", accept=(200, 401, 403), what="qbittorrent"):
        return
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    hdr = {"Referer": base, "Origin": base}
    st, body = http("POST", base + "/api/v2/auth/login", form={"username": app_user(), "password": app_password()},
                    headers=hdr, opener=opener)
    if not qbit_login_ok(st, body) and app_password_changed():   # still the old one: change it
        st, body = http("POST", base + "/api/v2/auth/login",
                        form={"username": app_user(), "password": previous_app_password()}, headers=hdr, opener=opener)
        if qbit_login_ok(st, body):
            http("POST", base + "/api/v2/app/setPreferences", form={"json": json.dumps({"web_ui_password": app_password()})},
                 headers=hdr, opener=opener)
            ok("qbittorrent: login changed to the new app password")
    if not qbit_login_ok(st, body):
        return warn(f"qbittorrent: login failed ({st} {str(body)[:60]}) – was the config created before nebula?")
    dl = env("DL_TORRENTS", "torrents")
    _, cats = http("GET", base + "/api/v2/torrents/categories", headers=hdr, opener=opener)
    for cat in ("tv", "movies", "music", "prowlarr"):
        if not isinstance(cats, dict) or cat not in cats:
            http("POST", base + "/api/v2/torrents/createCategory",
                 form={"category": cat, "savePath": f"/data/{dl}/{cat}"}, headers=hdr, opener=opener)
    prefs = {"save_path": f"/data/{dl}", "temp_path_enabled": False, "web_ui_host_header_validation_enabled": False}
    if host_net():
        # every app on this server reaches qBittorrent from the server's own IP: one app with
        # a stale password would get that IP banned for an hour, and with it every other app
        prefs.update(bypass_auth_subnet_whitelist_enabled=True, bypass_auth_subnet_whitelist=f"{env('HOST_IP')}/32")
    http("POST", base + "/api/v2/app/setPreferences", form={"json": json.dumps(prefs)}, headers=hdr, opener=opener)
    ok("qbittorrent: categories tv/movies/music ready")
    if host_net():
        st, body = http("POST", f"http://{env('HOST_IP')}:{CATALOG['qbittorrent']['port']}/api/v2/auth/login",
                        form={"username": app_user(), "password": app_password()}, headers=hdr)
        if st == 403 and "banned" in str(body):
            info("qbittorrent: the server's own IP was banned (old password) – restarting it to clear that")
            docker("restart", "qbittorrent")


def wire_sab() -> None:
    key = S.get("SABNZBD_API_KEY")
    url = f"{local_url('sabnzbd')}/api?mode=version&output=json&apikey={key}"
    if wait_for(url, what="sabnzbd"):
        ok("sabnzbd: API key verified")
        if app_password_changed():
            for kw, val in (("username", app_user()), ("password", app_password())):
                q = urllib.parse.urlencode({"mode": "set_config", "section": "misc", "keyword": kw, "value": val,
                                            "output": "json", "apikey": key})
                http("GET", f"{local_url('sabnzbd')}/api?{q}")
            ok("sabnzbd: login changed to the new app password")
        # the categories the apps send downloads with (also on a SABnzbd set up before nebula)
        _, have = http("GET", f"{local_url('sabnzbd')}/api?mode=get_cats&output=json&apikey={key}")
        have = set((have or {}).get("categories") or []) if isinstance(have, dict) else set()
        for cat in ("tv", "movies", "music", "prowlarr"):
            if cat not in have:
                q = urllib.parse.urlencode({"mode": "set_config", "section": "categories", "keyword": cat,
                                            "dir": cat, "output": "json", "apikey": key})
                http("GET", f"{local_url('sabnzbd')}/api?{q}")
        if env("USENET_HOST"):
            sab_ensure_server(key)
        else:
            warn("sabnzbd: no usenet server configured – add one in SABnzbd (Config > Servers)")


def sab_ensure_server(key: str) -> None:
    """The usenet server from USENET_* – also on a SABnzbd that was set up earlier
    (preseed only writes it into a brand-new sabnzbd.ini)."""
    base = local_url("sabnzbd")
    host = env("USENET_HOST")
    _, cfg = http("GET", f"{base}/api?mode=get_config&section=servers&output=json&apikey={key}")
    servers = ((cfg or {}).get("config") or {}).get("servers") or [] if isinstance(cfg, dict) else []
    if any(srv.get("host") == host for srv in servers):
        return
    q = urllib.parse.urlencode({
        "mode": "set_config", "section": "servers", "keyword": host, "name": host, "displayname": host,
        "host": host, "port": env("USENET_PORT", "563"), "username": env("USENET_USERNAME"),
        "password": env("USENET_PASSWORD"), "connections": env("USENET_CONNECTIONS", "20"),
        "ssl": 1 if truthy(env("USENET_SSL", "yes")) else 0, "ssl_verify": 2, "enable": 1,
        "output": "json", "apikey": key})
    st, _ = http("GET", f"{base}/api?{q}")
    _, cfg = http("GET", f"{base}/api?mode=get_config&section=servers&output=json&apikey={key}")
    servers = ((cfg or {}).get("config") or {}).get("servers") or [] if isinstance(cfg, dict) else []
    if any(srv.get("host") == host for srv in servers):
        ok(f"sabnzbd: usenet server {host} added")
    else:
        warn(f"sabnzbd: adding the usenet server {host} failed ({st}) – add it in SABnzbd (Config > Servers)")


# --------------------------------------------------------------------------- Bazarr
def wire_bazarr() -> None:
    cfg = app_data("bazarr") / "config" / "config.yaml"
    deadline = time.time() + 240
    while not cfg.exists() and time.time() < deadline:
        time.sleep(3)
    if not cfg.exists():
        return warn("bazarr: config.yaml never appeared")
    try:
        import yaml  # type: ignore
    except ImportError:
        return warn("bazarr: python3-yaml missing; skipping")

    def desired_changes(data: dict) -> bool:
        changed = False
        general = data.setdefault("general", {})
        for app in ("sonarr", "radarr"):
            if not is_on(app):
                continue
            want = {"ip": app, "port": CATALOG[app]["port"], "apikey": S.get(api_key_name(app)),
                    "base_url": "/", "ssl": False}
            section = data.setdefault(app, {})
            if any(section.get(k) != v for k, v in want.items()) or not general.get(f"use_{app}"):
                section.update(want)
                general[f"use_{app}"] = True
                changed = True
        auth = data.setdefault("auth", {})
        pw = hashlib.md5(app_password().encode()).hexdigest()
        if auth.get("type") != "form" or auth.get("username") != app_user() or auth.get("password") != pw:
            auth.update(type="form", username=app_user(), password=pw)
            changed = True
        return changed

    data = yaml.safe_load(cfg.read_text()) or {}
    if desired_changes(data):
        docker("stop", "bazarr")
        data = yaml.safe_load(cfg.read_text()) or {}
        desired_changes(data)
        cfg.write_text(yaml.safe_dump(data, default_flow_style=False, sort_keys=False))
        chown_tree(cfg.parent)
        docker("start", "bazarr")
        ok("bazarr: connected to " + ", ".join(a for a in ("sonarr", "radarr") if is_on(a)) + "; login set")
        warn("bazarr: pick your subtitle languages + providers once in the Bazarr UI (Settings > Languages)")
    key = (data.get("auth") or {}).get("apikey")
    if key:
        S.set("BAZARR_API_KEY", key)


# --------------------------------------------------------------------------- Plex
PLEX_TV = "https://plex.tv"


def plex_tv(path: str) -> str:
    return env("PLEX_TV_BASE", PLEX_TV) + path


def plex_headers(token: str = "") -> dict:
    h = {"Accept": "application/json", "X-Plex-Product": "Nebula", "X-Plex-Version": "1.0",
         "X-Plex-Client-Identifier": S.ensure("PLEX_CLIENT_ID", lambda: "nebula-" + pysecrets.token_hex(8)),
         "X-Plex-Device-Name": f"nebula setup on {env('HOST_NAME', 'server')}"}
    if token:
        h["X-Plex-Token"] = token
    return h


def plex_prefs() -> Path:
    return app_data("plex") / "Library" / "Application Support" / "Plex Media Server" / "Preferences.xml"


def plex_token() -> str:
    p = plex_prefs()
    if not p.exists():
        return ""
    try:
        return ET.parse(p).getroot().get("PlexOnlineToken", "")
    except ET.ParseError:
        return ""


def plex_account_token() -> str:
    return env("PLEX_ACCOUNT_TOKEN") or S.get("PLEX_ACCOUNT_TOKEN")


def plex_account(token: str) -> dict | None:
    st, body = http("GET", plex_tv("/api/v2/user"), headers=plex_headers(token))
    return body if st == 200 and isinstance(body, dict) else None


def plex_pass(account: dict | None) -> bool:
    sub = (account or {}).get("subscription") or {}
    return bool(sub.get("active"))


def cmd_plex_login(timeout: int = 600) -> int:
    """Sign in to plex.tv with a plex.tv/link code (works with Google/Apple sign-in too)
    and keep the account token, so nebula can claim the server itself."""
    tok = plex_account_token()
    acct = plex_account(tok) if tok else None
    if acct:
        ok(f"plex: signed in as {acct.get('username') or acct.get('email')}"
           f" (Plex Pass: {'yes' if plex_pass(acct) else 'no'})")
        return 0
    st, pin = http("POST", plex_tv("/api/v2/pins?strong=false"), headers=plex_headers())
    if st not in (200, 201) or not isinstance(pin, dict) or not pin.get("code"):
        warn(f"plex: could not get a sign-in code from plex.tv ({st})")
        return 1
    print()
    print(_c("1", "  Sign in to Plex") + " (your Plex Pass account):")
    print(f"    1. Open {_c('1;36', 'https://plex.tv/link')} on your phone or computer and sign in as usual")
    print(f"    2. Enter this code:  {_c('1;35', ' '.join(pin['code']))}")
    print(f"    Waiting for you... (Ctrl-C to skip; run `{nebula_cmd()} plex-login` later)", flush=True)
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            st, cur = http("GET", plex_tv(f"/api/v2/pins/{pin['id']}"), headers=plex_headers())
            if st == 200 and isinstance(cur, dict) and cur.get("authToken"):
                S.set("PLEX_ACCOUNT_TOKEN", cur["authToken"])
                acct = plex_account(cur["authToken"])
                ok(f"plex: signed in as {(acct or {}).get('username') or (acct or {}).get('email') or 'your account'}"
                   f" (Plex Pass: {'yes' if plex_pass(acct) else 'no'})")
                return 0
            time.sleep(2)
    except KeyboardInterrupt:
        print()
    warn("plex: sign-in skipped – run `sudo nebula plex-login` to claim the server later")
    return 1


def plex_claim(base: str, account_token: str) -> bool:
    """Claim the running, unclaimed server for the signed-in account (no 4-minute
    PLEX_CLAIM race, no container recreate)."""
    st, body = http("GET", plex_tv("/api/claim/token.json"), headers=plex_headers(account_token))
    claim = body.get("token") if st == 200 and isinstance(body, dict) else None
    if not claim:
        warn(f"plex: could not get a claim token from plex.tv ({st})")
        return False
    st, _ = http("POST", f"{base}/myplex/claim?{urllib.parse.urlencode({'token': claim})}",
                 headers=plex_headers())
    if st not in (200, 201):
        warn(f"plex: the server refused the claim ({st})")
        return False
    return True


def gpu_info() -> dict:
    """What hardware transcoding this host can offer. NEBULA_GPU (json) overrides, for tests."""
    if env("NEBULA_GPU"):
        return json.loads(env("NEBULA_GPU"))
    vendors = set()
    for f in Path("/sys/class/drm").glob("card*/device/vendor"):
        try:
            vendors.add(f.read_text().strip().lower())
        except OSError:
            pass
    render = any(Path("/dev/dri").glob("renderD*"))
    nvidia_card = "0x10de" in vendors or Path("/dev/nvidia0").exists()
    nvidia_ready = False
    if nvidia_card and shutil.which("nvidia-smi") and shutil.which("docker"):
        smi = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True)
        rt = subprocess.run(["docker", "info", "--format", "{{json .Runtimes}}"], capture_output=True, text=True)
        nvidia_ready = smi.returncode == 0 and "nvidia" in rt.stdout
    return {"intel": "0x8086" in vendors and render, "amd": "0x1002" in vendors and render,
            "vaapi": render, "nvidia_card": nvidia_card, "nvidia": nvidia_ready}


def hw_transcode_on() -> bool:
    return env("PLEX_HW_TRANSCODE", "auto").lower() not in ("off", "no", "false", "0")


def gpu_label(g: dict) -> str:
    names = [n for n, k in (("Intel Quick Sync", "intel"), ("AMD VAAPI", "amd"), ("NVIDIA NVENC", "nvidia")) if g.get(k)]
    if not names and g.get("vaapi"):
        names = ["VAAPI"]
    return " + ".join(names)


def plex_set_prefs(base: str, token: str, prefs: dict) -> list[str]:
    failed = []
    for k, v in prefs.items():
        st, _ = http("PUT", f"{base}/:/prefs?{urllib.parse.urlencode({k: v, 'X-Plex-Token': token})}")
        if st not in (200, 204):
            failed.append(k)
    return failed


def wire_plex() -> None:
    base = local_url("plex")
    if not wait_for(base + "/identity", what="plex"):
        return
    token = plex_token()
    acct_token = plex_account_token()
    if not token and acct_token and plex_claim(base, acct_token):
        for _ in range(20):
            token = plex_token()
            if token:
                break
            time.sleep(3)
        if token:
            ok("plex: server claimed for your account")
    if not token:
        for _ in range(10):          # a PLEX_CLAIM given at container start may still be processing
            token = plex_token()
            if token:
                break
            time.sleep(3)
    if not token:
        return warn("plex: not claimed yet – run `sudo nebula plex-login` (or sign in at "
                    f"http://{env('HOST_IP')}:32400/web), then: sudo nebula wire plex sonarr radarr lidarr")
    S.set("PLEX_TOKEN", token)
    # right after a claim the server answers 403 to its new token for a little while
    for _ in range(40):
        st, _ = http("GET", f"{base}/:/prefs?{urllib.parse.urlencode({'X-Plex-Token': token})}", timeout=10)
        if st == 200:
            break
        time.sleep(3)
    else:
        warn("plex: the server doesn't accept its token yet – re-run later: sudo nebula wire plex sonarr radarr")

    acct = plex_account(acct_token or token)
    has_pass = plex_pass(acct)
    g = gpu_info()
    prefs = {
        "FriendlyName": env("PLEX_SERVER_NAME") or env("HOST_NAME", "nebula"),
        # NAS shares can drop out: never let a scan of an offline share empty the library.
        "autoEmptyTrash": 0,
        # SMB has no file-change events; the *arr apps notify Plex, plus an hourly scan as a safety net.
        "ScheduledLibraryUpdatesEnabled": 1,
        "ScheduledLibraryUpdateInterval": 3600,
    }
    hw = hw_transcode_on() and (g.get("vaapi") or g.get("nvidia"))
    if hw:
        prefs.update(HardwareAcceleratedCodecs=1, HardwareAcceleratedEncoders=1)
    failed = plex_set_prefs(base, token, prefs)
    if failed:
        warn(f"plex: could not set {', '.join(failed)}")
    ok(f"plex: server '{prefs['FriendlyName']}' configured (trash kept when shares go offline, hourly scans)")
    if hw:
        ok(f"plex: hardware transcoding enabled ({gpu_label(g)})")
        if acct and not has_pass:
            warn("plex: hardware transcoding needs Plex Pass – it is switched on and starts working once the account has it")
    elif hw_transcode_on() and g.get("nvidia_card"):
        warn("plex: NVIDIA GPU found but not usable by Docker (driver or nvidia-container-toolkit missing) – software transcoding for now")
    elif hw_transcode_on():
        info("plex: no GPU found – using software transcoding")

    q = {"X-Plex-Token": token}
    st, body = http("GET", f"{base}/library/sections?{urllib.parse.urlencode(q)}")
    have = set()
    if st == 200 and isinstance(body, dict):
        for d in body.get("MediaContainer", {}).get("Directory", []) or []:
            for loc in d.get("Location", []) or []:
                have.add(loc.get("path", "").rstrip("/"))
    libs = [("Movies", "movie", "tv.plex.agents.movie", "Plex Movie", "LIB_MOVIES"),
            ("TV Shows", "show", "tv.plex.agents.series", "Plex TV Series", "LIB_TV"),
            ("Music", "artist", "tv.plex.agents.music", "Plex Music", "LIB_MUSIC")]
    for name, typ, agent, scanner, var in libs:
        if not env(var):            # left out in the wizard (e.g. no music)
            continue
        path = f"/data/{env(var)}".rstrip("/")
        if path in have:
            continue
        params = dict(q, name=name, type=typ, agent=agent, scanner=scanner, language="en-US", location=path)
        st, resp = http("POST", f"{base}/library/sections?{urllib.parse.urlencode(params)}")
        if st in (200, 201):
            ok(f"plex: library '{name}' -> {path}")
        else:
            warn(f"plex: creating library {name} failed ({st})")


# --------------------------------------------------------------------------- Tautulli
def tautulli_config(machine_id: str, plex_token_value: str) -> bool:
    """Write Plex + login + API settings into Tautulli's config.ini (other keys are kept).
    Returns True when something changed."""
    import configparser
    path = app_data("tautulli") / "config.ini"
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str
    if path.exists():
        cfg.read(path)
    host = env("HOST_IP", "127.0.0.1")
    want = {
        "General": {"first_run_complete": "1", "launch_browser": "0", "http_port": "8181",
                    "http_username": app_user(), "http_password": app_password(), "http_hash_password": "0",
                    "api_enabled": "1", "api_key": S.get("TAUTULLI_API_KEY")},
        "PMS": {"pms_ip": host, "pms_port": "32400", "pms_ssl": "0", "pms_is_remote": "0",
                "pms_url": f"http://{host}:32400", "pms_url_manual": "0", "pms_token": plex_token_value,
                "pms_identifier": machine_id, "pms_name": env("PLEX_SERVER_NAME") or env("HOST_NAME", "nebula")},
    }
    changed = False
    for section, values in want.items():
        if not cfg.has_section(section):
            cfg.add_section(section)
        for k, v in values.items():
            # once Tautulli has hashed the password, a matching plain one would just undo that
            if k in ("http_password", "http_hash_password") and cfg.get("General", "http_hash_password", fallback="0") == "1" \
                    and cfg.get("General", "http_username", fallback="") == app_user():
                continue
            if cfg.get(section, k, fallback=None) != v:
                cfg.set(section, k, v)
                changed = True
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as fh:
            cfg.write(fh)
        os.chmod(path, 0o600)
        chown_tree(path.parent)
    return changed


def wire_tautulli() -> None:
    token = S.get("PLEX_TOKEN") or plex_token()
    if not is_on("plex") or not token:
        return warn("tautulli: Plex isn't claimed yet – run `sudo nebula plex-login`, then: sudo nebula wire tautulli")
    st, ident = http("GET", local_url("plex") + "/identity")
    machine_id = (ident or {}).get("MediaContainer", {}).get("machineIdentifier", "") if isinstance(ident, dict) else ""
    if not machine_id:
        return warn(f"tautulli: could not read Plex's server ID ({st})")
    # Tautulli rewrites config.ini when it stops, so stop it before editing.
    running = container_running("tautulli")
    cfg_path = app_data("tautulli") / "config.ini"
    if not running or tautulli_config_needed(machine_id, token, cfg_path):
        if running:
            docker("stop", "tautulli")
        changed = tautulli_config(machine_id, token)
        if running or changed:
            docker("start", "tautulli")
        if changed:
            ok("tautulli: connected to Plex; login and API key set")
    url = f"{local_url('tautulli')}/api/v2?apikey={S.get('TAUTULLI_API_KEY')}&cmd=get_server_friendly_name"
    if wait_for(url, what="tautulli", timeout=180):
        st, body = http("GET", url)
        if isinstance(body, dict) and body.get("response", {}).get("result") == "success":
            ok(f"tautulli: talking to Plex server '{body['response'].get('data')}'")
        else:
            warn(f"tautulli: API answered but not with Plex's name: {str(body)[:120]}")


def tautulli_config_needed(machine_id: str, token: str, path: Path) -> bool:
    if not path.exists():
        return True
    import configparser
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str
    cfg.read(path)
    return (cfg.get("PMS", "pms_token", fallback="") != token
            or cfg.get("PMS", "pms_identifier", fallback="") != machine_id
            or cfg.get("General", "api_key", fallback="") != S.get("TAUTULLI_API_KEY")
            or cfg.get("General", "first_run_complete", fallback="0") != "1")


# --------------------------------------------------------------------------- Seerr
class Seerr:
    """Seerr (Overseerr's successor) – same /api/v1 as Overseerr."""

    def __init__(self):
        self.base = local_url("seerr") + "/api/v1"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.key = S.get("SEERR_API_KEY")

    def call(self, method: str, path: str, body=None, timeout: int = 60):
        hdr = {"X-Api-Key": self.key} if self.key else {}
        return http(method, self.base + path, json_body=body, headers=hdr, timeout=timeout, opener=self.opener)


def _pick_profile(profiles: list, wanted: str) -> dict:
    return next((p for p in profiles if _norm(p.get("name")) == _norm(wanted)), None) or (profiles or [{}])[0]


def _seerr_arr(sr: Seerr, app: str) -> None:
    st, existing = sr.call("GET", f"/settings/{app}")
    if st == 200 and isinstance(existing, list) and existing:
        return
    c = CATALOG[app]
    conn = {"hostname": internal_host(app), "port": internal_port(app), "apiKey": S.get(api_key_name(app)),
            "useSsl": False, "baseUrl": ""}
    st, test = sr.call("POST", f"/settings/{app}/test", conn)
    if st != 200 or not isinstance(test, dict):
        return warn(f"seerr: can't reach {app} ({st}): {str(test)[:150]}")
    prof = _pick_profile(test.get("profiles") or [], env("SEERR_QUALITY_PROFILE", "HD-1080p"))
    want_root = f"/data/{env(c['lib'])}".rstrip("/")
    roots = [r.get("path", "").rstrip("/") for r in test.get("rootFolders") or []]
    root = want_root if want_root in roots else (roots[0] if roots else want_root)
    body = dict(conn, name=c["title"], activeProfileId=prof.get("id"), activeProfileName=prof.get("name"),
                activeDirectory=root, is4k=False, isDefault=True, syncEnabled=True, preventSearch=False,
                externalUrl=public_href(app), tags=[])
    if app == "radarr":
        body["minimumAvailability"] = "released"
    else:
        body.update(enableSeasonFolders=True, seriesType="standard", animeSeriesType="anime",
                    activeAnimeProfileId=prof.get("id"), activeAnimeProfileName=prof.get("name"),
                    activeAnimeDirectory=root)
        langs = test.get("languageProfiles") or []
        if langs:
            body.update(activeLanguageProfileId=langs[0].get("id"), activeAnimeLanguageProfileId=langs[0].get("id"))
    st, resp = sr.call("POST", f"/settings/{app}", body)
    if st in (200, 201):
        ok(f"seerr: {c['title']} connected (profile {prof.get('name')}, folder {root})")
    else:
        warn(f"seerr: adding {app} failed ({st}): {str(resp)[:200]}")


def wire_seerr() -> None:
    sr = Seerr()
    if not wait_for(sr.base + "/status", what="seerr", timeout=240):
        return
    # 1. An admin: the Plex account you signed in with in the wizard
    if not sr.key:
        acct = plex_account_token()
        if not acct:
            return warn("seerr: needs your Plex sign-in – run `sudo nebula plex-login`, then: sudo nebula wire seerr")
        st, user = sr.call("POST", "/auth/plex", {"authToken": acct})
        if st not in (200, 201):
            return warn(f"seerr: signing in with your Plex account failed ({st}): {str(user)[:150]}")
        st, main = sr.call("GET", "/settings/main")
        if st != 200 or not isinstance(main, dict) or not main.get("apiKey"):
            return warn(f"seerr: signed in but couldn't read its API key ({st}) – is this Plex account the Seerr owner?")
        S.set("SEERR_API_KEY", main["apiKey"])
        sr.key = main["apiKey"]
        ok(f"seerr: admin is your Plex account ({(user or {}).get('displayName') or (user or {}).get('email') or 'signed in'})")
    # 2. Plex server + libraries
    st, plex = sr.call("GET", "/settings/plex")
    if is_on("plex") and not (isinstance(plex, dict) and plex.get("machineId")):
        st, resp = sr.call("POST", "/settings/plex", {"ip": env("HOST_IP"), "port": 32400, "useSsl": False})
        if st not in (200, 201):
            warn(f"seerr: connecting Plex failed ({st}): {str(resp)[:150]}")
        else:
            st, libs = sr.call("GET", "/settings/plex/library?sync=true", timeout=120)
            ids = [str(lib["id"]) for lib in libs or [] if isinstance(lib, dict)] if isinstance(libs, list) else []
            if ids:
                sr.call("GET", f"/settings/plex/library?enable={','.join(ids)}")
            ok(f"seerr: Plex connected ({len(ids)} libraries)")
    # 3. Sonarr + Radarr
    for app in ("radarr", "sonarr"):
        if is_on(app):
            _seerr_arr(sr, app)
    # 4. Its public address, then finish the setup wizard
    sr.call("POST", "/settings/main", {"applicationUrl": public_href("seerr")})
    st, pub = sr.call("GET", "/settings/public")
    if not (isinstance(pub, dict) and pub.get("initialized")):
        st, _ = sr.call("POST", "/settings/initialize")
        if st in (200, 201):
            ok("seerr: setup finished – share http(s)://requests.<your domain> or port 5055 with your Plex users")


# --------------------------------------------------------------------------- Jellyfin
JF_AUTH = 'MediaBrowser Client="Nebula", Device="nebula", DeviceId="nebula-setup", Version="1.0"'


def wire_jellyfin() -> None:
    base = local_url("jellyfin")
    if not wait_for(base + "/System/Info/Public", what="jellyfin"):
        return
    _, pub = http("GET", base + "/System/Info/Public")
    hdr = {"Authorization": JF_AUTH}
    if isinstance(pub, dict) and not pub.get("StartupWizardCompleted"):
        http("POST", base + "/Startup/Configuration", headers=hdr,
             json_body={"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"})
        http("GET", base + "/Startup/User", headers=hdr)
        http("POST", base + "/Startup/User", headers=hdr, json_body={"Name": app_user(), "Password": app_password()})
        http("POST", base + "/Startup/RemoteAccess", headers=hdr,
             json_body={"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False})
        st, _ = http("POST", base + "/Startup/Complete", headers=hdr)
        if st in (200, 204):
            ok("jellyfin: setup wizard completed")
    st, auth = http("POST", base + "/Users/AuthenticateByName", headers=hdr,
                    json_body={"Username": app_user(), "Pw": app_password()})
    if st != 200 or not isinstance(auth, dict):
        return warn(f"jellyfin: login as {app_user()} failed ({st})")
    tok = {"Authorization": f'{JF_AUTH}, Token="{auth["AccessToken"]}"'}
    _, keys = http("GET", base + "/Auth/Keys", headers=tok)
    items = (keys or {}).get("Items", []) if isinstance(keys, dict) else []
    mine = next((k for k in items if k.get("AppName") == "nebula-homepage"), None)
    if not mine:
        http("POST", base + "/Auth/Keys?app=nebula-homepage", headers=tok)
        _, keys = http("GET", base + "/Auth/Keys", headers=tok)
        items = (keys or {}).get("Items", []) if isinstance(keys, dict) else []
        mine = next((k for k in items if k.get("AppName") == "nebula-homepage"), None)
    if mine:
        S.set("JELLYFIN_API_KEY", mine.get("AccessToken", ""))
    _, folders = http("GET", base + "/Library/VirtualFolders", headers=tok)
    have = {loc.rstrip("/") for f in (folders or []) for loc in f.get("Locations", [])} if isinstance(folders, list) else set()
    for name, ctype, var in (("Movies", "movies", "LIB_MOVIES"), ("Shows", "tvshows", "LIB_TV"), ("Music", "music", "LIB_MUSIC")):
        if not env(var):            # left out in the wizard (e.g. no music)
            continue
        path = f"/data/{env(var)}".rstrip("/")
        if path in have:
            continue
        q = urllib.parse.urlencode({"name": name, "collectionType": ctype, "paths": path, "refreshLibrary": "true"})
        st, _ = http("POST", f"{base}/Library/VirtualFolders?{q}", headers=tok, json_body={"LibraryOptions": {}})
        if st in (200, 204):
            ok(f"jellyfin: library '{name}' -> {path}")
        else:
            warn(f"jellyfin: creating library {name} failed ({st})")


# --------------------------------------------------------------------------- Immich
def wire_immich() -> None:
    base = local_url("immich") + "/api"
    if not wait_for(base + "/server/ping", timeout=600, what="immich"):
        return
    _, cfg = http("GET", base + "/server/config")
    if isinstance(cfg, dict) and not cfg.get("isInitialized", True):
        st, resp = http("POST", base + "/auth/admin-sign-up",
                        json_body={"email": app_email(), "password": app_password(), "name": app_user()})
        if st in (200, 201):
            ok(f"immich: admin account {app_email()} created")
        else:
            return warn(f"immich: admin sign-up failed ({st}): {str(resp)[:200]}")
    existing = S.get("IMMICH_API_KEY")
    if existing:
        st, _ = http("GET", base + "/users/me", headers={"x-api-key": existing})
        if st == 200:
            return
    st, login = http("POST", base + "/auth/login", json_body={"email": app_email(), "password": app_password()})
    if st not in (200, 201) or not isinstance(login, dict):
        return warn(f"immich: login as {app_email()} failed ({st})")
    bearer = {"Authorization": f"Bearer {login['accessToken']}"}
    st, key = http("POST", base + "/api-keys", headers=bearer,
                   json_body={"name": "nebula-homepage", "permissions": ["all"]})
    if st in (200, 201) and isinstance(key, dict) and key.get("secret"):
        S.set("IMMICH_API_KEY", key["secret"])
        ok("immich: API key created for Homepage")
    else:
        warn(f"immich: creating API key failed ({st})")


# --------------------------------------------------------------------------- Nginx Proxy Manager
def npm_email() -> str:
    return env("NPM_EMAIL") or app_email()


def npm_password() -> str:
    return env("NPM_PASSWORD") or app_password()


def npm_token() -> str:
    """Log in to NPM and make sure its admin uses NPM_EMAIL / NPM_PASSWORD.

    Tries the wanted login first, then the last login nebula set, the shared app login
    and NPM's factory default; whichever works is then changed to the wanted one, so
    editing the NPM login in nebula.conf and re-running just works."""
    base = local_url("npm") + "/api"
    want = (npm_email(), npm_password())
    candidates = [want, (S.get("NPM_LOGIN_EMAIL"), S.get("NPM_LOGIN_PASSWORD")),
                  (app_email(), app_password()), ("admin@example.com", "changeme")]
    seen = set()
    for ident, secret in candidates:
        if not ident or not secret or (ident, secret) in seen:
            continue
        seen.add((ident, secret))
        token = npm_token_login(ident, secret)
        if not token:
            continue
        if (ident, secret) == want:
            S.set("NPM_LOGIN_EMAIL", want[0])
            S.set("NPM_LOGIN_PASSWORD", want[1])
            return token
        hdr = {"Authorization": f"Bearer {token}"}
        _, me = http("GET", base + "/users/me", headers=hdr)
        me = me if isinstance(me, dict) else {}
        uid = me.get("id", 1)
        st1, r1 = http("PUT", f"{base}/users/{uid}", headers=hdr, json_body={
            "name": me.get("name") or app_user(), "nickname": me.get("nickname") or app_user(),
            "email": want[0], "roles": ["admin"], "is_disabled": False})
        st2, r2 = http("PUT", f"{base}/users/{uid}/auth", headers=hdr, json_body={
            "type": "password", "current": secret, "secret": want[1]})
        if st1 == 200 and st2 in (200, 201):
            ok(f"npm: admin login changed from {ident} to {want[0]}")
            S.set("NPM_LOGIN_EMAIL", want[0])
            S.set("NPM_LOGIN_PASSWORD", want[1])
            return npm_token_login(*want) or token
        warn(f"npm: logged in as {ident} but could not change the login ({st1}/{st2}): {str(r2 or r1)[:150]}")
        return token
    return ""


def npm_token_login(ident: str, secret: str) -> str:
    st, body = http("POST", local_url("npm") + "/api/tokens", json_body={"identity": ident, "secret": secret})
    return body.get("token", "") if st == 200 and isinstance(body, dict) else ""


def proxy_targets() -> list[tuple[str, str, int]]:
    out = []
    for app in enabled():
        if app == "npm":
            out.append((CATALOG[app]["sub"], "npm", 81))
        else:
            out.append((CATALOG[app]["sub"], internal_host(app), internal_port(app)))
    if dockermgr_on():
        out.append(("dockermgr", env("HOST_IP", "127.0.0.1"), int(env("DOCKERMGR_WEB_PORT", "5050"))))
    return out


CF_API = "https://api.cloudflare.com/client/v4"


def tailscale_ip() -> str:
    if env("NEBULA_TAILSCALE_IP"):          # tests
        return env("NEBULA_TAILSCALE_IP")
    if not shutil.which("tailscale"):
        return ""
    r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True)
    return r.stdout.split()[0] if r.returncode == 0 and r.stdout.split() else ""


def tailnet_routes() -> list[str]:
    """Subnets reachable over the tailnet right now (this server's and every peer's active routes)."""
    if env("NEBULA_TS_ROUTES") or env("NEBULA_TAILSCALE_IP"):       # tests
        return [r for r in env("NEBULA_TS_ROUTES").split(",") if r]
    if not shutil.which("tailscale"):
        return []
    r = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True)
    try:
        st = json.loads(r.stdout)
    except ValueError:
        return []
    nodes = [st.get("Self") or {}] + list((st.get("Peer") or {}).values())
    return [route for n in nodes for route in (n.get("PrimaryRoutes") or [])]


def lan_on_tailnet() -> bool | None:
    """Is this server's LAN reachable over the tailnet (some node routes it)? None = can't tell."""
    try:
        lan = ipaddress.ip_interface(env("HOST_CIDR")).network
    except ValueError:
        return None
    for route in tailnet_routes():
        try:
            if lan.subnet_of(ipaddress.ip_network(route, strict=False)):
                return True
        except (ValueError, TypeError):
            continue
    return False


def dns_target() -> tuple[str, str]:
    """(ip, why) for the *.DOMAIN record.

    auto (default): the LAN IP – the addresses work at home for every device, Tailscale or
    not, and away from home over Tailscale as long as something routes this LAN (this
    server's subnet router option, or e.g. nova at home). CLOUDFLARE_DNS_TARGET=tailscale
    uses the server's Tailscale IP instead (tailnet devices only), or give an IP."""
    lan = env("HOST_IP")
    mode = env("CLOUDFLARE_DNS_TARGET", "auto").strip().lower()
    if mode not in ("auto", "lan", "tailscale"):
        return mode, "set by CLOUDFLARE_DNS_TARGET"
    if mode == "tailscale":
        ts = tailscale_ip()
        if ts:
            return ts, "Tailscale IP (CLOUDFLARE_DNS_TARGET=tailscale) – tailnet devices only"
        warn("cloudflare: wanted the Tailscale IP but Tailscale isn't connected – using the LAN IP for now (re-run after `tailscale up`)")
        return lan, "LAN IP (Tailscale not connected)"
    why = "LAN IP – works at home for every device"
    if truthy(env("TAILSCALE", "no")):
        routed = lan_on_tailnet()
        if routed:
            why += ", and away from home over Tailscale"
        elif routed is False:
            why += "; away from home only once a device routes this LAN over Tailscale"
            warn(f"cloudflare: no device on your tailnet routes this server's LAN ({env('HOST_CIDR')}), so its "
                 "web addresses only work at home – turn on this server's subnet router option "
                 "(TS_ADVERTISE_ROUTES=auto, then approve the route) to reach them over Tailscale too")
    return lan, why


def cloudflare_dns_record(domain: str, ip: str) -> bool:
    """Create or update the *.<domain> A record (DNS only) so every <app>.<domain> resolves
    to this server. The zone is the closest parent of <domain> that the token can see."""
    api = env("CF_API_BASE", CF_API)
    hdr = {"Authorization": f"Bearer {env('CLOUDFLARE_DNS_API_TOKEN')}"}
    parts = domain.split(".")
    zone = None
    for i in range(len(parts) - 1):
        name = ".".join(parts[i:])
        st, body = http("GET", f"{api}/zones?name={urllib.parse.quote(name)}", headers=hdr)
        if st == 200 and isinstance(body, dict) and body.get("result"):
            zone = body["result"][0]
            break
        if st in (401, 403):
            warn("cloudflare: the API token was rejected – it needs Zone → DNS → Edit for your zone")
            return False
    if not zone:
        warn(f"cloudflare: no zone for {domain} is visible to the API token")
        return False
    record = f"*.{domain}"
    q = urllib.parse.urlencode({"type": "A", "name": record})
    st, body = http("GET", f"{api}/zones/{zone['id']}/dns_records?{q}", headers=hdr)
    existing = (body or {}).get("result") or [] if isinstance(body, dict) else []
    want = {"type": "A", "name": record, "content": ip, "ttl": 1, "proxied": False,
            "comment": f"nebula: {env('HOST_NAME', 'server')}"}
    if existing:
        cur = existing[0]
        if cur.get("content") == ip and not cur.get("proxied"):
            return True
        st, body = http("PATCH", f"{api}/zones/{zone['id']}/dns_records/{cur['id']}", headers=hdr, json_body=want)
        verb = f"updated ({cur.get('content')} -> {ip})"
    else:
        st, body = http("POST", f"{api}/zones/{zone['id']}/dns_records", headers=hdr, json_body=want)
        verb = f"created -> {ip}"
    if st in (200, 201) and isinstance(body, dict) and body.get("success"):
        ok(f"cloudflare: DNS record {record} {verb} (DNS only)")
        return True
    errs = body.get("errors") if isinstance(body, dict) else body
    warn(f"cloudflare: could not write DNS record {record} ({st}): {str(errs)[:200]}")
    return False


def wire_npm() -> None:
    base = local_url("npm") + "/api"
    if not wait_for(base + "/", what="nginx proxy manager"):
        return
    token = npm_token()
    if not token:
        return warn("npm: could not log in with NPM_EMAIL/NPM_PASSWORD, the app login or NPM's defaults")
    ok(f"npm: admin login is {npm_email()}")
    domain = env("DOMAIN")
    if not domain or not truthy(env("NPM_CREATE_PROXY_HOSTS", "yes")):
        return
    hdr = {"Authorization": f"Bearer {token}"}
    cert_id = 0
    if env("CLOUDFLARE_DNS_API_TOKEN") and truthy(env("CLOUDFLARE_CREATE_DNS", "yes")):
        ip, why = dns_target()
        info(f"cloudflare: *.{domain} -> {ip} ({why})")
        cloudflare_dns_record(domain, ip)
    if env("CLOUDFLARE_DNS_API_TOKEN"):
        wildcard = f"*.{domain}"
        _, certs = http("GET", base + "/nginx/certificates", headers=hdr)
        for c in certs or []:
            if wildcard in c.get("domain_names", []):
                cert_id = c["id"]
        mail = env("APP_EMAIL") or npm_email()
        if not cert_id and re.search(r"(\.(lan|local|home|internal|localdomain)|@example\.(com|org|net))$", npm_email()):
            warn(f"npm: Let's Encrypt needs a real e-mail for the NPM login (now {npm_email()}) – "
                 "set NPM_EMAIL in the settings and re-run: sudo nebula wire npm")
        elif not cert_id:
            info(f"npm: requesting Let's Encrypt certificate for {wildcard} (can take a few minutes)...")
            meta = {"dns_challenge": True, "dns_provider": "cloudflare", "propagation_seconds": 30,
                    "dns_provider_credentials": f"dns_cloudflare_api_token = {env('CLOUDFLARE_DNS_API_TOKEN')}"}
            body = {"provider": "letsencrypt", "nice_name": wildcard, "domain_names": [wildcard, domain], "meta": meta}
            # NPM 2.17+ takes the e-mail from the admin account and rejects these two fields;
            # older versions need them
            st, c = http("POST", base + "/nginx/certificates", headers=hdr, timeout=600, json_body=body)
            if st == 400 and "additional properties" in str(c):
                meta.update(letsencrypt_email=mail, letsencrypt_agree=True)
                st, c = http("POST", base + "/nginx/certificates", headers=hdr, timeout=600, json_body=body)
            if st in (200, 201) and isinstance(c, dict):
                cert_id = c["id"]
                ok(f"npm: certificate for {wildcard} issued")
            else:
                warn(f"npm: certificate request failed ({st}): {str(c)[:300]}")
    if cert_id:
        S.set("NPM_CERT_ID", str(cert_id))
    _, hosts = http("GET", base + "/nginx/proxy-hosts", headers=hdr)
    hosts = hosts if isinstance(hosts, list) else []
    have = {d for h in hosts for d in h.get("domain_names", [])}
    if cert_id:              # addresses made before there was a certificate: switch them to HTTPS
        for h in hosts:
            names = h.get("domain_names") or []
            if h.get("certificate_id") or not any(n.endswith("." + domain) for n in names):
                continue
            st, _ = http("PUT", f"{base}/nginx/proxy-hosts/{h['id']}", headers=hdr, json_body={
                "certificate_id": cert_id, "ssl_forced": True, "http2_support": True})
            if st in (200, 201):
                ok(f"npm: {names[0]} now uses HTTPS")
            else:
                warn(f"npm: couldn't add the certificate to {names[0]} ({st})")
    for sub, target, port in proxy_targets():
        fqdn = f"{sub}.{domain}"
        if fqdn in have:
            continue
        st, resp = http("POST", base + "/nginx/proxy-hosts", headers=hdr, json_body={
            "domain_names": [fqdn], "forward_scheme": "http", "forward_host": target, "forward_port": port,
            "access_list_id": 0, "certificate_id": cert_id, "ssl_forced": bool(cert_id),
            "http2_support": bool(cert_id), "hsts_enabled": False, "hsts_subdomains": False,
            "block_exploits": True, "caching_enabled": False, "allow_websocket_upgrade": True,
            "advanced_config": "", "locations": [], "meta": {"letsencrypt_agree": False, "dns_challenge": False}})
        if st in (200, 201):
            ok(f"npm: {fqdn} -> {target}:{port}")
        else:
            warn(f"npm: proxy host {fqdn} failed ({st}): {str(resp)[:200]}")


# --------------------------------------------------------------------------- wire
WIRE_ORDER = ["npm", "qbittorrent", "sabnzbd", "plex", "tautulli", "jellyfin", "sonarr", "radarr", "lidarr",
              "prowlarr", "seerr", "bazarr", "immich"]
WIRERS = {"npm": wire_npm, "qbittorrent": wire_qbit, "sabnzbd": wire_sab, "plex": wire_plex,
          "jellyfin": wire_jellyfin, "tautulli": wire_tautulli, "seerr": wire_seerr, "bazarr": wire_bazarr, "immich": wire_immich,
          **{a: (lambda a=a: wire_arr(a)) for a in ARR_APPS}}


def dockermgr_on() -> bool:
    if truthy(env("ADOPTED", "no")):
        return Path("/etc/dockermgr-web/config.json").exists() or truthy(env("DOCKERMGR_WEB", "no"))
    return truthy(env("DOCKERMGR_WEB", "yes")) and bool(env("DOCKERMGR_WEB_REPO"))


def dockermgr_user() -> str:
    return env("DOCKERMGR_WEB_USER") or app_user()


def dockermgr_password() -> str:
    return env("DOCKERMGR_WEB_PASSWORD") or app_password()


def cmd_dockermgr_login(path: str) -> None:
    """Write a dockermgr-web --keep-login file: its first admin login as a pbkdf2_sha256
    hash (the format dockermgr-web stores), so its installer needs no password prompt."""
    pw = dockermgr_password()
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 600_000)
    stored = f"pbkdf2_sha256$600000${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"username": dockermgr_user(), "password_hash": stored}, fh)
    if len(pw) < 10:
        warn("dockermgr-web: its password is under 10 characters; the page will ask for a longer one when it's changed")


def cmd_wire(only: list[str]) -> None:
    for app in WIRE_ORDER:
        if not is_on(app) or (only and app not in only):
            continue
        info(f"Configuring {app}...")
        try:
            WIRERS[app]()
        except Exception as e:  # keep going – one app must not stop the rest
            warn(f"{app}: unexpected error while configuring: {e!r}")
    if not only and app_password():
        S.set("APP_PASSWORD_LAST", app_password())   # what the apps have now


# --------------------------------------------------------------------------- Homepage
def public_href(app: str) -> str:
    c = CATALOG[app]
    if env("DOMAIN") and is_on("npm") and truthy(env("NPM_CREATE_PROXY_HOSTS", "yes")):
        scheme = "https" if S.get("NPM_CERT_ID") else "http"
        return f"{scheme}://{c['sub']}.{env('DOMAIN')}{c.get('path', '')}"
    return f"http://{env('HOST_IP', 'localhost')}:{c['port']}{c.get('path', '')}"


# --------------------------------------------------------------------------- router + NAS links
# Recognised from their web pages; first match wins. Icons: dashboard-icons / selfh.st / mdi.
ROUTER_BRANDS = [
    (r"telus", "TELUS Home Hub", "mdi-router-wireless-#66CC00"),     # no TELUS logo in any icon set
    (r"bell|giga ?hub", "Bell Home Hub", "mdi-router-wireless-#00549A"),
    (r"rogers|ignite", "Rogers Ignite", "mdi-router-wireless-#DA291C"),
    (r"opnsense", "OPNsense", "opnsense.png"),
    (r"pfsense", "pfSense", "pfsense.png"),
    (r"asus|asuswrt|rt-a[cx]\d|main_login\.asp", "ASUS Router", "asus.png"),
    (r"unifi|ubiquiti|edgeos", "UniFi", "unifi.png"),
    (r"tp-?link|deco", "TP-Link", "tp-link.png"),
    (r"netgear|orbi", "NETGEAR", "netgear.png"),
    (r"fritz", "FRITZ!Box", "fritzbox.png"),
    (r"mikrotik|routeros", "MikroTik", "mikrotik.png"),
    (r"openwrt|luci", "OpenWrt", "openwrt.png"),
    (r"linksys", "Linksys", "si-linksys"),
    (r"google|nest wifi", "Google Wifi", "google-wifi.png"),
]
NAS_BRANDS = [
    (r"synology|diskstation", "Synology NAS", "synology-dsm.png"),
    (r"qnap|\bqts\b|quts", "QNAP NAS", "qnap.png"),
    (r"truenas|freenas", "TrueNAS", "truenas.png"),
    (r"unraid", "Unraid", "unraid.png"),
    (r"openmediavault", "OpenMediaVault", "openmediavault.png"),
]
NAS_PORTS = [("http", 5000), ("https", 5001), ("http", 8080), ("http", 9090), ("https", 443), ("http", 80)]


def _probe_page(url: str) -> tuple[int, str]:
    """(status, page text + final URL + Server header) – for recognising a device's web page."""
    import ssl
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (nebula)", "Accept": "text/html,*/*"})
    try:
        with opener.open(req, timeout=4) as r:
            return r.status, f"{r.read(300000).decode('utf-8', 'replace')} {r.geturl()} {r.headers.get('Server', '')}"
    except urllib.error.HTTPError as e:
        return e.code, f"{(e.read() or b'').decode('utf-8', 'replace')} {e.headers.get('Server', '')}"
    except (urllib.error.URLError, OSError, ValueError):
        return 0, ""


def _probe_device(base: str) -> tuple[int, str]:
    """A device's start page, following up to two JavaScript redirects (ASUS and QNAP only
    say who they are on the page they redirect to)."""
    st, text = _probe_page(base + "/")
    seen, page = {"/"}, text
    for _ in range(2):
        m = (re.search(r"""location(?:\.href)?\s*=\s*['"](/[^'"?#]*)""", page)
             or re.search(r"""redirect_suffix\s*=\s*['"](/[^'"?#]*)""", page))
        if not st or not m or m.group(1) in seen:
            break
        seen.add(m.group(1))
        st2, page = _probe_page(base + m.group(1))
        if not st2:
            break
        text += " " + page
    return st, text


def _brand(text: str, table: list) -> tuple[str, str] | None:
    low = text.lower()
    return next(((name, icon) for pat, name, icon in table if re.search(pat, low)), None)


def default_gateway() -> str:
    if env("STATIC_GATEWAY") and truthy(env("STATIC_IP", "no")):
        return env("STATIC_GATEWAY")
    r = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True)
    m = re.search(r"via (\S+)", r.stdout)
    return m.group(1) if m else ""


def detect_router(ip: str) -> dict:
    for scheme in ("http", "https"):
        st, text = _probe_device(f"{scheme}://{ip}")
        if st:
            name, icon = _brand(text, ROUTER_BRANDS) or ("Router", "router.png")
            return {"name": name, "icon": icon, "href": f"{scheme}://{ip}"}
    return {"name": "Router", "icon": "router.png", "href": f"http://{ip}"}


def detect_nas(host: str) -> dict:
    first = None
    for scheme, port in NAS_PORTS:
        st, text = _probe_device(f"{scheme}://{host}:{port}")
        if not st:
            continue
        href = f"{scheme}://{host}" + ("" if (scheme, port) in (("http", 80), ("https", 443)) else f":{port}")
        b = _brand(text, NAS_BRANDS)
        if b:
            return {"name": b[0], "icon": b[1], "href": href}
        first = first or href
    return {"name": "NAS", "icon": "mdi-nas", "href": first or f"http://{host}"}


def network_links() -> list[dict]:
    """Homepage cards for the router and the NAS (as on Abhay's dashboard). Recognised once
    and remembered; ROUTER_NAME/_URL/_ICON and NAS_NAME/_URL/_ICON override, and
    NETWORK_LINKS=no leaves them out."""
    if not truthy(env("NETWORK_LINKS", "yes")):
        return []
    cache = Path(env("NEBULA_STATE", "/var/lib/nebula")) / "network.json"
    try:
        known = json.loads(cache.read_text())
    except (OSError, ValueError):
        known = {}
    out = []
    for kind, host, detect, desc in (("router", env("ROUTER_HOST") or default_gateway(), detect_router, "Router admin"),
                                     ("nas", env("NAS_HOST"), detect_nas, "NAS admin")):
        if not host:
            continue
        k = f"{kind}:{host}"
        if k not in known:
            known[k] = detect(host)
        d = dict(known[k])
        p = kind.upper()
        d = {"name": env(f"{p}_NAME") or d["name"], "href": env(f"{p}_URL") or d["href"],
             "icon": env(f"{p}_ICON") or d["icon"]}
        out.append({d["name"]: {"href": d["href"], "description": desc, "icon": d["icon"]}})
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(known, indent=1))
    except OSError:
        pass
    return out


# What the service cards show (as on nova's dashboard)
HOMEPAGE_FIELDS = {
    "sonarr": {"enableQueue": True, "fields": ["series", "wanted", "queued"]},
    "radarr": {"enableQueue": True, "fields": ["movies", "wanted", "missing", "queued"]},
    "prowlarr": {"fields": ["numberOfGrabs", "numberOfQueries", "numberOfFailGrabs", "numberOfFailQueries"]},
}


def homepage_widget(app: str) -> dict | None:
    url = internal_url(app)
    if app in ARR_APPS or app == "bazarr":
        key = S.get(api_key_name(app))
        if not key:
            return None
        w = {"type": app, "url": url, "key": key}
        w.update(HOMEPAGE_FIELDS.get(app, {}))
        return w
    if app == "qbittorrent":
        return {"type": "qbittorrent", "url": url, "username": app_user(), "password": app_password()}
    if app == "sabnzbd":
        return {"type": "sabnzbd", "url": url, "key": S.get("SABNZBD_API_KEY"), "fields": ["rate", "queue", "timeleft"]}
    if app == "seerr":
        k = S.get("SEERR_API_KEY")
        return {"type": "overseerr", "url": url, "key": k} if k else None
    if app == "tautulli":
        return {"type": "tautulli", "url": url, "key": S.get("TAUTULLI_API_KEY"), "enableUser": True,
                "showEpisodeNumber": True, "expandOneStreamToTwoRows": False}
    if app == "plex":
        if not S.get("PLEX_TOKEN"):
            return None
        fields = ["streams", "movies", "tv"] + (["albums"] if env("LIB_MUSIC") else [])
        return {"type": "plex", "url": url, "key": S.get("PLEX_TOKEN"), "fields": fields}
    if app == "jellyfin":
        k = S.get("JELLYFIN_API_KEY")
        return {"type": "jellyfin", "url": url, "key": k, "enableBlocks": True, "enableNowPlaying": True} if k else None
    if app == "immich":
        k = S.get("IMMICH_API_KEY")
        return {"type": "immich", "url": url, "key": k, "version": 2} if k else None
    if app == "npm":
        return {"type": "npm", "url": url, "username": npm_email(), "password": npm_password()}
    return None


def homepage_services() -> list:
    groups: dict[str, list] = {g: [] for g in GROUPS}
    for app in enabled():
        c = CATALOG[app]
        if "group" not in c:
            continue
        svc = {"icon": c["icon"], "href": public_href(app), "description": c["desc"],
               "server": "local", "container": c.get("container", app)}
        w = homepage_widget(app)
        if w:
            svc["widget"] = w
        groups[c["group"]].append({c["title"]: svc})
    if vpn_on():
        groups["Downloads"].append({"VPN": {
            "icon": "gluetun.png", "description": "qBittorrent's VPN tunnel", "server": "local",
            "container": "gluetun",
            "widget": {"type": "gluetun", "url": "http://gluetun:8000", "key": S.get("GLUETUN_API_KEY")}}})
    if dockermgr_on():
        port = env("DOCKERMGR_WEB_PORT", "5050")
        if env("DOMAIN") and is_on("npm") and truthy(env("NPM_CREATE_PROXY_HOSTS", "yes")):
            href = f"{'https' if S.get('NPM_CERT_ID') else 'http'}://dockermgr.{env('DOMAIN')}"
        else:
            href = f"http://{env('HOST_IP', 'localhost')}:{port}"
        groups["Infrastructure"].insert(0, {"Docker Manager": {
            "icon": "docker-engine.png", "href": href, "description": "Start, stop and update apps",
            "siteMonitor": f"http://{env('HOST_IP', 'localhost')}:{port}/login"}})
    out = [{g: items} for g, items in groups.items() if items]
    net = network_links()
    if net:
        out.append({"Network": net})
    return out


def cmd_homepage(restart: bool = True) -> None:
    if not is_on("homepage"):
        return
    d = app_data("homepage")
    services = homepage_services()
    present = [next(iter(g)) for g in services]
    columns = {"Media": 3, "Library": 3, "Downloads": 3, "Infrastructure": 3}
    # The look of the owner's own dashboards (nova, Sarah, Abhay): dark slate, boxed header
    # widgets, full width. "row" groups with N columns collapse to one column on phones.
    settings = {
        "title": env("HOMEPAGE_TITLE") or env("HOST_NAME", "nebula"),
        "theme": "dark",
        "color": env("HOMEPAGE_COLOR", "slate"),
        "headerStyle": "boxedWidgets",
        "statusStyle": "dot",
        "useEqualHeights": True,
        "fullWidth": True,
        "hideVersion": True,
        "target": "_blank",
        "language": "en",
        "quicklaunch": {"searchDescriptions": True, "hideVisitURL": False},
        "layout": {g: {"style": "row", "columns": columns.get(g, 3)} for g in present},
    }
    # A subtle nebula background (stack/homepage/nebula.jpg, drawn by tools/make-nebula-background.py).
    # HOMEPAGE_BACKGROUND=none turns it off; or put your own picture in homepage/images/ and
    # set HOMEPAGE_BACKGROUND=/images/<file>.
    bg = env("HOMEPAGE_BACKGROUND", "nebula")
    images = app_dir("homepage") / "images"
    images.mkdir(parents=True, exist_ok=True)
    if bg == "nebula":
        shipped = SRC / "stack" / "homepage" / "nebula.jpg"
        if shipped.exists() and (not (images / "nebula.jpg").exists()
                                 or (images / "nebula.jpg").read_bytes() != shipped.read_bytes()):
            shutil.copyfile(shipped, images / "nebula.jpg")
        bg = "/images/nebula.jpg"
    if bg and bg.lower() != "none":
        settings["background"] = {"image": bg, "brightness": 90}
        settings["cardBlur"] = "sm"          # cards stay readable over the picture
    disks = ["/"] + mountpoints()
    widgets: list = [
        {"search": {"provider": "google", "target": "_blank", "focus": False, "showSearchSuggestions": True}},
        {"datetime": {"text_size": "xl", "format": {"dateStyle": "full", "timeStyle": "short",
                                                     "hour12": not truthy(env("CLOCK_24H", "no"))}}},
    ]
    if env("WEATHER_LAT") and env("WEATHER_LON"):
        widgets.append({"openmeteo": {
            "label": env("WEATHER_LABEL", "Weather"),
            "latitude": float(env("WEATHER_LAT")), "longitude": float(env("WEATHER_LON")),
            "timezone": env("TZ", "Etc/UTC"), "units": env("WEATHER_UNITS", "metric"), "cache": 5,
            "format": {"maximumFractionDigits": 0}}})
    widgets.append({"resources": {"cpu": True, "memory": True, "disk": disks if len(disks) > 1 else "/",
                                  "uptime": True}})
    header = ("# Generated by nebula (`nebula homepage`). You can edit it (e.g. in VS Code): nebula then\n"
              "# leaves it alone and puts its own new version next to it as <file>.nebula-new.\n")
    own = ids()
    changed = False
    for name, data in (("settings.yaml", settings), ("services.yaml", services), ("widgets.yaml", widgets),
                       ("docker.yaml", {"local": {"socket": "/var/run/docker.sock"}})):
        changed |= write_generated(d / name, header + to_yaml(data), 0o640, owner=own)
    if not (d / "bookmarks.yaml").exists():
        write_if_changed(d / "bookmarks.yaml", "# Your bookmarks (nebula leaves this file alone)\n[]\n", 0o640)
    for extra in ("custom.css", "custom.js"):
        if not (d / extra).exists():
            (d / extra).write_text("")
    if os.geteuid() == 0:            # editable as the admin user (VS Code runs as them)
        for f in [d, *d.iterdir(), *images.iterdir()]:
            if f.is_file() or f in (d, images):
                os.chown(f, *own)
    if changed:
        ok(f"homepage: dashboard generated ({sum(len(next(iter(g.values()))) for g in services)} services)")
        if restart and container_running("homepage"):
            docker("restart", "homepage")


# --------------------------------------------------------------------------- adopted servers' Homepage
# Icons that vanish (dark) or are hard to make out on Homepage's dark theme, and what to show instead.
DARK_ICONS = {
    "synology.png": "synology-dsm.png",
    "synology": "synology-dsm",
    "docker.png": "docker-engine.png",
    "docker": "docker-engine",
    "cockpit.png": "https://cdn.jsdelivr.net/gh/selfhst/icons/png/cockpit-light.png",
    "cockpit": "https://cdn.jsdelivr.net/gh/selfhst/icons/png/cockpit-light.png",
    "radarr.png": LIGHT_ICON.format("radarr"),
    "radarr": LIGHT_ICON.format("radarr"),
    "tautulli.png": LIGHT_ICON.format("tautulli"),
    "tautulli": LIGHT_ICON.format("tautulli"),
    "overseerr.png": "seerr.png",       # Overseerr became Seerr (2026); old dashboards keep its icon
    "overseerr": "seerr",
}
REFRESH_MARK = "before-nebula-bg"


def add_status_checks(text: str) -> str:
    """services.yaml: give every card with a link but no status check a siteMonitor on that
    link, so Homepage shows its status dot. Cards that already have one (siteMonitor, ping,
    or a Docker container status) are left alone. Works on the text, so comments stay."""
    lines = text.split("\n")
    out = []
    for i, line in enumerate(lines):
        out.append(line)
        m = re.match(r"""^([ \t]*)href:[ \t]*(["']?)(\S+?)\2[ \t]*$""", line)
        if not m:
            continue
        ind = m.group(1)

        def same_card(j: int) -> bool:
            l = lines[j]
            return not l.strip() or (len(l) - len(l.lstrip()) >= len(ind) and not l.lstrip().startswith("- "))

        keys = []
        j = i - 1
        while j >= 0 and same_card(j):
            keys.append(lines[j]); j -= 1
        j = i + 1
        while j < len(lines) and same_card(j):
            keys.append(lines[j]); j += 1
        if any(re.match(rf"^{re.escape(ind)}(siteMonitor|ping|server|container):", k) for k in keys):
            continue
        url = m.group(3)
        u = urllib.parse.urlparse(url)
        # Plex answers its web address with 401 until you sign in: check /identity instead
        if (u.hostname or "").startswith("plex.") or u.port == 32400:
            url = f"{u.scheme}://{u.netloc}/identity"
        out.append(f"{ind}siteMonitor: {url}")
    return "\n".join(out)


def _homepage_container() -> dict:
    if env("NEBULA_HOMEPAGE_INSPECT"):                       # tests
        return json.loads(Path(env("NEBULA_HOMEPAGE_INSPECT")).read_text())
    return _inspect("homepage")


def cmd_homepage_refresh() -> int:
    """An adopted server's own Homepage: nebula's background (and a light card blur) and
    icons that show up on the dark theme, keeping everything else as it is. Backups of the
    changed files end in .before-nebula-bg. Safe to re-run."""
    c = _homepage_container()
    mounts = {m.get("Destination"): m.get("Source") for m in c.get("Mounts") or []}
    if not mounts.get("/app/config"):
        info("homepage: no Homepage container here – nothing to refresh")
        return 0
    cfg = Path(mounts["/app/config"])
    labels = (c.get("Config") or {}).get("Labels") or {}
    compose = Path((labels.get("com.docker.compose.project.config_files") or "").split(",")[0] or "/nonexistent")
    st = cfg.stat()
    own = (st.st_uid, st.st_gid)

    def backup(p: Path) -> None:
        b = p.with_name(f"{p.name}.{REFRESH_MARK}")
        if p.exists() and not b.exists():
            shutil.copy2(p, b)

    recreate = restart = False
    images = Path(mounts["/app/public/images"]) if mounts.get("/app/public/images") else None
    bg = env("HOMEPAGE_BACKGROUND", "nebula")
    if bg.lower() != "none":
        if images is None:                     # give Homepage a folder it serves as /images
            images = (cfg.parent if cfg.name == "config" else cfg) / "images"
            text = compose.read_text() if compose.exists() else ""
            already = re.search(r"(?m)^[ \t]*- *[\"']?([^\n:\"']+):/app/public/images", text)
            if already:                        # added before, container not recreated yet
                images = Path(already.group(1))
                recreate = True
                text = ""
            m = None if already else re.search(r"(?m)^([ \t]*)- *[\"']?[^\n]*:/app/config[^\n]*$", text)
            if already:
                pass
            elif not m:
                warn(f"homepage: couldn't find its config volume in {compose} – background left out")
                images = None
            else:
                backup(compose)
                line = f"{m.group(1)}- {images}:/app/public/images"
                compose.write_text(text[:m.end()] + "\n" + line + text[m.end():])
                recreate = True
        if images is not None:
            images.mkdir(parents=True, exist_ok=True)
            pic = images / "nebula.jpg"
            shipped = SRC / "stack" / "homepage" / "nebula.jpg"
            if bg == "nebula" and (not pic.exists() or pic.read_bytes() != shipped.read_bytes()):
                shutil.copyfile(shipped, pic)
                restart = True
            if os.geteuid() == 0:
                for p in (images, pic):
                    if p.exists():
                        os.chown(p, *own)
            image = "/images/nebula.jpg" if bg == "nebula" else bg
            s_path = cfg / "settings.yaml"
            s = s_path.read_text() if s_path.exists() else ""
            if f"image: {image}" not in s:
                backup(s_path)
                s = re.sub(r"(?m)^background:.*(\n[ \t]+.*)*\n?", "", s)
                s = re.sub(r"(?m)^cardBlur:.*\n?", "", s)
                s = s.rstrip("\n") + f"\n\n# nebula's background\nbackground:\n  image: {image}\n  brightness: 90\ncardBlur: sm\n"
                s_path.write_text(s)
                restart = True

    svc = cfg / "services.yaml"
    if svc.exists():
        text = svc.read_text()
        new = re.sub(r"""(?m)^([ \t]*icon:[ \t]*)(["']?)([\w.-]+)\2[ \t]*$""",
                     lambda m: m.group(1) + m.group(2) + DARK_ICONS.get(m.group(3), m.group(3)) + m.group(2), text)
        # links to the router and the NAS (like Abhay's), unless the dashboard already has them
        missing = [item for item in network_links()
                   if (urllib.parse.urlparse(next(iter(item.values()))["href"]).hostname or "") not in new]
        if missing:
            new = new.rstrip("\n") + "\n\n" + to_yaml([{"Network": missing}])
            for item in missing:
                ok(f"homepage: added {next(iter(item))} ({next(iter(item.values()))['href']})")
        # a status dot on every card (as on Sarah's)
        checked = add_status_checks(new)
        if checked != new:
            ok(f"homepage: status dots for {checked.count('siteMonitor:') - new.count('siteMonitor:')} card(s)")
            new = checked
        if new != text:
            backup(svc)
            svc.write_text(new)
            restart = True

    s_path = cfg / "settings.yaml"
    if s_path.exists() and not re.search(r"(?m)^statusStyle:", s_path.read_text()):
        backup(s_path)
        s_path.write_text(s_path.read_text().rstrip("\n") + '\nstatusStyle: "dot"\n')
        restart = True

    if env("NEBULA_NO_DOCKER") == "1":
        pass
    elif recreate:
        wd = labels.get("com.docker.compose.project.working_dir") or str(compose.parent)
        subprocess.run(["docker", "compose", "--project-directory", wd, "-f", str(compose), "up", "-d"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif restart:
        docker("restart", "homepage")
    if recreate or restart:
        ok(f"homepage: nebula's background and readable icons (backups: *.{REFRESH_MARK})")
    else:
        ok("homepage: already up to date")
    return 0


# --------------------------------------------------------------------------- summary
def cmd_summary() -> None:
    rows = []
    for app in enabled():
        rows.append((CATALOG[app]["title"], public_href(app)))
    if dockermgr_on():
        rows.append(("Docker Manager", f"http://{env('HOST_IP', 'localhost')}:{env('DOCKERMGR_WEB_PORT', '5050')}"))
    if vpn_on():
        rows.append(("gluetun (VPN)", "qBittorrent traffic goes through the VPN"))
    print()
    print(_c("1", "Your apps:"))
    width = max((len(r[0]) for r in rows), default=10)
    for name, url in rows:
        print(f"  {name:<{width}}  {url}")
    print()
    print(_c("1", "Login for every app:"), f"user '{app_user()}'",
          f"(Immich: {app_email()}, NPM: {npm_email()}" + (" with its own password" if env("NPM_PASSWORD") else "") + ")",
          "password from APP_PASSWORD" if env("APP_PASSWORD") else "password: run `nebula secrets`")
    if truthy(env("TAILSCALE", "no")) and shutil.which("tailscale"):
        r = subprocess.run(["tailscale", "status", "--self", "--peers=false"], capture_output=True, text=True)
        parts = r.stdout.split()
        if r.returncode == 0 and len(parts) > 1:
            print(f"  Over Tailscale: http://{parts[1]}:<port> or http://{parts[0]}:<port> from any of your devices")
    if is_on("plex") and not S.get("PLEX_TOKEN"):
        print(f"  Plex is not claimed yet: run `{nebula_cmd()} plex-login` (shows a plex.tv/link code)")
    if is_on("prowlarr") and not prowlarr_indexer_specs():
        print("  Next: add your indexers in Prowlarr – they sync to Sonarr/Radarr/Lidarr automatically.")


# --------------------------------------------------------------------------- NAS probe (wizard)
SMB_ERRORS = [
    ("NT_STATUS_LOGON_FAILURE", "The NAS rejected that username/password."),
    ("NT_STATUS_ACCOUNT_DISABLED", "That NAS account is disabled."),
    ("NT_STATUS_ACCOUNT_LOCKED_OUT", "That NAS account is locked out."),
    ("NT_STATUS_ACCESS_DENIED", "The NAS refused access for that account."),
    ("NT_STATUS_BAD_NETWORK_NAME", "That share doesn't exist on the NAS."),
    ("NT_STATUS_HOST_UNREACHABLE", "Couldn't reach the NAS at {host} (wrong address, or it's off)."),
    ("NT_STATUS_IO_TIMEOUT", "Couldn't reach the NAS at {host} (no answer)."),
    ("NT_STATUS_CONNECTION_REFUSED", "{host} answered but has no file sharing (SMB) turned on."),
    ("NT_STATUS_RESOURCE_NAME_NOT_FOUND", "Couldn't find a NAS called {host}."),
]
NAS_CONTAINERS = {"media", "video", "videos", "library", "libraries", "data", "plex", "multimedia",
                  "share", "shared", "public", "content"}
NAS_SYNONYMS = {
    "movies": ["movies", "movie", "films", "film"],
    "tv": ["tv", "tvshows", "tvshow", "shows", "series", "television"],
    "music": ["music", "audio", "songs"],
    "torrents": ["torrents", "torrent"],
    "usenet": ["usenet", "nzb", "nzbs", "sabnzbd"],
    "photos": ["photos", "photo", "pictures", "immich", "images"],
}
NAS_DOWNLOADS = ["downloads", "download", "dl"]


def smb_args(auth: str) -> list[str]:
    return ["-N"] if auth in ("", "-") else ["-A", auth]


def smb_run(args: list[str], timeout: int = 25) -> tuple[int, str, str]:
    try:
        r = subprocess.run(["smbclient", *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except FileNotFoundError:
        return 127, "", "smbclient is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "NT_STATUS_IO_TIMEOUT"


def smb_error(text: str, host: str) -> str:
    for code, msg in SMB_ERRORS:
        if code in text:
            return msg.format(host=host)
    line = next((ln for ln in text.splitlines() if ln.strip()), "unknown error")
    return f"The NAS said: {line.strip()[:160]}"


def parse_smb_shares(text: str) -> list[str]:
    """`smbclient -L //host -g` -> disk share names (hidden $ shares left out)."""
    out = []
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and parts[0] == "Disk" and parts[1] and not parts[1].endswith("$"):
            out.append(parts[1])
    return out


_LS_LINE = re.compile(r"^  (?P<name>.+?)\s+(?P<attr>[A-Z]*)\s+\d+\s+\w{3} \w{3}\s+\d{1,2} \d\d:\d\d:\d\d \d{4}$")


def parse_smb_dirs(text: str) -> list[str]:
    """`smbclient ... -c ls` -> folder names, without dot/system folders (#recycle, @eaDir...)."""
    out = []
    for line in text.splitlines():
        m = _LS_LINE.match(line)
        if not m or "D" not in m.group("attr"):
            continue
        name = m.group("name")
        if name in (".", "..") or name[0] in ".#@$":
            continue
        out.append(name)
    return out


def guess_nas_layout(top: list[str], sub: dict[str, list[str]]) -> dict[str, tuple[str, bool]]:
    """{category: (relative path, found)} for the media share. Top-level names win over
    names one level down (e.g. Media/Movies)."""
    candidates = [(d, d) for d in top] + [(f"{p}/{c}", c) for p in top for c in sub.get(p, [])]
    result: dict[str, tuple[str, bool]] = {}
    for cat, names in NAS_SYNONYMS.items():
        hit = next((path for path, name in candidates if _norm(name) in names), None)
        if hit:
            result[cat] = (hit, True)
    dl = next((path for path, name in candidates if _norm(name) in NAS_DOWNLOADS), None)
    defaults = {"movies": "media/movies", "tv": "media/tv", "music": "media/music",
                "torrents": f"{dl}/torrents" if dl else "torrents",
                "usenet": f"{dl}/usenet" if dl else "usenet", "photos": "photos"}
    for cat, d in defaults.items():
        result.setdefault(cat, (d, False))
    return result


def _sh(**kv) -> str:
    return "".join(f"{k}={shlex.quote(str(v))}\n" for k, v in kv.items())


def cmd_smb_shares(host: str, auth: str) -> None:
    """For the wizard: prints PROBE_OK / PROBE_ERROR / PROBE_SHARES (newline separated) as shell."""
    rc, out, err = smb_run(["-L", f"//{host}", "-g", *smb_args(auth)])
    shares = parse_smb_shares(out)
    if rc == 0 and shares:
        print(_sh(PROBE_OK=1, PROBE_ERROR="", PROBE_SHARES="\n".join(shares)), end="")
    elif rc == 0:
        print(_sh(PROBE_OK=0, PROBE_ERROR="Logged in, but that account can't see any shares.", PROBE_SHARES=""), end="")
    else:
        print(_sh(PROBE_OK=0, PROBE_ERROR=smb_error(err + out, host), PROBE_SHARES=""), end="")


def smb_list(host: str, share: str, auth: str, folder: str = "") -> list[str]:
    cmd = f'cd "{folder}"; ls' if folder else "ls"
    rc, out, _ = smb_run([f"//{host}/{share}", *smb_args(auth), "-c", cmd])
    return parse_smb_dirs(out) if rc == 0 else []


def _share_line(share: str, names: list[str], n: int = 5) -> str:
    """One line per share for the wizard: "share<TAB>what's in it". A short list is shown as is;
    a long one (a movie library) as a count, plus the folders nebula recognises, if any."""
    if len(names) <= n:
        return f"{share}\t{', '.join(names) or '(empty)'}"
    known = {w for names_ in NAS_SYNONYMS.values() for w in names_} | set(NAS_DOWNLOADS) | NAS_CONTAINERS
    hits = [d for d in names if _norm(d) in known]
    more = f" – has {', '.join(hits[:n])}" if hits else ""
    return f"{share}\t{len(names)} folders{more}"


def cmd_smb_layout(host: str, share: str, auth: str) -> None:
    """For the wizard: prints PROBE_DIRS plus PROBE_<CAT> / PROBE_<CAT>_FOUND for each category."""
    top = smb_list(host, share, auth)
    sub = {d: smb_list(host, share, auth, d) for d in top if _norm(d) in NAS_CONTAINERS and '"' not in d}
    layout = guess_nas_layout(top, sub)
    kv = {"PROBE_DIRS": _share_line(share, top)}
    for cat, (path, found) in layout.items():
        kv[f"PROBE_{cat.upper()}"] = path
        kv[f"PROBE_{cat.upper()}_FOUND"] = int(found)
    print(_sh(**kv), end="")


def guess_multi_layout(shares: list[tuple[str, str, list[str], dict[str, list[str]]]]) -> dict[str, tuple[str, bool]]:
    """Media spread over several shares mounted side by side (/mnt/nas/<dir>).
    shares: (share name, its mount folder name, top folders, sub folders). Returns
    {category: (path relative to the shares' parent folder, found)}. A share named after a
    category is that category (a share "movies" is the movie library); otherwise folders found
    inside a share count; downloads go into a downloads share, else the first one."""
    result: dict[str, tuple[str, bool]] = {}
    dl_dir = None
    for share, d, _top, _sub in shares:                     # 1. shares named after a category
        n = _norm(share)
        for cat, names in NAS_SYNONYMS.items():
            if n in names and cat not in result:
                result[cat] = (d, True)
        if n in NAS_DOWNLOADS and dl_dir is None:
            dl_dir = d
    for share, d, top, sub in shares:                       # 2. folders inside a share
        for cat, (path, found) in guess_nas_layout(top, sub).items():
            if found and cat not in result:
                result[cat] = (f"{d}/{path}", True)
        if dl_dir is None:
            hit = next((t for t in top if _norm(t) in NAS_DOWNLOADS), None)
            if hit:
                dl_dir = f"{d}/{hit}"
    first = shares[0][1] if shares else "media"
    base = dl_dir or f"{first}/downloads"
    defaults = {"movies": f"{first}/movies", "tv": f"{first}/tv", "music": f"{first}/music",
                "torrents": f"{base}/torrents", "usenet": f"{base}/usenet", "photos": f"{first}/photos"}
    for cat, dflt in defaults.items():
        result.setdefault(cat, (dflt, False))
    return result


def cmd_smb_layout_multi(host: str, auth: str, pairs: list[str]) -> None:
    """For the wizard: like smb-layout, for several shares given as share=mountfolder."""
    shares, dirs = [], []
    for pair in pairs:
        share, _, d = pair.partition("=")
        top = smb_list(host, share, auth)
        sub = {t: smb_list(host, share, auth, t) for t in top if _norm(t) in NAS_CONTAINERS | set(NAS_DOWNLOADS) and '"' not in t}
        shares.append((share, d or share, top, sub))
        dirs.append(_share_line(share, top))
    kv = {"PROBE_DIRS": "\n".join(dirs)}
    for cat, (path, found) in guess_multi_layout(shares).items():
        kv[f"PROBE_{cat.upper()}"] = path
        kv[f"PROBE_{cat.upper()}_FOUND"] = int(found)
    print(_sh(**kv), end="")


def _geo_search(base: str, name: str, count: int) -> list[dict]:
    q = urllib.parse.urlencode({"name": name, "count": count, "language": "en", "format": "json"})
    st, body = http("GET", f"{base}/v1/search?{q}", timeout=15)
    return (body.get("results") or []) if st == 200 and isinstance(body, dict) else []


def _geo_matches(r: dict, region: str) -> bool:
    region = region.lower()
    return any(str(r.get(k) or "").lower().startswith(region)
               for k in ("admin1", "admin2", "country", "country_code"))


def geocode(query: str, show: int = 8) -> list[dict]:
    """Places matching a town, optionally narrowed by province/state/country:
    "London", "London, Ontario", "London Ontario", "London ON", "London, Canada"."""
    base = env("OPEN_METEO_GEO_BASE", "https://geocoding-api.open-meteo.com")
    query = " ".join(query.split())
    if "," in query:
        town, region = (x.strip() for x in query.split(",", 1))
        tries = [(town, region)]
    else:
        # no comma: "London Ontario" may be town + region, or a two-word town ("Port Hope")
        words = query.split(" ")
        tries = [(query, "")] + [(" ".join(words[:i]), " ".join(words[i:])) for i in range(len(words) - 1, 0, -1)]
    for town, region in tries:
        if len(town) < 2:
            continue
        found = _geo_search(base, town, 50 if region else show)
        if region:
            found = [r for r in found if _geo_matches(r, region)]
        if found:
            return found[:show]
    return []


def cmd_geocode(query: str) -> None:
    """For the wizard: the places matching a town (Open-Meteo, no key), as GEO_N plus
    GEO_<i>_DESC / _NAME / _LAT / _LON."""
    found = geocode(query)
    kv: dict = {"GEO_N": len(found)}
    for i, r in enumerate(found, 1):
        kv[f"GEO_{i}_DESC"] = ", ".join(str(x) for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
        kv[f"GEO_{i}_NAME"] = r.get("name", "")
        kv[f"GEO_{i}_LAT"] = round(float(r.get("latitude", 0)), 4)
        kv[f"GEO_{i}_LON"] = round(float(r.get("longitude", 0)), 4)
    print(_sh(**kv), end="")


# --------------------------------------------------------------------------- doctor
class Doctor:
    """Read-only health check. Each result is ok / warn / bad with a one-line fix."""

    def __init__(self):
        self.results: list[tuple[str, str, str]] = []   # (section, level, text)
        self.section = ""

    def add(self, level: str, text: str) -> None:
        if truenas():  # the same fixes, through nebula's TrueNAS helper
            text = text.replace("sudo nebula up", "nebula-tn up").replace("sudo nebula ", "nebula-tn ")
        self.results.append((self.section, level, text))

    def ok(self, t): self.add("ok", t)
    def warn(self, t): self.add("warn", t)
    def bad(self, t): self.add("bad", t)

    def report(self) -> int:
        sym = {"ok": _c("1;32", "✓"), "warn": _c("1;33", "!"), "bad": _c("1;31", "✗")}
        print()
        print(_c("1", f"nebula doctor – {env('HOST_NAME', 'server')} ({env('HOST_IP', '?')})"))
        last = None
        for section, level, text in self.results:
            if section != last:
                print(f"\n{_c('1', section)}")
                last = section
            print(f"  {sym[level]} {text}")
        n = {k: sum(1 for r in self.results if r[1] == k) for k in ("ok", "warn", "bad")}
        print(f"\n{n['ok']} OK, {n['warn']} warning(s), {n['bad']} problem(s)")
        return 1 if n["bad"] else 0


def _run(*cmd: str, timeout: int = 15) -> tuple[int, str]:
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def _inspect(name: str) -> dict:
    if truenas():      # just what the doctor reads: State.Status
        state = truenas_app_state(TRUENAS_APP_OF.get(name, name))
        status = {"RUNNING": "running", "STOPPED": "exited", "CRASHED": "dead", "DEPLOYING": "starting"}
        return {"State": {"Status": status.get(state, state.lower())}} if state else {}
    rc, out = _run("docker", "inspect", name)
    try:
        return json.loads(out)[0] if rc == 0 else {}
    except (ValueError, IndexError):
        return {}


def _cert_days(host: str, sni: str) -> int | None:
    import ssl
    import socket
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, 443), timeout=8) as sock, ctx.wrap_socket(sock, server_hostname=sni) as tls:
            der = tls.getpeercert(binary_form=True)
        r = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout", "-enddate"], input=der,
                           capture_output=True, timeout=10)
        end = r.stdout.decode().strip().split("=", 1)[-1]          # e.g. "Feb 25 12:00:00 2027 GMT"
        return int((ssl.cert_time_to_seconds(end) - time.time()) // 86400)
    except Exception:
        return None


def _arr_from_config_xml(folder: Path) -> tuple[str, str] | None:
    """(base url, api key) for an *arr app from its own config.xml (adopted servers)."""
    for cfg in (folder / "config" / "config.xml", folder / "config.xml"):
        if cfg.exists():
            try:
                root = ET.parse(cfg).getroot()
            except ET.ParseError:
                return None
            key, port = root.findtext("ApiKey"), root.findtext("Port")
            if key and port:
                return f"http://127.0.0.1:{port}{(root.findtext('UrlBase') or '').rstrip('/')}", key
    return None


def doctor_adopted_apps(d: Doctor) -> None:
    """Adopted server: every app folder's containers, plus the *arr apps' own health."""
    d.section = "Apps"
    root = paths()["stack"]
    folders = sorted(p for p in root.iterdir() if p.is_dir() and any(
        (p / f).exists() for f in ("compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml")))
    # by the folder the containers were started from, with links resolved: apps started
    # before a move (e.g. /home/sarah/docker -> /srv/docker) carry the old path
    rc, out = _run("docker", "ps", "-a", "--format",
                   '{{.Names}}|{{.State}}|{{.Status}}|{{index .Labels "com.docker.compose.project.working_dir"}}')
    by_dir: dict[str, list[list[str]]] = {}
    for r in out.splitlines():
        parts = r.split("|")
        if len(parts) == 4 and parts[3]:
            by_dir.setdefault(os.path.realpath(parts[3]), []).append(parts[:3])
    for folder in folders:
        rows = by_dir.get(os.path.realpath(folder), [])
        if not rows:
            d.warn(f"{folder.name}: no containers (never started?) – start it in dockermgr-web")
            continue
        for name, state, status in rows:
            if state != "running":
                d.bad(f"{name}: {status} – start it in dockermgr-web or: sudo nebula up {folder.name}")
            elif "unhealthy" in status:
                d.bad(f"{name}: running but unhealthy")
            else:
                d.ok(f"{name}: running")
        arr = _arr_from_config_xml(folder)
        if arr:
            base, key = arr
            for ver in ("v3", "v1"):
                st, health = http("GET", f"{base}/api/{ver}/health", headers={"X-Api-Key": key}, timeout=15)
                if st == 200:
                    for h in health or []:
                        if h.get("type") in ("warning", "error") and not _arr_advice(h):
                            (d.bad if h.get("type") == "error" else d.warn)(f"{folder.name}: {h.get('message', '').strip()}")
                    break
    if dockermgr_on():
        st, _ = http("GET", f"http://127.0.0.1:{env('DOCKERMGR_WEB_PORT', '5050')}/login", timeout=8)
        (d.ok if st == 200 else d.bad)("Docker Manager (dockermgr-web): " + ("page answers" if st == 200 else "no answer – systemctl status dockermgr-web"))


def doctor_apps(d: Doctor) -> None:
    if truthy(env("ADOPTED", "no")):
        return doctor_adopted_apps(d)
    d.section = "Apps"
    for app in enabled():
        c = CATALOG[app]
        name = c.get("container", app)
        info_ = _inspect(name)
        state = (info_.get("State") or {})
        if not info_:
            d.bad(f"{c['title']}: container '{name}' doesn't exist – run: sudo nebula up {app}")
            continue
        if state.get("Status") != "running":
            d.bad(f"{c['title']}: {state.get('Status', '?')} – start it: sudo nebula up {app}")
            continue
        health = (state.get("Health") or {}).get("Status")
        if health == "unhealthy":
            d.bad(f"{c['title']}: running but unhealthy – sudo nebula logs {app} --tail 50")
            continue
        try:
            doctor_app_api(d, app)
        except Exception as e:
            d.warn(f"{c['title']}: couldn't check ({e!r})")
    if dockermgr_on():
        st, _ = http("GET", f"http://127.0.0.1:{env('DOCKERMGR_WEB_PORT', '5050')}/login", timeout=8)
        if st == 200:
            d.ok("Docker Manager (dockermgr-web): page answers")
        else:
            d.bad(f"Docker Manager: no answer on port {env('DOCKERMGR_WEB_PORT', '5050')} – systemctl status dockermgr-web")


def _arr_advice(h: dict) -> bool:
    """*arr health notes that are advice, not problems (shown by every fresh install)."""
    return str(h.get("message", "")).startswith("Allowed Hosts is not configured")


def _wait_answering(url: str, timeout: int = 90) -> None:
    """An app that was just (re)started – e.g. at the end of a restore – takes a minute before
    its web server answers at all; wait for that quietly instead of calling it down."""
    deadline = time.time() + timeout
    while time.time() < deadline and http("GET", url, timeout=5)[0] == 0:
        time.sleep(3)


def doctor_app_api(d: Doctor, app: str) -> None:
    c = CATALOG[app]
    t = c["title"]
    _wait_answering(local_url(app))
    if app in ARR_APPS:
        a = Arr(app)
        # its health list is only refreshed now and then: re-check first, so a fixed
        # problem (e.g. a folder made since) doesn't still show
        st, cmd = a.call("POST", "/command", {"name": "CheckHealth"}, timeout=15)
        if st in (200, 201) and isinstance(cmd, dict) and cmd.get("id"):
            for _ in range(10):
                _, cur = a.call("GET", f"/command/{cmd['id']}", timeout=15)
                if not isinstance(cur, dict) or cur.get("status") in ("completed", "failed", "aborted"):
                    break
                time.sleep(1)
        st, health = a.call("GET", "/health", timeout=15)
        if st != 200:
            return d.bad(f"{t}: API not answering ({st}) – check its API key in {app_data(app)}/config.xml")
        issues = [h for h in health or [] if h.get("type") in ("warning", "error") and not _arr_advice(h)]
        if not issues:
            d.ok(f"{t}: running, no health issues")
        for h in issues:
            (d.bad if h.get("type") == "error" else d.warn)(f"{t}: {h.get('message', '').strip()}")
        if app == "prowlarr":
            _, idx = a.call("GET", "/indexer")
            if isinstance(idx, list) and not idx:
                d.warn("Prowlarr: no indexers yet – add some (or set NZBGEEK_API_KEY / PROWLARR_INDEXERS)")
            elif isinstance(idx, list):
                d.ok(f"Prowlarr: {len(idx)} indexer(s), synced to the *arr apps")
        return
    if app == "qbittorrent":
        st, body = http("POST", local_url(app) + "/api/v2/auth/login", form={"username": app_user(), "password": app_password()},
                        headers={"Referer": local_url(app)})
        return d.ok(f"{t}: login works") if qbit_login_ok(st, body) else d.bad(f"{t}: login failed ({st})")
    if app == "sabnzbd":
        key = S.get("SABNZBD_API_KEY")
        st, body = http("GET", f"{local_url(app)}/api?mode=get_config&section=servers&output=json&apikey={key}")
        if st != 200:
            return d.bad(f"{t}: API not answering ({st})")
        servers = ((body or {}).get("config") or {}).get("servers") if isinstance(body, dict) else None
        return d.ok(f"{t}: API OK, {len(servers)} usenet server(s)") if servers else d.warn(f"{t}: no usenet server – add one in SABnzbd > Config > Servers")
    if app == "plex":
        tok = plex_token()
        st, _ = http("GET", f"{local_url(app)}/identity")
        if st != 200:
            return d.bad(f"{t}: not answering on 32400")
        if not tok:
            return d.bad(f"{t}: not claimed – run: sudo nebula plex-login")
        st, body = http("GET", f"{local_url(app)}/library/sections?X-Plex-Token={tok}")
        n = len(((body or {}).get("MediaContainer") or {}).get("Directory") or []) if isinstance(body, dict) else 0
        d.ok(f"{t}: claimed, {n} libraries")
        return plex_remote_check(d, t, tok)
    if app == "tautulli":
        st, body = http("GET", f"{local_url(app)}/api/v2?apikey={S.get('TAUTULLI_API_KEY')}&cmd=get_server_friendly_name")
        ok_ = isinstance(body, dict) and body.get("response", {}).get("result") == "success"
        return d.ok(f"{t}: connected to Plex") if ok_ else d.bad(f"{t}: not connected to Plex – sudo nebula wire tautulli")
    if app == "seerr":
        st, body = http("GET", local_url(app) + "/api/v1/settings/public")
        ok_ = isinstance(body, dict) and body.get("initialized")
        return d.ok(f"{t}: set up") if ok_ else d.warn(f"{t}: setup not finished – sudo nebula wire seerr")
    if app == "jellyfin":
        st, body = http("GET", local_url(app) + "/System/Info/Public")
        ok_ = isinstance(body, dict) and body.get("StartupWizardCompleted")
        return d.ok(f"{t}: set up") if ok_ else d.warn(f"{t}: startup wizard not done – sudo nebula wire jellyfin")
    if app == "immich":
        st, body = http("GET", local_url(app) + "/api/server/ping")
        return d.ok(f"{t}: answering") if isinstance(body, dict) and body.get("res") == "pong" else d.bad(f"{t}: not answering ({st})")
    if app == "npm":
        return d.ok(f"{t}: admin login works") if npm_token_login(npm_email(), npm_password()) else d.bad(f"{t}: can't log in as {npm_email()}")
    if app == "bazarr":
        st, _ = http("GET", local_url(app) + "/api/system/status", headers={"X-API-KEY": S.get("BAZARR_API_KEY")})
        return d.ok(f"{t}: API OK") if st == 200 else d.warn(f"{t}: API answered {st}")
    st, _ = http("GET", local_url(app) + "/", timeout=8)
    return d.ok(f"{t}: answering") if st and st < 500 else d.bad(f"{t}: not answering on port {c['port']}")


def doctor_nas(d: Doctor) -> None:
    d.section = "NAS"
    mps = mountpoints()
    if not mps:
        return None if usb_on() else d.ok("No NAS shares configured")
    for mp in mps:
        rc, _ = _run("timeout", "10", "stat", "-f", mp)
        if not os.path.ismount(mp) or rc != 0:
            d.bad(f"{mp}: offline (locked, apps using it are stopped) – sudo nebula mounts")
            continue
        try:
            sv = os.statvfs(mp)
            free = sv.f_bavail * sv.f_frsize / 1e12
            d.ok(f"{mp}: online, {free:.1f} TB free")
        except OSError:
            d.ok(f"{mp}: online")
        _containers_see(d, mp, ("cifs", "smb3", "nfs", "nfs4"))


def _containers_see(d: Doctor, mp: str, fstypes: tuple[str, ...]) -> None:
    """Containers using storage at MP must see it, not the locked folder underneath."""
    rc, ids = _run("docker", "ps", "-q")
    for cid in ids.split():
        i = _inspect(cid)
        pid = (i.get("State") or {}).get("Pid")
        for m in i.get("Mounts") or []:
            src = m.get("Source", "")
            if m.get("Type") == "bind" and (src == mp or src.startswith(mp + "/")) and pid:
                try:
                    lines = Path(f"/proc/{pid}/mountinfo").read_text().splitlines()
                except OSError:
                    continue
                dest, best, fs = m.get("Destination", ""), -1, ""
                for ln in lines:
                    parts = ln.split()
                    mpnt = parts[4]
                    if dest == mpnt or dest.startswith(mpnt.rstrip("/") + "/"):
                        if len(mpnt) > best:
                            best, fs = len(mpnt), parts[parts.index("-") + 1]
                if fs and fs not in fstypes:
                    d.bad(f"{i.get('Name', cid).lstrip('/')}: sees the local folder at {dest}, not the storage – sudo nebula mounts")
                break


def doctor_usb(d: Doctor) -> None:
    """USB drives: each one connected and mounted, its space and SMART health, the pool,
    and a USB link that keeps resetting."""
    if not usb_on():
        return
    d.section = "USB drives"
    byuuid = Path(env("USB_BYUUID", "/dev/disk/by-uuid"))
    for fs, uuid, mp in usb_config():
        if not (byuuid / uuid).exists():
            d.bad(f"{mp}: its {fs} drive ({uuid}) isn't connected – apps using {env('USB_ROOT', '/mnt/usb')} "
                  "are stopped until it is")
            continue
        if not os.path.ismount(mp):
            d.bad(f"{mp}: the drive is connected but not mounted – sudo nebula deploy --only usb"
                  + (" (NTFS: run chkdsk in Windows if it wasn't shut down cleanly)" if fs == "ntfs" else ""))
            continue
        try:
            st = os.statvfs(mp)
            free, size = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
            pct = 100 - (100 * free // size) if size else 0
            msg = f"{mp} ({fs}): {_tb(free)} free of {_tb(size)}"
            (d.bad if pct >= 95 else d.warn if pct >= 90 else d.ok)(msg + (f" – {pct}% full" if pct >= 90 else ""))
        except OSError:
            d.bad(f"{mp}: not responding – sudo nebula mounts")
            continue
        rc, sm = _run("smartctl", "-H", "-d", "sat", str((byuuid / uuid).resolve()))
        if rc == 127:
            pass
        elif "PASSED" in sm or re.search(r"SMART Health Status:\s*OK", sm):
            d.ok(f"{mp}: SMART health OK")
        elif "FAILED" in sm:
            d.bad(f"{mp}: SMART says the drive is failing – copy what matters off it and replace it")
        # (a USB enclosure that doesn't pass SMART through says nothing either way)
    pool = env("USB_ROOT", "/mnt/usb")
    if not os.path.ismount(pool):
        d.bad(f"{pool}: the pool isn't mounted – apps using it are stopped – sudo nebula mounts")
    else:
        _containers_see(d, pool, ("fuse.mergerfs", "fuse"))
    rc, kl = _run("journalctl", "-k", "--since", "-7 days", "--no-pager", "-q")
    resets = len(re.findall(r"reset (?:SuperSpeed|high-speed|SuperSpeed Plus).*USB device|uas_eh_abort_handler", kl))
    if resets >= 3:
        d.warn(f"The USB connection reset {resets} times this week – try another port or cable, "
               "and give the drive its own power if it has a power socket")


def plex_remote_state(tok: str) -> dict:
    """Plex's own view of remote access: mappingState mapped / waiting / failed / unknown."""
    st, body = http("GET", f"{local_url('plex')}/myplex/account?X-Plex-Token={tok}", timeout=10)
    if st != 200 or not isinstance(body, dict):
        return {}
    return body.get("MyPlex") or body.get("MediaContainer") or {}


def plex_remote_check(d, t: str, tok: str) -> None:
    if env("PLEX_REMOTE", "yes").lower() in ("no", "off", "false", "0"):
        return
    acct = plex_remote_state(tok)
    state = acct.get("mappingState", "")
    if state == "mapped":
        port = acct.get("publicPort") or "32400"
        return d.ok(f"{t}: remote access works (public port {port})")
    hint = (f"forward TCP 32400 on the router to {env('HOST_IP')}:32400, then Plex > Settings > Remote Access > Retry"
            " (or PLEX_REMOTE=no for home-only)")
    if state in ("waiting", ""):
        return d.warn(f"{t}: remote access not confirmed yet – {hint}")
    d.warn(f"{t}: remote access not working ({acct.get('mappingError') or state}) – {hint}")


def doctor_truenas_system(d: Doctor) -> None:
    """TrueNAS: pool health, the apps pool and the web UI's ports (NPM needs 80/443)."""
    pools = midclt("pool.query", [], {"select": ["name", "status", "healthy"]})
    if not isinstance(pools, list):
        return d.bad("Can't reach the TrueNAS middleware (midclt) – is this user an admin?")
    for pool in pools:
        (d.ok if pool.get("healthy") else d.bad)(f"Pool {pool['name']}: {pool.get('status', '?')}")
    dc = midclt("docker.config") or {}
    (d.ok if dc.get("pool") else d.bad)(f"Apps pool: {dc.get('pool') or 'not set – nebula-tn apply --only docker'}")
    if is_on("npm"):
        g = midclt("system.general.config") or {}
        busy = {g.get("ui_port"), g.get("ui_httpsport")} & {80, 443}
        (d.bad if busy else d.ok)(f"TrueNAS web UI on {g.get('ui_port')}/{g.get('ui_httpsport')}" +
                                  (" – NPM needs 80/443: nebula-tn apply --only ui" if busy else ""))


def cmd_doctor() -> int:
    d = Doctor()
    # System
    d.section = "System"
    for path in ["/", str(paths()["stack"])]:
        try:
            sv = os.statvfs(path)
        except OSError:
            continue
        used = 100 - sv.f_bavail * 100 // max(sv.f_blocks, 1)
        free = sv.f_bavail * sv.f_frsize / 1e9
        msg = f"Disk {path}: {used}% used ({free:.0f} GB free)"
        (d.bad if used >= int(env("DISK_WARN_PERCENT", "90")) else d.ok)(msg)
    if truenas():
        doctor_truenas_system(d)
    for timer, wanted in () if truenas() else (("nebula-mount-guard.timer", bool(mountpoints())), ("nebula-monitor.timer", True),
                          ("nebula-cleanup.timer", True), ("nebula-backup.timer", truthy(env("BACKUP", "no")))):
        if wanted:
            rc, _ = _run("systemctl", "is-active", "--quiet", timer)
            (d.ok if rc == 0 else d.bad)(f"{timer}: {'active' if rc == 0 else 'NOT active – sudo nebula deploy'}")
    rc, kernel = _run("uname", "-r") if not truenas() else (1, "")
    def vkey(v: str):        # version order, so 6.12.115 > 6.12.33
        return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", v)]
    vm = sorted((p.name[8:] for p in Path("/boot").glob("vmlinuz-*")), key=vkey)
    if vm and kernel and vkey(vm[-1]) > vkey(kernel):
        d.warn(f"Reboot needed for the new kernel {vm[-1]} (running {kernel})")

    # Network
    d.section = "Network"
    if truthy(env("STATIC_IP", "no")) and env("STATIC_ADDRESS"):
        rc, addrs = _run("ip", "-4", "-o", "addr")
        want = env("STATIC_ADDRESS").split("/")[0]
        (d.ok if f" {want}/" in addrs else d.warn)(
            f"Fixed IP {want}: " + ("in use" if f" {want}/" in addrs else "set, applies after: sudo reboot"))
    domain = env("DOMAIN")
    if domain and is_on("npm"):
        import socket
        want_ip = dns_target()[0] if env("CLOUDFLARE_DNS_API_TOKEN") else env("HOST_IP")
        try:
            got = socket.gethostbyname(f"home.{domain}")
            (d.ok if got == want_ip else d.warn)(f"home.{domain} -> {got}" + ("" if got == want_ip else f" (expected {want_ip}; DNS may still be updating)"))
        except OSError:
            d.bad(f"home.{domain} doesn't resolve – check the Cloudflare record (or your router's DNS rebinding protection)")
        if env("CLOUDFLARE_DNS_API_TOKEN"):
            days = _cert_days("127.0.0.1", f"home.{domain}")
            if days is None:
                d.bad(f"No HTTPS certificate on home.{domain} – check Nginx Proxy Manager > SSL Certificates")
            else:
                (d.ok if days >= 14 else d.warn)(f"Certificate *.{domain}: {days} days left")
    if truthy(env("TAILSCALE", "no")) and truenas():
        st = truenas_app_state("tailscale")
        (d.ok if st == "RUNNING" else d.bad)("Tailscale app: " + (st.lower() if st else "not installed – nebula-tn apply --only apps"))
    elif truthy(env("TAILSCALE", "no")):
        rc, out = _run("tailscale", "status", "--json")
        try:
            ts = json.loads(out) if rc == 0 else {}
        except ValueError:
            ts = {}
        if ts.get("BackendState") == "Running":
            ips = (ts.get("Self") or {}).get("TailscaleIPs") or []
            d.ok(f"Tailscale connected ({ips[0] if ips else '?'})")
            if env("TS_ADVERTISE_ROUTES"):
                pr = (ts.get("Self") or {}).get("PrimaryRoutes") or []
                (d.ok if pr else d.warn)("Subnet route " + (", ".join(pr) + " live" if pr else "advertised but not approved – admin console > Machines"))
        else:
            d.bad("Tailscale not connected – sudo nebula deploy --only tailscale")

    if not truenas():
        doctor_nas(d)
        doctor_usb(d)
    doctor_apps(d)

    # Backups
    d.section = "Backups"
    if truthy(env("BACKUP", "no")):
        last = Path(env("NEBULA_STATE", "/var/lib/nebula")) / "backup-last-success"
        if last.exists():
            age_h = (time.time() - last.stat().st_mtime) / 3600
            (d.ok if age_h < 36 else d.bad)(f"Last backup {age_h:.0f} h ago" + ("" if age_h < 36 else " – sudo nebula backup status"))
        else:
            d.warn("No successful backup yet – the first runs tonight (or now: sudo nebula backup run)")
        try:
            meta = json.loads((Path(env("NEBULA_STATE", "/var/lib/nebula")) / "backup-last.json").read_text())
            d.ok(f"Backups use {meta.get('bytes', 0) / 1e9:.1f} GB of the {env('BACKUP_MAX_SIZE', '20G')} cap")
        except (OSError, ValueError):
            pass
        if env("BACKUP_SECONDARY"):
            failing = (Path(env("NEBULA_STATE", "/var/lib/nebula")) / "alerts" / "backup-secondary").exists()
            shown = re.sub(r"(://)[^@/]+@", r"\1***@", env("BACKUP_SECONDARY"))   # never print the login
            (d.bad if failing else d.ok)(f"Second copy to {shown}" + (": failing – sudo nebula backup status" if failing else ""))
    else:
        d.warn("Backups are off (BACKUP=no)")

    # UPS + alerts
    d.section = "Power & alerts"
    if env("UPS_MODE", "none") in ("usb", "nas") and not truenas():
        target = (Path("/etc/nut/nebula.env").read_text().split("UPS_TARGET=")[-1].splitlines()[0]
                  if Path("/etc/nut/nebula.env").exists() else "ups@localhost")
        rc, status = _run("upsc", target.strip("'\""), "ups.status")
        (d.ok if rc == 0 and status else d.bad)(f"UPS {target}: " + (status if rc == 0 and status else "not reachable – sudo nebula deploy --only ups"))
    if env("NOTIFY_URL"):
        d.ok(f"Alerts go to {env('NOTIFY_URL')}")
    else:
        d.warn("No alerts configured (NOTIFY_URL) – you won't hear about problems")
    return d.report()


# --------------------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, rest = argv[0], argv[1:]
    rc = 0
    if cmd == "secrets":
        cmd_secrets()
    elif cmd == "render":
        cmd_render()
    elif cmd == "preseed":
        cmd_preseed()
    elif cmd == "wire":
        cmd_wire(rest)
        cmd_homepage()
    elif cmd == "homepage":
        cmd_homepage()
    elif cmd == "summary":
        cmd_summary()
    elif cmd == "doctor":
        rc = cmd_doctor()
    elif cmd == "plex-login":
        rc = cmd_plex_login()
    elif cmd == "usb-disks":
        cmd_usb_disks()
    elif cmd == "smb-shares":
        cmd_smb_shares(rest[0], rest[1] if len(rest) > 1 else "-")
    elif cmd == "smb-layout":
        cmd_smb_layout(rest[0], rest[1], rest[2] if len(rest) > 2 else "-")
    elif cmd == "homepage-refresh":
        rc = cmd_homepage_refresh()
    elif cmd == "geocode":
        cmd_geocode(" ".join(rest))
    elif cmd == "smb-layout-multi":
        cmd_smb_layout_multi(rest[0], rest[1], rest[2:])
    elif cmd == "gpu":
        g = gpu_info()
        print(json.dumps(dict(g, label=gpu_label(g))))
    elif cmd == "dockermgr-login":
        cmd_dockermgr_login(rest[0])
    elif cmd == "qbit-hash":
        print(qbit_password_hash(rest[0]))
    else:
        print(__doc__)
        return 1
    if WARNINGS and env("NEBULA_WARN_FILE"):
        with open(env("NEBULA_WARN_FILE"), "a") as fh:
            fh.writelines(w.replace("\n", " ") + "\n" for w in WARNINGS)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
