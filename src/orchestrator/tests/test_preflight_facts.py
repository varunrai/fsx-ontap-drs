import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn import handler, preflight_facts  # noqa: E402
from drs_fsxn.ontap import OntapError  # noqa: E402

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
        self.assertEqual(preflight_facts.luns_and_volumes(IGROUPS, [MAPS]), (2, ["app01_data", "app01_log"]))

    def test_qtree_path_uses_volume(self):
        m = {"records": [{"lun": {"name": "/vol/v1/q/lun0"}}]}
        self.assertEqual(preflight_facts.luns_and_volumes(IGROUPS, [m]), (1, ["v1"]))

    def test_duplicate_luns_in_two_igroups_counted_once(self):
        self.assertEqual(preflight_facts.luns_and_volumes(IGROUPS, [MAPS, MAPS])[0], 2)

    def test_no_igroup_means_zero_luns(self):
        self.assertEqual(preflight_facts.luns_and_volumes(EMPTY, []), (0, []))

    def test_igroup_without_maps(self):
        self.assertEqual(preflight_facts.luns_and_volumes(IGROUPS, [EMPTY]), (0, []))

    def test_failures_are_unknown(self):
        for ig, maps in ((None, []), ({"error": {"message": "x"}}, []), (IGROUPS, [None]), (IGROUPS, [{"error": 1}]),
                         ([1], []), (IGROUPS, [{"records": [{"lun": {"name": "weird"}}]}])):
            self.assertEqual(preflight_facts.luns_and_volumes(ig, maps), (None, None), (ig, maps))


class CgTest(unittest.TestCase):
    def test_finds_cg_by_volume(self):
        self.assertEqual(preflight_facts.consistency_group(CGS, ["app01_log"]), "cg_app01")

    def test_subset_cg_is_not_accepted(self):
        cgs = {"records": [{"name": "cg_part", "volumes": [{"name": "app01_data"}]}]}
        self.assertEqual(preflight_facts.consistency_group(cgs, ["app01_data", "app01_log"]), "")

    def test_superset_cg_is_accepted(self):
        cgs = {"records": [{"name": "cg_big", "volumes": [{"name": "app01_data"}, {"name": "app01_log"}, {"name": "x"}]}]}
        self.assertEqual(preflight_facts.consistency_group(cgs, ["app01_data", "app01_log"]), "cg_big")

    def test_explicit_cg_must_exist_and_cover_volumes(self):
        vols = ["app01_data", "app01_log"]
        self.assertEqual(preflight_facts.resolve_consistency_group(CGS, vols, "cg_app01"), ("cg_app01", ""))
        name, err = preflight_facts.resolve_consistency_group(CGS, vols, "cg_typo")
        self.assertEqual(name, "")
        self.assertIn("cg_typo", err)
        self.assertIn("not found", err)
        name, err = preflight_facts.resolve_consistency_group(CGS, ["app01_data", "other"], "cg_app01")
        self.assertEqual(name, "")
        self.assertIn("other", err)

    def test_explicit_cg_unverifiable_is_kept(self):
        self.assertEqual(preflight_facts.resolve_consistency_group(None, ["a"], "cg_x"), ("cg_x", ""))
        self.assertEqual(preflight_facts.resolve_consistency_group(CGS, [], "cg_x"), ("cg_x", ""))

    def test_none_when_no_match_or_failure(self):
        self.assertEqual(preflight_facts.consistency_group(CGS, ["nope"]), "")
        self.assertEqual(preflight_facts.consistency_group(None, ["app01_log"]), "")
        self.assertEqual(preflight_facts.consistency_group(EMPTY, ["app01_log"]), "")


class LifTest(unittest.TestCase):
    RESP = {"records": [{"ip": {"address": "198.51.100.10"}}, {"ip": {"address": "198.51.100.11"}}]}

    def test_valid(self):
        self.assertEqual(preflight_facts.lif_ips(self.RESP), (["198.51.100.10", "198.51.100.11"], []))

    def test_invalid_dropped(self):
        bad = ["1.2.3", "256.1.1.1", "1.2.3.4; calc", "$(x)", "1.2.3.4.5", "01.2.3.4", "fd00::1", "", " 1.2.3.4", "1.2.3.4\n"]
        resp = {"records": [{"ip": {"address": a}} for a in bad + ["0.0.0.0", "255.255.255.255"]] + [{"ip": {}}, {}]}
        good, dropped = preflight_facts.lif_ips(resp)
        self.assertEqual(good, ["0.0.0.0", "255.255.255.255"])
        self.assertEqual(len(dropped), len(bad))

    def test_bad_shape(self):
        self.assertEqual(preflight_facts.lif_ips(None), ([], []))
        self.assertEqual(preflight_facts.lif_ips({"records": "x"}), ([], []))


