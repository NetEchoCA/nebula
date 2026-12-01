"""lib/machine.py: what the backup keeps of the machine, and how a rebuild puts it back
(fake root, fake commands)."""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(root):
    with mock.patch.dict(os.environ, {"NEBULA_MACHINE_ROOT": str(root)}):
        spec = importlib.util.spec_from_file_location("machine", ROOT / "lib" / "machine.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


def write(root, path, text, mode=0o644):
    f = Path(root) / path.lstrip("/")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    os.chmod(f, mode)


OLD = {   # the old server (like Abhay's)
    "/etc/passwd": "root:x:0:0::/root:/bin/bash\nabhay:x:1000:1000:Abhay:/home/abhay:/bin/bash\n"
                   "netecho:x:1001:1001::/home/netecho:/bin/bash\nnobody:x:65534:65534::/:/usr/sbin/nologin\n",
    "/etc/group": "sudo:x:27:abhay,netecho\ndocker:x:113:abhay,netecho\nabhay:x:1000:\nnetecho:x:1001:\n"
                  "dockeradmin:x:1003:netecho,abhay\nrender:x:105:\n",
    "/etc/shadow": "root:$y$root:1::::::\nabhay:$y$abhayhash:1::::::\nnetecho:$y$netechohash:1::::::\n",
    "/etc/ssh/ssh_host_ed25519_key": "PRIVATE", "/etc/ssh/ssh_host_ed25519_key.pub": "PUBLIC",
    "/etc/ssh/sshd_config": "Port 22\n",
    "/home/netecho/.ssh/authorized_keys": "ssh-ed25519 AAAA netecho@comet\n",
    "/root/.smbcredentials": "username=abhay\npassword=x\n",
    "/etc/fstab": "UUID=1 / ext4 defaults 0 1\n//192.168.20.3/Multimedia /mnt/media cifs credentials=/root/.smbcredentials,uid=1000 0 0\n",
    "/etc/network/interfaces": "auto lo\niface lo inet loopback\nallow-hotplug enp1s0\niface enp1s0 inet static\n"
                               "  address 192.168.20.4/24\n  gateway 192.168.20.1\n",
    "/etc/resolv.conf": "nameserver 192.168.20.1\n",
    "/etc/apt/sources.list.d/webmin.list": "deb [signed-by=/usr/share/keyrings/webmin.gpg] https://download.webmin.com/download/newkey/repository stable contrib\n",
    "/usr/share/keyrings/webmin.gpg": "KEY",
    "/etc/apt/sources.list.d/docker.list": "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian trixie stable\n",
    "/etc/ufw/ufw.conf": "ENABLED=yes\n", "/etc/ufw/user.rules": "-A ufw-user-input -p tcp --dport 22 -j ACCEPT\n",
    "/etc/webmin/miniserv.conf": "port=10000\n",
    "/etc/docker/daemon.json": '{"log-driver": "json-file"}\n',
    "/var/spool/cron/crontabs/abhay": "0 1 * * * echo hi\n",
    "/etc/systemd/system/homelab-ai.service": "[Service]\nExecStart=/bin/true\n",
    "/etc/systemd/system/nebula-backup.service": "[Service]\n",
    "/etc/timezone": "America/Toronto\n",
}

CMDS = {
    ("ip", "-4", "route", "show", "default"): "default via 192.168.20.1 dev enp1s0 proto static\n",
    ("ip", "-o", "-4", "addr", "show", "dev", "enp1s0"): "2: enp1s0    inet 192.168.20.4/24 brd 192.168.20.255 scope global enp1s0\n",
    ("tailscale", "debug", "prefs"): json.dumps({"Hostname": "", "AdvertiseRoutes": ["192.168.20.0/24"], "RunSSH": False}),
    ("tailscale", "status", "--json", "--self", "--peers=false"): json.dumps({"Self": {"DNSName": "plexserver.tail1234.ts.net.", "HostName": "PlexServer"}}),
    ("docker", "network", "ls", "--format", "{{.Name}}"): "bridge\nhost\nnone\nnebula\nmedia_network\nplex_default\n",
    ("docker", "network", "inspect", "nebula"): json.dumps([{"Driver": "bridge", "Labels": {}, "IPAM": {"Config": [{"Subnet": "172.30.0.0/16", "Gateway": "172.30.0.1"}]}}]),
    ("docker", "network", "inspect", "media_network"): json.dumps([{"Driver": "bridge", "Labels": {}, "IPAM": {"Config": []}}]),
    ("docker", "network", "inspect", "plex_default"): json.dumps([{"Driver": "bridge", "Labels": {"com.docker.compose.network": "default"}, "IPAM": {"Config": []}}]),
    ("docker", "ps", "--format", '{{.Label "com.docker.compose.project.working_dir"}}'): "/srv/docker/plex\n/home/abhay/docker/sonarr\n/srv/docker/qbittorrent\n/srv/docker/qbittorrent\n/elsewhere/x\n",
    ("apt-mark", "showmanual"): "webmin\ncockpit-ws\ndocker-ce\ngrub-efi-amd64\niperf3\nufw\n",
    ("systemctl", "is-enabled", "homelab-ai.service"): "enabled\n",
    ("hostname", "-s"): "PlexServer\n",
}


class Machine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.old = self.tmp / "old"
        for path, text in OLD.items():
            write(self.old, path, text, 0o600 if "shadow" in path or "key" in path or "smbcred" in path else 0o644)
        (self.old / "home/abhay").mkdir(parents=True)
        os.symlink("/srv/docker", self.old / "home/abhay/docker")
        # inside the fake root the link must resolve there too (sonarr was started from ~/docker)
        (self.old / "srv/docker").mkdir(parents=True)
        self.m = load(self.old)
        self.m.run = lambda cmd, **kw: CMDS.get(tuple(cmd), "")
        self.out = self.tmp / "machine"
        self.m.capture(str(self.out))
        self.pr = json.loads((self.out / "profile.json").read_text())

    def test_users_groups_and_passwords(self):
        users = {u["name"]: u for u in self.pr["users"]}
        self.assertEqual(sorted(users), ["abhay", "netecho"])          # not root, not nobody
        self.assertEqual(users["netecho"]["uid"], 1001)
        self.assertIn("dockeradmin", users["abhay"]["groups"])
        groups = {g["name"]: g for g in self.pr["groups"]}
        self.assertEqual(groups["dockeradmin"]["gid"], 1003)
        self.assertFalse(groups["dockeradmin"]["system"])
        self.assertTrue(groups["docker"]["system"])                    # a user's group, made at restore
        self.assertNotIn("render", groups)                             # nobody's in it
        shadow = json.loads((self.out / "shadow.json").read_text())
        self.assertEqual(shadow, {"abhay": "$y$abhayhash", "netecho": "$y$netechohash"})
        self.assertEqual(os.stat(self.out / "shadow.json").st_mode & 0o777, 0o600)
        self.assertNotIn("abhayhash", (self.out / "profile.json").read_text())   # hashes only in shadow.json

    def test_files_kept(self):
        f = set(self.pr["files"])
        for want in ("/etc/ssh/ssh_host_ed25519_key", "/etc/ssh/ssh_host_ed25519_key.pub",
                     "/home/netecho/.ssh/authorized_keys", "/root/.smbcredentials",
                     "/etc/apt/sources.list.d/webmin.list", "/usr/share/keyrings/webmin.gpg",
                     "/etc/ufw", "/etc/webmin", "/etc/docker/daemon.json", "/var/spool/cron/crontabs/abhay",
                     "/etc/systemd/system/homelab-ai.service"):
            self.assertIn(want, f)
            self.assertTrue((self.out / "files" / want.lstrip("/")).exists(), want)
        self.assertNotIn("/etc/apt/sources.list.d/docker.list", f)     # nebula's docker step adds its own
        self.assertNotIn("/etc/ssh/sshd_config", f)
        self.assertNotIn("/etc/systemd/system/nebula-backup.service", f)
        self.assertEqual(self.pr["credentials"], ["/root/.smbcredentials"])
        self.assertEqual(os.stat(self.out / "files/etc/ssh/ssh_host_ed25519_key").st_mode & 0o777, 0o600)
        self.assertEqual(self.pr["units"], [{"name": "homelab-ai.service", "path": "/etc/systemd/system/homelab-ai.service", "enabled": True}])
        self.assertEqual(self.pr["links"][0]["path"], "/home/abhay/docker")

    def test_network_tailscale_docker(self):
        self.assertEqual(self.pr["network"], {"iface": "enp1s0", "address": "192.168.20.4/24", "gateway": "192.168.20.1",
                                              "dns": ["192.168.20.1"], "static": True})
        self.assertEqual(self.pr["tailscale"]["hostname"], "plexserver")
        self.assertEqual(self.pr["tailscale"]["routes"], ["192.168.20.0/24"])
        self.assertEqual(self.pr["docker"]["running"], ["plex", "qbittorrent", "sonarr"])
        nets = {n["name"]: n for n in self.pr["docker"]["networks"]}
        self.assertTrue(nets["plex_default"]["compose"])
        self.assertEqual(nets["nebula"]["subnet"], "172.30.0.0/16")
        self.assertTrue(self.pr["ufw"])
        self.assertIn("webmin", self.pr["packages"])

    def test_env_for_the_wizard(self):
        out = subprocess.run(["python3", str(ROOT / "lib/machine.py"), "env", str(self.out)],
                             capture_output=True, text=True, check=True).stdout
        env = dict(line.split("=", 1) for line in out.splitlines())
        self.assertEqual(env["M_ADDRESS"], "192.168.20.4/24")
        self.assertEqual(env["M_STATIC"], "yes")
        self.assertEqual(env["M_TS_ROUTES"], "192.168.20.0/24")
        self.assertEqual(env["M_RUNNING"], "'plex qbittorrent sonarr'")
        self.assertNotIn("hash", out)

    def test_apply_on_a_new_machine(self):
        new = self.tmp / "new"
        for path in ("/etc/passwd", "/etc/group"):
            write(new, path, "root:x:0:0::/root:/bin/bash\nabhay:x:1000:1000::/home/abhay:/bin/bash\n"
                  if "passwd" in path else "root:x:0:\nabhay:x:1000:\nsudo:x:27:\ncrontab:x:101:\n")
        (new / "home/abhay").mkdir(parents=True)
        m = load(new)
        did = []
        passwd = {"abhay": ["abhay", "x", "1000", "1000"]}
        groups = {"root": ["root", "x", "0"], "abhay": ["abhay", "x", "1000"], "sudo": ["sudo", "x", "27"],
                  "crontab": ["crontab", "x", "101"]}

        def getent(db, key):
            key = str(key)
            table = passwd if db == "passwd" else groups
            for name, row in table.items():
                if key in (name, row[2]):
                    return row
            return []

        def sh(cmd, **kw):
            did.append(cmd)
            if cmd[0] == "groupadd":
                groups[cmd[-1]] = [cmd[-1], "x", cmd[cmd.index("-g") + 1] if "-g" in cmd else "999"]
            if cmd[0] == "useradd":
                passwd[cmd[-1]] = [cmd[-1], "x", cmd[cmd.index("-u") + 1], "x"]
            return True
        m.getent, m.sh = getent, sh
        m.run = lambda cmd, **kw: ("webmin:\n  Installed: (none)\n  Candidate: 2.1\niperf3:\n  Installed: (none)\n"
                                   "  Candidate: 3.1\nufw:\n  Installed: 0.36\n  Candidate: 0.36\n"
                                   "cockpit-ws:\n  Installed: (none)\n  Candidate: (none)\n") if cmd[:2] == ["apt-cache", "policy"] else ""
        with mock.patch.object(m.shutil, "which", lambda x: "/usr/sbin/ufw"):
            m.apply_early(str(self.out))
        self.assertIn(["groupadd", "-g", "1003", "dockeradmin"], did)
        self.assertIn(["groupadd", "-r", "docker"], did)
        self.assertTrue(any(c[:1] == ["useradd"] and "-u" in c and c[c.index("-u") + 1] == "1001" and c[-1] == "netecho" for c in did))
        self.assertIn(["usermod", "-p", "$y$netechohash", "netecho"], did)
        self.assertIn(["usermod", "-p", "$y$abhayhash", "abhay"], did)
        self.assertTrue((new / "etc/ssh/ssh_host_ed25519_key").exists())
        self.assertEqual((new / "home/netecho/.ssh/authorized_keys").read_text(), OLD["/home/netecho/.ssh/authorized_keys"])
        self.assertTrue((new / "root/.smbcredentials").exists())
        self.assertTrue((new / "etc/apt/sources.list.d/webmin.list").exists())
        self.assertEqual(os.readlink(new / "home/abhay/docker"), "/srv/docker")
        installs = [c for c in did if c[:2] == ["apt-get", "install"]]
        self.assertEqual(installs[0][-2:], ["iperf3", "webmin"])           # not ufw (there), not docker/grub
        self.assertFalse(any("grub-efi-amd64" in c or "docker-ce" in c for c in installs))
        self.assertIn(["ufw", "--force", "enable"], did)
        self.assertFalse((new / "etc/systemd/system/homelab-ai.service").exists())   # only in the late phase
        m.apply_late(str(self.out))
        self.assertTrue((new / "etc/systemd/system/homelab-ai.service").exists())
        self.assertIn(["systemctl", "enable", "--now", "homelab-ai.service"], did)

    def test_docker_networks(self):
        m = self.m
        did = []
        m.sh = lambda cmd, **kw: did.append(cmd) or True
        m.run = lambda cmd, **kw: ""                     # none exist yet
        m.apply_docker(str(self.out))
        made = [c[-1] for c in did if c[:3] == ["docker", "network", "create"]]
        self.assertEqual(made, ["nebula", "media_network"])               # not compose's own plex_default
        self.assertIn("172.30.0.0/16", did[0])


if __name__ == "__main__":
    unittest.main()
