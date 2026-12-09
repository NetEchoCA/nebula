"""Tests for lib/nebula.py. Run: python3 -m unittest discover -s tests -v"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None


class AppData:
    """<apps folder>/<app>/config – where an app's data lives (nebula's app_data())."""
    def __truediv__(self, app: str) -> Path:
        return Path(os.environ["STACK_DIR"]) / app / "config"


def load_engine(tmp: Path, **overrides):
    """Import nebula.py fresh with a test environment."""
    env = {
        "NEBULA_SECRETS": str(tmp / "secrets.env"),
        "NEBULA_STATE": str(tmp / "state"),
        "NETWORK_LINKS": "no",            # no probing the real network in tests
        "NEBULA_HOME": str(tmp / "nebula"),
        "STACK_DIR": str(tmp / "home" / "adminuser" / "docker"),
        "APPS": "homepage npm sonarr radarr lidarr prowlarr bazarr qbittorrent sabnzbd plex jellyfin immich code-server",
        "APP_USERNAME": "admin",
        "APP_PASSWORD": "s3cret-Pass",
        "APP_EMAIL": "me@example.com",
        "HOST_IP": "192.168.1.50",
        "HOST_CIDR": "192.168.1.50/24",
        "HOST_NAME": "nebula1",
        "HOST_FQDN": "nebula1.lan",
        "TZ": "America/Toronto",
        "PUID": str(os.getuid()),
        "PGID": str(os.getgid()),
        "MEDIA_ROOT": "/mnt/nas/media",
        "PHOTOS_ROOT": "/mnt/nas/media/photos",
        "NAS_SHARES": "media=/mnt/nas/media archive=/mnt/nas/archive",
        "LIB_MOVIES": "media/movies", "LIB_TV": "media/tv", "LIB_MUSIC": "media/music",
        "DL_TORRENTS": "torrents", "DL_USENET": "usenet",
        "QBIT_VPN": "no", "DOMAIN": "", "USENET_HOST": "",
        "PLATFORM": "", "APP_NETWORK": "",
        "NEBULA_GPU": '{"vaapi": false, "nvidia": false, "nvidia_card": false}',
    }
    env.update(overrides)
    for k in list(os.environ):
        if k in env:
            del os.environ[k]
    os.environ.update(env)
    spec = importlib.util.spec_from_file_location("nebula_engine", ROOT / "lib" / "nebula.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EngineTest(unittest.TestCase):
    def setUp(self):
        self._env = dict(os.environ)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmpdir.cleanup()


class YamlTests(EngineTest):
    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_roundtrip(self):
        n = load_engine(self.tmp)
        data = [
            {"Media": [{"Plex": {"href": "http://x:1/web", "widget": {"type": "plex", "key": "a:b #c"}}}]},
            {"Empty": []},
            {"Weird key: yes": {"list": [1, True, None, "on", {"a": [{"b": "c"}]}], "d": {}}},
        ]
        self.assertEqual(yaml.safe_load(n.to_yaml(data)), data)

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_strings_that_look_like_other_types_stay_strings(self):
        n = load_engine(self.tmp)
        data = {"a": "yes", "b": "0123", "c": "null", "d": "- x", "e": "${VAR}"}
        self.assertEqual(yaml.safe_load(n.to_yaml(data)), data)


class SecretsTests(EngineTest):
    def test_generated_once_and_shell_compatible(self):
        n = load_engine(self.tmp, APP_PASSWORD="")
        n.cmd_secrets()
        first = dict(n.S.data)
        self.assertRegex(first["SONARR_API_KEY"], r"^[0-9a-f]{32}$")
        self.assertIn("APP_PASSWORD_GENERATED", first)
        n2 = load_engine(self.tmp, APP_PASSWORD="")
        n2.cmd_secrets()
        self.assertEqual(first, n2.S.data)
        self.assertEqual(oct((self.tmp / "secrets.env").stat().st_mode & 0o777), "0o600")
        # bash can source it
        import subprocess
        out = subprocess.run(["bash", "-c", f"source '{self.tmp / 'secrets.env'}'; echo $SONARR_API_KEY"],
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, first["SONARR_API_KEY"])


@unittest.skipUnless(yaml, "PyYAML not installed")
class RenderTests(EngineTest):
    def render(self, **kw):
        n = load_engine(self.tmp, **kw)
        n.cmd_secrets()
        n.cmd_render()
        return n, Path(os.environ["STACK_DIR"])

    def test_one_folder_per_app(self):
        n, root = self.render()
        apps = (root / "enabled-apps").read_text().split()
        self.assertEqual(apps, n.enabled())
        for app in apps:
            d = root / app
            self.assertTrue((d / "compose.yml").exists(), app)
            self.assertTrue((d / ".nebula-managed").exists(), app)
            doc = yaml.safe_load((d / "compose.yml").read_text())
            self.assertEqual(doc["networks"], {"default": {"name": "nebula", "external": True}})
        envtext = (root / "sonarr" / ".env").read_text()
        self.assertIn("APP_PASSWORD='s3cret-Pass'", envtext)
        self.assertIn("192.168.1.50:3000", envtext)
        self.assertIn(f"DOCKER_ROOT='{root}'", envtext)
        self.assertEqual(oct((root / "sonarr" / ".env").stat().st_mode & 0o777), "0o600")

    def test_every_compose_variable_is_defined(self):
        n, root = self.render(QBIT_VPN="yes", VPN_SERVICE_PROVIDER="mullvad")
        for app in (root / "enabled-apps").read_text().split():
            d = root / app
            defined = set(re.findall(r"^([A-Z_]+)=", (d / ".env").read_text(), re.M)) | {"PLEX_CLAIM"}
            text = (d / "compose.yml").read_text()
            for var in re.findall(r"\$\{([A-Z_]+)(?::?-[^}]*)?\}", text):
                self.assertIn(var, defined, f"{app}/compose.yml uses undefined ${{{var}}}")
        qb = yaml.safe_load((root / "qbittorrent" / "compose.yml").read_text())["services"]
        self.assertEqual(qb["qbittorrent"]["network_mode"], "service:gluetun")
        self.assertEqual(qb["gluetun"]["env_file"], ["gluetun.env"])
        g = (root / "qbittorrent" / "gluetun.env").read_text()
        self.assertIn("FIREWALL_OUTBOUND_SUBNETS='192.168.1.0/24'", g)
        self.assertIn('HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE=\'{"auth":"apikey"', g)
        self.assertIn("VPN_SERVICE_PROVIDER='mullvad'", g)

    def test_homepage_gets_nas_mounts_merged(self):
        n, root = self.render()
        hp = yaml.safe_load((root / "homepage" / "compose.yml").read_text())["services"]["homepage"]
        self.assertIn("/mnt/nas/media:/mnt/nas/media:ro", hp["volumes"])
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock:ro", hp["volumes"])

    def test_disabled_app_folder_removed_but_user_folders_kept(self):
        n, root = self.render()
        (root / "myapp").mkdir()
        (root / "myapp" / "compose.yml").write_text("services: {}\n")
        n, root = self.render(APPS="sonarr homepage")
        folders = {p.name for p in root.iterdir() if p.is_dir()}
        self.assertEqual(folders, {"sonarr", "homepage", "myapp"})

    def test_single_quote_password_rejected(self):
        with self.assertRaises(SystemExit):
            self.render(APP_PASSWORD="it's")


class DockermgrTests(EngineTest):
    def test_keep_login_file_matches_dockermgr_format(self):
        n = load_engine(self.tmp, DOCKERMGR_WEB_REPO="https://github.com/NetEchoCA/dockermgr-web.git")
        n.cmd_secrets()
        f = self.tmp / "login.json"
        n.cmd_dockermgr_login(str(f))
        c = json.loads(f.read_text())
        self.assertEqual(c["username"], "admin")
        algo, rounds, salt, digest = c["password_hash"].split("$")
        self.assertEqual((algo, rounds), ("pbkdf2_sha256", "600000"))
        self.assertEqual(hashlib.pbkdf2_hmac("sha256", b"s3cret-Pass", base64.b64decode(salt), 600000),
                         base64.b64decode(digest))
        self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600")

    def test_own_login_used_when_set(self):
        n = load_engine(self.tmp, DOCKERMGR_WEB_REPO="x", DOCKERMGR_WEB_USER="jordan", DOCKERMGR_WEB_PASSWORD="ten-chars-pw")
        n.cmd_secrets()
        f = self.tmp / "login.json"
        n.cmd_dockermgr_login(str(f))
        c = json.loads(f.read_text())
        self.assertEqual(c["username"], "jordan")
        _, rounds, salt, digest = c["password_hash"].split("$")
        self.assertEqual(hashlib.pbkdf2_hmac("sha256", b"ten-chars-pw", base64.b64decode(salt), int(rounds)),
                         base64.b64decode(digest))
        self.assertEqual(n.WARNINGS, [])

    def test_homepage_and_proxy_entries(self):
        n = load_engine(self.tmp, DOCKERMGR_WEB_REPO="x", DOMAIN="home.example.com")
        n.cmd_secrets()
        self.assertIn(("dockermgr", "192.168.1.50", 5050), n.proxy_targets())
        infra = next(g["Infrastructure"] for g in n.homepage_services() if "Infrastructure" in g)
        self.assertEqual(next(iter(infra[0])), "Docker Manager")


class PreseedTests(EngineTest):
    def setup_engine(self, **kw):
        n = load_engine(self.tmp, **kw)
        n.cmd_secrets()
        n.cmd_preseed()
        return n, AppData()

    def test_arr_config(self):
        n, appdata = self.setup_engine()
        import xml.etree.ElementTree as ET
        root = ET.parse(appdata / "sonarr" / "config.xml").getroot()
        self.assertEqual(root.findtext("ApiKey"), n.S.get("SONARR_API_KEY"))
        self.assertEqual(root.findtext("Port"), "8989")
        self.assertEqual(root.findtext("AuthenticationRequired"), "Enabled")

    def test_existing_arr_key_wins(self):
        appdata = self.tmp / "home" / "adminuser" / "docker" / "radarr" / "config"
        appdata.mkdir(parents=True)
        (appdata / "config.xml").write_text("<Config><ApiKey>feedfacefeedfacefeedfacefeedface</ApiKey></Config>")
        n, _ = self.setup_engine()
        self.assertEqual(n.S.get("RADARR_API_KEY"), "feedfacefeedfacefeedfacefeedface")

    def test_qbit_hash_verifies(self):
        n = load_engine(self.tmp)
        h = n.qbit_password_hash("hunter2")
        m = re.fullmatch(r"@ByteArray\(([^:]+):([^)]+)\)", h)
        salt, dk = base64.b64decode(m.group(1)), base64.b64decode(m.group(2))
        self.assertEqual(len(salt), 16)
        self.assertEqual(hashlib.pbkdf2_hmac("sha512", b"hunter2", salt, 100000, 64), dk)

    def test_qbit_and_sab_files(self):
        n, appdata = self.setup_engine(USENET_HOST="news.example.com", USENET_USERNAME="u", USENET_PASSWORD="p")
        q = (appdata / "qbittorrent" / "qBittorrent" / "qBittorrent.conf").read_text()
        self.assertIn("WebUI\\Username=admin", q)
        self.assertIn("Session\\DefaultSavePath=/data/torrents", q)
        s = (appdata / "sabnzbd" / "sabnzbd.ini").read_text()
        self.assertIn(f"api_key = {n.S.get('SABNZBD_API_KEY')}", s)
        self.assertIn("host = news.example.com", s)
        self.assertIn("complete_dir = /data/usenet/complete", s)
        self.assertRegex(s, r"host_whitelist = sabnzbd, nebula1")


class HomepageTests(EngineTest):
    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_generated_dashboard(self):
        n = load_engine(self.tmp, QBIT_VPN="yes", VPN_SERVICE_PROVIDER="mullvad")
        n.cmd_secrets()
        n.S.set("PLEX_TOKEN", "plextoken")
        n.cmd_homepage(restart=False)
        d = AppData() / "homepage"
        settings = yaml.safe_load((d / "settings.yaml").read_text())
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(settings["layout"]["Media"]["style"], "row")
        services = yaml.safe_load((d / "services.yaml").read_text())
        groups = {next(iter(g)): g[next(iter(g))] for g in services}
        self.assertEqual(list(groups), ["Media", "Library", "Downloads", "Infrastructure"])
        flat = {next(iter(s)): s[next(iter(s))] for items in groups.values() for s in items}
        self.assertEqual(flat["Sonarr"]["widget"], {"type": "sonarr", "url": "http://sonarr:8989",
                                                    "key": n.S.get("SONARR_API_KEY"), "enableQueue": True,
                                                    "fields": ["series", "wanted", "queued"]})
        self.assertEqual(flat["Plex"]["widget"]["fields"], ["streams", "movies", "tv", "albums"])
        self.assertEqual(flat["qBittorrent"]["widget"]["url"], "http://gluetun:8080")
        self.assertEqual(flat["Plex"]["widget"]["url"], "http://192.168.1.50:32400")
        self.assertEqual(flat["Plex"]["href"], "http://192.168.1.50:32400/web")
        self.assertNotIn("widget", flat["Jellyfin"])        # no key yet
        self.assertTrue(flat["Radarr"]["icon"].endswith("/radarr-light.png"))   # readable on the dark background
        self.assertEqual(n.CATALOG["seerr"]["icon"], "seerr.png")
        self.assertIn("VPN", flat)
        widgets = yaml.safe_load((d / "widgets.yaml").read_text())
        self.assertEqual([next(iter(w)) for w in widgets], ["search", "datetime", "resources"])   # no weather set
        self.assertEqual(widgets[-1]["resources"]["disk"], ["/", "/mnt/nas/media", "/mnt/nas/archive"])
        self.assertEqual((settings["headerStyle"], settings["fullWidth"]), ("boxedWidgets", True))
        self.assertEqual(oct((d / "services.yaml").stat().st_mode & 0o777), "0o640")
        self.assertEqual(settings["background"]["image"], "/images/nebula.jpg")
        self.assertEqual((d.parent / "images" / "nebula.jpg").read_bytes(), (ROOT / "stack" / "homepage" / "nebula.jpg").read_bytes())

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_background_off_or_own(self):
        for bg, want in (("none", None), ("/images/mine.png", "/images/mine.png")):
            n = load_engine(self.tmp, HOMEPAGE_BACKGROUND=bg)
            n.cmd_secrets()
            n.cmd_homepage(restart=False)
            st = yaml.safe_load((AppData() / "homepage" / "settings.yaml").read_text())
            self.assertEqual((st.get("background") or {}).get("image"), want, bg)

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_weather_widget(self):
        n = load_engine(self.tmp, WEATHER_LABEL="Woodstock", WEATHER_LAT="43.1306", WEATHER_LON="-80.7467")
        n.cmd_secrets()
        n.cmd_homepage(restart=False)
        widgets = yaml.safe_load((AppData() / "homepage" / "widgets.yaml").read_text())
        self.assertEqual([next(iter(w)) for w in widgets], ["search", "datetime", "openmeteo", "resources"])
        om = widgets[2]["openmeteo"]
        self.assertEqual((om["label"], om["latitude"], om["longitude"], om["timezone"], om["units"]),
                         ("Woodstock", 43.1306, -80.7467, "America/Toronto", "metric"))

    def test_hand_edits_are_kept(self):
        n = load_engine(self.tmp)
        f = self.tmp / "app" / "compose.yml"
        self.assertTrue(n.write_generated(f, "v1\n"))
        self.assertTrue(n.write_generated(f, "v2\n"))              # untouched: nebula updates it
        f.write_text("my edit\n")                                  # changed by hand (e.g. VS Code)
        self.assertFalse(n.write_generated(f, "v2\n"))              # nebula unchanged: nothing to offer
        self.assertFalse((self.tmp / "app" / "compose.yml.nebula-new").exists())
        self.assertFalse(n.write_generated(f, "v3\n"))
        self.assertEqual(f.read_text(), "my edit\n")
        self.assertEqual((self.tmp / "app" / "compose.yml.nebula-new").read_text(), "v3\n")
        f.unlink()                                                 # back to nebula's version
        self.assertTrue(n.write_generated(f, "v3\n"))
        self.assertFalse((self.tmp / "app" / "compose.yml.nebula-new").exists())

    def test_domain_links(self):
        n = load_engine(self.tmp, DOMAIN="home.example.com")
        n.cmd_secrets()
        self.assertEqual(n.public_href("sonarr"), "http://sonarr.home.example.com")
        n.S.set("NPM_CERT_ID", "3")
        self.assertEqual(n.public_href("homepage"), "https://home.home.example.com")


class FakeGeo(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        q = parse_qs(urlparse(self.path).query)
        res = [{"name": "Woodstock", "admin1": "Ontario", "country": "Canada", "latitude": 43.130554, "longitude": -80.746666},
               {"name": "Woodstock", "admin1": "Illinois", "country": "United States", "latitude": 42.31, "longitude": -88.45}]
        if q.get("name") == ["London"]:
            res = [{"name": "London", "admin1": "England", "country": "United Kingdom", "country_code": "GB",
                    "latitude": 51.5085, "longitude": -0.1257},
                   {"name": "London", "admin1": "Ontario", "country": "Canada", "country_code": "CA",
                    "latitude": 42.9834, "longitude": -81.233}]
        elif q.get("name") != ["Woodstock"]:
            res = []
        body = json.dumps({"results": res} if res else {}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HomepageRefreshTests(EngineTest):
    """An adopted server's own Homepage (set up like Sarah's and Abhay's)."""

    def setup_homepage(self, with_images: bool) -> tuple[Path, Path]:
        d = self.tmp / "home" / "friend" / "docker" / "homepage"
        cfg = d / "config"
        cfg.mkdir(parents=True)
        (cfg / "settings.yaml").write_text("---\ntitle: Friend's Homelab\n\nbackground: {}\ncardBlur: sm\ntheme: dark\n"
                                           "layout:\n  Media:\n    style: row\n    columns: 2\n")
        (cfg / "services.yaml").write_text("- Admin:\n    - Docker Manager:\n        icon: docker.png\n"
                                           "    - Cockpit:\n        icon: cockpit.png\n    - Plex:\n        icon: plex.png\n"
                                           "    - NAS:\n        icon: \"synology.png\"\n"
                                           "    - Radarr:\n        icon: radarr\n    - Requests:\n        icon: overseerr.png\n")
        vols = [f"      - {cfg}:/app/config", "      - /var/run/docker.sock:/var/run/docker.sock:ro"]
        mounts = [{"Source": str(cfg), "Destination": "/app/config"}]
        if with_images:
            vols.insert(1, f"      - {d}/images:/app/public/images")
            mounts.append({"Source": str(d / "images"), "Destination": "/app/public/images"})
        (d / "compose.yml").write_text("services:\n  homepage:\n    image: ghcr.io/gethomepage/homepage:latest\n"
                                       "    volumes:\n" + "\n".join(vols) + "\n    restart: unless-stopped\n")
        insp = self.tmp / "inspect.json"
        insp.write_text(json.dumps({"Mounts": mounts, "Config": {"Labels": {
            "com.docker.compose.project.config_files": str(d / "compose.yml"),
            "com.docker.compose.project.working_dir": str(d)}}}))
        return d, insp

    def test_without_images_folder(self):                 # like Sarah's
        d, insp = self.setup_homepage(with_images=False)
        n = load_engine(self.tmp, NEBULA_HOMEPAGE_INSPECT=str(insp), NEBULA_NO_DOCKER="1")
        n.cmd_homepage_refresh()
        cfg = d / "config"
        self.assertIn(f"- {d}/images:/app/public/images", (d / "compose.yml").read_text())
        self.assertTrue((d / "images" / "nebula.jpg").exists())
        st = (cfg / "settings.yaml").read_text()
        self.assertIn("background:\n  image: /images/nebula.jpg", st)
        self.assertEqual(st.count("cardBlur"), 1)
        self.assertNotIn("background: {}", st)
        self.assertIn("title: Friend's Homelab", st)              # the rest is kept
        sv = (cfg / "services.yaml").read_text()
        self.assertIn("icon: docker-engine.png", sv)
        self.assertIn("cockpit-light.png", sv)
        self.assertIn("icon: plex.png", sv)
        self.assertIn('icon: "synology-dsm.png"', sv)                 # quoted names too
        self.assertIn("icon: https://cdn.jsdelivr.net/gh/selfhst/icons/png/radarr-light.png", sv)
        self.assertIn("icon: seerr.png", sv)                          # Overseerr's icon becomes Seerr's
        for f in (cfg / "settings.yaml", cfg / "services.yaml", d / "compose.yml"):
            self.assertTrue(f.with_name(f.name + ".before-nebula-bg").exists(), f)
        before = {f: f.read_text() for f in (cfg / "settings.yaml", cfg / "services.yaml", d / "compose.yml")}
        n.cmd_homepage_refresh()                                  # again: nothing changes
        self.assertEqual({f: f.read_text() for f in before}, before)

    def test_adds_router_and_nas_links(self):
        d, insp = self.setup_homepage(with_images=True)
        n = load_engine(self.tmp, NEBULA_HOMEPAGE_INSPECT=str(insp), NEBULA_NO_DOCKER="1", NETWORK_LINKS="yes",
                        ROUTER_HOST="192.168.10.1", NAS_HOST="192.168.10.3")
        n._probe_page = lambda url: NetworkLinksTests.PAGES.get(url, (0, ""))
        n.cmd_homepage_refresh()
        services = yaml.safe_load((d / "config" / "services.yaml").read_text()) if yaml else None
        text = (d / "config" / "services.yaml").read_text()
        self.assertIn("TELUS Home Hub", text)
        self.assertIn("http://192.168.10.3:5000", text)
        if services:
            self.assertEqual(next(iter(services[-1])), "Network")
        n.cmd_homepage_refresh()                                   # already linked: not added twice
        self.assertEqual((d / "config" / "services.yaml").read_text().count("TELUS Home Hub"), 1)

    def test_status_dots(self):
        n = load_engine(self.tmp)
        text = ("- Media:\n    - Sonarr:\n        href: https://sonarr.a.netecho.ca\n        icon: sonarr.png\n"
                "        widget:\n          type: sonarr\n          url: http://192.168.20.4:8989\n"
                "    - Plex:\n        icon: plex.png\n        href: \"https://plex.a.netecho.ca/web\"\n"
                "        siteMonitor: http://192.168.20.4:32400\n"
                "    - Homepage:\n        href: http://x:3000\n        server: local\n        container: homepage\n")
        out = n.add_status_checks(text)
        self.assertIn("        href: https://sonarr.a.netecho.ca\n        siteMonitor: https://sonarr.a.netecho.ca\n", out)
        self.assertEqual(out.count("siteMonitor:"), 2)       # Plex and Homepage already had a status
        plex = n.add_status_checks("    - Plex:\n        href: https://plex.a.netecho.ca/web\n")
        self.assertIn("siteMonitor: https://plex.a.netecho.ca/identity", plex)   # /web needs a login
        self.assertEqual(n.add_status_checks(out), out)      # again: nothing more

    def test_with_images_folder(self):                    # like Abhay's
        d, insp = self.setup_homepage(with_images=True)
        compose = (d / "compose.yml").read_text()
        n = load_engine(self.tmp, NEBULA_HOMEPAGE_INSPECT=str(insp), NEBULA_NO_DOCKER="1")
        n.cmd_homepage_refresh()
        self.assertEqual((d / "compose.yml").read_text(), compose)          # no compose change
        self.assertFalse((d / "compose.yml.before-nebula-bg").exists())
        self.assertTrue((d / "images" / "nebula.jpg").exists())

    def test_no_homepage(self):
        insp = self.tmp / "none.json"
        insp.write_text("{}")
        n = load_engine(self.tmp, NEBULA_HOMEPAGE_INSPECT=str(insp), NEBULA_NO_DOCKER="1")
        self.assertEqual(n.cmd_homepage_refresh(), 0)


