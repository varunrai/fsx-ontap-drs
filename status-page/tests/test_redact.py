"""Tests for redact.py (stdlib unittest; fake identifiers only)."""

import copy
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import collector  # noqa: E402
import redact as redact_mod  # noqa: E402
import test_collector as tc  # noqa: E402

KEY = b"test-key-1"
FAKE_ACCOUNT = "123456789012"
FAKE_ARN = f"arn:aws:iam::{FAKE_ACCOUNT}:role/fake-role"
FAKE_UUID = "11111111-2222-3333-4444-555555555555"

ID_RE = re.compile(r"\b(?:i|vol|sg|subnet|fs|s|drsjob)-[0-9a-f]+\b")
MASKED_ID_RE = re.compile(r"\b(?:i|vol|sg|subnet|fs|s|drsjob)-[0-9a-f]{8}\b")
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def full_status():
    st = collector.build_status(tc.base_raw(), tc.CFG, tc.NOW)
    host = st["hosts"][0]
    host["replication"]["sourceServerId"] = "s-0bbbbbbbbbbbbbbbb"
    st["errors"] = [f"AccessDenied: {FAKE_ARN} account {FAKE_ACCOUNT} from 10.0.0.1 for {tc.SRC}"]
    st["events"].append({"time": "2025-01-10T12:00:00Z", "level": "info",
                         "text": f"job drsjob-0cccccccccccccccc exec {FAKE_UUID}"})
    return st


class RedactTest(unittest.TestCase):
    def test_masks_known_fields(self):
        st = full_status()
        out = redact_mod.redact(st, KEY)
        host, ohost = st["hosts"][0], out["hosts"][0]
        self.assertNotEqual(ohost["iqn"], host["iqn"])
        self.assertRegex(ohost["iqn"], r"^iqn\.masked:[0-9a-f]{8}$")
        inst, oinst = host["instances"][0], ohost["instances"][0]
        self.assertRegex(oinst["instanceId"], r"^i-[0-9a-f]{8}$")
        self.assertNotEqual(oinst["instanceId"], inst["instanceId"])
        self.assertRegex(oinst["ips"][0], r"^10\.255\.\d+\.\d+$")
        self.assertRegex(oinst["paths"][0]["lif"], r"^10\.255\.\d+\.\d+$")
        self.assertRegex(out["fsxn"]["lifs"][0]["ip"], r"^10\.255\.\d+\.\d+$")
        self.assertRegex(out["fsxn"]["id"], r"^fs-[0-9a-f]{8}$")
        ebs = next(i for i in ohost["instances"] if i["ebs"])["ebs"][0]
        self.assertRegex(ebs["id"], r"^vol-[0-9a-f]{8}$")
        self.assertRegex(ohost["replication"]["sourceServerId"], r"^s-[0-9a-f]{8}$")

    def test_free_text_is_masked(self):
        st = full_status()
        out = json.dumps(redact_mod.redact(st, KEY))
        for leaked in (tc.DRILL, tc.SRC, FAKE_ARN, FAKE_ACCOUNT, "10.0.0.1",
                       "drsjob-0cccccccccccccccc", FAKE_UUID, "arn:aws"):
            self.assertNotIn(leaked, out)
        self.assertIn("<arn>", out)
        self.assertEqual(redact_mod.redact({"t": f"{FAKE_ACCOUNT} x"}, KEY), {"t": "<account> x"})
        alert = redact_mod.redact({"alerts": [{"text": f"{tc.DRILL}: MPIO 2/4 paths"}]}, KEY)["alerts"][0]["text"]
        self.assertRegex(alert, r"^i-[0-9a-f]{8}: MPIO 2/4 paths$")

    def test_no_identifier_pattern_survives(self):
        out = json.dumps(redact_mod.redact(full_status(), KEY))
        for m in ID_RE.findall(out):
            self.assertRegex(m, MASKED_ID_RE, m)
        for m in IP_RE.findall(out):
            self.assertRegex(m, r"^10\.255\.\d+\.\d+$", m)
        for m in re.findall(r"iqn\.\S+", out):
            self.assertRegex(m, r"^iqn\.masked:[0-9a-f]{8}\W*$", m)
        self.assertIsNone(re.search(r"\b\d{12}\b", out))
        self.assertNotIn("arn:", out)
        self.assertNotIn(FAKE_UUID, out)

    def test_mask_is_consistent_within_and_across_calls(self):
        st = full_status()
        a, b = redact_mod.redact(st, KEY), redact_mod.redact(st, KEY)
        self.assertEqual(a, b)
        host = a["hosts"][0]
        ids = {i["instanceId"] for i in host["instances"]}
        self.assertIn(host["replication"]["replicatingInstanceId"], ids)
        self.assertIn(host["productionInstanceId"], ids)
        lif_ips = {l["ip"] for l in a["fsxn"]["lifs"]}
        for inst in host["instances"]:
            for p in inst["paths"]:
                self.assertIn(p["lif"], lif_ips)
        # the same IQN in a host and an instance masks identically
        self.assertIn(host["iqn"], [i["iqn"] for i in host["instances"]])

    def test_different_key_changes_masks(self):
        st = full_status()
        self.assertNotEqual(redact_mod.redact(st, KEY), redact_mod.redact(st, b"other-key"))

    def test_input_not_mutated(self):
        st = full_status()
        before = copy.deepcopy(st)
        redact_mod.redact(st, KEY)
        self.assertEqual(st, before)

    def test_keeps_operational_fields(self):
        st = full_status()
        out = redact_mod.redact(st, KEY)
        host, ohost = st["hosts"][0], out["hosts"][0]
        for k in ("hostname", "state", "health", "consistencyGroup", "volumes", "driveLetters"):
            self.assertEqual(ohost[k], host[k])
        self.assertEqual(ohost["replication"]["lagSeconds"], host["replication"]["lagSeconds"])
        self.assertEqual(ohost["instances"][0]["ebs"][0]["sizeGiB"], 80)
        self.assertEqual([v["name"] for v in out["volumes"]], [v["name"] for v in st["volumes"]])
        self.assertEqual(out["fsxn"]["capacity"], st["fsxn"]["capacity"])
        self.assertEqual(out["fsxn"]["azs"], st["fsxn"]["azs"])
        self.assertEqual(out["generatedAt"], st["generatedAt"])

    def test_numbers_are_never_touched(self):
        # R4: the 12-digit account check applies to strings only
        data = {"epochMs": 1736510400000, "twelve": 123456789012, "f": 1.5}
        self.assertEqual(redact_mod.redact(data, KEY), data)

    def test_never_raises_on_odd_values(self):
        for v in (None, 0, 7, 1.5, True, False, [], {}, "", [None, 1, True, [], {}],
                  {"a": None, "b": [], "c": {"d": False, "e": 3}}):
            redact_mod.redact(v, KEY)
        self.assertEqual(redact_mod.redact({"a": None, "b": [], "c": True, "d": 4}, KEY),
                         {"a": None, "b": [], "c": True, "d": 4})


if __name__ == "__main__":
    unittest.main()
