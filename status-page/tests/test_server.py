"""Tests for server.py argument defaults (stdlib unittest; no AWS access)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


class DefaultsTest(unittest.TestCase):
    def test_default_tf_dir_is_the_lab_example(self):
        args = server.make_parser().parse_args([])
        self.assertEqual(os.path.normpath(args.tf_dir),
                         os.path.normpath(os.path.join(server.HERE, "..", "examples", "lab")))
        self.assertTrue(os.path.isdir(args.tf_dir))


class RedactFlagTest(unittest.TestCase):
    def test_redact_flag(self):
        self.assertIs(server.make_parser().parse_args(["--redact"]).redact, True)
        self.assertIs(server.make_parser().parse_args([]).redact, False)


class ReadinessConfigTest(unittest.TestCase):
    def test_build_config_maps_readiness_outputs(self):
        args = server.make_parser().parse_args(["--tf-dir", "/nonexistent"])
        outs = {"orchestrator_function": "f", "fsx_file_system_id": "fs-0aaaaaaaaaaaaaaaa", "svm_name": "svm1",
                "automation_document": "doc", "dr_subnet_id": "subnet-0aaaaaaaaaaaaaaaa",
                "recovery_instance_profile": "drs-fsxn-recovery", "post_launch_document": "drs-fsxn-PostLaunchTrigger"}
        orig = server.terraform_outputs
        server.terraform_outputs = lambda d: outs
        try:
            cfg, missing = server.build_config(args)
        finally:
            server.terraform_outputs = orig
        self.assertEqual(missing, [])
        self.assertEqual((cfg["drSubnetId"], cfg["recoveryProfile"], cfg["postLaunchDoc"]),
                         ("subnet-0aaaaaaaaaaaaaaaa", "drs-fsxn-recovery", "drs-fsxn-PostLaunchTrigger"))
        self.assertEqual((cfg["drillMaxAgeDays"], cfg["progressStaleHours"], cfg["readinessTtl"]), (30, 2, 300))
        self.assertEqual((cfg["ladderStaleHours"], cfg["verifiedWarnHours"], cfg["backupTestMaxAgeDays"]), (2, 48, 30))

    def test_verified_window_is_clipped_to_half_the_lab_lock(self):
        # #222: the lab's locks last lock_max_hours (3 h); a 48 h window would flag every fresh mark, as in the sweep
        args = server.make_parser().parse_args(["--tf-dir", "/nonexistent"])
        orig = server.terraform_outputs
        server.terraform_outputs = lambda d: {"lock_max_hours": 3}
        try:
            cfg, _ = server.build_config(args)
        finally:
            server.terraform_outputs = orig
        self.assertEqual(cfg["verifiedWarnHours"], 1.5)

    def test_flags_override(self):
        args = server.make_parser().parse_args([
            "--no-terraform", "--dr-subnet", "subnet-x", "--recovery-profile", "p", "--post-launch-doc", "d",
            "--drill-max-age-days", "14", "--progress-stale-hours", "1", "--readiness-ttl", "60",
            "--ladder-stale-hours", "4", "--verified-warn-hours", "1", "--backup-test-max-age-days", "7"])
        cfg, _ = server.build_config(args)
        self.assertEqual((cfg["drSubnetId"], cfg["recoveryProfile"], cfg["postLaunchDoc"]), ("subnet-x", "p", "d"))
        self.assertEqual((cfg["drillMaxAgeDays"], cfg["progressStaleHours"], cfg["readinessTtl"]), (14, 1, 60))
        self.assertEqual((cfg["ladderStaleHours"], cfg["verifiedWarnHours"], cfg["backupTestMaxAgeDays"]), (4, 1, 7))


class BackendsConfigTest(unittest.TestCase):
    def cfg(self, *argv):
        args = server.make_parser().parse_args(["--no-terraform", *argv])
        return server.build_config(args)

    def test_legacy_flags_make_one_backend(self):
        import backends
        cfg, missing = self.cfg("--function", "f", "--fsx-id", "fs-0aaaaaaaaaaaaaaaa", "--svm", "s",
                                "--automation-doc", "d")
        self.assertEqual(missing, [])
        self.assertNotIn("backends", cfg)
        out = backends.resolve_backends(cfg, [])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["function"], "f")

    def test_repeated_backend_flags(self):
        cfg, missing = self.cfg("--backend", "name=a,function=fa,fsx-id=fs-0aaaaaaaaaaaaaaaa,svm=s,prefix=/a/,doc=da",
                                "--backend", "name=b,function=fb,fsx-id=fs-0bbbbbbbbbbbbbbbb,svm=s,prefix=/b,doc=db")
        self.assertEqual(missing, [])
        self.assertEqual([b["name"] for b in cfg["backends"]], ["a", "b"])
        self.assertEqual(cfg["backends"][0]["paramPrefix"], "/a")
        self.assertEqual(cfg["function"], "fa")

    def test_backends_file(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump([{"name": "a", "function": "fa", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "s",
                        "paramPrefix": "/a", "automationDoc": "da"}], fh)
        self.addCleanup(os.unlink, fh.name)
        cfg, missing = self.cfg("--backends-file", fh.name)
        self.assertEqual((missing, [b["name"] for b in cfg["backends"]]), ([], ["a"]))

    def test_missing_field_reported_by_backend_name(self):
        _, missing = self.cfg("--backend", "name=a,function=fa,fsx-id=fs-0aaaaaaaaaaaaaaaa,svm=s,prefix=/a")
        self.assertEqual(missing, ["backend a: automationDoc"])

    def test_discover_flag_off_by_default(self):
        self.assertFalse(self.cfg()[0]["discover"])
        self.assertTrue(self.cfg("--discover")[0]["discover"])
        self.assertEqual(self.cfg("--discovery-prefix", "x")[0]["discoveryPrefix"], "x")


class CacheFleetTest(unittest.TestCase):
    def test_cache_produces_file_systems_for_two_backends(self):
        import collector
        from unittest import mock
        cfg = {"region": "r", "function": "fa", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "s", "paramPrefix": "/a",
               "automationDoc": "da", "discover": False,
               "backends": [{"name": "a", "function": "fa", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "s",
                             "paramPrefix": "/a", "automationDoc": "da"},
                            {"name": "b", "function": "fb", "fsxId": "fs-0bbbbbbbbbbbbbbbb", "svm": "s",
                             "paramPrefix": "/b", "automationDoc": "db"}]}
        seen = []

        def fetch_raw(cli, c, now=None, readiness=None, shared=None):
            seen.append((cli.function, c["fsxId"]))
            return {"fileSystem": {"FileSystemId": c["fsxId"]}, "volumes": []}
        with mock.patch.object(collector, "fetch_raw", fetch_raw), \
                mock.patch.object(collector, "fetch_shared", lambda *a, **k: {"errors": []}):
            status = server.Cache(cfg, 0).get()
        self.assertEqual(len(status["fileSystems"]), 2)
        self.assertEqual(sorted(seen), [("fa", "fs-0aaaaaaaaaaaaaaaa"), ("fb", "fs-0bbbbbbbbbbbbbbbb")])


class ClientGoneTest(unittest.TestCase):
    """#103: a browser that drops a slow /api/status request must not produce tracebacks or a second write."""

    def test_dropped_connection_is_one_quiet_line(self):
        import contextlib
        import io
        import socket
        import struct
        import threading
        import time
        from http.server import ThreadingHTTPServer

        class SlowCache:
            def get(self):
                time.sleep(0.4)
                return {"blob": "x" * 4_000_000}  # large enough that writing to a closed socket fails

        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(SlowCache()))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                c = socket.create_connection(srv.server_address)
                c.sendall(b"GET /api/status HTTP/1.1\r\nHost: x\r\n\r\n")
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # RST on close
                c.close()
                time.sleep(1.5)
                ok = __import__("urllib.request").request.urlopen(
                    f"http://127.0.0.1:{srv.server_address[1]}/api/status", timeout=10)
                self.assertEqual(ok.status, 200)  # the server keeps serving
        finally:
            srv.shutdown()
            srv.server_close()
        out = err.getvalue()
        self.assertNotIn("Traceback", out)
        self.assertNotIn("BrokenPipeError", out)
        self.assertIn("client went away", out)

if __name__ == "__main__":
    unittest.main()