class NetworkLinksTests(EngineTest):
    PAGES = {
        "http://192.168.10.1/": (200, '<script>location="login.htm"</script> TELUS http://192.168.10.1/login.htm'),
        "http://192.168.10.3:5000/": (200, "<title>sarah-nas - Synology NAS</title>"),
        # ASUS and QNAP only name themselves on the page their start page redirects to
        "http://192.168.20.1/": (200, "<script>window.top.location.href='/Main_Login.asp';</script>"),
        "http://192.168.20.1/Main_Login.asp": (200, "<title>Wireless Router GT-BE98 Pro</title>"),
        "http://192.168.20.3:5000/": (401, "<title>401 Unauthorized</title> Apache"),
        "http://192.168.20.3:9090/": (200, 'redirect_suffix = "/redirect.html?count="+Math.random();'),
        "http://192.168.20.3:9090/redirect.html": (200, "QTS"),
        "http://192.168.30.1/": (200, "<title>Login</title>"),
    }

    def engine(self, **kw):
        n = load_engine(self.tmp, NETWORK_LINKS="yes", **kw)
        n._probe_page = lambda url: self.PAGES.get(url, (0, ""))
        return n

    def test_recognised(self):
        n = self.engine(ROUTER_HOST="192.168.10.1", NAS_HOST="192.168.10.3")          # like Sarah's
        self.assertEqual(n.network_links(), [
            {"TELUS Home Hub": {"href": "http://192.168.10.1", "description": "Router admin", "icon": "mdi-router-wireless-#66CC00"}},
            {"Synology NAS": {"href": "http://192.168.10.3:5000", "description": "NAS admin", "icon": "synology-dsm.png"}}])
        n = self.engine(ROUTER_HOST="192.168.20.1", NAS_HOST="192.168.20.3")          # like Abhay's
        self.assertEqual([(next(iter(x)), next(iter(x.values()))["icon"]) for x in n.network_links()],
                         [("ASUS Router", "asus.png"), ("QNAP NAS", "qnap.png")])
        self.assertEqual(next(iter(n.network_links()[1].values()))["href"], "http://192.168.20.3:9090")

    def test_unknown_and_overrides(self):
        n = self.engine(ROUTER_HOST="192.168.30.1", NAS_HOST="192.168.30.5", NAS_NAME="Big NAS", NAS_URL="http://nas.lan")
        links = n.network_links()
        self.assertEqual(links[0], {"Router": {"href": "http://192.168.30.1", "description": "Router admin", "icon": "router.png"}})
        self.assertEqual(links[1], {"Big NAS": {"href": "http://nas.lan", "description": "NAS admin", "icon": "mdi-nas"}})

    def test_remembered(self):
        n = self.engine(ROUTER_HOST="192.168.10.1", NAS_HOST="192.168.10.3")
        n.network_links()
        n._probe_page = lambda url: (_ for _ in ()).throw(AssertionError("probed again"))
        self.assertEqual(next(iter(n.network_links()[0])), "TELUS Home Hub")

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_on_the_dashboard(self):
        n = self.engine(ROUTER_HOST="192.168.10.1", NAS_HOST="192.168.10.3")
        n.cmd_secrets()
        n.cmd_homepage(restart=False)
        services = yaml.safe_load((AppData() / "homepage" / "services.yaml").read_text())
        self.assertEqual(next(iter(services[-1])), "Network")


