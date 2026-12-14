"""Tests for lambda_handler.py (stdlib unittest; no AWS access, fake values only)."""

import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import lambda_handler as lh  # noqa: E402

KEY = b"test-key-not-real"
FAKE_IP = "10.20.30.40"
FAKE_ID = "i-0123456789abcdef0"


def fake_status():
    return {"generatedAt": "2026-01-01T00:00:00Z", "source": "live",
            "servers": [{"name": "web", "ip": FAKE_IP, "instanceId": FAKE_ID, "count": 3}]}


def event(path, method="GET", query=""):
    return {"rawPath": path, "rawQueryString": query, "headers": {},
            "requestContext": {"http": {"method": method, "path": path}}, "isBase64Encoded": False}


class HandlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.web = self.tmp.name
        for name, body in {"index.html": "<html>hi</html>", "app.js": "var a=1;",
                           "demo.js": "var d=1;", "summary.js": "var s=1;",
                           "drives.js": "var r=1;", "topology.js": "var t=1;", "diagram.js": "var g=1;", "panel.js": "var p=1;", "style.css": "body{}"}.items():
            with open(os.path.join(self.web, name), "w") as f:
                f.write(body)
        with open(os.path.join(os.path.dirname(self.web), "secret"), "w") as f:
            f.write("TOPSECRET")
        self.calls = 0
        self.now = [1000.0]

    def produce(self):
        self.calls += 1
        return fake_status()

    def handler(self, produce=None, **kw):
        return lh.make_handler(produce or self.produce, KEY, self.web, clock=lambda: self.now[0], **kw)


class ApiTest(HandlerCase):
    def test_api_status_is_redacted(self):
        resp = self.handler()(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 200)
        self.assertNotIn(FAKE_IP, resp["body"])
        self.assertNotIn(FAKE_ID, resp["body"])
        self.assertEqual(json.loads(resp["body"])["servers"][0]["count"], 3)

    def test_source_errors_are_logged_but_not_served(self):
        def produce():
            return dict(fake_status(), errors=["fileSystem: AccessDenied for role xyz"])
        with self.assertLogs("status-page", level="WARNING") as cm:
            resp = self.handler(produce)(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 200)
        self.assertTrue(any("fileSystem" in line for line in cm.output))
        self.assertNotIn("xyz", resp["body"])
        self.assertNotIn("AccessDenied", resp["body"])
        self.assertEqual(json.loads(resp["body"])["errors"], ["fileSystem: unavailable"])

    def test_logged_error_entries_are_truncated(self):
        def produce():
            return dict(fake_status(), errors=["ontap: " + "x" * 1000])
        with self.assertLogs("status-page", level="WARNING") as cm:
            self.handler(produce)(event("/api/status"), None)
        self.assertLess(len(cm.records[0].getMessage()), 330)

    def test_module_logger_emits_info_access_lines(self):
        self.assertEqual(lh.log.level, logging.INFO)
        with self.assertLogs("status-page", level="INFO") as cm:
            self.handler()(event("/api/status", query="token=abc"), None)
        info = [r.getMessage() for r in cm.records if r.levelname == "INFO"]
        self.assertEqual(info, ["GET api -> 200"])

    def test_api_status_200_json_content_type(self):
        resp = self.handler()(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 200)
        self.assertEqual(resp["headers"]["Content-Type"], "application/json")
        self.assertIs(resp["isBase64Encoded"], False)

    def test_cached_within_ttl(self):
        h = self.handler(ttl=30)
        h(event("/api/status"), None)
        self.now[0] += 10
        h(event("/api/status"), None)
        self.assertEqual(self.calls, 1)
        self.now[0] += 31
        h(event("/api/status"), None)
        self.assertEqual(self.calls, 2)

    def test_produce_failure_returns_502_without_detail(self):
        def boom():
            raise RuntimeError("secret detail 10.9.9.9")
        resp = self.handler(boom)(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 502)
        self.assertEqual(json.loads(resp["body"]), {"error": "status collection failed"})
        self.assertNotIn("secret detail", resp["body"])

    def test_empty_key_rejected_at_construction(self):
        for bad in (b"", "text-key", None, bytearray(b"x")):
            with self.assertRaises(ValueError):
                lh.make_handler(self.produce, bad, self.web)

    def test_redaction_failure_returns_502_not_unredacted_data(self):
        def bad_redact(status, key):
            raise RuntimeError("redact broke")
        resp = self.handler(redact_fn=bad_redact)(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 502)
        self.assertEqual(json.loads(resp["body"]), {"error": "status collection failed"})
        self.assertNotIn(FAKE_IP, resp["body"])
        self.assertNotIn(FAKE_ID, resp["body"])
        self.assertNotIn("servers", resp["body"])

    def test_errors_reduced_to_source_names(self):
        def produce():
            st = fake_status()
            st["errors"] = ["ssm: AccessDenied for role fake-role-xyz at /fake/path/param",
                            "ontap: GET /api/fake failed: 500 boom", "bare text fake-role-xyz"]
            return st
        body = self.handler(produce)(event("/api/status"), None)["body"]
        self.assertNotIn("fake-role-xyz", body)
        self.assertNotIn("/fake/path", body)
        self.assertNotIn("boom", body)
        self.assertEqual(json.loads(body)["errors"], ["ssm: unavailable", "ontap: unavailable", "unavailable"])

    def test_empty_errors_stay_empty_list(self):
        def produce():
            st = fake_status()
            st["errors"] = []
            return st
        self.assertEqual(json.loads(self.handler(produce)(event("/api/status"), None)["body"])["errors"], [])

    def test_query_string_ignored_for_routing(self):
        resp = self.handler()(event("/api/status", query="x=1"), None)
        self.assertEqual(resp["statusCode"], 200)


