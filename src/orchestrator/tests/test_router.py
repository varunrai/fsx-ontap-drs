"""#125: one orchestrator, several backends (FSx for ONTAP file systems): routing."""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn import logic  # noqa: E402
from drs_fsxn.backends import Backend  # noqa: E402
from drs_fsxn.logic import FailClosed, SafetyError  # noqa: E402
from drs_fsxn.ontap import OntapError  # noqa: E402
from drs_fsxn.router import Router  # noqa: E402
from drs_fsxn.workflows import Orchestrator  # noqa: E402
from fakes import FakeOntap  # noqa: E402
from test_workflows import DR, HOST_PARAM, SRC, build  # noqa: E402


class CountingAws:
    """Passes every call to the fake and records its name."""

    def __init__(self, aws):
        self._aws, self.calls = aws, []

    def __getattr__(self, name):
        target = getattr(self._aws, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self.calls.append(name)
            return target(*args, **kwargs)
        return call


def backend(name, prefix="/drs-fsxn", host=None):
    return Backend(name, host or f"198.51.100.{len(name) + ord(name[0]) % 50}", f"arn:secret:{name}", "svm1", "",
                   prefix)


def router(names=("a", "b"), owner="b", prefixes=None, ontap_fails=(), named=True):
    """A Router over backends `names`; the host APP01 (record, LUNs, DRS launch DR) lives on `owner`.

    Returns (router, ontaps by name, the shared fake aws, CountingAws, made: names whose ONTAP client was built)."""
    orch, built_ontap, aws = build()
    prefixes = prefixes or {}
    backends = {n: backend(n, prefixes.get(n, "/drs-fsxn"), host=f"198.51.100.{i + 10}") for i, n in enumerate(names)}
    ontaps = {n: (built_ontap if n == owner else FakeOntap()) for n in names}
    if owner in backends:
        rec = json.loads(aws.params.pop(HOST_PARAM))
        if owner != logic.DEFAULT_BACKEND and named:
            rec["backend"] = owner
        aws.params[f"{backends[owner].param_prefix}/host/APP01"] = json.dumps(rec)
    made = []

    def make_ontap(b):
        made.append(b.name)
        if b.name in ontap_fails:
            raise RuntimeError(f"secret {b.secret_arn} unreadable")
        return ontaps[b.name]

    def make_orchestrator(cfg, ontap, aws_):
        return Orchestrator(cfg, ontap, aws_, sleep=orch.sleep, clock=orch.clock)

    counting = CountingAws(aws)
    return Router(orch.cfg, backends, counting, make_ontap, make_orchestrator), ontaps, aws, counting, made


class RouterTests(unittest.TestCase):
    def test_single_backend_passthrough(self):
        # The same calls, in the same order, as the orchestrator alone (no lookup, no extra AWS call).
        direct, _, direct_aws = build()
        counted = CountingAws(direct_aws)
        direct.aws = counted
        expected = direct.prepare(DR)
        r, _, _, counting, _ = router(names=("default",), owner="default")
        got = r.prepare(DR)
        self.assertEqual(got["mode"], expected["mode"])
        self.assertTrue(got["planB64"])
        self.assertEqual(counting.calls, counted.calls)
        self.assertEqual(set(r.teardown(DR)), {"instanceId", "removed"})
        self.assertNotIn("backends", r.sweep())

    def test_drill_routes_to_host_backend(self):
        r, ontaps, _, _, made = router()
        self.assertEqual(r.prepare(DR)["mode"], logic.DRILL)
        self.assertTrue([v for v in ontaps["b"].vols if v.startswith("drl_")])
        self.assertEqual((ontaps["a"].vols, ontaps["a"].calls), ({}, []))
        self.assertEqual(made, ["b"])  # a's secret is never read

    def test_host_actions_route_by_hostname(self):
        r, _, _, _, made = router()
        with self.assertRaisesRegex(FailClosed, "stopped|running"):  # reached b's restore_luns checks
            r.restore_luns("app01", confirm_hostname="APP01", dry_run=True)
        self.assertEqual(made, ["b"])

    def test_unknown_backend_fails_closed(self):
        r, _, aws, _, made = router()
        rec = json.loads(aws.params[HOST_PARAM])
        aws.params[HOST_PARAM] = json.dumps({**rec, "backend": "c"})
        with self.assertRaisesRegex(FailClosed, "'c'.*not in the registry"):
            r.prepare(DR)
        self.assertEqual(made, [])

    def test_ambiguous_host_fails_closed(self):
        r, _, aws, _, _ = router(prefixes={"b": "/drs-fsxn2"})
        rec = json.loads(aws.params["/drs-fsxn2/host/APP01"])
        aws.params[HOST_PARAM] = json.dumps({k: v for k, v in rec.items() if k != "backend"} | {"backend": "a"})
        with self.assertRaisesRegex(FailClosed, "several backends"):
            r.prepare(DR)

    def test_record_under_wrong_prefix_fails_closed(self):
        r, _, aws, _, _ = router(prefixes={"b": "/drs-fsxn2"})
        aws.params[HOST_PARAM] = aws.params.pop("/drs-fsxn2/host/APP01")  # names b, sits under a's prefix
        with self.assertRaisesRegex(FailClosed, "/drs-fsxn2"):
            r.prepare(DR)

    def test_unregistered_host_fails_closed(self):
        r, _, aws, _, _ = router()
        aws.params.clear()
        with self.assertRaisesRegex(FailClosed, "not registered"):
            r.prepare(DR)
        with self.assertRaisesRegex(FailClosed, "not registered"):
            r.ensure_ladder("app01", ["hourly:3"])

    def test_not_drs_instance_goes_to_fallback(self):
        # As with one backend: no DRS signals means the launch type cannot be determined (fail closed).
        r, _, aws, _, made = router()
        aws.ri.clear()
        with self.assertRaisesRegex(FailClosed, "cannot determine launch type"):
            r.prepare("i-0dddddddddddddddd")
        self.assertEqual(made, ["a"])

    def test_diagnostic_launch_is_noop_even_unregistered(self):
        r, _, aws, _, _ = router()
        aws.jobs["drsjob-1"] = {"initiatedBy": "DIAGNOSTIC"}
        aws.params.clear()
        self.assertEqual(r.prepare(DR)["mode"], logic.NOOP)

    def test_teardown_fans_out_and_raises_after_all(self):
        r, ontaps, _, _, _ = router()
        r.prepare(DR)

        def broken(*a, **k):
            raise OntapError("a unreachable")
        ontaps["a"].volumes = broken
        with self.assertRaisesRegex(RuntimeError, "'a'"):
            r.teardown(DR)
        self.assertFalse([v for v in ontaps["b"].vols if v.startswith("drl_")])

    def test_teardown_keeps_a_safety_error(self):
        r, ontaps, _, _, _ = router()

        def unsafe(*a, **k):
            raise SafetyError("clone mapped to a foreign igroup")
        ontaps["a"].volumes = unsafe
        with self.assertRaisesRegex(SafetyError, "backend 'a'"):
            r.teardown(DR)

    def test_teardown_result_names_every_backend(self):
        r, _, _, _, _ = router()
        r.prepare(DR)
        out = r.teardown(DR)
        self.assertEqual(sorted(out["backends"]), ["a", "b"])
        self.assertTrue(any(x.startswith("volume:drl_") for x in out["backends"]["b"]["removed"]))

    def test_sweep_isolates_a_failing_backend(self):
        r, _, aws, _, _ = router(ontap_fails=("a",))
        out = r.sweep()
        self.assertIn("RuntimeError", out["backends"]["a"]["error"])
        self.assertIn("tornDown", out["backends"]["b"])
        self.assertTrue(any("sweep failed on backend a" in n[0] for n in aws.notifications))
        out = r.ladder_check()
        self.assertIn("error", out["backends"]["a"])
        self.assertNotIn("error", out["backends"]["b"])

    def test_backends_without_time_left_are_skipped_and_reported(self):  # #290
        for action in ("ladder_check", "sweep"):
            r, _, aws, _, _ = router()
            t = [0.0]
            r._clock, r.deadline = (lambda: t[0]), 540.0
            real_get = r._get

            def slow_get(name, real_get=real_get):
                if name == "a":
                    t[0] += 400  # backend a waited out an unreachable ONTAP
                return real_get(name)
            r._get = slow_get
            out = getattr(r, action)()
            self.assertNotIn("error", out["backends"]["a"], action)
            self.assertIn("TimeoutError: not run", out["backends"]["b"]["error"], action)
            self.assertTrue(any(f"{action} failed on backend b" in n[0] for n in aws.notifications), action)

    def test_without_a_deadline_every_backend_runs(self):  # #290: tests, scripts and the default
        r, _, _, _, _ = router()
        self.assertIsNone(r.deadline)
        out = r.ladder_check()
        self.assertFalse([n for n, res in out["backends"].items() if "error" in res])

    def test_register_refuses_other_backend(self):
        r, _, _, _, _ = router()
        with self.assertRaisesRegex(ValueError, "registered on backend 'b'"):
            r.register_source("app01", SRC, backend="a")
        self.assertEqual(r.register_source("app01", SRC, backend="b")["host"]["backend"], "b")

    def test_register_passes_drop_to_the_backend(self):  # #252
        r, _, _, _, _ = router()
        target = r.backend("b")
        with mock.patch.object(target, "register_source", return_value={"host": {}}) as reg:
            r.register_source("app01", SRC, backend="b", drop=["consistencyGroup"])
        reg.assert_called_once_with("app01", SRC, None, None, drop=["consistencyGroup"])

    def test_default_resolution(self):
        r, _, _, _, _ = router()
        with self.assertRaisesRegex(ValueError, "backend"):
            r.backend()
        with self.assertRaisesRegex(ValueError, "'c'"):
            r.backend("c")
        self.assertEqual(r.backend("a").cfg.backend, "a")
        r, _, _, _, _ = router(names=("default", "b"))
        self.assertEqual(r.backend().cfg.backend, "default")
        r, _, _, _, _ = router(names=("x",), owner="x")
        self.assertEqual(r.backend().cfg.backend, "x")

    def test_early_trigger_needs_no_lookup(self):
        r, _, _, counting, made = router()
        r.early_trigger(DR)
        self.assertNotIn("recovery_instance", counting.calls)
        self.assertNotIn("get_json_param", counting.calls)
        self.assertEqual(made, ["a"])

    def test_drs_lookups_memoized(self):
        r, _, _, counting, _ = router()
        r.prepare(DR)
        self.assertEqual(counting.calls.count("recovery_instance"), 1)
        self.assertEqual(counting.calls.count("source_server"), 1)



class ReviewFixTests(unittest.TestCase):
    """Final review of #125 phase 1."""

    # Critical 1: backends sharing a prefix must not share ladder_check samples (volume names repeat across SVMs).
    def test_ladder_samples_are_per_backend(self):
        from drs_fsxn.config import Config
        self.assertEqual(Config(svm="s").ladder_param("data"), "/drs-fsxn/ladder/data")  # default: unchanged
        self.assertEqual(Config(svm="s", backend="b").ladder_param("data"), "/drs-fsxn/ladder/b/data")
        r, ontaps, aws, _, _ = router()
        ontaps["b"].vols["app01_data"]["space"] = {"size": 100 * 2 ** 30, "snapshot": {"used": 10 * 2 ** 30}}
        r.ladder_check()
        written = [k for k in aws.params if "/ladder/" in k]
        self.assertTrue(written)
        self.assertTrue(all(k.startswith("/drs-fsxn/ladder/b/") for k in written), written)

    # Important 2: a record without "backend" under a prefix only one backend uses belongs to that backend.
    def test_unnamed_record_on_its_own_prefix_belongs_to_that_backend(self):
        r, ontaps, _, _, _ = router(prefixes={"b": "/drs-fsxn2"}, named=False)
        self.assertEqual(r.prepare(DR)["mode"], logic.DRILL)
        self.assertTrue([v for v in ontaps["b"].vols if v.startswith("drl_")])
        self.assertIn("APP01", json.dumps(r.sweep()["backends"]["b"]))  # its walk sees it too

    def test_unnamed_record_on_a_shared_prefix_without_default_fails_closed_and_is_reported(self):
        r, _, aws, _, _ = router(named=False)  # a and b share /drs-fsxn, no "default"
        with self.assertRaisesRegex(FailClosed, "names no backend"):
            r.prepare(DR)
        out = r.sweep()
        self.assertIn("/drs-fsxn/host/APP01", out["unowned"])
        self.assertTrue(any("not owned by any backend" in n[0] for n in aws.notifications))

    def test_record_of_an_unknown_backend_is_reported_by_the_walks(self):
        r, _, aws, _, _ = router()
        rec = json.loads(aws.params[HOST_PARAM])
        aws.params[HOST_PARAM] = json.dumps({**rec, "backend": "c"})
        self.assertIn(HOST_PARAM, r.ladder_check()["unowned"])
        self.assertIn(HOST_PARAM, r.sweep()["unowned"])

    def test_owned_records_are_not_reported(self):
        r, _, _, _, _ = router()
        self.assertEqual(r.sweep()["unowned"], [])

    # Important 3: a routing failure after the network was opened must still contain the instance and alert.
    def test_finalize_routing_failure_isolates_and_fails_closed(self):
        for call in (lambda r: r.finalize(DR, logic.DRILL, "APP01", "Failed", "x"),
                     lambda r: r.finalize(DR, logic.DRILL, "APP01"),
                     lambda r: r.verify_sessions(DR)):
            r, _, aws, _, _ = router()
            aws.sgs[DR] = ["sg-iso", "sg-drill-iscsi"]
            rec = json.loads(aws.params[HOST_PARAM])
            aws.params[HOST_PARAM] = json.dumps({**rec, "backend": "c"})
            with self.assertRaisesRegex(FailClosed, "isolated"):
                call(r)
            self.assertEqual(aws.sgs[DR], ["sg-iso"])

    def test_unreadable_record_fails_closed(self):
        r, _, aws, _, _ = router()
        aws.params[HOST_PARAM] = "{not json"
        with self.assertRaisesRegex(FailClosed, "unreadable"):
            r.prepare(DR)


if __name__ == "__main__":
    unittest.main()