class GeocodeTests(EngineTest):
    def test_town_lookup(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeGeo)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, OPEN_METEO_GEO_BASE=f"http://127.0.0.1:{srv.server_address[1]}")
            import contextlib, io, subprocess
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                n.cmd_geocode("Woodstock")
            r = subprocess.run(["bash", "-c", out.getvalue() + 'echo "$GEO_N|$GEO_1_DESC|$GEO_1_LAT|$GEO_1_LON|$GEO_2_DESC"'],
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "2|Woodstock, Ontario, Canada|43.1306|-80.7467|Woodstock, Illinois, United States")
            for q in ("London Ontario", "London, Ontario", "London ON", "London, Canada"):
                self.assertEqual([(r["admin1"], r["latitude"]) for r in n.geocode(q)], [("Ontario", 42.9834)], q)
            self.assertEqual(len(n.geocode("London")), 2)          # both, to pick from
            self.assertEqual(n.geocode("London, Narnia"), [])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                n.cmd_geocode("Nowhereville")
            self.assertIn("GEO_N=0", out.getvalue())
        finally:
            srv.shutdown()
            srv.server_close()


class FakeArr(BaseHTTPRequestHandler):
    """Just enough of the Sonarr v3 API for the wiring code."""
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth(self):
        if self.headers.get("X-Api-Key") != self.state["key"]:
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self._auth():
            return
        p = self.path.split("?")[0]
        s = self.state
        if p == "/api/v3/system/status":
            return self._send(200, {"version": "4.0"})
        if p == "/api/v3/health":
            return self._send(200, s.get("health", []))
        if p == "/api/v3/config/host":
            return self._send(200, s["host"])
        if p == "/api/v3/rootfolder":
            return self._send(200, s["roots"])
        if p == "/api/v3/downloadclient":
            return self._send(200, s["clients"])
        if p == "/api/v3/downloadclient/schema":
            return self._send(200, [
                {"implementation": "QBittorrent", "protocol": "torrent", "enable": False,
                 "fields": [{"name": n} for n in ("host", "port", "username", "password", "tvCategory", "useSsl")]},
                {"implementation": "Sabnzbd", "protocol": "usenet", "enable": False,
                 "fields": [{"name": n} for n in ("host", "port", "apiKey", "tvCategory", "useSsl")]},
            ])
        self._send(404, {})

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")

    def do_POST(self):
        if not self._auth():
            return
        p = self.path.split("?")[0]
        body = self._body()
        if p == "/api/v3/rootfolder":
            self.state["roots"].append(body)
            return self._send(201, body)
        if p == "/api/v3/downloadclient":
            self.state["clients"].append(body)
            return self._send(201, body)
        self._send(404, {})

    def do_PUT(self):
        if not self._auth():
            return
        self.state["host"] = self._body()
        self._send(202, self.state["host"])


