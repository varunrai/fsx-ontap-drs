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
FAKE_UUID = "11111111-2222-3333-4444-55555555555a"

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


class MoreIdFormsTest(unittest.TestCase):
    def test_fsx_volume_svm_snapshot_eni_vpc_and_ami_ids_are_masked(self):  # #324
        for kind in ("fsvol", "svm", "snap", "eni", "vpc", "ami"):
            raw = f"{kind}-0123456789abcdef0"
            out = redact_mod.redact({"t": f"failed on {raw} (see log)"}, KEY)["t"]
            self.assertNotIn(raw, out, kind)
            self.assertRegex(out, rf"failed on {kind}-[0-9a-f]{{8}} \(see log\)", kind)
        self.assertEqual(redact_mod.redact({"t": "host web-svm-01"}, KEY)["t"], "host web-svm-01")  # not an id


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

    def test_alert_ref_is_masked_like_the_text(self):
        host = redact_mod.redact(full_status(), KEY)["hosts"][0]
        mpio = next(a for a in host["alerts"] if a["kind"] == "mpio")
        self.assertRegex(mpio["ref"], r"^i-[0-9a-f]{8}$")
        self.assertNotIn(tc.DRILL, json.dumps(host["alerts"]))
        self.assertTrue(mpio["text"].startswith(mpio["ref"] + ":"))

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

    def test_launch_template_id_masked(self):
        lt = "lt-" + "0a1b2c3d" + "4e5f60718"  # built from fragments: no scannable literal in this file
        out = redact_mod.redact({"x": f"template {lt}"}, KEY)["x"]
        self.assertNotIn(lt, out)
        self.assertRegex(out, r"^template lt-[0-9a-f]{8}$")
        self.assertEqual(out, redact_mod.redact({"x": f"template {lt}"}, KEY)["x"])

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
        # prod volume names are kept; clone names keep their parent part (id hex masked, see FixRound1Test)
        self.assertEqual(out["volumes"][0]["name"], st["volumes"][0]["name"])
        self.assertTrue(out["volumes"][1]["name"].endswith("_app01_data"))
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


class FixRound1Test(unittest.TestCase):
    def test_derived_drl_names_are_masked_consistently(self):
        out = redact_mod.redact(full_status(), KEY)
        text = json.dumps(out)
        self.assertNotIn(tc.DRILL[2:], text)
        self.assertIsNone(re.search(r"drl_" + tc.DRILL[2:], text))
        masked_id = next(i for i in out["hosts"][0]["instances"] if i["role"] == "drill")["instanceId"]
        suffix = masked_id[2:]
        clone = next(v for v in out["volumes"] if v["kind"] == "clone")
        self.assertEqual(clone["name"], f"drl_{suffix}_app01_data")
        self.assertEqual(clone["name"].split("_")[2:], ["app01", "data"])  # app.js splits on "_"
        lun = clone["luns"][0]
        self.assertEqual(lun["lun"], f"/vol/drl_{suffix}_app01_data/lun0")
        self.assertEqual(lun["igroups"], [f"drl_{suffix}"])
        drill = next(i for i in out["hosts"][0]["instances"] if i["role"] == "drill")
        dl = drill["luns"][0]
        self.assertEqual((dl["volume"], dl["igroup"]), (clone["name"], f"drl_{suffix}"))

    def test_fsxid_node_names_are_masked(self):
        st = {"fsxn": {"nodes": [{"name": "FsxId0aaaaaaaaaaaaaaaa-01"}, {"name": "FsxId0aaaaaaaaaaaaaaaa-02"}],
                       "lifs": [{"node": "FsxId0aaaaaaaaaaaaaaaa-01", "homeNode": "FsxId0aaaaaaaaaaaaaaaa-02"}],
                       "id": "fs-0aaaaaaaaaaaaaaaa"}}
        out = redact_mod.redact(st, KEY)
        self.assertNotIn("0aaaaaaaaaaaaaaaa", json.dumps(out))
        n1, n2 = (n["name"] for n in out["fsxn"]["nodes"])
        self.assertRegex(n1, r"^FsxId[0-9a-f]{8}-01$")
        self.assertRegex(n2, r"^FsxId[0-9a-f]{8}-02$")
        self.assertEqual(out["fsxn"]["lifs"][0]["node"], n1)
        self.assertEqual(out["fsxn"]["lifs"][0]["homeNode"], n2)
        # short fixture style still works and stays consistent
        short = redact_mod.redact({"a": "FsxId1-01", "b": "FsxId1-02"}, KEY)
        self.assertEqual(short["a"][:-2], short["b"][:-2])
        self.assertNotIn("FsxId1-", short["a"])

    def test_hostnames_are_not_mistaken_for_ids(self):
        for host in ("sql-fs-01", "web-s-1a", "app-sg-bad", "dc-i-beef", "x-vol-cccccccc", "my-subnet-dddddddd"):
            self.assertEqual(redact_mod.redact({"h": host}, KEY), {"h": host}, host)
        out = redact_mod.redact({"t": "i-0aaaaaaaaaaaaaaaa i-eeeeeeee (vol-0ffffffffffffffff) fs-0eeeeeeeeeeeeeeee."}, KEY)["t"]
        self.assertRegex(out, r"^i-[0-9a-f]{8} i-[0-9a-f]{8} \(vol-[0-9a-f]{8}\) fs-[0-9a-f]{8}\.$")
        # wrong-length hex is not an AWS id form and is left alone
        self.assertEqual(redact_mod.redact({"t": "i-beef fs-1"}, KEY), {"t": "i-beef fs-1"})


if __name__ == "__main__":
    unittest.main()