class RealWebDirTest(unittest.TestCase):
    """The page the Lambda serves must be able to load: every script and stylesheet index.html references has to be served."""

    WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")

    def test_every_asset_index_html_references_is_served(self):
        with open(os.path.join(self.WEB, "index.html"), encoding="utf-8") as f:
            html = f.read()
        refs = re.findall(r'<script[^>]+src="([^"?#]+)', html) + re.findall(r'<link[^>]+rel="stylesheet"[^>]+href="([^"?#]+)', html)
        self.assertGreaterEqual(len(refs), 5, refs)  # style.css and the four scripts today
        h = lh.make_handler(fake_status, KEY, self.WEB, clock=lambda: 1000.0)
        for ref in refs:
            self.assertEqual(h(event("/" + ref), None)["statusCode"], 200, ref)


class StaticTest(HandlerCase):
    def test_serves_index_at_root(self):
        for path in ("/", "/index.html"):
            resp = self.handler()(event(path), None)
            self.assertEqual(resp["statusCode"], 200)
            self.assertIn("<html>hi</html>", resp["body"])
            self.assertTrue(resp["headers"]["Content-Type"].startswith("text/html"))

    def test_content_types(self):
        h = self.handler()
        self.assertTrue(h(event("/app.js"), None)["headers"]["Content-Type"].startswith("text/javascript"))
        self.assertTrue(h(event("/demo.js"), None)["headers"]["Content-Type"].startswith("text/javascript"))
        self.assertTrue(h(event("/style.css"), None)["headers"]["Content-Type"].startswith("text/css"))

    def test_only_the_known_files_are_served(self):
        for name in ("foo.json", "notes.txt", "logo.png"):
            with open(os.path.join(self.web, name), "w") as f:
                f.write("stray")
        h = self.handler()
        for path in ("/foo.json", "/notes.txt", "/logo.png"):
            self.assertEqual(h(event(path), None)["statusCode"], 404, path)
        for path in ("/", "/index.html", "/app.js", "/demo.js", "/summary.js", "/drives.js", "/topology.js", "/diagram.js", "/panel.js", "/style.css"):
            self.assertEqual(h(event(path), None)["statusCode"], 200, path)

    def test_symlinked_allowlisted_file_404(self):
        os.remove(os.path.join(self.web, "app.js"))
        try:
            os.symlink(os.path.join(os.path.dirname(self.web), "secret"), os.path.join(self.web, "app.js"))
        except OSError as e:  # #328: Windows without the symlink right; the Lambda runs on Linux, where it is tested
            self.skipTest(f"cannot create a symlink here: {e}")
        resp = self.handler()(event("/app.js"), None)
        self.assertEqual(resp["statusCode"], 404)
        self.assertNotIn("TOPSECRET", resp["body"])

    def test_unknown_path_404(self):
        self.assertEqual(self.handler()(event("/nope"), None)["statusCode"], 404)
        self.assertEqual(self.handler()(event("/api/other"), None)["statusCode"], 404)

    def test_path_traversal_404(self):
        for path in ("/../secret", "/%2e%2e/secret", "//etc/passwd", "/web/../../x",
                     "/..\\secret", "/index.html%00", "/%2fetc/passwd", "/app.js/../secret"):
            resp = self.handler()(event(path), None)
            self.assertEqual(resp["statusCode"], 404, path)
            self.assertNotIn("TOPSECRET", resp["body"])

    def test_subdirectory_and_non_files_not_served(self):
        os.mkdir(os.path.join(self.web, "sub"))
        self.assertEqual(self.handler()(event("/sub"), None)["statusCode"], 404)

    def test_allowlisted_file_added_after_construction_is_served(self):
        os.remove(os.path.join(self.web, "demo.js"))
        h = self.handler()
        self.assertEqual(h(event("/demo.js"), None)["statusCode"], 404)
        with open(os.path.join(self.web, "demo.js"), "w") as f:
            f.write("x")
        self.assertEqual(h(event("/demo.js"), None)["statusCode"], 200)