class FakeProwlarr(FakeArr):
    def do_GET(self):
        if not self._auth():
            return
        p = self.path.split("?")[0]
        s = self.state
        if p == "/api/v1/indexer":
            return self._send(200, s["indexers"])
        if p == "/api/v1/indexer/schema":
            return self._send(200, [
                {"name": "NZBgeek", "definitionName": "nzbgeek", "implementation": "Newznab", "protocol": "usenet",
                 "fields": [{"name": "baseUrl", "value": "https://api.nzbgeek.info"}, {"name": "apiKey"}]},
                {"name": "SomeTracker", "definitionName": "sometracker", "implementation": "Cardigann",
                 "fields": [{"name": "username"}, {"name": "password"}]},
            ])
        if p == "/api/v1/appprofile":
            return self._send(200, [{"id": 7, "name": "Standard"}])
        self._send(404, {})

    def do_POST(self):
        if not self._auth():
            return
        p = self.path.split("?")[0]
        body = self._body()
        if p == "/api/v1/indexer":
            self.state["indexers"].append(body)
            return self._send(201, body)
        if p == "/api/v1/command":
            self.state["commands"].append(body["name"])
            return self._send(201, body)
        self._send(404, {})


class FakeCloudflare(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/zones":
            res = [{"id": "z1", "name": "netecho.ca"}] if q.get("name") == "netecho.ca" else []
            return self._send(200, {"success": True, "result": res})
        if u.path == "/zones/z1/dns_records":
            res = [r for r in self.state["records"] if r["name"] == q.get("name") and r["type"] == q.get("type")]
            return self._send(200, {"success": True, "result": res})
        self._send(404, {"success": False})

    def do_POST(self):
        rec = dict(self._body(), id=f"r{len(self.state['records'])}")
        self.state["records"].append(rec)
        self.state["calls"].append("POST")
        self._send(200, {"success": True, "result": rec})

    def do_PATCH(self):
        rid = self.path.rsplit("/", 1)[1]
        rec = next(r for r in self.state["records"] if r["id"] == rid)
        rec.update(self._body())
        self.state["calls"].append("PATCH")
        self._send(200, {"success": True, "result": rec})


class FakeNPM(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")

    def _authed(self):
        return self.headers.get("Authorization") == "Bearer tok"

    def do_POST(self):
        b = self._body()
        u = self.state["user"]
        if self.path == "/api/tokens":
            if (b["identity"], b["secret"]) == (u["email"], u["password"]):
                return self._send(200, {"token": "tok"})
            return self._send(401, {"error": "bad"})
        if self.path == "/api/nginx/proxy-hosts" and self._authed():
            hosts = self.state.setdefault("hosts", [])
            b["id"] = len(hosts) + 1
            hosts.append(b)
            return self._send(201, b)
        self._send(404, {})

    def do_GET(self):
        if self.path == "/api/":
            return self._send(200, {"status": "OK"})
        if self.path == "/api/users/me" and self._authed():
            return self._send(200, {"id": 1, "name": "Admin", "nickname": "Admin", "email": self.state["user"]["email"]})
        if self.path == "/api/nginx/certificates" and self._authed():
            return self._send(200, self.state.get("certs", []))
        if self.path == "/api/nginx/proxy-hosts" and self._authed():
            return self._send(200, self.state.get("hosts", []))
        self._send(404, {})

    def do_PUT(self):
        b = self._body()
        u = self.state["user"]
        if not self._authed():
            return self._send(401, {})
        if self.path == "/api/users/1":
            u["email"] = b["email"]
            return self._send(200, b)
        if self.path.startswith("/api/nginx/proxy-hosts/"):
            h = next(x for x in self.state["hosts"] if x["id"] == int(self.path.rsplit("/", 1)[1]))
            h.update(b)
            return self._send(200, h)
        if self.path == "/api/users/1/auth":
            if b["current"] != u["password"]:
                return self._send(400, {"error": "wrong current"})
            u["password"] = b["secret"]
            return self._send(200, True)
        self._send(404, {})


class FakePlex(BaseHTTPRequestHandler):
    """plex.tv (pins, user, claim token) and a Plex Media Server in one."""
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=None):
        raw = json.dumps(body if body is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        st = self.state
        if u.path == "/api/v2/pins":
            return self._send(201, {"id": 42, "code": "ABCD"})
        if u.path == "/myplex/claim":
            assert q["token"] == "claim-xyz"
            st["prefs_xml"].parent.mkdir(parents=True, exist_ok=True)
            st["prefs_xml"].write_text('<Preferences PlexOnlineToken="server-tok"/>')
            return self._send(200)
        if u.path == "/library/sections":
            st["libs"].append((q["name"], q["location"], q["agent"]))
            return self._send(201)
        self._send(404)

    def do_GET(self):
        from urllib.parse import urlparse
        u = urlparse(self.path)
        st = self.state
        if u.path == "/api/v2/pins/42":
            st["polls"] += 1
            return self._send(200, {"id": 42, "authToken": "acct-tok" if st["polls"] >= 2 else None})
        if u.path == "/api/v2/user":
            if self.headers.get("X-Plex-Token") in ("acct-tok", "server-tok"):
                return self._send(200, {"username": "netecho", "subscription": {"active": True, "plan": "lifetime"}})
            return self._send(401)
        if u.path == "/api/claim/token.json":
            return self._send(200, {"token": "claim-xyz"})
        if u.path == "/identity":
            return self._send(200, {"MediaContainer": {"claimed": False}})
        if u.path == "/library/sections":
            return self._send(200, {"MediaContainer": {"Directory": [
                {"Location": [{"path": loc}]} for _, loc, _ in st["libs"]]}})
        if u.path == "/:/prefs":
            # a just-claimed server refuses its new token for a few calls (seen on real Plex)
            st["prefs_checks"] = st.get("prefs_checks", 0) + 1
            return self._send(403 if st["prefs_checks"] <= st.get("refuse_first", 0) else 200, {})
        self._send(404)

    def do_PUT(self):
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        if u.path == "/:/prefs":
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            assert q.pop("X-Plex-Token") == "server-tok"
            self.state["prefs"].update(q)
            return self._send(200)
        self._send(404)


class TautulliTests(EngineTest):
    def test_config_written_and_existing_keys_kept(self):
        n = load_engine(self.tmp, APPS="plex tautulli")
        n.cmd_secrets()
        ini = AppData() / "tautulli" / "config.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[General]\ncheck_github = 0\n[Monitoring]\nmonitoring_interval = 60\n")
        self.assertTrue(n.tautulli_config("abc123", "server-tok"))
        self.assertFalse(n.tautulli_config("abc123", "server-tok"))      # idempotent
        import configparser
        c = configparser.ConfigParser(interpolation=None)
        c.read(ini)
        self.assertEqual(c["PMS"]["pms_identifier"], "abc123")
        self.assertEqual(c["PMS"]["pms_token"], "server-tok")
        self.assertEqual(c["PMS"]["pms_url"], "http://192.168.1.50:32400")
        self.assertEqual(c["General"]["api_key"], n.S.get("TAUTULLI_API_KEY"))
        self.assertEqual(c["General"]["first_run_complete"], "1")
        self.assertEqual(c["General"]["check_github"], "0")                  # untouched
        self.assertEqual(c["Monitoring"]["monitoring_interval"], "60")
        self.assertFalse(n.tautulli_config_needed("abc123", "server-tok", ini))
        self.assertTrue(n.tautulli_config_needed("abc123", "new-tok", ini))

    def test_hashed_password_left_alone(self):
        n = load_engine(self.tmp, APPS="plex tautulli")
        n.cmd_secrets()
        ini = AppData() / "tautulli" / "config.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[General]\nhttp_username = admin\nhttp_password = $2b$hashed\nhttp_hash_password = 1\n")
        n.tautulli_config("abc", "tok")
        self.assertIn("http_password = $2b$hashed", ini.read_text())

    def test_homepage_widget(self):
        n = load_engine(self.tmp, APPS="plex tautulli homepage")
        n.cmd_secrets()
        w = n.homepage_widget("tautulli")
        self.assertEqual((w["type"], w["url"], w["key"]), ("tautulli", "http://tautulli:8181", n.S.get("TAUTULLI_API_KEY")))


