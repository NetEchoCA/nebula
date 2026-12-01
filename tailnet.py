#!/usr/bin/env python3
"""tailnet.py – add a friend's server to your tailnet the nebula way, from your laptop.

Friends join your tailnet with their own account (an invite link), sign in their devices
and their server themselves, and get access by person and network – never by 100.x
address. This tool only edits the "nebula:" sections of your tailnet policy:

    // nebula:begin friends   one group per friend          // nebula:end friends
    // nebula:begin routes    their home network approved   // nebula:end routes
    // nebula:begin access    their network + nova backups  // nebula:end access
    // nebula:begin tests     what they may / may not reach // nebula:end tests

Every change: only lines inside those sections may change (checked), you see the diff,
Tailscale validates it (including every test in the file – it refuses a version that
breaks one), it's saved only if nobody changed the policy meanwhile, and the previous
version is kept in ~/.local/share/nebula/tailnet-policy/ (restore puts one back).

    tailnet.py show                                  friends, devices, routes; validates
    tailnet.py add-friend NAME EMAIL SUBNET [--no-nova] [--setup-ssh] [--dry-run]
                                     (--setup-ssh: their server may SSH to nova while the offsite
                                      copy is enrolled; run add-friend again without it afterwards)
    tailnet.py remove-friend NAME [--dry-run]
    tailnet.py invite EMAIL                          invite link for a friend (member role)
    tailnet.py approve DEVICE [ROUTE,...]            key expiry off, device + routes approved
    tailnet.py restore FILE                          put a saved policy back
    tailnet.py nova-ssh IP on|off [--yes]            let the friend whose home network has IP SSH
                                     to nova for a moment (a restore fetching its offsite login), and
                                     take it away again

The API access token (admin console > Settings > Keys > Generate access token – short
expiry is fine) is typed at a hidden prompt, or taken from $TS_API_KEY. It's never saved.
"""
from __future__ import annotations

import difflib
import getpass
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = os.environ.get("TS_API_URL", "https://api.tailscale.com/api/v2")
BACKUPS = Path(os.environ.get("NEBULA_TAILNET_BACKUPS", Path.home() / ".local/share/nebula/tailnet-policy"))
SECTIONS = ("friends", "routes", "access", "tests")
NOVA_LAN = os.environ.get("NOVA_LAN", "192.168.1.2")      # nova's address on the home network
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")


class Refuse(Exception):
    """Something isn't right – stop without changing anything."""


