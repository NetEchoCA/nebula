#!/usr/bin/env python3
"""machine.py – the parts of the machine itself a rebuilt server needs, beyond its apps.

nebula-backup captures them every night into the (encrypted) system snapshot; a restore on
new hardware puts them back, so the server comes back "as if nothing happened":

  * logins: the users (same UIDs, groups, password hashes, authorized_keys) and the
    groups the app files belong to (e.g. dockeradmin, with the same GID), and links like
    ~/docker -> /srv/docker
  * the SSH host keys (nobody sees "host key changed")
  * the network: the fixed IP (applied to whatever the new network card is called), the
    Tailscale name and advertised routes
  * extra software installed by hand (Webmin, Cockpit, GPU drivers, ...) and the package
    sources it came from, ufw's rules, Webmin's settings, crontabs, the NAS login files
  * Docker: daemon.json, the networks the apps expect (e.g. nebula, media_network), which
    apps were running; the server's own systemd units

    machine.py capture DIR          write the profile + files into DIR (as root)
    machine.py env DIR              shell variables for the restore wizard
    machine.py apply DIR PHASE      early (before the install steps), docker (before the
                                    apps start) or late (after they run)

Never prints a secret (password hashes and key files are copied, not shown).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

ROOT = os.environ.get("NEBULA_MACHINE_ROOT", "/")     # tests point this at a fake root
DOCKER_ROOT = os.environ.get("DOCKER_ROOT", "/srv/docker")
UID_MIN, UID_MAX = 1000, 59999
# Installed by nebula's own steps (their own package sources) or tied to the old hardware's boot
SKIP_PKG = re.compile(r"^(docker-|containerd|tailscale|linux-(image|headers)|grub|shim|efibootmgr|os-prober|"
                      r"firmware-|intel-microcode|amd64-microcode|installation-report|task-|tasksel)")
SKIP_SOURCES = re.compile(r"download\.docker\.com|pkgs\.tailscale\.com")
OWN_UNITS = re.compile(r"^(nebula-|dockermgr)")
EXTRA_DIRS = ("/etc/webmin",)           # settings of extra software, put back after it's installed
# dockermgr-web's logins and state: put back once nebula has reinstalled it (owned by its own
# system user, whose ID differs on the new machine)
LATE_DIRS = {"/etc/dockermgr-web": "dockermgr-web", "/var/lib/dockermgr-web": "dockermgr-web"}


def p(path: str) -> str:
    return os.path.join(ROOT, path.lstrip("/"))


def run(cmd: list[str], **kw) -> str:
    """Output of a command, or "" if it's missing or fails."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 120), **kw)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def sh(cmd: list[str], **kw) -> bool:
    """Run a command that changes something; True if it worked."""
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=kw.pop("timeout", 1800), **kw).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ok(msg: str) -> None:
    print(f"✓ {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"! {msg}", flush=True)
    wf = os.environ.get("NEBULA_WARN_FILE")
    if wf:
        with open(wf, "a") as fh:
            fh.write(msg + "\n")


def resolve(path: str) -> str:
    """PATH with its links followed, as the live system sees it (links pointing to an
    absolute path stay inside ROOT, so tests with a fake root work the same)."""
    parts, out, hops = [x for x in path.split("/") if x], "", 0
    while parts:
        cur = f"{out}/{parts.pop(0)}"
        if os.path.islink(p(cur)) and hops < 40:
            hops += 1
            t = os.readlink(p(cur))
            parts = [x for x in (t if t.startswith("/") else f"{out}/{t}").split("/") if x] + parts
            out = ""
            continue
        out = os.path.normpath(cur)
    return out or "/"


def ls(path: str) -> list[str]:
    """Names in a folder of the live system ([] if it's missing or unreadable)."""
    try:
        return sorted(os.listdir(p(path)))
    except OSError:
        return []


def read(path: str) -> str:
    try:
        with open(p(path), errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# --------------------------------------------------------------------------- capture
def users_and_groups() -> tuple[list[dict], list[dict], dict[str, str]]:
    groups_by_gid, members = {}, {}
    for ln in read("/etc/group").splitlines():
        f = ln.split(":")
        if len(f) >= 4 and f[2].isdigit():
            groups_by_gid[int(f[2])] = f[0]
            for m in filter(None, f[3].split(",")):
                members.setdefault(m, []).append(f[0])
    users = []
    for ln in read("/etc/passwd").splitlines():
        f = ln.split(":")
        if len(f) < 7 or not f[2].isdigit() or not UID_MIN <= int(f[2]) <= UID_MAX:
            continue
        users.append({"name": f[0], "uid": int(f[2]), "gid": int(f[3]), "gecos": f[4], "home": f[5],
                      "shell": f[6], "group": groups_by_gid.get(int(f[3]), f[0]),
                      "groups": sorted(members.get(f[0], []))})
    # every group in the user range (app files may belong to it, e.g. dockeradmin) and the
    # system groups the users are in (docker, render, video, sudo, ...)
    wanted = {u["group"] for u in users} | {g for u in users for g in u["groups"]}
    groups = [{"name": n, "gid": g, "system": not UID_MIN <= g <= UID_MAX}
              for g, n in sorted(groups_by_gid.items()) if UID_MIN <= g <= UID_MAX or n in wanted]
    names = {u["name"] for u in users}
    hashes = {}
    for ln in read("/etc/shadow").splitlines():
        f = ln.split(":")
        if len(f) > 1 and f[0] in names:
            hashes[f[0]] = f[1]
    return users, groups, hashes


def default_route() -> tuple[str, str]:
    for ln in run(["ip", "-4", "route", "show", "default"]).splitlines():
        w = ln.split()
        dev = w[w.index("dev") + 1] if "dev" in w else ""
        via = w[w.index("via") + 1] if "via" in w else ""
        if dev:
            return dev, via
    return "", ""


def network() -> dict:
    iface, gw = default_route()
    addr = ""
    for ln in run(["ip", "-o", "-4", "addr", "show", "dev", iface]).splitlines() if iface else []:
        w = ln.split()
        if "inet" in w:
            addr = w[w.index("inet") + 1]
            break
    dns = [w[1] for w in (ln.split() for ln in read("/etc/resolv.conf").splitlines())
           if len(w) > 1 and w[0] == "nameserver" and not w[1].startswith("127.")]
    static = False
    ifup = read("/etc/network/interfaces")
    if os.path.isdir(p("/etc/network/interfaces.d")):
        ifup += "".join(read(f"/etc/network/interfaces.d/{n}") for n in ls("/etc/network/interfaces.d"))
    if iface and re.search(rf"^\s*iface\s+{re.escape(iface)}\s+inet\s+static", ifup, re.M):
        static = True
    if not static and iface:
        con = run(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", iface]).strip()
        if con and run(["nmcli", "-g", "ipv4.method", "connection", "show", con]).strip() == "manual":
            static = True
    if not static:
        for n in ls("/etc/netplan"):
            t = read(f"/etc/netplan/{n}")
            if iface in t and re.search(r"addresses:", t) and not re.search(r"dhcp4:\s*(true|yes)", t):
                static = True
    if os.environ.get("STATIC_IP", "").lower() in ("1", "y", "yes", "true", "on"):
        static = True
    return {"iface": iface, "address": addr, "gateway": gw, "dns": dns, "static": static}


def tailscale() -> dict:
    prefs = run(["tailscale", "debug", "prefs"])
    try:
        d = json.loads(prefs) if prefs else {}
    except ValueError:
        d = {}
    if not d:
        return {}
    st = run(["tailscale", "status", "--json", "--self", "--peers=false"])
    try:
        self_ = (json.loads(st) or {}).get("Self") or {} if st else {}
    except ValueError:
        self_ = {}
    name = d.get("Hostname") or (self_.get("DNSName") or "").split(".")[0] or self_.get("HostName", "")
    routes = [r for r in d.get("AdvertiseRoutes") or [] if r not in ("0.0.0.0/0", "::/0")]
    return {"hostname": name.lower(), "routes": routes,
            "exit_node": any(r in ("0.0.0.0/0", "::/0") for r in d.get("AdvertiseRoutes") or []),
            "ssh": bool(d.get("RunSSH"))}


def docker_state() -> dict:
    nets = []
    for name in run(["docker", "network", "ls", "--format", "{{.Name}}"]).split():
        if name in ("bridge", "host", "none"):
            continue
        try:
            n = json.loads(run(["docker", "network", "inspect", name]) or "[]")[0]
        except (ValueError, IndexError):
            continue
        labels = n.get("Labels") or {}
        cfg = ((n.get("IPAM") or {}).get("Config") or [{}])[0] or {}
        nets.append({"name": name, "driver": n.get("Driver", "bridge"),
                     "compose": bool(labels.get("com.docker.compose.network")),
                     "subnet": cfg.get("Subnet", ""), "gateway": cfg.get("Gateway", "")})
    running = set()
    root = resolve(DOCKER_ROOT).rstrip("/")
    for wd in run(["docker", "ps", "--format", '{{.Label "com.docker.compose.project.working_dir"}}']).split("\n"):
        # links resolved: apps started before a move (~/docker -> /srv/docker) carry the old path
        wd = resolve(wd.strip()) if wd.strip() else ""
        if wd.startswith(root + "/"):
            running.add(wd[len(root) + 1:].split("/")[0])
    return {"networks": nets, "running": sorted(running)}


def apt_sources() -> list[str]:
    """Package sources added by hand (not Debian's, not the ones nebula adds itself) and
    the keyrings they're signed with."""
    out = []
    d = "/etc/apt/sources.list.d"
    for n in ls(d):
        if not n.endswith((".list", ".sources")):
            continue
        t = read(f"{d}/{n}")
        if SKIP_SOURCES.search(t) or not re.search(r"^\s*(deb|Types:|URIs:)", t, re.M):
            continue
        out.append(f"{d}/{n}")
        for key in re.findall(r"(?:signed-by=|Signed-By:\s*)(/[^\s\]]+)", t, re.I):
            if os.path.isfile(p(key)):
                out.append(key)
    return out


def custom_units() -> list[dict]:
    out = []
    d = "/etc/systemd/system"
    for n in ls(d):
        f = f"{d}/{n}"
        if not n.endswith((".service", ".timer", ".path")) or OWN_UNITS.match(n) or "@" in n:
            continue
        if os.path.islink(p(f)) or not os.path.isfile(p(f)):
            continue
        if run(["dpkg", "-S", f]):          # belongs to a package: comes back with it
            continue
        state = run(["systemctl", "is-enabled", n]).strip()
        out.append({"name": n, "path": f, "enabled": state == "enabled"})
    return out


def credential_files(users: list[dict]) -> list[str]:
    files = set()
    for ln in read("/etc/fstab").splitlines():
        w = ln.split()
        if len(w) >= 4 and not ln.lstrip().startswith("#") and w[2] in ("cifs", "smb3", "nfs", "nfs4"):
            for o in w[3].split(","):
                if o.startswith("credentials="):
                    files.add(o.split("=", 1)[1])
    if os.environ.get("SMB_CREDENTIALS_FILE"):
        files.add(os.environ["SMB_CREDENTIALS_FILE"])
    return sorted(f for f in files if os.path.isfile(p(f)))


def home_links(users: list[dict]) -> list[dict]:
    """~/docker -> /srv/docker and the like (old paths kept working after a move)."""
    out = []
    for u in users:
        h = u["home"]
        for n in ls(h):
            f = os.path.join(h, n)
            if os.path.islink(p(f)):
                t = os.readlink(p(f))
                if t.startswith("/") and not t.startswith(h + "/"):
                    out.append({"path": f, "target": t, "uid": u["uid"], "gid": u["gid"]})
    return out


def copy_in(src: str, dest_root: str) -> None:
    """Copy SRC (file or folder, from the live system) to DEST_ROOT/SRC, keeping modes and owners."""
    s, d = p(src), os.path.join(dest_root, src.lstrip("/"))
    os.makedirs(os.path.dirname(d), exist_ok=True)
    if os.path.isdir(s) and not os.path.islink(s):
        shutil.copytree(s, d, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(s, d, follow_symlinks=False)
    for base, dirs, names in os.walk(s) if os.path.isdir(s) else [(os.path.dirname(s), [], [os.path.basename(s)])]:
        for n in dirs + names:
            sp = os.path.join(base, n)
            dp = os.path.join(d, os.path.relpath(sp, s)) if os.path.isdir(s) else d
            try:
                st = os.lstat(sp)
                os.lchown(dp, st.st_uid, st.st_gid)
            except OSError:
                pass


def capture(out: str) -> int:
    if os.path.isdir(out):
        shutil.rmtree(out)
    files_root = os.path.join(out, "files")
    os.makedirs(files_root, mode=0o700)
    os.chmod(out, 0o700)
    users, groups, hashes = users_and_groups()
    files = sorted(set(
        [f"/etc/ssh/{n}" for n in ls("/etc/ssh") if n.startswith("ssh_host_") and "_key" in n]
        + [f"{u['home']}/.ssh/authorized_keys" for u in users if os.path.isfile(p(f"{u['home']}/.ssh/authorized_keys"))]
        + credential_files(users)
        + apt_sources()
        + [f"/var/spool/cron/crontabs/{n}" for n in ls("/var/spool/cron/crontabs")]
        + [f for f in ("/etc/docker/daemon.json",) if os.path.isfile(p(f))]
        + [f for f in ("/etc/ufw",) + EXTRA_DIRS + tuple(LATE_DIRS) if os.path.isdir(p(f))]))
    units = custom_units()
    files += [u["path"] for u in units]
    for f in files:
        try:
            copy_in(f, files_root)
        except OSError as e:
            warn(f"Couldn't keep {f}: {e.strerror}")
    ufw_on = bool(re.search(r"^\s*ENABLED\s*=\s*yes", read("/etc/ufw/ufw.conf"), re.M))
    packages = sorted(set(run(["apt-mark", "showmanual"]).split()))
    tz = read("/etc/timezone").strip() or run(["timedatectl", "show", "-p", "Timezone", "--value"]).strip()
    profile = {
        "version": 1, "captured": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "hostname": (run(["hostname", "-s"]).strip() or os.uname().nodename.split(".")[0]),
        "timezone": tz, "users": users, "groups": groups, "network": network(), "tailscale": tailscale(),
        "docker": docker_state(), "packages": packages, "files": files, "units": units,
        "links": home_links(users), "ufw": ufw_on, "credentials": credential_files(users),
    }
    with open(os.path.join(out, "profile.json"), "w") as fh:
        json.dump(profile, fh, indent=1)
    fd = os.open(os.path.join(out, "shadow.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(hashes, fh)
    print(f"machine profile: {len(users)} users, {len(packages)} packages, {len(files)} files")
    return 0


# --------------------------------------------------------------------------- restore
def load(d: str) -> dict:
    with open(os.path.join(d, "profile.json")) as fh:
        return json.load(fh)


def cmd_env(d: str) -> int:
    """KEY=value lines for the restore wizard (sourced by bash)."""
    pr = load(d)
    net, ts, dk = pr.get("network") or {}, pr.get("tailscale") or {}, pr.get("docker") or {}
    v = {"M_HOSTNAME": pr.get("hostname", ""), "M_TIMEZONE": pr.get("timezone", ""),
         "M_STATIC": "yes" if net.get("static") else "no", "M_ADDRESS": net.get("address", ""),
         "M_GATEWAY": net.get("gateway", ""), "M_DNS": " ".join(net.get("dns") or []),
         "M_TS": "yes" if ts else "no", "M_TS_HOSTNAME": ts.get("hostname", ""),
         "M_TS_ROUTES": ",".join(ts.get("routes") or []), "M_TS_EXIT": "yes" if ts.get("exit_node") else "no",
         "M_TS_SSH": "yes" if ts.get("ssh") else "no", "M_RUNNING": " ".join(dk.get("running") or []),
         "M_USERS": " ".join(u["name"] for u in pr.get("users") or []),
         "M_CAPTURED": pr.get("captured", "")}
    for k, val in v.items():
        print(f"{k}={shlex.quote(str(val))}")
    return 0


def getent(db: str, key: str) -> list[str]:
    out = run(["getent", db, str(key)]).strip()
    return out.split(":") if out else []


def put_back(d: str, path: str, overwrite: bool = True) -> bool:
    """Copy one kept file/folder from DIR/files back to its place (owner and mode as they were)."""
    src = os.path.join(d, "files", path.lstrip("/"))
    if not os.path.lexists(src):
        return False
    dst = p(path)
    if os.path.lexists(dst) and not overwrite:
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
        walk = [(b, ds + fs) for b, ds, fs in os.walk(src)]
        pairs = [(src, dst)] + [(os.path.join(b, n), os.path.join(dst, os.path.relpath(os.path.join(b, n), src)))
                                for b, ns in walk for n in ns]
    else:
        if os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst)):
            os.unlink(dst)
        shutil.copy2(src, dst, follow_symlinks=False)
        pairs = [(src, dst)]
    for s, t in pairs:
        try:
            st = os.lstat(s)
            os.lchown(t, st.st_uid, st.st_gid)
        except OSError:
            pass
    return True


def apply_groups_users(d: str, pr: dict) -> None:
    for g in pr.get("groups") or []:
        have = getent("group", g["name"])
        if have:
            if not g["system"] and int(have[2]) != g["gid"]:
                warn(f"Group {g['name']} has GID {have[2]} here but {g['gid']} on the old server – files may show the wrong group")
            continue
        args = ["groupadd"] + (["-r"] if g["system"] else [])
        if not g["system"] and not getent("group", g["gid"]):
            args += ["-g", str(g["gid"])]
        if sh(args + [g["name"]]):
            ok(f"Group {g['name']}" + ("" if g["system"] else f" (GID {g['gid']})"))
        else:
            warn(f"Couldn't create group {g['name']}")
    try:
        with open(os.path.join(d, "shadow.json")) as fh:
            hashes = json.load(fh)
    except (OSError, ValueError):
        hashes = {}
    for u in pr.get("users") or []:
        have = getent("passwd", u["name"])
        if not have:
            args = ["useradd", "-m", "-d", u["home"], "-s", u["shell"] or "/bin/bash", "-c", u["gecos"]]
            if not getent("passwd", u["uid"]):
                args += ["-u", str(u["uid"])]
            if getent("group", u["group"]):
                args += ["-g", u["group"]]
            else:
                args += ["-U"]
            if sh(args + [u["name"]]):
                ok(f"User {u['name']} (UID {u['uid']})")
            else:
                warn(f"Couldn't create user {u['name']}")
                continue
        elif int(have[2]) != u["uid"]:
            warn(f"{u['name']} has UID {have[2]} here but {u['uid']} on the old server – the app files are "
                 f"owned by UID {u['uid']}; reinstall Debian with {u['name']} as the first user, or fix with usermod -u")
        h = hashes.get(u["name"], "")
        if h and h not in ("*", "!", "!*") and sh(["usermod", "-p", h, u["name"]]):
            ok(f"{u['name']}'s password is the same as on the old server")
        add = [g for g in u.get("groups") or [] if getent("group", g)]
        if add:
            sh(["usermod", "-aG", ",".join(add), u["name"]])
        missing = [g for g in u.get("groups") or [] if not getent("group", g)]
        if missing:
            warn(f"{u['name']}: groups not here yet: {', '.join(missing)}")


def apt_candidates(pkgs: list[str]) -> tuple[list[str], list[str]]:
    """(installable and not installed yet, not available here)"""
    out = run(["apt-cache", "policy", *pkgs], timeout=300)
    state, cur = {}, None
    for ln in out.splitlines():
        if ln and not ln.startswith(" ") and ln.endswith(":"):
            cur = ln[:-1]
            state[cur] = {}
        elif cur and ln.strip().startswith(("Installed:", "Candidate:")):
            k, v = ln.strip().split(":", 1)
            state[cur][k] = v.strip()
    want = [x for x in pkgs if state.get(x, {}).get("Candidate", "(none)") != "(none)"
            and state.get(x, {}).get("Installed", "(none)") == "(none)"]
    gone = [x for x in pkgs if state.get(x, {}).get("Candidate", "(none)") == "(none)"]
    return want, gone


def apply_packages(d: str, pr: dict) -> None:
    srcs = [f for f in pr.get("files") or [] if f.startswith(("/etc/apt/", "/usr/share/keyrings/"))]
    added = [f for f in srcs if put_back(d, f, overwrite=False)]
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    if added:
        ok(f"Package sources back: {', '.join(os.path.basename(f) for f in added if '/sources.list.d/' in f)}")
        sh(["apt-get", "update", "-qq"], env=env)
    pkgs = [x for x in pr.get("packages") or [] if not SKIP_PKG.match(x)]
    if not pkgs:
        return
    want, gone = apt_candidates(pkgs)
    if not want:
        ok("Software installed by hand: all here already")
        return
    print(f"Installing the software the old server had ({len(want)} packages, e.g. "
          f"{', '.join(w for w in want if not w.startswith('lib'))[:150]})...", flush=True)
    base = ["apt-get", "install", "-y", "-qq", "-o", "Dpkg::Options::=--force-confold",
            "-o", "Dpkg::Options::=--force-confdef"]
    if not sh(base + want, env=env):
        failed = [x for x in want if not sh(base + [x], env=env)]
        if failed:
            warn(f"Couldn't install: {' '.join(failed)}")
    ok("Software installed by hand on the old server is back")
    gone = [g for g in gone if not g.startswith(("lib", "python3.", "gcc-", "cpp-", "perl-modules-"))]
    if gone:
        print(f"  (not available on this Debian version, skipped: {' '.join(gone[:20])})")


def apply_early(d: str) -> int:
    pr = load(d)
    apply_groups_users(d, pr)
    files = pr.get("files") or []
    # logins, SSH identity, NAS login files, crontabs, Docker's settings
    for f in files:
        if f.startswith("/etc/ssh/ssh_host_") or f == "/etc/docker/daemon.json" or f in (pr.get("credentials") or []):
            put_back(d, f)
        elif f.endswith("/.ssh/authorized_keys") and put_back(d, f):
            st = os.lstat(p(f))
            os.chown(os.path.dirname(p(f)), st.st_uid, st.st_gid)
            os.chmod(os.path.dirname(p(f)), 0o700)
        elif f.startswith("/var/spool/cron/crontabs/") and put_back(d, f):
            cg = getent("group", "crontab")
            if cg:
                os.chown(p(f), -1, int(cg[2]))
    if any(f.startswith("/etc/ssh/ssh_host_") for f in files):
        sh(["systemctl", "reload-or-restart", "ssh"])
        ok("SSH host keys are the old server's (no 'host key changed' warnings)")
    for ln in pr.get("links") or []:
        if not os.path.lexists(p(ln["path"])):
            try:
                os.symlink(ln["target"], p(ln["path"]))
                os.lchown(p(ln["path"]), ln["uid"], ln["gid"])
            except OSError:
                pass
    apply_packages(d, pr)
    for x in EXTRA_DIRS:
        if x in files and os.path.isdir(p(x)):
            svc = os.path.basename(x)
            sh(["systemctl", "stop", svc])
            put_back(d, x)
            sh(["systemctl", "start", svc])
            ok(f"{svc.capitalize()}'s settings are back")
    if "/etc/ufw" in files and shutil.which("ufw"):
        put_back(d, "/etc/ufw")
        if pr.get("ufw"):
            if sh(["ufw", "--force", "enable"]):
                ok("Firewall (ufw) on with the old server's rules")
            else:
                warn("Couldn't turn ufw on – check its rules: ufw status")
    return 0


def apply_docker(d: str) -> int:
    """The networks the apps expect but don't create themselves."""
    pr = load(d)
    for n in (pr.get("docker") or {}).get("networks") or []:
        if n["compose"] or run(["docker", "network", "inspect", n["name"]]):
            continue
        base = ["docker", "network", "create", "--driver", n.get("driver") or "bridge"]
        sub = ["--subnet", n["subnet"]] + (["--gateway", n["gateway"]] if n.get("gateway") else []) if n.get("subnet") else []
        if sh(base + sub + [n["name"]]) or sh(base + [n["name"]]):
            ok(f"Docker network {n['name']}")
        else:
            warn(f"Couldn't create Docker network {n['name']}")
    return 0


def apply_late(d: str) -> int:
    pr = load(d)
    files = pr.get("files") or []
    for x, svc in LATE_DIRS.items():
        if x not in files or not os.path.isdir(p(x)):
            continue
        st = os.stat(p(x))
        sh(["systemctl", "stop", svc])
        put_back(d, x)
        for base, dirs, names in os.walk(p(x)):
            for n in [base] + [os.path.join(base, m) for m in dirs + names]:
                try:
                    os.lchown(n, st.st_uid, st.st_gid)
                except OSError:
                    pass
        sh(["systemctl", "start", svc])
    if any(x in files for x in LATE_DIRS):
        ok("dockermgr-web's logins are the old server's")
    units = pr.get("units") or []
    for u in units:
        put_back(d, u["path"])
    if units:
        sh(["systemctl", "daemon-reload"])
    for u in units:
        if u["enabled"]:
            if sh(["systemctl", "enable", "--now", u["name"]]):
                ok(f"{u['name']} back on")
            else:
                warn(f"{u['name']} didn't start – check: systemctl status {u['name']}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "capture":
        return capture(argv[1])
    if len(argv) >= 2 and argv[0] == "env":
        return cmd_env(argv[1])
    if len(argv) >= 3 and argv[0] == "apply":
        return {"early": apply_early, "docker": apply_docker, "late": apply_late}[argv[2]](argv[1])
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
