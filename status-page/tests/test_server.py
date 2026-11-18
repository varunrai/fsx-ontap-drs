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

    def test_flags_override(self):
        args = server.make_parser().parse_args([
            "--no-terraform", "--dr-subnet", "subnet-x", "--recovery-profile", "p", "--post-launch-doc", "d",
            "--drill-max-age-days", "14", "--progress-stale-hours", "1", "--readiness-ttl", "60"])
        cfg, _ = server.build_config(args)
        self.assertEqual((cfg["drSubnetId"], cfg["recoveryProfile"], cfg["postLaunchDoc"]), ("subnet-x", "p", "d"))
        self.assertEqual((cfg["drillMaxAgeDays"], cfg["progressStaleHours"], cfg["readinessTtl"]), (14, 1, 60))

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
