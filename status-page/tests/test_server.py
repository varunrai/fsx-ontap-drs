"""Tests for server.py argument defaults (stdlib unittest; no AWS access)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


def with_region(cls):
    """Run a test class with AWS_REGION set: build_config has no built-in Region, so these tests (which are about
    other settings) must not depend on the Region of whoever runs them."""
    orig_set_up = cls.setUp if "setUp" in cls.__dict__ else None

    def set_up(self):
        patcher = mock.patch.dict(os.environ, {"AWS_REGION": "us-east-1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        if orig_set_up:
            orig_set_up(self)
    cls.setUp = set_up
    return cls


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


class RegionTest(unittest.TestCase):
    """There is no built-in Region: --region, the Terraform output, AWS_REGION, AWS_DEFAULT_REGION, else missing."""

    def build(self, argv=(), outs=None, env=None):
        args = server.make_parser().parse_args(["--tf-dir", "/nonexistent", *argv])
        with mock.patch.dict(os.environ, env or {}, clear=True), \
                mock.patch.object(server, "terraform_outputs", lambda d: outs or {}):
            return server.build_config(args)

    def test_no_region_anywhere_is_reported_missing_and_never_guessed(self):
        cfg, missing = self.build()
        self.assertIsNone(cfg["region"])
        self.assertEqual(missing[0], "region")
        self.assertNotIn("southeast", repr(cfg))

    def test_missing_region_is_reported_with_the_other_missing_values(self):
        _, missing = self.build(argv=["--no-terraform"])
        self.assertEqual(missing, ["region", "function", "fsxId", "svm", "automationDoc"])

    def test_precedence(self):
        env = {"AWS_REGION": "eu-west-1", "AWS_DEFAULT_REGION": "eu-central-1"}
        self.assertEqual(self.build(["--region", "us-west-2"], {"region": "ap-south-1"}, env)[0]["region"], "us-west-2")
        self.assertEqual(self.build([], {"region": "ap-south-1"}, env)[0]["region"], "ap-south-1")
        self.assertEqual(self.build([], {}, env)[0]["region"], "eu-west-1")
        self.assertEqual(self.build([], {}, {"AWS_DEFAULT_REGION": "eu-central-1"})[0]["region"], "eu-central-1")

    def test_a_region_clears_the_missing_entry(self):
        _, missing = self.build(["--region", "us-west-2"])
        self.assertNotIn("region", missing)

    def test_main_stops_with_the_region_hint(self):
        argv = ["server.py", "--tf-dir", "/nonexistent", "--no-browser"]
        with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(server, "terraform_outputs", lambda d: {}):
            with self.assertRaises(SystemExit) as stop:
                server.main()
        self.assertIn("no default Region", str(stop.exception))
        self.assertIn("--region", str(stop.exception))


@with_region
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


@with_region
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


@with_region
class RegistryConfigTest(unittest.TestCase):
    """#125 phase 3: one orchestrator with several file systems (Terraform output backends)."""
    OUTS = {"orchestrator_function": "drs-fsxn-orchestrator", "param_prefix": "/drs-fsxn",
            "fsx_file_system_id": "fs-0aaaaaaaaaaaaaaaa", "svm_name": "svm1", "automation_document": "doc",
            "isolated_security_group_id": "sg-0aaaaaaaaaaaaaaaa", "recovery_instance_profile": "drs-fsxn-recovery",
            "post_launch_document": "drs-fsxn-PostLaunchTrigger", "dr_subnet_id": "subnet-0aaaaaaaaaaaaaaaa",
            "backends": {"secondary": {"param_prefix": "/drs-fsxn-secondary", "file_system_id": "fs-0bbbbbbbbbbbbbbbb",
                                       "svm_name": "svm2"},
                         "default": {"param_prefix": "/drs-fsxn", "file_system_id": "fs-0aaaaaaaaaaaaaaaa",
                                     "svm_name": "svm1"}}}

    def cfg(self, outs, *argv):
        args = server.make_parser().parse_args(["--tf-dir", "/nonexistent", *argv])
        orig = server.terraform_outputs
        server.terraform_outputs = lambda d: outs
        try:
            return server.build_config(args)
        finally:
            server.terraform_outputs = orig

    def test_build_config_from_registry_outputs(self):
        cfg, missing = self.cfg(self.OUTS)
        self.assertEqual(missing, [])
        bs = cfg["backends"]
        self.assertEqual([b["name"] for b in bs], ["default", "secondary"])
        self.assertEqual([b["registryName"] for b in bs], ["default", "secondary"])
        self.assertEqual({b["function"] for b in bs}, {"drs-fsxn-orchestrator"})
        self.assertEqual([b["paramPrefix"] for b in bs], ["/drs-fsxn", "/drs-fsxn-secondary"])
        self.assertEqual([b["fsxId"] for b in bs], ["fs-0aaaaaaaaaaaaaaaa", "fs-0bbbbbbbbbbbbbbbb"])
        self.assertEqual([b["svm"] for b in bs], ["svm1", "svm2"])
        self.assertEqual({b["diskPrefix"] for b in bs}, {"/drs-fsxn"})
        self.assertEqual({(b["isolatedSg"], b["recoveryProfile"], b["postLaunchDoc"], b["drSubnetId"]) for b in bs},
                         {("sg-0aaaaaaaaaaaaaaaa", "drs-fsxn-recovery", "drs-fsxn-PostLaunchTrigger",
                           "subnet-0aaaaaaaaaaaaaaaa")})
        self.assertEqual((cfg["function"], cfg["fsxId"], cfg["paramPrefix"]),
                         ("drs-fsxn-orchestrator", "fs-0aaaaaaaaaaaaaaaa", "/drs-fsxn"))

    def test_one_registry_entry_keeps_single_config(self):
        outs = dict(self.OUTS, backends={"default": self.OUTS["backends"]["default"]})
        cfg, missing = self.cfg(outs)
        self.assertEqual(missing, [])
        self.assertNotIn("backends", cfg)

    def test_explicit_backend_flags_win_over_outputs(self):
        cfg, _ = self.cfg(self.OUTS, "--backend", "name=a,function=fa,fsx-id=fs-0aaaaaaaaaaaaaaaa,svm=s,prefix=/a,doc=da")
        self.assertEqual([b["name"] for b in cfg["backends"]], ["a"])

    def test_backend_flag_registry_key(self):
        cfg, _ = self.cfg({}, "--backend", "name=a,function=fa,fsx-id=fs-0aaaaaaaaaaaaaaaa,svm=s,prefix=/a,doc=da,registry=a")
        self.assertEqual(cfg["backends"][0]["registryName"], "a")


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


