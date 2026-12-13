import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
PORT = 18778
TOKEN = "test-token"


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = pathlib.Path(cls.tmp.name)
        meta = {
            "generated": "test",
            "count": 1,
            "cats": [],
            "apps": [{
                "name": "Fake", "display": "Fake", "path": "/Applications/Fake.app",
                "cat": "other", "catName": "其他", "desc": "测试", "tags": [],
                "lv": 4, "icon": "",
            }],
        }
        (data / "appmeta.json").write_text(json.dumps(meta), encoding="utf-8")
        (data / "groups.json").write_text(
            json.dumps({"groups": [{"id": "g1", "name": "测试", "icon": "📁",
                                     "apps": ["/Applications/Fake.app"]}],
                        "hidden": []}),
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "LAUNCHPAD_DATA": str(data),
            "LAUNCHPAD_PORT": str(PORT),
            "LAUNCHBLOOM_TOKEN": TOKEN,
        }
        cls.proc = subprocess.Popen(
            [sys.executable, "server.py"], cwd=ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        for _ in range(50):
            try:
                if cls.request("/api/ping", token=True)[1].get("ready"):
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not become ready")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=5)
        cls.tmp.cleanup()

    @classmethod
    def request(cls, path, body=None, token=False, headers=None, raw=False):
        data = None
        req_headers = dict(headers or {})
        if token:
            req_headers["X-LaunchBloom-Token"] = TOKEN
        if body is not None:
            data = body if raw else json.dumps(body).encode()
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}", data=data,
            headers=req_headers, method="POST" if body is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_ping_identity(self):
        status, body = self.request("/api/ping", token=True)
        self.assertEqual(status, 200)
        self.assertEqual(body["app"], "LaunchBloom")
        self.assertTrue(body["ready"])

    def test_api_requires_token(self):
        status, _ = self.request("/api/apps")
        self.assertEqual(status, 403)

    def test_cross_site_simple_post_rejected(self):
        status, _ = self.request(
            "/api/settings", body=b'{"theme":"dark"}', raw=True,
            headers={"Content-Type": "text/plain", "Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)

    def test_settings_validation_and_btn_icons_only(self):
        status, body = self.request(
            "/api/settings",
            body={"btnIconsOnly": True, "fontSize": 99, "theme": "bogus"},
            token=True,
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["settings"]["btnIconsOnly"])
        self.assertEqual(body["settings"]["fontSize"], 20)
        self.assertNotEqual(body["settings"]["theme"], "bogus")

    def test_groups_schema_validation(self):
        status, _ = self.request(
            "/api/groups", body={"groups": [{"id": "x", "apps": "bad"}]}, token=True
        )
        self.assertEqual(status, 400)

    def test_update_not_configured_by_default(self):
        status, body = self.request("/api/update", token=True)
        self.assertEqual(status, 200)
        self.assertFalse(body["configured"])


if __name__ == "__main__":
    unittest.main()