# --------------------------------------------------------------------------- HuJSON
def hujson_to_json(text: str) -> str:
    """Tailscale's policy format is JSON with comments and trailing commas."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':                                   # a string: copy as-is
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def parse(text: str) -> dict:
    try:
        return json.loads(hujson_to_json(text))
    except ValueError as e:
        raise Refuse(f"The policy isn't valid HuJSON: {e}")


# --------------------------------------------------------------------------- sections
def sections(text: str) -> dict[str, tuple[int, int]]:
    """name -> (first line inside, line of the end marker), 0-based. Refuses if a marker
    is missing, doubled or unbalanced."""
    lines = text.split("\n")
    found: dict[str, tuple[int, int]] = {}
    for name in SECTIONS:
        b = [i for i, ln in enumerate(lines) if re.match(rf"\s*// nebula:begin {name}\b", ln)]
        e = [i for i, ln in enumerate(lines) if re.match(rf"\s*// nebula:end {name}\b", ln)]
        if len(b) != 1 or len(e) != 1 or e[0] < b[0]:
            raise Refuse(f"The policy's 'nebula:{name}' section is missing or broken "
                         f"(begin x{len(b)}, end x{len(e)}) – fix it by hand first")
        found[name] = (b[0] + 1, e[0])
    return found


def indent_of(lines: list[str], start: int, end: int, fallback: str) -> str:
    for ln in lines[start:end]:
        if ln.strip() and not ln.strip().startswith("//"):
            return re.match(r"\s*", ln).group(0)
    m = re.match(r"\s*", lines[start - 1])               # the begin marker's own indent
    return m.group(0) if m else fallback


def friend_lines(lines: list[str], start: int, end: int, name: str, section: str) -> list[int]:
    """Which lines in a section belong to NAME."""
    if section == "friends":
        return [i for i in range(start, end) if re.match(rf'\s*"group:{re.escape(name)}"\s*:', lines[i])]
    if section == "routes":
        return [i for i in range(start, end) if re.search(rf'\[\s*"group:{re.escape(name)}"\s*\]', lines[i])]
    # access / tests: a "// ---- name" header up to the next header or the end marker
    out, inside = [], False
    for i in range(start, end):
        m = re.match(r"\s*// ---- (\S+)", lines[i])
        if m:
            inside = m.group(1) == name
        if inside:
            out.append(i)
    return out


def friends_in(text: str) -> dict[str, dict]:
    pol = parse(text)
    out = {}
    for g, members in (pol.get("groups") or {}).items():
        name = g.split(":", 1)[1]
        if g.startswith("group:") and name != "admins":
            out[name] = {"emails": members, "subnets": []}
    for route, owners in ((pol.get("autoApprovers") or {}).get("routes") or {}).items():
        for o in owners:
            if o.startswith("group:") and o[6:] in out:
                out[o[6:]]["subnets"].append(route)
    return out


def admin_of(pol: dict) -> str:
    admins = (pol.get("groups") or {}).get("group:admins") or []
    if not admins:
        raise Refuse("No group:admins in the policy – it needs at least you in it")
    return admins[0]


def first_host(subnet: str) -> str:
    net = ipaddress.ip_network(subnet, strict=False)
    return str(next(net.hosts()))


def friend_blocks(name: str, email: str, subnet: str, nova: bool, pol: dict, ind: dict[str, str],
                  members: set[str] | None = None, setup_ssh: bool = False) -> dict[str, list[str]]:
    """Tests about someone's own devices (email:22) only work once they've joined the
    tailnet (no devices = nothing to reach): until then only their network is tested.
    Re-running add-friend after they joined adds those tests."""
    joined = members is None or email.lower() in members
    hosts = pol.get("hosts") or {}
    nova_ip = hosts.get("nova", "")
    admin = admin_of(pol)
    others = {n: f for n, f in friends_in_pol(pol).items() if n != name}
    deny = [f"{admin}:22", f"{first_host_of_home(pol)}:443"]
    if nova_ip and not setup_ssh:
        deny.append(f"{nova_ip}:22")
    for f in others.values():
        deny += [f"{e}:22" for e in f["emails"] if members is None or e.lower() in members]
        deny += [f"{first_host(s)}:443" for s in f["subnets"]]
    accept = ([f"{email}:22"] if joined else []) + [f"{first_host(subnet)}:443"] + \
        ([f"{nova_ip}:8000"] if nova and nova_ip else [])
    a, t = ind["access"], ind["tests"]
    access = [f"{a}// ---- {name}",
              f'{a}{{"src": ["group:{name}"], "dst": ["{subnet}"], "ip": ["*"]}},']
    if nova:
        access.append(f'{a}{{"src": ["group:{name}"], "dst": ["nova", "{NOVA_LAN}"], "ip": ["tcp:8000"]}},')
    if setup_ssh:   # offsite enrollment SSHes to nova once – remove it again afterwards
        access.append(f'{a}{{"src": ["group:{name}"], "dst": ["nova"], "ip": ["tcp:22"]}},  // TEMPORARY: setup only')
    tests = [f"{t}// ---- {name}",
             f'{t}{{"src": {json.dumps(email)}, "proto": "tcp", "accept": {json.dumps(accept)}, "deny": {json.dumps(deny)}}},',
             f'{t}{{"src": {json.dumps(admin)}, "proto": "tcp", "accept": {json.dumps(([f"{email}:22"] if joined else []) + [f"{first_host(subnet)}:443"])}}},']
    return {"friends": [f'{ind["friends"]}"group:{name}": [{json.dumps(email)}],'],
            "routes": [f'{ind["routes"]}{json.dumps(subnet)}: ["group:{name}"],'],
            "access": access, "tests": tests}


def friends_in_pol(pol: dict) -> dict[str, dict]:
    return friends_in(json.dumps(pol))


def first_host_of_home(pol: dict) -> str:
    """Something on your own home network a friend must NOT reach (nova's LAN's router)."""
    return str(ipaddress.ip_network(f"{NOVA_LAN}/24", strict=False).network_address + 1)


def edit(text: str, name: str, add: dict[str, list[str]] | None) -> str:
    """Remove NAME's lines from every section, then (add) append its new lines."""
    lines = text.split("\n")
    secs = sections(text)
    drop = set()
    for s, (start, end) in secs.items():
        drop.update(friend_lines(lines, start, end, name, s))
    inserts = {secs[s][1]: add[s] for s in SECTIONS} if add else {}
    out = []
    for i, ln in enumerate(lines):
        if i in inserts:
            out += inserts[i]
        if i not in drop:
            out.append(ln)
    return "\n".join(out)


