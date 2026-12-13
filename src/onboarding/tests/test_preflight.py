import json
import os
import subprocess
import sys
import unittest

SRC = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, SRC)

from onboarding import preflight  # noqa: E402


def healthy(**over):
    facts = {
        "fsx_deployment_type": "MULTI_AZ_2",
        "ssm_online": True,
        "mpio_claimed": True,
        "host_iqn": "iqn.1991-05.com.microsoft:app01.example.com",
        "host_iqn_actual": "iqn.1991-05.com.microsoft:app01.example.com",
        "igroup_lun_count": 2,
        "volume_names": ["app01_data"],
        "consistency_group": None,
        "lif_reachable": [True, True],
        "iscsi_sessions": [2, 2],
        "drs_agent_state": "CONTINUOUS",
    }
    facts.update(over)
    return facts


def get(checks, name):
    return next(c for c in checks if c.name == name)


class PreflightTest(unittest.TestCase):
    def test_single_az_fails(self):
        c = get(preflight.evaluate(healthy(fsx_deployment_type="SINGLE_AZ_2")), "fsx_multi_az")
        self.assertEqual(c.status, "fail")
        self.assertIn("SINGLE_AZ_2", c.detail)

    def test_multi_az_passes(self):
        for t in ("MULTI_AZ_1", "MULTI_AZ_2"):
            self.assertEqual(get(preflight.evaluate(healthy(fsx_deployment_type=t)), "fsx_multi_az").status, "pass")

    def test_missing_deployment_type_fails(self):
        c = get(preflight.evaluate({}), "fsx_multi_az")
        self.assertEqual(c.status, "fail")
        self.assertIn("could not be determined", c.detail)

    def test_multi_volume_without_cg_fails(self):
        c = get(preflight.evaluate(healthy(volume_names=["a", "b"], consistency_group=None)), "consistency_group")
        self.assertEqual(c.status, "fail")

    def test_multi_volume_with_cg_passes(self):
        c = get(preflight.evaluate(healthy(volume_names=["a", "b"], consistency_group="cg1")), "consistency_group")
        self.assertEqual(c.status, "pass")

    def test_explicit_cg_error_fails_even_for_single_volume(self):
        c = get(preflight.evaluate(healthy(volume_names=["a"], consistency_group=None,
                                           consistency_group_error="consistency group 'x' not found")),
                "consistency_group")
        self.assertEqual(c.status, "fail")
        self.assertIn("not found", c.detail)

    def test_single_volume_without_cg_passes(self):
        c = get(preflight.evaluate(healthy(volume_names=["a"], consistency_group=None)), "consistency_group")
        self.assertEqual(c.status, "pass")

    def test_not_ssm_managed_warns_manual_install(self):
        facts = healthy(ssm_online=False, mpio_claimed=None, host_iqn=None, drs_agent_state=None)
        checks = preflight.evaluate(facts)
        c = get(checks, "ssm_online")
        self.assertEqual(c.status, "warn")
        self.assertIn("manual", c.detail.lower())
        self.assertIn("install", c.detail.lower())
        self.assertEqual(get(checks, "mpio_claimed").status, "warn")
        self.assertEqual(get(checks, "host_iqn").status, "warn")

    def test_mpio_not_claimed_fails(self):
        self.assertEqual(get(preflight.evaluate(healthy(mpio_claimed=False)), "mpio_claimed").status, "fail")

    def test_one_lif_unreachable_fails(self):
        c = get(preflight.evaluate(healthy(lif_reachable=[True, False])), "lif_reachable")
        self.assertEqual(c.status, "fail")

    def test_no_luns_for_iqn_fails(self):
        self.assertEqual(get(preflight.evaluate(healthy(igroup_lun_count=0)), "igroup_luns").status, "fail")

    def test_healthy_host_ok(self):
        self.assertTrue(preflight.ok(preflight.evaluate(healthy())))

    def test_missing_facts_warn_without_exception(self):
        checks = preflight.evaluate({"fsx_deployment_type": "MULTI_AZ_1"})
        self.assertTrue(preflight.ok(checks))
        for n in ("mpio_claimed", "host_iqn", "igroup_luns", "consistency_group", "lif_reachable", "drs_agent"):
            self.assertEqual(get(checks, n).status, "warn", n)

    def test_drs_agent_states(self):
        for s, want in (("CONTINUOUS", "pass"), ("DISCONNECTED", "fail"), ("STALLED", "fail"),
                        ("INITIAL_SYNC", "warn"), (None, "warn")):
            self.assertEqual(get(preflight.evaluate(healthy(drs_agent_state=s)), "drs_agent").status, want, s)

    def test_wrong_typed_facts_warn_without_exception(self):
        cases = {
            "ssm_online": ("ssm_online", "yes"),
            "mpio_claimed": ("mpio_claimed", "yes"),
            "host_iqn": ("host_iqn", 5),
            "igroup_luns": ("igroup_lun_count", "3"),
            "consistency_group": ("consistency_group", 7),
            "lif_reachable": ("lif_reachable", 5),
            "drs_agent": ("drs_agent_state", 3),
        }
        for check, (key, bad) in cases.items():
            c = get(preflight.evaluate(healthy(**{key: bad})), check)
            self.assertEqual(c.status, "warn", key)
            self.assertIn("unexpected type", c.detail, key)
        for key, bad in (("igroup_lun_count", True), ("lif_reachable", [True, "no"]), ("volume_names", "a"),
                         ("volume_names", [1, 2])):
            checks = preflight.evaluate(healthy(**{key: bad}))
            self.assertEqual(len(checks), 9, key)
            self.assertTrue(all(c.status in ("pass", "fail", "warn") for c in checks))
        self.assertEqual(get(preflight.evaluate(healthy(igroup_lun_count=True)), "igroup_luns").status, "warn")
        self.assertEqual(get(preflight.evaluate(healthy(lif_reachable=[True, "no"])), "lif_reachable").status, "warn")

    def test_whitespace_consistency_group_is_not_present(self):
        for cg in ("", " ", "\t\n  "):
            c = get(preflight.evaluate(healthy(volume_names=["a", "b"], consistency_group=cg)), "consistency_group")
            self.assertEqual(c.status, "fail", repr(cg))
        c = get(preflight.evaluate(healthy(volume_names=["a", "b"], consistency_group=" cg1 ")), "consistency_group")
        self.assertEqual((c.status, c.detail), ("pass", "cg1"))

    def test_summary_counts_unverified(self):
        self.assertEqual(preflight.summary(preflight.evaluate(healthy())), [])
        checks = preflight.evaluate(healthy(igroup_lun_count=None, volume_names=None))
        self.assertEqual(preflight.summary(checks), ["2 check(s) unverified (WARN): verify them manually before onboarding"])

    def test_all_unknown_is_not_success_but_exit_zero(self):
        facts = {"fsx_deployment_type": "MULTI_AZ_1"}
        checks = [c for c in preflight.evaluate(facts) if c.name != "fsx_multi_az"]
        self.assertTrue(any("NOT a success" in line for line in preflight.summary(checks)))
        p = self._run({k: v for k, v in healthy().items() if k != "fsx_deployment_type"} | {"fsx_deployment_type": None})
        self.assertEqual(p.returncode, 1)  # undetermined deployment type is a FAIL
        p = self._run(healthy(ssm_online=False, mpio_claimed=None, host_iqn=None, igroup_lun_count=None,
                              volume_names=None, lif_reachable=None, drs_agent_state=None))
        self.assertEqual(p.returncode, 0)  # warnings keep the existing exit-0 contract
        self.assertIn("7 check(s) unverified", p.stdout)

    def test_wrong_typed_deployment_type_fails(self):
        self.assertEqual(get(preflight.evaluate(healthy(fsx_deployment_type=5)), "fsx_multi_az").status, "fail")

    def test_non_dict_facts_do_not_raise(self):
        self.assertEqual(len(preflight.evaluate([1])), 9)

    def _run(self, facts):
        env = dict(os.environ, PYTHONPATH=os.path.abspath(SRC))
        return subprocess.run([sys.executable, "-m", "onboarding.preflight"], input=json.dumps(facts),
                              capture_output=True, text=True, env=env)

    def test_cli_exit_codes(self):
        p = self._run(healthy())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("fsx_multi_az", p.stdout)
        self.assertEqual(self._run(healthy(fsx_deployment_type="SINGLE_AZ_1")).returncode, 1)

