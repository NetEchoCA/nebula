"""TrueNAS: truenas/tn.py against a fake middleware, and the engine's PLATFORM=truenas parts."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_nebula import load_engine  # noqa: E402

# A fake midclt: answers from a JSON state file and records every call.
FAKE_MIDCLT = r'''#!/usr/bin/env python3
import json, os, sys
state_f = os.environ["FAKE_STATE"]
st = json.load(open(state_f))
args = [a for a in sys.argv[2:] if a != "-j"]
method, params = args[0], [json.loads(a) for a in args[1:]]
st.setdefault("calls", []).append([method, params])
out = None
if method == "app.create":
    st["apps"].append({"name": params[0]["app_name"], "state": "RUNNING"})
elif method == "app.query":
    out = [a for a in st["apps"] if not params or not params[0] or a["name"] == params[0][0][2]]
elif method == "docker.update":
    st["docker"]["pool"] = params[0]["pool"]
elif method == "sharing.smb.create":
    st["shares"].append({"name": params[0]["name"]})
elif method == "service.update":
    st["cifs"]["enable"] = params[1]["enable"]
elif method == "service.control":
    st["cifs"]["state"] = "RUNNING"
elif method == "system.general.update":
    st["general"].update(params[0])
else:
    out = {"system.info": {"version": "27.0.0-RC.1", "hostname": "tn"},
           "network.configuration.config": {"hostname": "tn", "ipv4gateway": "192.168.2.1"},
           "system.general.config": st["general"], "docker.config": st["docker"],
           "user.query": [{"uid": 3000, "username": "alex", "group": {"bsdgrp_gid": 3000}, "groups": [40]}],
           "group.query": [{"gid": 544, "id": 40}],
           "sharing.smb.query": st["shares"], "pool.snapshottask.query": [],
           "service.query": [st["cifs"]],
           "pool.query": [{"name": "AppData", "status": "ONLINE", "healthy": True}],
           }.get(method)
json.dump(st, open(state_f, "w"))
print(json.dumps(out))
'''

CONF = """APPS="homepage npm sonarr radarr prowlarr sabnzbd plex immich code-server"
APPS_POOL=AppData
DATA_POOL=Storage
APP_USERNAME=alex
TAILSCALE=yes
TS_ADVERTISE_ROUTES=192.168.2.0/24
HOST_IP=192.168.2.2
"""


class TrueNASHelper(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "nebula").mkdir()
        (self.tmp / "nebula" / "nebula.conf").write_text(CONF)
        self.midclt = self.tmp / "midclt"
        self.midclt.write_text(FAKE_MIDCLT)
        self.midclt.chmod(0o755)
        self.state = self.tmp / "state.json"
        self.state.write_text(json.dumps({"apps": [], "shares": [], "docker": {"pool": None},
                                          "cifs": {"id": 4, "service": "cifs", "enable": False, "state": "STOPPED"},
                                          "general": {"ui_port": 80, "ui_httpsport": 443, "timezone": "America/Toronto"}}))

    def tn(self, *args, extra_conf: str = ""):
        if extra_conf:
            with open(self.tmp / "nebula" / "nebula.conf", "a") as fh:
                fh.write(extra_conf)
        env = dict(os.environ, NEBULA_TEST="1", MIDCLT=str(self.midclt), FAKE_STATE=str(self.state),
                   NEBULA_HOME=str(self.tmp / "nebula"), FAKE_DATASETS='["AppData", "Storage"]')
        for k in ("APPS", "PLATFORM", "STACK_DIR", "DOCKER_ROOT", "MEDIA_ROOT"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, str(ROOT / "truenas" / "tn.py"), *args], env=env,
                           capture_output=True, text=True)
        return r

    def calls(self, method=None):
        c = json.loads(self.state.read_text()).get("calls", [])
        return [p for m, p in c if m == method] if method else c

    def test_render_makes_apps_truenas_shaped(self):
        r = self.tn("render", "sonarr")
        self.assertEqual(r.returncode, 0, r.stderr)
        y = r.stdout
        self.assertIn("network_mode: host", y)
        self.assertNotIn("ports:", y)                              # host networking: no port maps
        self.assertIn("- /mnt/AppData/sonarr/config:/config", y)   # the app's dataset, not ./config
        self.assertIn("- /mnt/Storage/media:/data", y)             # one media dataset as /data
        self.assertIn("PUID=3000", y)                              # the apps owner's uid
        self.assertNotIn("${", y)

    def test_render_separate_layout_still_uses_data_paths(self):
        y = self.tn("render", "radarr", extra_conf="MEDIA_LAYOUT=separate\n").stdout
        for n in ("movies", "tv", "downloads"):
            self.assertIn(f"- /mnt/Storage/{n}:/data/{n}", y)

    def test_immich_keeps_its_own_network(self):
        y = self.tn("render", "immich").stdout
        self.assertIn('"2283:2283"', y)
        self.assertNotIn("network_mode: host", y)
        self.assertIn("/mnt/AppData/immich/postgres:/var/lib/postgresql/data", y)

    def test_code_server_sees_each_app_but_not_nebula(self):
        y = self.tn("render", "code-server").stdout
        self.assertIn("/mnt/AppData/sonarr:/config/workspace/apps/sonarr", y)
        self.assertNotIn("/mnt/AppData:/", y)                      # nebula's secrets stay out
        self.assertNotIn("AppData/nebula", y)

    def test_tailscale_template(self):
        y = self.tn("render", "tailscale").stdout
        self.assertIn("TS_ROUTES=192.168.2.0/24", y)
        self.assertIn("network_mode: host", y)
        self.assertNotIn("hostname:", y)                           # not allowed with host networking

    def test_plan_changes_nothing(self):
        r = self.tn("plan")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("create AppData/sonarr", r.stdout)
        self.assertIn("create Storage/media", r.stdout)
        self.assertIn("Move the TrueNAS web UI to 9080/9443", r.stdout)
        self.assertIn("install app tailscale", r.stdout)
        writes = [m for m, _ in self.calls() if not m.endswith((".query", ".config", ".info"))]
        self.assertEqual(writes, [])

    def test_apply_builds_in_order(self):
        r = self.tn("apply", "--only", "docker,shares,snapshots,ui", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls("docker.update"), [[{"pool": "AppData"}]])
        shares = sorted(p[0]["name"] for p in self.calls("sharing.smb.create"))
        self.assertEqual(shares, ["backup", "media"])
        self.assertEqual(self.calls("service.control")[0][:2], ["START", "cifs"])
        ui = self.calls("system.general.update")[0][0]
        self.assertEqual((ui["ui_port"], ui["ui_httpsport"]), (9080, 9443))
        snap = self.calls("pool.snapshottask.create")[0][0]
        self.assertEqual((snap["dataset"], snap["lifetime_value"], snap["exclude"]), ("AppData", 14, ["AppData/ix-apps"]))
        # again: nothing new
        self.state.write_text(json.dumps(dict(json.loads(self.state.read_text()), calls=[])))
        self.tn("apply", "--only", "docker,shares,ui", "--yes")
        self.assertEqual([m for m, _ in self.calls() if m.endswith((".update", ".create"))], [])

    def test_apply_installs_apps_and_skips_unchanged(self):
        self.tn("secrets")
        r = self.tn("apply", "--only", "apps", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        made = [p[0]["app_name"] for p in self.calls("app.create")]
        self.assertEqual(made[:3], ["npm", "homepage", "sabnzbd"])
        npm = next(p[0]["custom_compose_config_string"] for p in self.calls("app.create") if p[0]["app_name"] == "npm")
        self.assertIn('"81:81"', npm)                                # own network: NPM's API sits on 3000  # tailscale waits for an auth key
        self.assertIn("no auth key yet", r.stderr)
        body = next(p[0]["custom_compose_config_string"] for p in self.calls("app.create") if p[0]["app_name"] == "sonarr")
        self.assertIn("network_mode: host", body)
        self.state.write_text(json.dumps(dict(json.loads(self.state.read_text()), calls=[])))
        self.tn("apply", "--only", "apps", "--yes")
        self.assertEqual(self.calls("app.update") + self.calls("app.create"), [])

    def test_pool_create_needs_yes(self):
        r = self.tn("pool-create", "Storage", "mirror", "vdc", "vdd")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.calls("pool.create"), [])

    def test_media_folders(self):
        spec = importlib.util.spec_from_file_location("tn", ROOT / "truenas" / "tn.py")
        tn = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tn)
        tn.C = {"APPS": "sonarr radarr sabnzbd qbittorrent lidarr"}
        self.assertEqual(tn.media_subfolders({"name": "Storage/media"})[:3], ["movies", "tv", "music"])
        self.assertIn("downloads/torrents/movies", tn.media_subfolders({"name": "Storage/media"}))
        self.assertIn("downloads/usenet/complete/music", tn.media_subfolders({"name": "Storage/media"}))
        self.assertIn("downloads/usenet/incomplete", tn.media_subfolders({"name": "Storage/media"}))
        tn.C["MEDIA_LAYOUT"] = "separate"
        self.assertIn("torrents/tv", tn.media_subfolders({"name": "Storage/downloads"}))
        self.assertEqual(tn.media_subfolders({"name": "Storage/tv"}), [])


class EngineOnTrueNAS(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_apps_reach_each_other_at_the_host_ip(self):
        n = load_engine(self.tmp, PLATFORM="truenas", HOST_IP="192.168.2.2")
        self.assertEqual(n.internal_url("sonarr"), "http://192.168.2.2:8989")
        self.assertEqual((n.internal_host("sabnzbd"), n.internal_port("sabnzbd")), ("192.168.2.2", 8081))
        n = load_engine(self.tmp, PLATFORM="", HOST_IP="192.168.2.2")
        self.assertEqual(n.internal_url("sabnzbd"), "http://sabnzbd:8080")   # Debian: unchanged

    def test_sabnzbd_listens_on_its_host_port(self):
        n = load_engine(self.tmp, PLATFORM="truenas", APPS="sabnzbd")
        n.cmd_secrets()
        n.preseed_sab()
        ini = (n.app_data("sabnzbd") / "sabnzbd.ini").read_text()
        self.assertIn("port = 8081", ini)

    def test_doctor_hints_use_nebula_tn(self):
        n = load_engine(self.tmp, PLATFORM="truenas")
        d = n.Doctor()
        d.bad("Sonarr: exited – start it: sudo nebula up sonarr")
        self.assertEqual(d.results[0][2], "Sonarr: exited – start it: nebula-tn up sonarr")

    def test_container_state_from_middleware(self):
        n = load_engine(self.tmp, PLATFORM="truenas")
        n.midclt = lambda method, *p, **k: [{"name": "immich", "state": "RUNNING"}] if method == "app.query" else None
        self.assertEqual(n._inspect("immich_server"), {"State": {"Status": "running"}})
        self.assertTrue(n.container_running("immich_server"))

    def test_changed_app_password_is_noticed(self):
        n = load_engine(self.tmp, PLATFORM="", APP_PASSWORD="")
        n.cmd_secrets()
        self.assertFalse(n.app_password_changed())                 # generated, never changed
        n = load_engine(self.tmp, PLATFORM="", APP_PASSWORD="typed-later")
        self.assertTrue(n.app_password_changed())                  # typed after the apps got the generated one
        self.assertEqual(n.previous_app_password(), n.S.get("APP_PASSWORD_GENERATED"))
        n.S.set("APP_PASSWORD_LAST", "typed-later")
        self.assertFalse(n.app_password_changed())

    def test_midclt_null_answer_is_success(self):
        n = load_engine(self.tmp, PLATFORM="truenas")
        fake = self.tmp / "midclt"
        fake.write_text("#!/bin/sh\necho null\n")
        fake.chmod(0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = f"{self.tmp}:{old}"
        try:
            self.assertTrue(n.docker("restart", "homepage"))
        finally:
            os.environ["PATH"] = old

    def test_usenet_server_added_to_running_sabnzbd(self):
        n = load_engine(self.tmp, PLATFORM="", USENET_HOST="news.example.net", USENET_USERNAME="u",
                        USENET_PASSWORD="p", USENET_PORT="563")
        servers, calls = [], []

        def fake(method, url, **k):
            calls.append(url)
            if "mode=set_config" in url:
                servers.append({"host": "news.example.net"})
            return 200, {"config": {"servers": list(servers)}}
        n.http = fake
        n.sab_ensure_server("KEY")
        self.assertEqual(servers, [{"host": "news.example.net"}])
        sent = next(u for u in calls if "set_config" in u)
        self.assertIn("ssl=1", sent)
        self.assertIn("connections=20", sent)
        calls.clear()
        n.sab_ensure_server("KEY")                     # already there: nothing sent
        self.assertFalse(any("set_config" in u for u in calls))


if __name__ == "__main__":
    unittest.main()