def only_sections_changed(old: str, new: str) -> None:
    """Refuse unless every changed line is inside a nebula: section."""
    def outside(text):
        lines = text.split("\n")
        secs = sections(text)
        inside = set()
        for start, end in secs.values():
            inside.update(range(start, end))
        return [ln for i, ln in enumerate(lines) if i not in inside]
    if outside(old) != outside(new):
        raise Refuse("The change would touch lines outside the nebula: sections – refusing")


# --------------------------------------------------------------------------- API
class TS:
    def __init__(self, token: str):
        self.token = token

    def call(self, method: str, path: str, body=None, raw: bytes | None = None, headers=None):
        h = {"Authorization": f"Bearer {self.token}"}
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(f"{API}{path}", method=method, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read(), r.headers.get("ETag", "")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), ""
        except OSError as e:
            raise Refuse(f"Can't reach the Tailscale API: {e}")

    def policy(self) -> tuple[str, str]:
        st, body, etag = self.call("GET", "/tailnet/-/acl", headers={"Accept": "application/hujson"})
        if st != 200:
            raise Refuse(f"Couldn't read the policy ({st}) – is the token right and not expired?")
        return body.decode(), etag

    def validate(self, text: str) -> None:
        st, body, _ = self.call("POST", "/tailnet/-/acl/validate", raw=text.encode(),
                                headers={"Content-Type": "application/hujson"})
        res = json.loads(body or b"{}") if body.strip().startswith(b"{") else {}
        if st != 200 or res.get("message"):
            raise Refuse(f"Tailscale says the new policy isn't OK ({st}):\n{json.dumps(res, indent=1)[:2000]}")

    def save(self, text: str, etag: str) -> None:
        st, body, _ = self.call("POST", "/tailnet/-/acl", raw=text.encode(),
                                headers={"Content-Type": "application/hujson", "If-Match": etag,
                                         "Accept": "application/hujson"})
        if st == 412:
            raise Refuse("Someone changed the policy meanwhile – nothing saved; run it again")
        if st != 200:
            raise Refuse(f"Tailscale refused the policy ({st}): {body.decode()[:800]}")

    def devices(self) -> list[dict]:
        st, body, _ = self.call("GET", "/tailnet/-/devices?fields=all")
        if st != 200:
            raise Refuse(f"Couldn't list devices ({st})")
        return json.loads(body).get("devices", [])

    def users(self) -> list[dict]:
        st, body, _ = self.call("GET", "/tailnet/-/users")
        return json.loads(body).get("users", []) if st == 200 else []


def token() -> str:
    t = os.environ.get("TS_API_KEY") or getpass.getpass("Tailscale API access token (hidden): ")
    t = t.strip()
    if not t:
        raise Refuse("No token")
    return t


# --------------------------------------------------------------------------- apply
def change_policy(ts: TS, change, what: str, dry: bool, yes: bool) -> bool:
    old, etag = ts.policy()
    new = change(old)
    if new == old:
        print(f"Nothing to change – {what} is already in the policy.")
        return False
    only_sections_changed(old, new)
    parse(new)
    diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "policy (now)", "policy (new)", n=1))
    print(diff)
    ts.validate(new)
    print("✓ Tailscale validated it – the rules and every test pass.")
    if dry:
        print("Dry run – nothing saved.")
        return False
    if not yes:
        if not sys.stdin.isatty():
            raise Refuse("No terminal to confirm – run it in a terminal (or add --yes)")
        if input(f"Save this change ({what})? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing saved.")
            return False
    BACKUPS.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUPS, 0o700)
    copy = BACKUPS / f"policy-{time.strftime('%Y%m%d-%H%M%S')}.hujson"
    fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(old)
    ts.save(new, etag)
    stored, _ = ts.policy()
    if parse(stored) != parse(new):
        print(f"! Saved, but what Tailscale stored means something different – compare in the admin console "
              f"(previous version: {copy})")
    else:
        try:
            sections(stored)
        except Refuse:
            print("! Saved, but Tailscale didn't keep the nebula: markers – add them back before the next change")
        print(f"✓ Saved. Previous version: {copy}  (undo: tailnet.py restore {copy})")
    return True