class PreflightMessagesTest(unittest.TestCase):
    def _cli_json(self, facts):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "pf.json")
            r = subprocess.run([sys.executable, "-m", "onboarding.preflight", "--json-out", out],
                               input=json.dumps(facts), capture_output=True, text=True,
                               env={**os.environ, "PYTHONPATH": SRC})
            with open(out) as f:
                return r, json.load(f)

    def test_json_out_written(self):
        r, doc = self._cli_json(healthy(iscsi_sessions=[1, 2]))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(doc["result"], "warn")
        self.assertTrue(doc["checks"])
        self.assertTrue(all(len(c) == 3 and c[1] in ("PASS", "WARN", "FAIL") for c in doc["checks"]))
        self.assertIn("PASS", r.stdout)  # human table still printed

    def test_json_out_fail(self):
        r, doc = self._cli_json(healthy(mpio_claimed=False))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(doc["result"], "fail")

    def test_json_out_pass_and_detail_truncated(self):
        r, doc = self._cli_json(healthy())
        self.assertEqual(doc["result"], "pass")
        self.assertTrue(all(len(c[2]) <= 120 for c in doc["checks"]))

    def test_mpio_fail_names_the_fix(self):
        c = get(preflight.evaluate(healthy(mpio_claimed=False)), "mpio_claimed")
        self.assertEqual(c.status, "fail")
        self.assertIn("Enable-MSDSMAutomaticClaim -BusType iSCSI -Confirm:$false", c.detail)

    def test_an_iqn_that_is_not_the_hosts_fails(self):  # #279
        c = get(preflight.evaluate(healthy(host_iqn="iqn.1991-05.com.microsoft:app02.example.com")), "host_iqn")
        self.assertEqual(c.status, "fail")
        self.assertIn("app02.example.com is not this host's IQN", c.detail)
        self.assertIn("reports iqn.1991-05.com.microsoft:app01.example.com", c.detail)
        self.assertFalse(preflight.ok(preflight.evaluate(healthy(host_iqn="iqn.1991-05.com.microsoft:app02"))))

    def test_iqn_comparison_ignores_case(self):  # #279: Windows may report another case than the one typed
        c = get(preflight.evaluate(healthy(host_iqn="IQN.1991-05.com.microsoft:APP01.example.com")), "host_iqn")
        self.assertEqual(c.status, "pass")

    def test_a_given_iqn_that_cannot_be_compared_warns(self):  # #279: was a pass before
        c = get(preflight.evaluate(healthy(host_iqn_actual=None, ssm_online=False)), "host_iqn")
        self.assertEqual(c.status, "warn")
        self.assertIn("could not be compared", c.detail)

    def test_wrong_typed_actual_iqn_warns(self):
        c = get(preflight.evaluate(healthy(host_iqn_actual=5)), "host_iqn")
        self.assertEqual(c.status, "warn")
        self.assertIn("unexpected type", c.detail)

    def test_empty_iqn_hints_at_the_iscsi_service(self):
        c = get(preflight.evaluate(healthy(host_iqn=None)), "host_iqn")
        self.assertEqual(c.status, "warn")
        self.assertIn("Microsoft iSCSI service", c.detail)

    def test_sessions_per_lif(self):
        ok = get(preflight.evaluate(healthy(iscsi_sessions=[2, 2])), "iscsi_sessions")
        self.assertEqual(ok.status, "pass")
        one = get(preflight.evaluate(healthy(iscsi_sessions=[1, 1])), "iscsi_sessions")
        self.assertEqual(one.status, "warn")
        self.assertIn("expects 2", one.detail)
        missing_lif = get(preflight.evaluate(healthy(iscsi_sessions=[2])), "iscsi_sessions")
        self.assertEqual(missing_lif.status, "warn")
        self.assertEqual(get(preflight.evaluate(healthy(iscsi_sessions=[])), "iscsi_sessions").status, "warn")
        self.assertEqual(get(preflight.evaluate(healthy(iscsi_sessions=None)), "iscsi_sessions").status, "warn")
        self.assertEqual(get(preflight.evaluate(healthy(iscsi_sessions=["x"])), "iscsi_sessions").status, "warn")


if __name__ == "__main__":
    unittest.main()