IQN = "iqn.1991-05.com.example:app01"
LIFS = {"records": [{"ip": {"address": "198.51.100.10"}}, {"ip": {"address": "198.51.100.11"}}]}


class ReadOnlyOntap:
    """Fake client that serves canned GET bodies; any non-GET method fails the test."""

    def __init__(self, routes=None, fail=()):
        self.routes = {"/protocols/san/igroups": IGROUPS, "/protocols/san/lun-maps": MAPS,
                       "/application/consistency-groups": CGS, "/network/ip/interfaces": LIFS, **(routes or {})}
        self.fail = fail
        self.gets = []

    def get(self, path, **params):
        self.gets.append((path, params))
        if path in self.fail:
            raise OntapError("GET failed: secret-body-text")
        return self.routes[path]

    def _forbidden(self, *a, **k):
        raise AssertionError("only GET is allowed")

    post = patch = delete = records = _forbidden


class GatherTest(unittest.TestCase):
    def test_happy_path_and_exact_queries(self):
        c = ReadOnlyOntap()
        out = preflight_facts.gather(c, "svm1", IQN)
        self.assertEqual(out, {"luns": 2, "volumes": ["app01_data", "app01_log"], "consistencyGroup": "cg_app01",
                               "consistencyGroupError": "", "lifIps": ["198.51.100.10", "198.51.100.11"],
                               "droppedLifs": [], "errors": []})
        self.assertEqual(c.gets, [
            ("/protocols/san/igroups", {"initiators.name": IQN, "fields": "name,uuid", "svm.name": "svm1"}),
            ("/protocols/san/lun-maps", {"igroup.name": "ig_app01", "fields": "lun.name,igroup.name", "svm.name": "svm1"}),
            ("/application/consistency-groups", {"fields": "name,volumes.name", "svm.name": "svm1"}),
            ("/network/ip/interfaces", {"services": "data_iscsi", "fields": "ip.address", "svm.name": "svm1"}),
        ])

    def test_no_svm_means_unscoped(self):
        c = ReadOnlyOntap()
        preflight_facts.gather(c, "", IQN)
        self.assertTrue(all("svm.name" not in p for _, p in c.gets))

    def test_igroup_failure_leaves_luns_unknown_others_still_returned(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/protocols/san/igroups",)), "svm1", IQN)
        self.assertEqual((out["luns"], out["volumes"], out["consistencyGroup"]), (None, None, ""))
        self.assertEqual(out["lifIps"], ["198.51.100.10", "198.51.100.11"])
        self.assertEqual(out["errors"], ["luns: OntapError"])

    def test_lun_map_failure_leaves_luns_unknown(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/protocols/san/lun-maps",)), "svm1", IQN)
        self.assertEqual((out["luns"], out["volumes"]), (None, None))
        self.assertEqual(out["errors"], ["luns: OntapError"])
        self.assertEqual(len(out["lifIps"]), 2)

    def test_cg_failure_is_independent(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/application/consistency-groups",)), "svm1", IQN)
        self.assertEqual(out["luns"], 2)
        self.assertEqual((out["consistencyGroup"], out["consistencyGroupError"]), ("", ""))
        self.assertEqual(out["errors"], ["consistencyGroup: OntapError"])
        self.assertEqual(len(out["lifIps"]), 2)

    def test_lif_failure_is_independent(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/network/ip/interfaces",)), "svm1", IQN)
        self.assertEqual((out["luns"], out["consistencyGroup"], out["lifIps"]), (2, "cg_app01", []))
        self.assertEqual(out["errors"], ["lifs: OntapError"])

    def test_error_strings_carry_no_response_body(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/protocols/san/igroups", "/network/ip/interfaces")), "s", IQN)
        self.assertFalse(any("secret" in e for e in out["errors"]))

    def test_non_ontap_exception_is_caught(self):
        c = ReadOnlyOntap()
        c.get = mock.Mock(side_effect=RuntimeError("boom"))
        out = preflight_facts.gather(c, "s", IQN)
        self.assertEqual(out["errors"], ["luns: RuntimeError", "lifs: RuntimeError"])
        self.assertEqual((out["luns"], out["lifIps"]), (None, []))

    def test_explicit_cg_found(self):
        out = preflight_facts.gather(ReadOnlyOntap(), "svm1", IQN, "cg_app01")
        self.assertEqual((out["consistencyGroup"], out["consistencyGroupError"]), ("cg_app01", ""))

    def test_explicit_cg_missing(self):
        out = preflight_facts.gather(ReadOnlyOntap(), "svm1", IQN, "cg_typo")
        self.assertEqual(out["consistencyGroup"], "")
        self.assertIn("not found", out["consistencyGroupError"])

    def test_explicit_cg_without_all_volumes(self):
        cgs = {"records": [{"name": "cg_app01", "volumes": [{"name": "app01_data"}]}]}
        out = preflight_facts.gather(ReadOnlyOntap({"/application/consistency-groups": cgs}), "svm1", IQN, "cg_app01")
        self.assertEqual(out["consistencyGroup"], "")
        self.assertIn("app01_log", out["consistencyGroupError"])

    def test_explicit_cg_kept_when_unverifiable(self):
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/application/consistency-groups",)), "svm1", IQN, "cg_app01")
        self.assertEqual((out["consistencyGroup"], out["consistencyGroupError"]), ("cg_app01", ""))
        out = preflight_facts.gather(ReadOnlyOntap(fail=("/protocols/san/igroups",)), "svm1", IQN, "cg_app01")
        self.assertEqual(out["consistencyGroup"], "cg_app01")

    def test_no_igroup_means_zero_luns_and_no_cg_lookup(self):
        c = ReadOnlyOntap({"/protocols/san/igroups": EMPTY})
        out = preflight_facts.gather(c, "svm1", IQN)
        self.assertEqual((out["luns"], out["volumes"], out["consistencyGroup"]), (0, [], ""))
        self.assertNotIn("/application/consistency-groups", [p for p, _ in c.gets])

    def test_invalid_lifs_dropped_and_reported(self):
        lifs = {"records": [{"ip": {"address": "198.51.100.10"}}, {"ip": {"address": "1.2.3.4; x"}}]}
        out = preflight_facts.gather(ReadOnlyOntap({"/network/ip/interfaces": lifs}), "svm1", IQN)
        self.assertEqual((out["lifIps"], out["droppedLifs"]), (["198.51.100.10"], ["1.2.3.4; x"]))

    def test_only_get_is_used(self):
        # post/patch/delete/records raise AssertionError in ReadOnlyOntap; gather must complete without them
        preflight_facts.gather(ReadOnlyOntap(), "svm1", IQN, "cg_app01")


class PreflightFactsActionTest(unittest.TestCase):
    def _call(self, event):
        orch = mock.MagicMock()
        orch.cfg.svm = "svm1"
        orch.ontap = ReadOnlyOntap()
        orch.backend.return_value = orch  # #125: _build returns a Router; its one backend is this orchestrator
        orch.multi = False  # one backend: an svm override stays allowed (#242 refuses it only with several)
        with mock.patch.object(handler, "_build", return_value=orch):
            return orch, handler.lambda_handler(event, None)

    def test_valid_event(self):
        orch, out = self._call({"action": "preflight_facts", "iqn": IQN, "consistencyGroup": "cg_app01"})
        self.assertEqual(set(out), {"luns", "volumes", "consistencyGroup", "consistencyGroupError", "lifIps",
                                    "droppedLifs", "errors", "svm"})
        self.assertEqual((out["luns"], out["consistencyGroup"], out["svm"]), (2, "cg_app01", "svm1"))  # svm: #222
        self.assertTrue(all(p["svm.name"] == "svm1" for _, p in orch.ontap.gets))

    def test_svm_override(self):
        orch, out = self._call({"action": "preflight_facts", "iqn": IQN, "svm": "svmx"})
        self.assertTrue(all(p["svm.name"] == "svmx" for _, p in orch.ontap.gets))
        self.assertEqual(out["svm"], "svmx")

    def test_cg_optional(self):
        _, out = self._call({"action": "preflight_facts", "iqn": IQN})
        self.assertEqual(out["consistencyGroup"], "cg_app01")

    def test_missing_or_empty_iqn_rejected(self):
        for ev in ({"action": "preflight_facts"}, {"action": "preflight_facts", "iqn": ""},
                   {"action": "preflight_facts", "iqn": "  "}, {"action": "preflight_facts", "iqn": 5}):
            with self.assertRaises(ValueError):
                self._call(ev)

    def test_non_string_svm_or_cg_rejected(self):
        for field in ("svm", "consistencyGroup"):
            for bad in (5, ["x"], {"a": 1}, True):
                with self.assertRaises(ValueError):
                    self._call({"action": "preflight_facts", "iqn": IQN, field: bad})


if __name__ == "__main__":
    unittest.main()