def cmd_add_friend(ts, name, email, subnet, nova, dry, yes, setup_ssh=False):
    if not NAME_RE.match(name) or name == "admins":
        raise Refuse("NAME: lower-case letters, digits and -, e.g. alex")
    if "@" not in email:
        raise Refuse("EMAIL: the address the friend signs in to Tailscale with")
    try:
        net = ipaddress.ip_network(subnet, strict=True)
    except ValueError:
        raise Refuse(f"SUBNET: a network like 192.168.2.0/24 (got {subnet})")
    if not net.is_private:
        raise Refuse(f"{subnet} isn't a private home network")

    def change(text):
        pol = parse(text)
        mine = ipaddress.ip_network(f"{NOVA_LAN}/24", strict=False)
        clash = [(n, s) for n, f in friends_in(text).items() if n != name for s in f["subnets"]
                 if ipaddress.ip_network(s).overlaps(net)]
        if net.overlaps(mine):
            raise Refuse(f"{subnet} is the same network as your home ({mine}) – the friend's router needs a "
                         "different range (e.g. 192.168.2.0/24) before their network can be reached over Tailscale")
        if clash:
            raise Refuse(f"{subnet} overlaps {clash[0][0]}'s network {clash[0][1]} – one of them needs another range")
        for n, f in friends_in(text).items():
            if n != name and email.lower() in (e.lower() for e in f["emails"]):
                raise Refuse(f"{email} is already friend '{n}'")
        lines = text.split("\n")
        secs = sections(text)
        ind = {s: indent_of(lines, *secs[s], fallback="\t\t") for s in SECTIONS}
        return edit(text, name, friend_blocks(name, email, subnet, nova, pol, ind, users, setup_ssh))

    users = {u.get("loginName", "").lower() for u in ts.users()}
    changed = change_policy(ts, change, f"friend {name}", dry, yes)
    if email.lower() not in users:
        print(f"\n{email} isn't in your tailnet yet – invite them (tailnet.py invite {email}); once they've "
              f"joined, run this again to add the tests for their own devices")
    return 0 if changed or dry else 0


def cmd_nova_ssh(ts, ip, state, yes):
    """The temporary tcp:22 grant to nova for the friend whose home network holds IP –
    used by a restore on that friend's new server, then removed again."""
    if state not in ("on", "off"):
        raise Refuse("nova-ssh IP on|off")
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        raise Refuse(f"{ip} isn't an IP address")
    text, _ = ts.policy()
    hits = [(n, f) for n, f in friends_in(text).items()
            if any(addr in ipaddress.ip_network(s, strict=False) for s in f["subnets"])]
    if not hits:
        raise Refuse(f"{ip} isn't on any friend's home network in the policy – a server on your own "
                     "network reaches nova already (your account isn't limited)")
    name, f = hits[0]
    if len(f["emails"]) != 1 or len(f["subnets"]) != 1:
        raise Refuse(f"Friend {name} has several accounts or networks – change their nova access by hand")
    grants = parse(text).get("grants") or []
    nova = any(f"group:{name}" in (g.get("src") or []) and "nova" in (g.get("dst") or [])
               and "tcp:8000" in (g.get("ip") or []) for g in grants)
    print(f"{'Opening' if state == 'on' else 'Closing'} tcp:22 to nova for {name} ({f['subnets'][0]})")
    return cmd_add_friend(ts, name, f["emails"][0], f["subnets"][0], nova, False, yes, setup_ssh=state == "on")


def cmd_remove_friend(ts, name, dry, yes):
    def change(text):
        if name not in friends_in(text):
            return text
        return edit(text, name, None)
    change_policy(ts, change, f"removing friend {name}", dry, yes)
    print("(Their account and devices stay in the tailnet – remove those in the admin console if wanted.)")
    return 0


def cmd_show(ts):
    text, _ = ts.policy()
    secs = sections(text)
    pol = parse(text)
    print(f"Admins: {', '.join((pol.get('groups') or {}).get('group:admins', []))}")
    devs = ts.devices()
    for name, f in friends_in(text).items():
        print(f"\n{name}: {', '.join(f['emails'])}  network {', '.join(f['subnets']) or '-'}")
        for d in devs:
            if d.get("user", "").lower() in (e.lower() for e in f["emails"]):
                routes = d.get("enabledRoutes") or []
                print(f"  {d.get('hostname')}: {(d.get('addresses') or ['?'])[0]}"
                      f"{'  routes ' + ','.join(routes) if routes else ''}"
                      f"{'' if d.get('keyExpiryDisabled') else '  (key expires)'}")
    ts.validate(text)
    print(f"\n✓ Policy valid, every test passes; nebula sections: {', '.join(secs)}")
    return 0