class CacheRegistryClientsTest(unittest.TestCase):
    def cache(self):
        cfg = {"region": "r", "function": "fa", "fsxId": "fs-0aaaaaaaaaaaaaaaa", "svm": "s", "paramPrefix": "/a",
               "automationDoc": "da", "discover": False}
        return server.Cache(cfg, 0)

    def test_cache_two_backends_same_function_get_own_clients(self):
        import collector
        c = self.cache()
        a = c._cli_for({"name": "default", "registryName": "default", "function": "fa"})
        b = c._cli_for({"name": "secondary", "registryName": "secondary", "function": "fa"})
        self.assertIsInstance(a, collector.FunctionCli)
        self.assertIsInstance(b, collector.FunctionCli)
        self.assertEqual((a.function, a.registry, b.function, b.registry), ("fa", "default", "fa", "secondary"))

    def test_discovered_backend_sends_no_backend(self):
        import collector
        c = self.cache()
        other = c._cli_for({"name": "x", "function": "fb"})
        self.assertIsInstance(other, collector.FunctionCli)
        self.assertIsNone(other.registry)
        self.assertIs(c._cli_for({"name": "y", "function": "fa"}), c.cli)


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
                c.sendall(b"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % srv.server_address[1])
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


class HostCheckTest(unittest.TestCase):
    """#323: a DNS-rebinding page must not read the topology: only Host 127.0.0.1:<port> or localhost:<port>."""

    def _serve(self):
        import threading
        from http.server import ThreadingHTTPServer

        class Cache:
            def get(self):
                return {"hosts": ["APP01"]}

        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(Cache()))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _get(self, port, host, path="/api/status", method="GET"):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest(method, path, skip_host=True)
        if host is not None:
            conn.putheader("Host", host)
        conn.endheaders()
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res.status, body

    def test_a_foreign_host_is_refused(self):
        port = self._serve()
        for host in ("attacker.example.com", f"attacker.example.com:{port}", "127.0.0.1", "127.0.0.1:1", None):
            status, body = self._get(port, host)
            self.assertEqual(status, 403, host)
            self.assertNotIn(b"APP01", body, host)
        self.assertEqual(self._get(port, "attacker.example.com", path="/")[0], 403)
        self.assertEqual(self._get(port, "attacker.example.com", path="/", method="HEAD")[0], 403)

    def test_the_two_local_names_are_served(self):
        port = self._serve()
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
            status, body = self._get(port, host)
            self.assertEqual(status, 200, host)
            self.assertIn(b"APP01", body, host)


if __name__ == "__main__":
    unittest.main()