class NasProbeTests(EngineTest):
    def test_parse_shares_and_dirs(self):
        n = load_engine(self.tmp)
        shares = n.parse_smb_shares("Disk|media|Media\nDisk|Plex Media|\nDisk|backup$|\nIPC|IPC$|x\n"
                                    "Printer|hp|\nServer|NAS|\nWorkgroup|WG|NAS\n")
        self.assertEqual(shares, ["media", "Plex Media"])
        ls = ("  .                                   D        0  Mon Jan  1 12:00:00 2024\n"
              "  ..                                  D        0  Mon Jan  1 12:00:00 2024\n"
              "  TV Shows                            D        0  Sun Mar  3 09:05:01 2024\n"
              "  Movies                             DA        0  Mon Jan  1 12:00:00 2024\n"
              "  #recycle                           DH        0  Mon Jan  1 12:00:00 2024\n"
              "  @eaDir                              D        0  Mon Jan  1 12:00:00 2024\n"
              "  readme.txt                          A     1234  Mon Jan  1 12:00:00 2024\n"
              "\n\t\t7811058504 blocks of size 1024. 1234 blocks available\n")
        self.assertEqual(n.parse_smb_dirs(ls), ["TV Shows", "Movies"])

    def test_guess_layout(self):
        n = load_engine(self.tmp)
        g = n.guess_nas_layout(["Films", "TV", "torrents", "Usenet", "Pictures"], {})
        self.assertEqual(g["movies"], ("Films", True))
        self.assertEqual(g["tv"], ("TV", True))
        self.assertEqual(g["music"], ("media/music", False))
        self.assertEqual(g["torrents"], ("torrents", True))
        self.assertEqual(g["usenet"], ("Usenet", True))
        self.assertEqual(g["photos"], ("Pictures", True))
        g = n.guess_nas_layout(["Media", "downloads"], {"Media": ["Movies", "Series", "Music"]})
        self.assertEqual((g["movies"][0], g["tv"][0], g["music"][0]), ("Media/Movies", "Media/Series", "Media/Music"))
        self.assertEqual((g["torrents"], g["usenet"]), (("downloads/torrents", False), ("downloads/usenet", False)))

    def test_folder_list_kept_short(self):
        n = load_engine(self.tmp)
        self.assertEqual(n._share_line("downloads", ["sabnzbd"]), "downloads\tsabnzbd")
        self.assertEqual(n._share_line("movies", [f"Film {i} (2001)" for i in range(147)]), "movies\t147 folders")
        self.assertEqual(n._share_line("media", ["Movies", "TV"] + [f"x{i}" for i in range(9)]), "media\t11 folders – has Movies, TV")
        self.assertEqual(n._share_line("empty", []), "empty\t(empty)")

    def test_qbit_login_answers(self):
        n = load_engine(self.tmp)
        self.assertTrue(n.qbit_login_ok(200, "Ok."))     # qBittorrent 4.x
        self.assertTrue(n.qbit_login_ok(204, None))      # 5.x
        self.assertFalse(n.qbit_login_ok(200, "Fails."))
        self.assertFalse(n.qbit_login_ok(401, "Forbidden"))

    def test_guess_multi_layout(self):
        n = load_engine(self.tmp)
        # a share each, named after what's in it; the downloads share has its own folders
        g = n.guess_multi_layout([("Movies", "movies", ["Action"], {}), ("TV", "tv", [], {}),
                                  ("downloads", "downloads", ["torrents", "movies", "usenet"], {})])
        self.assertEqual(g["movies"], ("movies", True))
        self.assertEqual(g["tv"], ("tv", True))
        self.assertEqual(g["torrents"], ("downloads/torrents", True))
        self.assertEqual(g["usenet"], ("downloads/usenet", True))
        self.assertEqual(g["music"], ("movies/music", False))
        # no downloads share: a downloads folder inside a share, else a new one in the first share
        g = n.guess_multi_layout([("films", "films", [], {}), ("data", "data", ["Downloads"], {})])
        self.assertEqual((g["movies"][0], g["torrents"][0]), ("films", "data/Downloads/torrents"))
        g = n.guess_multi_layout([("films", "films", [], {}), ("series", "series", [], {})])
        self.assertEqual((g["tv"][0], g["usenet"]), ("series", ("films/downloads/usenet", False)))

    def test_errors_explained(self):
        n = load_engine(self.tmp)
        self.assertIn("rejected", n.smb_error("session setup failed: NT_STATUS_LOGON_FAILURE", "nas"))
        self.assertIn("reach the NAS at 10.0.0.9",
                      n.smb_error("do_connect: Connection to 10.0.0.9 failed (Error NT_STATUS_HOST_UNREACHABLE)", "10.0.0.9"))

    def test_shell_output_is_safely_quoted(self):
        n = load_engine(self.tmp)
        import subprocess
        out = n._sh(PROBE_DIRS="Movies, it's $(rm -rf x); `y`", PROBE_OK=1)
        r = subprocess.run(["bash", "-c", out + 'printf "%s|%s" "$PROBE_DIRS" "$PROBE_OK"'], capture_output=True, text=True)
        self.assertEqual(r.stdout, "Movies, it's $(rm -rf x); `y`|1")


class DnsTargetTests(EngineTest):
    def test_rules(self):
        cases = [
            (dict(TAILSCALE="no"), "192.168.1.50"),
            (dict(TAILSCALE="yes", TS_ADVERTISE_ROUTES="auto"), "192.168.1.50"),
            (dict(TAILSCALE="yes", TS_ADVERTISE_ROUTES=""), "192.168.1.50"),          # LAN by default
            (dict(TAILSCALE="yes", TS_ADVERTISE_ROUTES="", CLOUDFLARE_DNS_TARGET="lan"), "192.168.1.50"),
            (dict(TAILSCALE="no", CLOUDFLARE_DNS_TARGET="tailscale"), "100.101.102.103"),
            (dict(CLOUDFLARE_DNS_TARGET="10.0.0.9"), "10.0.0.9"),
        ]
        for kw, want in cases:
            n = load_engine(self.tmp, NEBULA_TAILSCALE_IP="100.101.102.103", **kw)
            self.assertEqual(n.dns_target()[0], want, kw)

    def test_tailscale_down_falls_back_to_lan(self):
        n = load_engine(self.tmp, CLOUDFLARE_DNS_TARGET="tailscale", NEBULA_TAILSCALE_IP="")
        n.tailscale_ip = lambda: ""
        self.assertEqual(n.dns_target()[0], "192.168.1.50")
        self.assertTrue(n.WARNINGS)

    def test_warns_when_nothing_routes_the_lan(self):
        n = load_engine(self.tmp, TAILSCALE="yes", NEBULA_TAILSCALE_IP="100.101.102.103",
                        NEBULA_TS_ROUTES="192.168.20.0/24")
        ip, why = n.dns_target()
        self.assertEqual(ip, "192.168.1.50")
        self.assertIn("only once a device routes this LAN", why)
        self.assertTrue(any("only work at home" in w for w in n.WARNINGS))
        n = load_engine(self.tmp, TAILSCALE="yes", NEBULA_TAILSCALE_IP="100.101.102.103",
                        NEBULA_TS_ROUTES="192.168.20.0/24,192.168.1.0/24")       # e.g. nova routes it
        ip, why = n.dns_target()
        self.assertIn("away from home over Tailscale", why)
        self.assertEqual(n.WARNINGS, [])