def cmd_invite(ts, email):
    st, body, _ = ts.call("POST", "/tailnet/-/user-invites", [{"role": "member", "email": email}])
    try:
        res = json.loads(body)
    except ValueError:
        res = {}
    inv = res[0] if isinstance(res, list) and res else res
    url = inv.get("inviteUrl") if isinstance(inv, dict) else None
    if st not in (200, 201) or not url:
        raise Refuse(f"Couldn't create the invite ({st}): {body.decode()[:300]} – invite them in the admin "
                     "console (Users > Invite users) instead")
    print(f"Invite for {email} (Tailscale also e-mails it to them):\n  {url}")
    print("They open it, sign in with their own account and choose your tailnet.")
    return 0


def find_device(ts, name):
    want = name.lower()
    devs = [d for d in ts.devices() if d.get("hostname", "").lower() == want
            or d.get("name", "").split(".")[0].lower() == want]
    if not devs:
        raise Refuse(f"No device called {name} in the tailnet yet – is it signed in?")
    if len(devs) > 1:
        raise Refuse(f"{len(devs)} devices are called {name} – rename one first")
    return devs[0]


def cmd_approve(ts, name, routes):
    d = find_device(ts, name)
    if not d.get("authorized", True):
        st, _, _ = ts.call("POST", f"/device/{d['id']}/authorized", {"authorized": True})
        print(("✓ device approved" if st == 200 else f"! approving the device failed ({st})"))
    if not d.get("keyExpiryDisabled"):
        st, _, _ = ts.call("POST", f"/device/{d['id']}/key", {"keyExpiryDisabled": True})
        print(("✓ key expiry off" if st == 200 else f"! turning off key expiry failed ({st})"))
    else:
        print("✓ key expiry already off")
    want = routes or (d.get("advertisedRoutes") or [])
    if want:
        if set(want) - set(d.get("advertisedRoutes") or []):
            print(f"! {name} doesn't advertise {','.join(set(want) - set(d.get('advertisedRoutes') or []))} yet")
        st, _, _ = ts.call("POST", f"/device/{d['id']}/routes", {"routes": want})
        print((f"✓ routes {','.join(want)} approved" if st == 200 else f"! approving routes failed ({st})"))
    return 0


def cmd_restore(ts, path, yes):
    new = Path(path).read_text()
    parse(new)
    old, etag = ts.policy()
    print("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "policy (now)", "policy (restored)", n=1)))
    ts.validate(new)
    if not yes and input("Put this version back? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        return 0
    ts.save(new, etag)
    print("✓ Restored.")
    return 0


def main(argv: list[str]) -> int:
    flags = {a for a in argv if a.startswith("--")}
    args = [a for a in argv if not a.startswith("--")]
    if not args or args[0] in ("help", "-h"):
        print(__doc__)
        return 0
    cmd, rest = args[0], args[1:]
    dry, yes = "--dry-run" in flags, "--yes" in flags
    try:
        need = {"show": 0, "add-friend": 3, "remove-friend": 1, "invite": 1, "approve": 1, "restore": 1,
                "nova-ssh": 2}
        if cmd not in need or len(rest) < need[cmd]:
            print(__doc__)
            return 1
        ts = TS(token())
        if cmd == "show":
            return cmd_show(ts)
        if cmd == "add-friend":
            return cmd_add_friend(ts, rest[0].lower(), rest[1], rest[2], "--no-nova" not in flags, dry, yes,
                                  "--setup-ssh" in flags)
        if cmd == "remove-friend":
            return cmd_remove_friend(ts, rest[0].lower(), dry, yes)
        if cmd == "invite":
            return cmd_invite(ts, rest[0])
        if cmd == "approve":
            return cmd_approve(ts, rest[0], rest[1].split(",") if len(rest) > 1 else [])
        if cmd == "restore":
            return cmd_restore(ts, rest[0], yes)
        if cmd == "nova-ssh":
            return cmd_nova_ssh(ts, rest[0], rest[1], yes)
    except Refuse as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
