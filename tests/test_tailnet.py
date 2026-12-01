"""tailnet.py: edits stay inside the nebula sections, refusals, and the save flow (fake API)."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("tailnet", ROOT / "tailnet.py")
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)

POLICY = """// my policy – my comments stay
{
	"groups": {
		"group:admins": ["me@example.com"],
		// nebula:begin friends
		"group:abhay": ["abhay@example.com"],
		// nebula:end friends
	},
	"hosts": {"nova": "100.86.28.69"},
	"autoApprovers": {
		"routes": {
			// nebula:begin routes
			"192.168.20.0/24": ["group:abhay"],
			// nebula:end routes
		},
	},
	"grants": [
		{"src": ["group:admins"], "dst": ["*"], "ip": ["*"]},   // me: everything
		// nebula:begin access
		// ---- abhay
		{"src": ["group:abhay"], "dst": ["192.168.20.0/24"], "ip": ["*"]},
		// nebula:end access
	],
	"tests": [
		// nebula:begin tests
		// ---- abhay
		{"src": "abhay@example.com", "accept": ["192.168.20.1:443"]},
		// nebula:end tests
	],
}
"""


class FakeTS:
    def __init__(self, text):
        self.text, self.etag, self.saved, self.validated = text, "v1", [], []

    def policy(self):
        return self.text, self.etag

    def validate(self, text):
        self.validated.append(text)

    def save(self, text, etag):
        if etag != self.etag:
            raise t.Refuse("changed meanwhile")
        self.saved.append(text)
        self.text, self.etag = text, "v2"

    def users(self):
        return [{"loginName": "me@example.com"}]


class Tailnet(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        t.BACKUPS = self.tmp / "backups"

    def add(self, ts, name="alex", email="alex@example.com", subnet="192.168.2.0/24", dry=False):
        return t.cmd_add_friend(ts, name, email, subnet, True, dry, True)

    def test_hujson(self):
        self.assertEqual(t.parse('{"a": "http://x//y", /* c */ "b": [1,2,], // end\n}'),
                         {"a": "http://x//y", "b": [1, 2]})

    def test_add_friend_only_touches_nebula_sections(self):
        ts = FakeTS(POLICY)
        self.add(ts)
        new = ts.saved[0]
        self.assertIn("// my policy – my comments stay", new)
        self.assertIn('"group:admins"], "dst": ["*"], "ip": ["*"]},   // me: everything', new)
        pol = t.parse(new)
        self.assertEqual(pol["groups"]["group:alex"], ["alex@example.com"])
        self.assertEqual(pol["autoApprovers"]["routes"]["192.168.2.0/24"], ["group:alex"])
        self.assertIn({"src": ["group:alex"], "dst": ["192.168.2.0/24"], "ip": ["*"]}, pol["grants"])
        self.assertIn({"src": ["group:alex"], "dst": ["nova", "192.168.1.2"], "ip": ["tcp:8000"]}, pol["grants"])
        alex = next(x for x in pol["tests"] if x["src"] == "alex@example.com")
        self.assertIn("192.168.2.1:443", alex["accept"])
        self.assertNotIn("alex@example.com:22", alex["accept"])   # not joined yet: no devices to test
        self.assertIn("192.168.20.1:443", alex["deny"])       # not abhay's network
        self.assertIn("me@example.com:22", alex["deny"])       # not my devices
        mine = next(x for x in pol["tests"] if x["src"] == "me@example.com")
        self.assertIn("192.168.2.1:443", mine["accept"])       # I reach his network
        self.assertEqual(ts.validated, [new])                  # validated before saving
        self.assertEqual(len(list(t.BACKUPS.iterdir())), 1)    # previous version kept

    def test_device_tests_once_joined(self):
        ts = FakeTS(POLICY)
        self.add(ts)
        ts.users = lambda: [{"loginName": "me@example.com"}, {"loginName": "alex@example.com"}]
        self.add(ts)
        alex = next(x for x in t.parse(ts.text)["tests"] if x["src"] == "alex@example.com")
        self.assertIn("alex@example.com:22", alex["accept"])

    def test_temporary_ssh_to_nova(self):
        ts = FakeTS(POLICY)
        t.cmd_add_friend(ts, "alex", "alex@example.com", "192.168.2.0/24", True, False, True, setup_ssh=True)
        self.assertIn({"src": ["group:alex"], "dst": ["nova"], "ip": ["tcp:22"]}, t.parse(ts.text)["grants"])
        self.add(ts)                                            # again without it: gone
        self.assertNotIn({"src": ["group:alex"], "dst": ["nova"], "ip": ["tcp:22"]}, t.parse(ts.text)["grants"])
        alex = next(x for x in t.parse(ts.text)["tests"] if x["src"] == "alex@example.com")
        self.assertIn("100.86.28.69:22", alex["deny"])

    def test_running_twice_changes_nothing(self):
        ts = FakeTS(POLICY)
        self.add(ts)
        ts.saved.clear()
        self.add(ts)
        self.assertEqual(ts.saved, [])

    def test_remove_friend(self):
        ts = FakeTS(POLICY)
        t.cmd_remove_friend(ts, "abhay", False, True)
        pol = t.parse(ts.saved[0])
        self.assertNotIn("group:abhay", pol["groups"])
        self.assertEqual(pol["autoApprovers"]["routes"], {})
        self.assertEqual(pol["tests"], [])
        self.assertEqual(len(pol["grants"]), 1)

    def test_dry_run_saves_nothing(self):
        ts = FakeTS(POLICY)
        self.add(ts, dry=True)
        self.assertEqual(ts.saved, [])
        self.assertEqual(len(ts.validated), 1)

    def test_refuses_a_network_that_clashes(self):
        for subnet in ("192.168.1.0/24", "192.168.20.0/25"):     # my home; abhay's
            with self.assertRaises(t.Refuse):
                self.add(FakeTS(POLICY), subnet=subnet)
        with self.assertRaises(t.Refuse):
            self.add(FakeTS(POLICY), subnet="8.8.8.0/24")        # not a home network

    def test_refuses_broken_markers(self):
        with self.assertRaises(t.Refuse):
            self.add(FakeTS(POLICY.replace("// nebula:end routes", "")))
        with self.assertRaises(t.Refuse):
            self.add(FakeTS(POLICY.replace("// nebula:begin tests", "// nebula:begin tests\n// nebula:begin tests")))

    def test_refuses_changes_outside_sections(self):
        new = POLICY.replace('"dst": ["*"]', '"dst": ["192.168.1.0/24"]')
        with self.assertRaises(t.Refuse):
            t.only_sections_changed(POLICY, new)

    def test_nova_ssh_for_a_restore(self):
        ts = FakeTS(POLICY)
        self.add(ts, name="abhay", email="abhay@example.com", subnet="192.168.20.0/24")   # nova access as usual
        t.cmd_nova_ssh(ts, "192.168.20.4", "on", True)       # the new server on abhay's network
        ssh = {"src": ["group:abhay"], "dst": ["nova"], "ip": ["tcp:22"]}
        self.assertIn(ssh, t.parse(ts.text)["grants"])
        self.assertIn({"src": ["group:abhay"], "dst": ["nova", "192.168.1.2"], "ip": ["tcp:8000"]}, t.parse(ts.text)["grants"])
        t.cmd_nova_ssh(ts, "192.168.20.4", "off", True)
        self.assertNotIn(ssh, t.parse(ts.text)["grants"])
        self.assertEqual(t.friends_in(ts.text)["abhay"]["subnets"], ["192.168.20.0/24"])   # nothing else changed
        with self.assertRaises(t.Refuse):
            t.cmd_nova_ssh(ts, "192.168.1.50", "on", True)    # my own network: not a friend's

    def test_policy_changed_meanwhile(self):
        ts = FakeTS(POLICY)
        real_policy = ts.policy
        ts.policy = lambda: (real_policy()[0], "stale")
        with self.assertRaises(t.Refuse):
            self.add(ts)
        self.assertEqual(ts.saved, [])


if __name__ == "__main__":
    unittest.main()
