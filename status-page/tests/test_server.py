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


if __name__ == "__main__":
    unittest.main()