class MethodAndHeaderTest(HandlerCase):
    def test_post_405(self):
        resp = self.handler()(event("/api/status", method="POST"), None)
        self.assertEqual(resp["statusCode"], 405)
        self.assertEqual(resp["headers"]["Allow"], "GET, HEAD")
        self.assertEqual(self.calls, 0)

    def test_head_has_no_body(self):
        for path in ("/api/status", "/"):
            resp = self.handler()(event(path, method="HEAD"), None)
            self.assertEqual(resp["statusCode"], 200)
            self.assertEqual(resp["body"], "")

    def test_headers_no_store_and_nosniff(self):
        h = self.handler()
        for ev in (event("/api/status"), event("/"), event("/nope"), event("/", method="PUT")):
            resp = h(ev, None)
            self.assertEqual(resp["headers"]["Cache-Control"], "no-store")
            self.assertEqual(resp["headers"]["X-Content-Type-Options"], "nosniff")

    def test_no_cors_header(self):
        h = self.handler()
        for ev in (event("/api/status"), event("/"), event("/nope"), event("/", method="OPTIONS")):
            keys = [k.lower() for k in h(ev, None)["headers"]]
            self.assertFalse([k for k in keys if k.startswith("access-control-")])

    def test_logs_do_not_include_body_or_query(self):
        with mock.patch("builtins.print") as pr, self.assertLogs("status-page", level="DEBUG") as cm:
            self.handler()(event("/api/status", query="token=SEKRET"), None)
        text = " ".join(cm.output) + str(pr.call_args_list)
        self.assertNotIn("SEKRET", text)
        self.assertNotIn("servers", text)