class FakeSeerr(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=None, cookie=None):
        raw = json.dumps(body if body is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n)) if n else None

    def _authed(self):
        return "connect.sid=s1" in (self.headers.get("Cookie") or "") or self.headers.get("X-Api-Key") == "seerr-key"

    def do_GET(self):
        st = self.state
        p, _, q = self.path.partition("?")
        p = p.replace("/api/v1", "")
        if p == "/status":
            return self._send(200, {"version": "3.0.0"})
        if p == "/settings/public":
            return self._send(200, {"initialized": st["initialized"]})
        if not self._authed():
            return self._send(403, {"message": "auth"})
        if p == "/settings/main":
            return self._send(200, {"apiKey": "seerr-key"})
        if p == "/settings/plex":
            return self._send(200, st["plex"])
        if p == "/settings/plex/library":
            if "enable=" in q:
                st["enabled"] = q.split("enable=")[1]
            return self._send(200, [{"id": 1, "name": "Movies"}, {"id": 2, "name": "TV Shows"}])
        if p in ("/settings/radarr", "/settings/sonarr"):
            return self._send(200, st[p.rsplit("/", 1)[1]])
        self._send(404)

    def do_POST(self):
        st = self.state
        p = self.path.split("?")[0].replace("/api/v1", "")
        b = self._body()
        if p == "/auth/plex":
            assert b["authToken"] == "acct-tok"
            return self._send(200, {"displayName": "netecho"}, cookie="connect.sid=s1; Path=/")
        if not self._authed():
            return self._send(403)
        if p == "/settings/plex":
            st["plex"] = dict(b, machineId="m1")
            return self._send(200, st["plex"])
        if p.endswith("/test"):
            app = p.split("/")[2]
            assert b["apiKey"] and b["hostname"] == app
            return self._send(200, {"profiles": [{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}],
                                    "rootFolders": [{"id": 1, "path": "/data/media/movies" if app == "radarr" else "/data/media/tv"}],
                                    "languageProfiles": [{"id": 1, "name": "English"}] if app == "sonarr" else None})
        if p in ("/settings/radarr", "/settings/sonarr"):
            st[p.rsplit("/", 1)[1]].append(b)
            return self._send(201, b)
        if p == "/settings/main":
            st["main"] = b
            return self._send(200, b)
        if p == "/settings/initialize":
            st["initialized"] = True
            st["init_calls"] += 1
            return self._send(200, {"initialized": True})
        self._send(404)


class FakeQbit(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *a):
        pass

    def _send(self, code, text="", cookie=None):
        raw = text.encode()
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _form(self):
        from urllib.parse import parse_qs
        n = int(self.headers.get("Content-Length", 0))
        return {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}

    def do_GET(self):
        if self.path == "/api/v2/app/version":
            return self._send(403)
        if self.path == "/api/v2/torrents/categories":
            if "SID=abc" not in (self.headers.get("Cookie") or ""):
                return self._send(403)
            return self._send(200, json.dumps({c: {} for c in self.state["cats"]}))
        self._send(404)

    def do_POST(self):
        f = self._form()
        if self.path == "/api/v2/auth/login":
            if (f["username"], f["password"]) == ("admin", "s3cret-Pass"):
                return self._send(200, "Ok.", cookie="SID=abc; Path=/")
            return self._send(200, "Fails.")
        if "SID=abc" not in (self.headers.get("Cookie") or ""):
            return self._send(403)
        if self.path == "/api/v2/torrents/createCategory":
            self.state["cats"][f["category"]] = f["savePath"]
            return self._send(200)
        if self.path == "/api/v2/app/setPreferences":
            self.state["prefs"] = json.loads(f["json"])
            return self._send(200)
        self._send(404)


class DoctorTests(EngineTest):
    def test_arr_health_issues_reported(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeArr)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, APPS="sonarr")
            n.cmd_secrets()
            FakeArr.state = {"key": n.S.get("SONARR_API_KEY"), "roots": [], "clients": [], "host": {},
                             "health": [{"type": "warning", "message": "Download client qBittorrent is unavailable"},
                                        {"type": "notice", "message": "ignored"}]}
            n.CATALOG["sonarr"]["port"] = srv.server_address[1]
            d = n.Doctor()
            d.section = "Apps"
            n.doctor_app_api(d, "sonarr")
            self.assertEqual(d.results, [("Apps", "warn", "Sonarr: Download client qBittorrent is unavailable")])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_plex_remote_access_check(self):
        n = load_engine(self.tmp, APPS="plex", HOST_IP="192.168.1.50")
        cases = [({"MyPlex": {"mappingState": "mapped", "publicPort": "32400"}}, "ok", "remote access works"),
                 ({"MyPlex": {"mappingState": "failed", "mappingError": "unreachable"}}, "warn", "not working (unreachable)"),
                 ({"MyPlex": {"mappingState": "waiting"}}, "warn", "not confirmed yet"),
                 (None, "warn", "not confirmed yet")]
        for body, level, text in cases:
            n.http = lambda *a, body=body, **k: (200 if body else 0, body)
            d = n.Doctor()
            n.plex_remote_check(d, "Plex", "tok")
            self.assertEqual(d.results[0][1], level, body)
            self.assertIn(text, d.results[0][2])
            if level == "warn":
                self.assertIn("192.168.1.50:32400", d.results[0][2])
        n = load_engine(self.tmp, APPS="plex", PLEX_REMOTE="no")
        n.http = lambda *a, **k: self.fail("home-only servers aren't checked")
        d = n.Doctor()
        n.plex_remote_check(d, "Plex", "tok")
        self.assertEqual(d.results, [])

    def test_adopted_server_reads_arr_config_xml(self):
        n = load_engine(self.tmp, ADOPTED="yes")
        f = self.tmp / "docker" / "sonarr" / "config"
        f.mkdir(parents=True)
        (f / "config.xml").write_text("<Config><Port>8989</Port><UrlBase>/tv</UrlBase><ApiKey>abc</ApiKey></Config>")
        self.assertEqual(n._arr_from_config_xml(self.tmp / "docker" / "sonarr"), ("http://127.0.0.1:8989/tv", "abc"))
        self.assertIsNone(n._arr_from_config_xml(self.tmp / "docker" / "plex"))

    def test_adopted_doctor_without_docker_does_not_crash(self):
        stack = self.tmp / "adopted"
        (stack / "sonarr").mkdir(parents=True)
        (stack / "sonarr" / "compose.yml").write_text("services: {}\n")
        n = load_engine(self.tmp, ADOPTED="yes", STACK_DIR=str(stack), NAS_SHARES="", NEBULA_STATE=str(self.tmp / "s"))
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            n.cmd_doctor()
        self.assertIn("sonarr: no containers", buf.getvalue())

    def test_full_run_without_docker_does_not_crash(self):
        n = load_engine(self.tmp, APPS="sonarr homepage", NAS_SHARES="", BACKUP="yes", NOTIFY_URL="",
                        NEBULA_STATE=str(self.tmp / "state"))
        n.cmd_secrets()
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = n.cmd_doctor()
        out = buf.getvalue()
        self.assertIn("nebula doctor", out)
        self.assertIn("Sonarr", out)
        self.assertIn("No alerts configured", out)
        self.assertIn(rc, (0, 1))


