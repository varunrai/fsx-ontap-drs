import json
import os
import subprocess
import sys
import unittest

SRC = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, SRC)

from onboarding import ontap_facts  # noqa: E402

# Realistic ONTAP REST bodies: /protocols/san/igroups?fields=name,uuid
IGROUPS = {"records": [{"uuid": "11111111-2222-3333-4444-aaaaaaaaaaaa", "name": "ig_app01",
                        "_links": {"self": {"href": "/api/protocols/san/igroups/11111111"}}}],
           "num_records": 1, "_links": {"self": {"href": "/api/protocols/san/igroups"}}}
# /protocols/san/lun-maps?igroup.name=ig_app01&fields=lun.name,igroup.name  (igroup has no initiators)
MAPS = {"records": [
    {"lun": {"name": "/vol/app01_data/lun0", "uuid": "a"}, "igroup": {"name": "ig_app01", "uuid": "b"}},
    {"lun": {"name": "/vol/app01_log/lun1", "uuid": "c"}, "igroup": {"name": "ig_app01", "uuid": "b"}},
], "num_records": 2}
CGS = {"records": [{"name": "cg_other", "volumes": [{"name": "zzz"}]},
                   {"name": "cg_app01", "volumes": [{"name": "app01_data"}, {"name": "app01_log"}]}], "num_records": 2}
EMPTY = {"num_records": 0}


class LunFactsTest(unittest.TestCase):
    def test_luns_and_volumes(self):
        self.assertEqual(ontap_facts.luns_and_volumes(IGROUPS, [MAPS]), (2, ["app01_data", "app01_log"]))

    def test_qtree_path_uses_volume(self):
        m = {"records": [{"lun": {"name": "/vol/v1/q/lun0"}}]}
        self.assertEqual(ontap_facts.luns_and_volumes(IGROUPS, [m]), (1, ["v1"]))

    def test_duplicate_luns_in_two_igroups_counted_once(self):
        self.assertEqual(ontap_facts.luns_and_volumes(IGROUPS, [MAPS, MAPS])[0], 2)

    def test_no_igroup_means_zero_luns(self):
        self.assertEqual(ontap_facts.luns_and_volumes(EMPTY, []), (0, []))

    def test_igroup_without_maps(self):
        self.assertEqual(ontap_facts.luns_and_volumes(IGROUPS, [EMPTY]), (0, []))

    def test_failures_are_unknown(self):
        for ig, maps in ((None, []), ({"error": {"message": "x"}}, []), (IGROUPS, [None]), (IGROUPS, [{"error": 1}]),
                         ([1], []), (IGROUPS, [{"records": [{"lun": {"name": "weird"}}]}])):
            self.assertEqual(ontap_facts.luns_and_volumes(ig, maps), (None, None), (ig, maps))


class CgTest(unittest.TestCase):
    def test_finds_cg_by_volume(self):
        self.assertEqual(ontap_facts.consistency_group(CGS, ["app01_log"]), "cg_app01")

    def test_subset_cg_is_not_accepted(self):
        cgs = {"records": [{"name": "cg_part", "volumes": [{"name": "app01_data"}]}]}
        self.assertEqual(ontap_facts.consistency_group(cgs, ["app01_data", "app01_log"]), "")

    def test_superset_cg_is_accepted(self):
        cgs = {"records": [{"name": "cg_big", "volumes": [{"name": "app01_data"}, {"name": "app01_log"}, {"name": "x"}]}]}
        self.assertEqual(ontap_facts.consistency_group(cgs, ["app01_data", "app01_log"]), "cg_big")

    def test_explicit_cg_must_exist_and_cover_volumes(self):
        vols = ["app01_data", "app01_log"]
        self.assertEqual(ontap_facts.resolve_consistency_group(CGS, vols, "cg_app01"), ("cg_app01", ""))
        name, err = ontap_facts.resolve_consistency_group(CGS, vols, "cg_typo")
        self.assertEqual(name, "")
        self.assertIn("cg_typo", err)
        self.assertIn("not found", err)
        name, err = ontap_facts.resolve_consistency_group(CGS, ["app01_data", "other"], "cg_app01")
        self.assertEqual(name, "")
        self.assertIn("other", err)

    def test_explicit_cg_unverifiable_is_kept(self):
        self.assertEqual(ontap_facts.resolve_consistency_group(None, ["a"], "cg_x"), ("cg_x", ""))
        self.assertEqual(ontap_facts.resolve_consistency_group(CGS, [], "cg_x"), ("cg_x", ""))

    def test_none_when_no_match_or_failure(self):
        self.assertEqual(ontap_facts.consistency_group(CGS, ["nope"]), "")
        self.assertEqual(ontap_facts.consistency_group(None, ["app01_log"]), "")
        self.assertEqual(ontap_facts.consistency_group(EMPTY, ["app01_log"]), "")


class LifTest(unittest.TestCase):
    RESP = {"records": [{"ip": {"address": "198.51.100.10"}}, {"ip": {"address": "198.51.100.11"}}]}

    def test_valid(self):
        self.assertEqual(ontap_facts.lif_ips(self.RESP), (["198.51.100.10", "198.51.100.11"], []))

    def test_invalid_dropped(self):
        bad = ["1.2.3", "256.1.1.1", "1.2.3.4; calc", "$(x)", "1.2.3.4.5", "01.2.3.4", "fd00::1", "", " 1.2.3.4", "1.2.3.4\n"]
        resp = {"records": [{"ip": {"address": a}} for a in bad + ["0.0.0.0", "255.255.255.255"]] + [{"ip": {}}, {}]}
        good, dropped = ontap_facts.lif_ips(resp)
        self.assertEqual(good, ["0.0.0.0", "255.255.255.255"])
        self.assertEqual(len(dropped), len(bad))

    def test_bad_shape(self):
        self.assertEqual(ontap_facts.lif_ips(None), ([], []))
        self.assertEqual(ontap_facts.lif_ips({"records": "x"}), ([], []))


class CliTest(unittest.TestCase):
    def _run(self, cmd, payload):
        env = dict(os.environ, PYTHONPATH=os.path.abspath(SRC))
        return subprocess.run([sys.executable, "-m", "onboarding.ontap_facts", cmd], input=json.dumps(payload),
                              capture_output=True, text=True, env=env)

    def test_luns_cli(self):
        p = self._run("luns", {"igroups": IGROUPS, "maps": [MAPS]})
        self.assertEqual(json.loads(p.stdout), {"luns": 2, "volumes": ["app01_data", "app01_log"]})
        p = self._run("luns", {"igroups": None, "maps": []})
        self.assertEqual(json.loads(p.stdout), {"luns": None, "volumes": None})

    def test_cg_cli(self):
        self.assertEqual(json.loads(self._run("cg", {"cgs": CGS, "volumes": ["app01_data"]}).stdout),
                         {"name": "cg_app01", "error": ""})

    def test_cg_cli_explicit_name(self):
        p = self._run("cg", {"cgs": CGS, "volumes": ["app01_data"], "name": "cg_typo"})
        out = json.loads(p.stdout)
        self.assertEqual(out["name"], "")
        self.assertIn("cg_typo", out["error"])

    def test_lifs_cli_warns_on_stderr(self):
        p = self._run("lifs", {"records": [{"ip": {"address": "198.51.100.10"}}, {"ip": {"address": "x; y"}}]})
        self.assertEqual(p.stdout.split(), ["198.51.100.10"])
        self.assertIn("invalid", p.stderr)


if __name__ == "__main__":
    unittest.main()