class LambdaEntryTest(unittest.TestCase):
    ENV = {"STATUS_CONFIG": json.dumps({"region": "xx-test-1", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "svm1",
                                        "paramPrefix": "/p/", "automationDoc": "doc",
                                        "securityGroups": {"isolated": ["sg-1"], "drill": [], "prod": []}}),
           "STATUS_ONTAP_SECRET_ARN": "arn:fake"}

    def setUp(self):
        lh._HANDLER = None
        self.addCleanup(setattr, lh, "_HANDLER", None)

    def test_key_derived_from_secret_when_no_override(self):
        cli = mock.Mock()
        cli.secret_bytes.return_value = b"fake-secret"
        with mock.patch.dict(os.environ, self.ENV, clear=True), \
                mock.patch.object(lh, "BotoCli", return_value=cli), \
                mock.patch.object(lh, "make_handler", return_value=lambda e, c: {"statusCode": 200}) as mh:
            lh.lambda_handler(event("/"), None)
            lh.lambda_handler(event("/"), None)
        self.assertEqual(mh.call_count, 1)  # built once, reused
        self.assertEqual(mh.call_args.args[1], hashlib.sha256(b"fake-secret").digest())

    def _produce(self, env, discovery):
        """Run the hosted produce() with a fake discovery result; returns (status, cli.for_backend calls)."""
        seen = []
        cli = mock.Mock()
        cli.for_backend.side_effect = lambda host, arn: seen.append((host, arn)) or mock.Mock()
        cli.secret_bytes.return_value = b"k"

        def fetch_raw(c, cfg, now=None, readiness=None, shared=None):
            return {"fileSystem": {"FileSystemId": cfg["fsxId"]}, "volumes": []}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(lh, "BotoCli", return_value=cli), \
                mock.patch.object(lh.backends_mod, "discover", return_value=discovery), \
                mock.patch.object(lh.collector, "fetch_raw", side_effect=fetch_raw), \
                mock.patch.object(lh.collector, "fetch_shared", return_value={"errors": []}), \
                mock.patch.object(lh, "make_handler") as mh:
            lh.lambda_handler(event("/"), None)
            return mh.call_args.args[0](), seen

    def test_discover_false_is_one_file_system(self):
        cfg = dict(json.loads(self.ENV["STATUS_CONFIG"]), discover=False)
        status, _ = self._produce(dict(self.ENV, STATUS_CONFIG=json.dumps(cfg)), ([], []))
        self.assertEqual(len(status["fileSystems"]), 1)

    def test_discovered_backend_adds_a_file_system(self):
        extra = {"name": "drs-fsxn-b", "function": "drs-fsxn-b", "fsxId": "fs-0bbbbbbbbbbbbbbbb", "svm": "s",
                 "paramPrefix": "/b", "automationDoc": "d", "ontapHost": "10.0.0.2", "secretArn": "arn:fake-b"}
        status, seen = self._produce(self.ENV, ([extra], []))
        self.assertEqual(len(status["fileSystems"]), 2)
        self.assertEqual(seen, [("10.0.0.2", "arn:fake-b")])

    def test_primary_backend_is_named_by_the_config(self):
        cfg = dict(json.loads(self.ENV["STATUS_CONFIG"]), backendName="drs-fsxn-main")
        status, _ = self._produce(dict(self.ENV, STATUS_CONFIG=json.dumps(cfg)), ([], []))
        self.assertEqual(status["fileSystems"][0]["backend"], "drs-fsxn-main")
        self.assertEqual(status["hosts"], [])

    def test_explicit_backends_list_from_the_config(self):
        # #125 phase 2: the module renders every file system of the registry; the first is the primary (env secret)
        cfg = dict(json.loads(self.ENV["STATUS_CONFIG"]), discover=False, backends=[
            {"name": "default", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "svm1", "paramPrefix": "/p",
             "diskPrefix": "/p", "automationDoc": "doc", "ontapHost": "10.0.0.1", "secretArn": "arn:fake"},
            {"name": "fs2", "fsxId": "fs-0bbbbbbbbbbbbbbbb", "svm": "svm2", "paramPrefix": "/p-fs2",
             "diskPrefix": "/p", "automationDoc": "doc", "ontapHost": "10.0.0.2", "secretArn": "arn:fake-b"}])
        status, seen = self._produce(dict(self.ENV, STATUS_CONFIG=json.dumps(cfg)), ([], []))
        self.assertEqual([f["backend"] for f in status["fileSystems"]], ["default", "fs2"])
        self.assertEqual(seen, [("10.0.0.2", "arn:fake-b")])

    def test_discovered_backend_without_host_or_secret_is_an_error_and_skipped(self):
        extra = {"name": "drs-fsxn-b", "function": "drs-fsxn-b", "fsxId": "fs-0bbbbbbbbbbbbbbbb", "svm": "s",
                 "paramPrefix": "/b", "automationDoc": "d"}
        status, seen = self._produce(self.ENV, ([extra], []))
        self.assertEqual(len(status["fileSystems"]), 1)
        self.assertEqual(seen, [])
        self.assertTrue(any("drs-fsxn-b" in e for e in status["errors"]))

    def test_readiness_config_and_fetcher_passed_to_collector(self):
        cfg_env = json.loads(self.ENV["STATUS_CONFIG"])
        cfg_env.update(drSubnetId="subnet-0aaaaaaaaaaaaaaaa", recoveryProfile="prof", postLaunchDoc="doc-pl",
                       drillMaxAgeDays=14, progressStaleHours=1, readinessTtl=60,
                       ladderStaleHours=4, verifiedWarnHours=1, backupTestMaxAgeDays=7)
        env = dict(self.ENV, STATUS_CONFIG=json.dumps(cfg_env), REDACTION_KEY="k")
        seen = {}

        def fetch_raw(cli, cfg, now=None, readiness=None, shared=None):
            seen.update(cfg=cfg, readiness=readiness)
            return {}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(lh, "BotoCli", return_value=mock.Mock()), \
                mock.patch.object(lh.collector, "fetch_raw", side_effect=fetch_raw), \
                mock.patch.object(lh.collector, "fetch_shared", return_value={"errors": []}), \
                mock.patch.object(lh.collector, "build_status", return_value={"hosts": []}), \
                mock.patch.object(lh, "make_handler") as mh:
            lh.lambda_handler(event("/"), None)
            mh.call_args.args[0]()  # produce()
        cfg = seen["cfg"]
        self.assertEqual((cfg["drSubnetId"], cfg["recoveryProfile"], cfg["postLaunchDoc"]),
                         ("subnet-0aaaaaaaaaaaaaaaa", "prof", "doc-pl"))
        self.assertEqual((cfg["drillMaxAgeDays"], cfg["progressStaleHours"]), (14, 1))
        self.assertEqual((cfg["ladderStaleHours"], cfg["verifiedWarnHours"], cfg["backupTestMaxAgeDays"]), (4, 1, 7))
        self.assertIs(cfg["hideFreeText"], True)  # #324: the hosted page never serves free text
        self.assertIsInstance(seen["readiness"], lh.collector.ReadinessFetcher)
        self.assertEqual(seen["readiness"]._ttl, 60)

    def test_readiness_launch_template_id_redacted_in_body(self):
        lt = "lt-" + "0a1b2c3d" + "4e5f60718"  # built from fragments: no scannable literal in this file
        status = {"hosts": [{"readiness": {"checks": [{"id": "launchTemplate", "text": f"template {lt}"}]}}]}
        h = lh.make_handler(lambda: status, KEY, tempfile.mkdtemp())
        body = h(event("/api/status"), None)["body"]
        self.assertNotIn(lt, body)
        self.assertIn("lt-", body)

    def test_redaction_key_env_overrides(self):
        env = dict(self.ENV, REDACTION_KEY="override")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(lh, "BotoCli", return_value=mock.Mock()), \
                mock.patch.object(lh, "make_handler", return_value=lambda e, c: {"statusCode": 200}) as mh:
            lh.lambda_handler(event("/"), None)
        self.assertEqual(mh.call_args.args[1], b"override")

    def test_build_failure_returns_generic_502_and_retries(self):
        with mock.patch.dict(os.environ, {}, clear=True):  # no STATUS_CONFIG
            resp = lh.lambda_handler(event("/"), None)
        self.assertEqual(resp["statusCode"], 502)
        self.assertEqual(json.loads(resp["body"]), {"error": "status collection failed"})
        self.assertIsNone(lh._HANDLER)

    def test_produce_wires_fetch_and_build(self):
        cli = mock.Mock()
        cli.secret_bytes.return_value = b"s"
        with mock.patch.dict(os.environ, self.ENV, clear=True), \
                mock.patch.object(lh, "BotoCli", return_value=cli), \
                mock.patch.object(lh.collector, "fetch_raw", return_value={"raw": 1}) as fr, \
                mock.patch.object(lh.collector, "build_status", return_value=fake_status()) as bs:
            resp = lh.lambda_handler(event("/api/status"), None)
        self.assertEqual(resp["statusCode"], 200)
        cfg = fr.call_args.args[1]
        self.assertEqual(cfg["paramPrefix"], "/p")
        self.assertEqual(cfg["region"], "xx-test-1")
        bs.assert_called_once()


if __name__ == "__main__":
    unittest.main()