class WireTests(EngineTest):
    def test_qbittorrent_login_and_categories(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeQbit)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, APPS="qbittorrent")
            n.CATALOG["qbittorrent"]["port"] = srv.server_address[1]
            FakeQbit.state = {"cats": {}, "prefs": {}}
            n.wire_qbit()
            st = FakeQbit.state
            self.assertEqual(st["cats"]["tv"], "/data/torrents/tv")
            self.assertEqual(sorted(st["cats"]), ["movies", "music", "prowlarr", "tv"])
            self.assertEqual(st["prefs"]["save_path"], "/data/torrents")
            self.assertEqual(n.WARNINGS, [])
        finally:
            srv.shutdown()
            srv.server_close()
    def test_seerr_full_setup_and_rerun(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeSeerr)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, APPS="plex sonarr radarr seerr")
            n.cmd_secrets()
            n.S.set("PLEX_ACCOUNT_TOKEN", "acct-tok")
            n.CATALOG["seerr"]["port"] = srv.server_address[1]
            FakeSeerr.state = {"initialized": False, "plex": {}, "radarr": [], "sonarr": [], "init_calls": 0}
            n.wire_seerr()
            n.wire_seerr()                       # re-run: nothing added twice
            st = FakeSeerr.state
            self.assertEqual(n.S.get("SEERR_API_KEY"), "seerr-key")
            self.assertEqual((st["plex"]["ip"], st["plex"]["port"]), ("192.168.1.50", 32400))
            self.assertEqual(st["enabled"], "1,2")
            self.assertEqual(len(st["radarr"]), 1)
            self.assertEqual(len(st["sonarr"]), 1)
            r, so = st["radarr"][0], st["sonarr"][0]
            self.assertEqual((r["hostname"], r["port"], r["activeProfileName"], r["activeDirectory"]),
                             ("radarr", 7878, "HD-1080p", "/data/media/movies"))
            self.assertEqual(r["apiKey"], n.S.get("RADARR_API_KEY"))
            self.assertEqual((so["activeDirectory"], so["activeLanguageProfileId"], so["seriesType"]),
                             ("/data/media/tv", 1, "standard"))
            self.assertEqual(st["init_calls"], 1)
            self.assertTrue(st["initialized"])
            self.assertEqual(n.WARNINGS, [])
            self.assertEqual(n.homepage_widget("seerr")["type"], "overseerr")
        finally:
            srv.shutdown()
            srv.server_close()
    def test_plex_link_claim_prefs_libraries(self):
        srv = HTTPServer(("127.0.0.1", 0), FakePlex)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            port = srv.server_address[1]
            n = load_engine(self.tmp, APPS="plex", PLEX_TV_BASE=f"http://127.0.0.1:{port}",
                            NEBULA_GPU='{"intel": true, "vaapi": true, "nvidia": false}')
            n.CATALOG["plex"]["port"] = port
            FakePlex.state = {"polls": 0, "libs": [], "prefs": {}, "prefs_xml": n.plex_prefs(), "refuse_first": 2}
            self.assertEqual(n.cmd_plex_login(timeout=20), 0)
            self.assertEqual(n.S.get("PLEX_ACCOUNT_TOKEN"), "acct-tok")
            self.assertEqual(n.cmd_plex_login(timeout=20), 0)     # already signed in: no new pin
            from unittest import mock
            with mock.patch.object(n.time, "sleep", lambda _s: None):
                n.wire_plex()                                     # waits out the 403s after the claim
            self.assertEqual(FakePlex.state["prefs_checks"], 3)
            n.wire_plex()                                         # re-run: no duplicate libraries
            st = FakePlex.state
            self.assertEqual(n.S.get("PLEX_TOKEN"), "server-tok")
            self.assertEqual(st["prefs"]["HardwareAcceleratedCodecs"], "1")
            self.assertEqual(st["prefs"]["HardwareAcceleratedEncoders"], "1")
            self.assertEqual(st["prefs"]["autoEmptyTrash"], "0")
            self.assertEqual(st["prefs"]["FriendlyName"], "nebula1")
            self.assertEqual([lib[0] for lib in st["libs"]], ["Movies", "TV Shows", "Music"])
            self.assertEqual(st["libs"][1][1], "/data/media/tv")
            self.assertEqual(n.WARNINGS, [])
        finally:
            srv.shutdown()
            srv.server_close()

    @unittest.skipUnless(yaml, "PyYAML not installed")
    def test_gpu_devices_in_plex_compose(self):
        for gpu, want_dri, want_nv in (('{"vaapi": true, "intel": true}', True, False),
                                       ('{"vaapi": false, "nvidia": true}', False, True),
                                       ('{"vaapi": true}', False, False)):
            hw = "off" if gpu == '{"vaapi": true}' else "auto"
            n = load_engine(self.tmp, APPS="plex", NEBULA_GPU=gpu, PLEX_HW_TRANSCODE=hw)
            n.cmd_secrets()
            n.cmd_render()
            svc = yaml.safe_load((Path(os.environ["STACK_DIR"]) / "plex" / "compose.yml").read_text())["services"]["plex"]
            self.assertEqual("/dev/dri:/dev/dri" in svc.get("devices", []), want_dri, gpu)
            self.assertEqual("deploy" in svc, want_nv, gpu)
            if want_nv:
                self.assertIn("NVIDIA_DRIVER_CAPABILITIES=compute,video,utility", svc["environment"])

    def test_npm_login_set_and_rotated(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeNPM)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            FakeNPM.state = {"user": {"email": "admin@example.com", "password": "changeme"}}
            port = srv.server_address[1]
            # 1st run: factory default -> own login
            n = load_engine(self.tmp, NPM_EMAIL="npm@example.com", NPM_PASSWORD="first-pass")
            n.CATALOG["npm"]["port"] = port
            self.assertEqual(n.npm_token(), "tok")
            self.assertEqual(FakeNPM.state["user"], {"email": "npm@example.com", "password": "first-pass"})
            # 2nd run: unchanged, logs straight in
            self.assertEqual(n.npm_token(), "tok")
            # password changed in nebula.conf: old login is remembered and updated
            n = load_engine(self.tmp, NPM_EMAIL="npm@example.com", NPM_PASSWORD="second-pass")
            n.CATALOG["npm"]["port"] = port
            self.assertEqual(n.npm_token(), "tok")
            self.assertEqual(FakeNPM.state["user"]["password"], "second-pass")
            self.assertEqual(n.S.get("NPM_LOGIN_PASSWORD"), "second-pass")
            self.assertEqual(n.WARNINGS, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_npm_https_for_every_address(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeNPM)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            FakeNPM.state = {"user": {"email": "me@example.com", "password": "s3cret-Pass"},
                             "certs": [{"id": 7, "domain_names": ["*.nova.example.com", "nova.example.com"]}],
                             # made by an earlier run without a certificate
                             "hosts": [{"id": 1, "domain_names": ["home.nova.example.com"], "certificate_id": 0,
                                        "ssl_forced": False},
                                       {"id": 2, "domain_names": ["other.elsewhere.com"], "certificate_id": 0}]}
            n = load_engine(self.tmp, APPS="homepage npm sonarr", DOMAIN="nova.example.com",
                            CLOUDFLARE_DNS_API_TOKEN="cf-tok", CLOUDFLARE_CREATE_DNS="no")
            n.cmd_secrets()
            n.CATALOG["npm"]["port"] = srv.server_address[1]
            n.wire_npm()
            hosts = {h["domain_names"][0]: h for h in FakeNPM.state["hosts"]}
            self.assertEqual((hosts["home.nova.example.com"]["certificate_id"], hosts["home.nova.example.com"]["ssl_forced"]), (7, True))
            self.assertEqual(hosts["other.elsewhere.com"]["certificate_id"], 0)        # not ours: left alone
            self.assertEqual((hosts["sonarr.nova.example.com"]["certificate_id"], hosts["sonarr.nova.example.com"]["ssl_forced"]), (7, True))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_npm_defaults_to_app_login(self):
        n = load_engine(self.tmp)
        self.assertEqual((n.npm_email(), n.npm_password()), ("me@example.com", "s3cret-Pass"))

    def test_cloudflare_record_create_noop_update(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeCloudflare)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, CLOUDFLARE_DNS_API_TOKEN="cf", CF_API_BASE=f"http://127.0.0.1:{srv.server_address[1]}")
            FakeCloudflare.state = {"records": [], "calls": []}
            self.assertTrue(n.cloudflare_dns_record("nova.netecho.ca", "192.168.1.50"))
            self.assertTrue(n.cloudflare_dns_record("nova.netecho.ca", "192.168.1.50"))   # unchanged: no write
            self.assertTrue(n.cloudflare_dns_record("nova.netecho.ca", "192.168.1.60"))   # server moved
            st = FakeCloudflare.state
            self.assertEqual(st["calls"], ["POST", "PATCH"])
            self.assertEqual(len(st["records"]), 1)
            r = st["records"][0]
            self.assertEqual((r["name"], r["type"], r["content"], r["proxied"]),
                             ("*.nova.netecho.ca", "A", "192.168.1.60", False))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_prowlarr_indexers(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeProwlarr)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, APPS="prowlarr sonarr radarr", NZBGEEK_API_KEY="geekkey",
                            PROWLARR_INDEXERS="sometracker=x nosuchindexer=y")
            n.cmd_secrets()
            FakeProwlarr.state = {"key": n.S.get("PROWLARR_API_KEY"), "indexers": [], "commands": []}
            n.CATALOG["prowlarr"]["port"] = srv.server_address[1]
            a = n.Arr("prowlarr")
            n.wire_prowlarr_indexers(a)
            n.wire_prowlarr_indexers(a)   # re-run: nothing new
            st = FakeProwlarr.state
            self.assertEqual([i["name"] for i in st["indexers"]], ["NZBgeek"])
            geek = st["indexers"][0]
            self.assertEqual({f["name"]: f.get("value") for f in geek["fields"]}["apiKey"], "geekkey")
            self.assertEqual(geek["appProfileId"], 7)
            self.assertTrue(geek["enable"])
            self.assertEqual(st["commands"], ["ApplicationIndexerSync"])
            self.assertTrue(any("doesn't use an API key" in w for w in n.WARNINGS))
            self.assertTrue(any("nosuchindexer" in w for w in n.WARNINGS))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_sonarr_wiring_is_idempotent(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeArr)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            n = load_engine(self.tmp, APPS="sonarr qbittorrent sabnzbd", QBIT_VPN="yes")
            n.cmd_secrets()
            FakeArr.state = {"key": n.S.get("SONARR_API_KEY"), "roots": [], "clients": [],
                             "host": {"id": 1, "authenticationMethod": "none"}}
            n.CATALOG["sonarr"]["port"] = srv.server_address[1]
            n.wire_arr("sonarr")
            n.wire_arr("sonarr")   # second run must not duplicate anything
            st = FakeArr.state
            self.assertEqual([r["path"] for r in st["roots"]], ["/data/media/tv"])
            self.assertEqual(sorted(c["name"] for c in st["clients"]), ["SABnzbd", "qBittorrent"])
            qb = next(c for c in st["clients"] if c["name"] == "qBittorrent")
            fields = {f["name"]: f.get("value") for f in qb["fields"]}
            self.assertEqual(fields["host"], "gluetun")
            self.assertEqual(fields["tvCategory"], "tv")
            self.assertTrue(qb["enable"])
            self.assertEqual(st["host"]["username"], "admin")
            self.assertEqual(st["host"]["authenticationRequired"], "enabled")
            self.assertEqual(n.WARNINGS, [])
        finally:
            srv.shutdown()
            srv.server_close()


