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

if __name__ == "__main__":
    unittest.main()