class AdoptedDoctorTests(EngineTest):
    def test_apps_started_from_the_old_path_count(self):   # like Sarah's: ~/docker -> /srv/docker
        stack = self.tmp / "srv" / "docker"
        for app in ("plex", "sonarr"):
            (stack / app).mkdir(parents=True)
            (stack / app / "compose.yml").write_text("services: {}\n")
        old = self.tmp / "home" / "sarah" / "docker"
        old.parent.mkdir(parents=True)
        old.symlink_to(stack)
        n = load_engine(self.tmp, STACK_DIR=str(stack))
        ps = f"plex|running|Up 23 hours|{old}/plex\nsonarr|exited|Exited (1)|{stack}/sonarr\n"
        n._run = lambda *a, **kw: (0, ps)
        d = n.Doctor()
        n.doctor_adopted_apps(d)
        texts = [t for _, _, t in d.results]
        self.assertIn("plex: running", texts)
        self.assertTrue(any(t.startswith("sonarr: Exited") for t in texts))
        self.assertFalse(any("no containers" in t for t in texts))


class UsbTests(EngineTest):
    def setup_disks(self, **env):
        byid = self.tmp / "by-id"
        byid.mkdir()
        for name, dev in (("usb-JMicron_Disk1-0:0", "sdb"), ("ata-WDC_WD80EFPX_AAA1", "sdb"),
                          ("ata-ST8000VN004_BBB2", "sdc"), ("ata-ST4000DM004_CCC3", "sdd"),
                          ("ata-WDC_WD80EFPX_AAA1-part1", "sdb1"), ("usb-Stick_Boot-0:0", "sda"),
                          ("ata-WD_Elements_EEE5", "sdf"), ("ata-Seagate_Old_FFF6", "sdg")):
            (byid / name).symlink_to(f"../../{dev}")
        disk = lambda n, tran, size, model, serial, **kw: dict(name=n, path=f"/dev/{n}", type="disk", tran=tran,
                                                               size=size, model=model, serial=serial, **kw)
        part = lambda n, size, **kw: dict(name=n, type="part", size=size, **kw)
        js = {"blockdevices": [
            disk("sda", "usb", 32_000_000_000, "Boot Stick", "S0", children=[part("sda1", 1, mountpoint="/", fstype="ext4")]),
            disk("sdb", "usb", 8_001_563_222_016, "WDC WD80EFPX", "AAA1"),
            disk("sdc", "usb", 8_001_563_222_016, "ST8000VN004", "BBB2",
                 children=[part("sdc1", 8_000_000_000_000, fstype="zfs_member", label="tank")]),
            disk("sdd", "usb", 4_000_787_030_016, "ST4000DM004", "CCC3",
                 children=[part("sdd1", 100_000_000, fstype="vfat", uuid="AB12-CD34"),
                           part("sdd2", 4_000_000_000_000, fstype="ntfs", label="Movies", uuid="0123456789ABCDEF")]),
            disk("sdf", "usb", 5_000_000_000_000, "WD Elements", "EEE5",
                 children=[part("sdf1", 5_000_000_000_000, fstype="exfat", uuid="5E5E-5E5E",
                                mountpoint="/media/abhay/Elements")]),
            disk("sdg", "usb", 2_000_000_000_000, "Seagate Old", "FFF6",
                 children=[part("sdg1", 2_000_000_000_000, fstype="ext4", uuid="1111aaaa-0000-4000-8000-000000000001",
                                mountpoint=str(self.tmp / "disks" / "usb-1111aaaa"))]),
            disk("sde", "sata", 1_000_000_000_000, "Internal", "D4"),
            disk("nvme0n1", "nvme", 500_000_000_000, "Samsung", "E5"),
        ]}
        (self.tmp / "lsblk.json").write_text(json.dumps(js))
        return load_engine(self.tmp, NEBULA_LSBLK_JSON=str(self.tmp / "lsblk.json"), NEBULA_BYID_DIR=str(byid),
                           USB_DISK_ROOT=str(self.tmp / "disks"), **env)

    def test_usb_drives_and_what_is_on_them(self):
        n = self.setup_disks()
        disks = {x["dev"]: x for x in n.usb_disks()}
        self.assertEqual(sorted(disks), ["/dev/sdb", "/dev/sdc", "/dev/sdd", "/dev/sdf", "/dev/sdg"])  # not the boot stick, SATA, NVMe
        self.assertEqual(disks["/dev/sdb"]["id"], "ata-WDC_WD80EFPX_AAA1")        # ata- name preferred, no -part
        self.assertEqual(disks["/dev/sdb"]["state"], "empty")
        self.assertEqual(disks["/dev/sdc"]["state"], "data")                      # a ZFS member: format only
        d = disks["/dev/sdd"]                                                     # the big NTFS partition, not the small one
        self.assertEqual((d["state"], d["fstype"], d["uuid"]), ("keep", "ntfs", "0123456789ABCDEF"))
        self.assertIn("ntfs 'Movies'", d["detail"])
        self.assertEqual(disks["/dev/sdf"]["state"], "mounted")                   # in use elsewhere: left alone
        self.assertEqual(disks["/dev/sdg"]["state"], "keep")                      # mounted by nebula already: fine
        self.assertEqual(n._tb(disks["/dev/sdb"]["size"]), "8.0 TB")

    def test_mountpoint_names(self):
        n = load_engine(self.tmp, USB="yes", USB_DISKS="ext4:1111AAAA-0000 ntfs:0123456789ABCDEF")
        self.assertEqual([x[2] for x in n.usb_config()], ["/mnt/disks/usb-1111aaaa", "/mnt/disks/usb-01234567"])

    def test_doctor_usb(self):
        byuuid = self.tmp / "by-uuid"
        byuuid.mkdir()
        (byuuid / "1111aaaa").touch()
        n = load_engine(self.tmp, USB="yes", USB_DISKS="ext4:1111aaaa ntfs:2222bbbb", USB_BYUUID=str(byuuid),
                        USB_DISK_ROOT=str(self.tmp / "disks"), USB_ROOT=str(self.tmp / "usb"))
        n._run = lambda *a, **k: (0, "SMART overall-health self-assessment test result: FAILED!") if a[0] == "smartctl" else (1, "")
        st = type("S", (), dict(f_bavail=4, f_frsize=1_000_000_000_000, f_blocks=100))()
        d = n.Doctor()
        with mock.patch("os.path.ismount", lambda p: p.endswith("usb-1111aaaa")), mock.patch("os.statvfs", lambda p: st):
            n.doctor_usb(d)
        texts = [f"{lvl}:{t}" for _, lvl, t in d.results]
        self.assertTrue(any(t.startswith("bad:") and "usb-1111aaaa (ext4)" in t and "96% full" in t for t in texts), texts)
        self.assertTrue(any(t.startswith("bad:") and "SMART says the drive is failing" in t for t in texts))
        self.assertTrue(any(t.startswith("bad:") and "usb-2222bbbb" in t and "isn't connected" in t for t in texts))
        self.assertTrue(any(t.startswith("bad:") and "the pool isn't mounted" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
