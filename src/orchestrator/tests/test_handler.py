import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn import handler  # noqa: E402

LAB_EVENTS = [
    {"action": "lab_setup", "iqn": "iqn.x:a", "igroup": "g1", "luns": []},
    {"action": "lab_cleanup", "consistencyGroup": "cg_app01"},
    {"action": "lab_release_ladder"},
]


class LabActionGateTests(unittest.TestCase):
    def _call(self, event, flag):
        env = {} if flag is None else {"ENABLE_LAB_ACTIONS": flag}
        orch = mock.MagicMock()
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(handler, "_build", return_value=orch):
            if flag is None:
                os.environ.pop("ENABLE_LAB_ACTIONS", None)
            try:
                return orch, handler.lambda_handler(event, None)
            except ValueError as e:
                return orch, e

    def test_refused_by_default(self):
        for ev in LAB_EVENTS:
            orch, res = self._call(ev, None)
            self.assertIsInstance(res, ValueError)
            self.assertIn("lab actions are disabled", str(res))
            orch.backend.return_value.lab.lab_setup.assert_not_called()
            orch.backend.return_value.lab.lab_cleanup.assert_not_called()

    def test_refused_unless_exactly_true(self):
        for flag in ("false", "", "True", "1"):
            for ev in LAB_EVENTS:
                _, res = self._call(ev, flag)
                self.assertIsInstance(res, ValueError, flag)

    def test_allowed_when_enabled(self):
        orch, _ = self._call(LAB_EVENTS[0], "true")
        orch.backend.return_value.lab.lab_setup.assert_called_once()
        orch, _ = self._call(LAB_EVENTS[1], "true")
        orch.backend.return_value.lab.lab_cleanup.assert_called_once_with("cg_app01")
        orch.backend.assert_called_once_with(None)

    def test_other_actions_unaffected(self):
        orch, _ = self._call({"action": "sweep"}, None)
        orch.sweep.assert_called_once()
        orch, _ = self._call({"action": "teardown", "instanceId": "i-0aaaaaaaaaaaaaaaa"}, "false")
        orch.teardown.assert_called_once_with("i-0aaaaaaaaaaaaaaaa")


class DispatchTests(unittest.TestCase):
    def _call(self, event, orch=None):
        orch = orch or mock.MagicMock()
        with mock.patch.object(handler, "_build", return_value=orch):
            return orch, handler.lambda_handler(event, None)

    def test_prepare_passes_the_execution_id(self):  # #316
        orch, _ = self._call({"action": "prepare", "instanceId": "i-0123456789abcdef0", "executionId": "e-1"})
        self.assertEqual(orch.prepare.call_args.kwargs["execution_id"], "e-1")

    def test_unknown_action_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown action 'nope'"):
            self._call({"action": "nope"})
        with self.assertRaisesRegex(ValueError, "unknown action 'None'"):
            self._call({})

    def test_every_documented_action_has_a_handler(self):
        documented = {"prepare", "open_network", "verify_sessions", "finalize", "early_trigger", "teardown", "sweep",
                      "register_source", "lab_setup", "lab_cleanup", "inspect", "ontap_get", "preflight_facts",
                      "ensure_ladder", "lab_release_ladder", "restore_luns", "ladder_check", "clear_anomaly"}
        self.assertEqual(set(handler._actions(mock.MagicMock())), documented)

    def test_restore_luns_is_routed(self):
        orch, _ = self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01",
                              "dryRun": True})
        orch.restore_luns.assert_called_once_with("APP01", None, "APP01", True, False)
        orch, _ = self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01"})
        orch.restore_luns.assert_called_once_with("APP01", None, "APP01", False, False)
        orch, _ = self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01",
                              "snapshot": "s1", "allowAfterAnomaly": True})
        orch.restore_luns.assert_called_once_with("APP01", "s1", "APP01", False, True)

    def test_restore_luns_dry_run_must_be_a_boolean(self):
        """review #193: a quoted "true" must not become a real restore."""
        for bad in ("true", "false", 1, None):
            with self.assertRaisesRegex(ValueError, "dryRun"):
                self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01", "dryRun": bad})

    def test_restore_luns_allow_after_anomaly_must_be_a_boolean(self):
        """#274: a quoted "false" must not lift the anomaly check."""
        for bad in ("true", "false", 1, None):
            with self.assertRaisesRegex(ValueError, "allowAfterAnomaly"):
                self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01",
                            "allowAfterAnomaly": bad})

    def test_ladder_check_and_clear_anomaly_are_routed(self):
        orch, _ = self._call({"action": "ladder_check"})
        orch.ladder_check.assert_called_once_with()
        orch, _ = self._call({"action": "clear_anomaly", "hostname": "APP01", "confirmHostname": "APP01",
                              "reason": "false positive"})
        orch.clear_anomaly.assert_called_once_with("APP01", "APP01", "false positive")

    def test_ensure_ladder_is_routed(self):
        sched = [{"schedule": "hourly", "count": 24, "retentionHours": 24}]
        orch, _ = self._call({"action": "ensure_ladder", "hostname": "APP01", "schedules": sched})
        orch.ensure_ladder.assert_called_once_with("APP01", sched, True)

    def test_state_change_events_map_to_early_trigger_or_teardown(self):
        for state, method in (("running", "early_trigger"), ("terminated", "teardown")):
            orch, _ = self._call({"detail-type": "EC2 Instance State-change Notification",
                                  "detail": {"state": state, "instance-id": "i-0aaaaaaaaaaaaaaaa"}})
            getattr(orch, method).assert_called_once_with("i-0aaaaaaaaaaaaaaaa")

    def test_fail_closed_is_notified_and_reraised(self):
        orch = mock.MagicMock()
        orch.teardown.side_effect = handler.FailClosed("unsafe")
        with self.assertRaises(handler.FailClosed):
            self._call({"action": "teardown", "instanceId": "i-0aaaaaaaaaaaaaaaa"}, orch)
        subject = orch.aws.notify.call_args[0][1]
        self.assertEqual(subject, "DRS-FSxN teardown FAILED CLOSED")

    def test_ontap_get_single_and_batch(self):
        orch, _ = self._call({"action": "ontap_get", "path": "/x", "params": {"a": 1}})
        orch.backend.return_value.ontap.get.assert_called_once_with("/x", a=1)
        orch = mock.MagicMock()
        orch.backend.return_value.ontap.get.side_effect = ["r1", "r2"]
        _, res = self._call({"action": "ontap_get", "requests": [{"path": "/x"}, {"path": "/y"}]}, orch)
        self.assertEqual(res, ["r1", "r2"])


class BackendTests(unittest.TestCase):
    """#125: the Lambda builds a Router over the backend registry; events may name a backend."""

    def _call(self, event):
        orch = mock.MagicMock()
        with mock.patch.dict(os.environ, {"ENABLE_LAB_ACTIONS": "true"}), \
                mock.patch.object(handler, "_build", return_value=orch):
            handler.lambda_handler(event, None)
        return orch

    def test_backend_is_passed(self):
        orch = self._call({"action": "lab_cleanup", "consistencyGroup": "c", "backend": "b"})
        orch.backend.assert_called_once_with("b")
        orch.backend.return_value.lab.lab_cleanup.assert_called_once_with("c")
        orch = self._call({"action": "ontap_get", "path": "/x", "backend": "b"})
        orch.backend.assert_called_once_with("b")
        orch = self._call({"action": "preflight_facts", "iqn": "iqn.1991-05.com.microsoft:app01", "backend": "b"})
        orch.backend.assert_called_once_with("b")
        orch = self._call({"action": "register_source", "hostname": "APP01", "instanceId": "i-0aaaaaaaaaaaaaaaa",
                           "backend": "b"})
        orch.register_source.assert_called_once_with("APP01", "i-0aaaaaaaaaaaaaaaa", None, None, backend="b", drop=None)
        orch = self._call({"action": "register_source", "hostname": "APP01", "instanceId": "i-0aaaaaaaaaaaaaaaa",
                           "drop": ["consistencyGroup"]})  # #252
        orch.register_source.assert_called_once_with("APP01", "i-0aaaaaaaaaaaaaaaa", None, None, backend=None,
                                                     drop=["consistencyGroup"])
        orch = self._call({"action": "inspect", "backend": "b"})
        orch.inspect.assert_called_once_with(None, backend="b")

    def _preflight(self, multi, svm):
        router = mock.MagicMock()
        router.multi = multi
        router.backend.return_value.cfg.svm = "svm_test"
        router.backend.return_value.cfg.backend = "test"
        with mock.patch.object(handler, "gather_preflight_facts", return_value={"luns": []}) as gather:
            event = {"action": "preflight_facts", "iqn": "iqn.1991-05.com.microsoft:app05", "backend": "test"}
            if svm:
                event["svm"] = svm
            return handler._preflight_facts(router, event), gather

    def test_preflight_facts_svm_of_another_backend_refused(self):
        # #242: with several backends, an SVM that is not the named backend's would read another backend's SVM
        with self.assertRaisesRegex(ValueError, "svm_drs.*not.*svm_test"):
            self._preflight(True, "svm_drs")

    def test_preflight_facts_backend_svm_used(self):
        res, gather = self._preflight(True, None)
        self.assertEqual(res["svm"], "svm_test")
        self.assertEqual(gather.call_args[0][1], "svm_test")
        res, _ = self._preflight(True, "svm_test")
        self.assertEqual(res["svm"], "svm_test")

    def test_preflight_facts_single_backend_keeps_the_override(self):
        res, _ = self._preflight(False, "svm_other")
        self.assertEqual(res["svm"], "svm_other")

    def setUp(self):
        handler._reset()
        self.addCleanup(handler._reset)

    def test_build_without_registry(self):
        env = {"ONTAP_HOST": "198.51.100.5", "ONTAP_SECRET_ARN": "arn:secret:a", "SVM_NAME": "svm1",
               "PARAM_PREFIX": "/drs-fsxn"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(handler, "AwsAdapter") as adapter, \
                mock.patch.object(handler, "OntapClient") as client:
            adapter.return_value.secret_json.return_value = {"username": "u", "password": "p"}
            router = handler._build()
            self.assertIsInstance(router, handler.Router)
            self.assertEqual(sorted(router.backends), ["default"])
            adapter.return_value.secret_json.assert_not_called()  # no secret read until ONTAP is needed
            adapter.return_value.get_json_param.assert_not_called()
            self.assertEqual(router.backend().cfg.svm, "svm1")
            adapter.return_value.secret_json.assert_called_once_with("arn:secret:a")
            client.assert_called_once_with("198.51.100.5", "u", "p", verify_tls=False)

    def test_build_with_registry(self):
        env = {"BACKENDS_PARAM": "/drs-fsxn/backends", "PARAM_PREFIX": "/drs-fsxn"}  # phase 2: no SVM_NAME
        reg = {"a": {"ontapHost": "198.51.100.5", "secretArn": "arn:a", "svm": "svm1"},
               "b": {"ontapHost": "198.51.100.6", "secretArn": "arn:b", "svm": "svm2", "paramPrefix": "/drs-fsxn2"}}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(handler, "AwsAdapter") as adapter, \
                mock.patch.object(handler, "OntapClient"):
            adapter.return_value.get_json_param.return_value = reg
            router = handler._build()
            self.assertEqual(sorted(router.backends), ["a", "b"])
            self.assertEqual(router.backend("b").cfg.param_prefix, "/drs-fsxn2")
            adapter.return_value.get_json_param.return_value = None
            with self.assertRaisesRegex(ValueError, "/drs-fsxn/backends"):
                handler._build()

    ENV = {"ONTAP_HOST": "198.51.100.5", "ONTAP_SECRET_ARN": "arn:secret:a", "SVM_NAME": "svm1"}

    def test_a_warm_container_reuses_the_clients_and_the_secret(self):  # #328
        clock = [1000.0]
        with mock.patch.dict(os.environ, self.ENV, clear=True), mock.patch.object(handler, "AwsAdapter") as adapter, \
                mock.patch.object(handler, "OntapClient"), mock.patch.object(handler.time, "time", lambda: clock[0]):
            adapter.return_value.secret_json.return_value = {"username": "u", "password": "p"}
            handler._build().backend()
            handler._build().backend()
            self.assertEqual(adapter.call_count, 1)  # one set of boto3 clients
            self.assertEqual(adapter.return_value.secret_json.call_count, 1)
            clock[0] += handler.SECRET_TTL_SECONDS
            handler._build().backend()
            self.assertEqual(adapter.return_value.secret_json.call_count, 2)  # read again after the TTL

    def test_an_ontap_401_drops_the_cached_secrets(self):
        from drs_fsxn.ontap import OntapError
        handler._CACHE["secrets"]["arn:secret:a"] = (handler.time.time(), {"username": "u", "password": "old"})
        orch = mock.Mock()
        orch.ladder_check.side_effect = OntapError("GET /cluster -> HTTP 401: unauthorized")
        with mock.patch.object(handler, "_build", return_value=orch), self.assertRaises(OntapError):
            handler.lambda_handler({"action": "ladder_check"}, None)
        self.assertEqual(handler._CACHE["secrets"], {})
        handler._CACHE["secrets"]["arn:secret:a"] = (handler.time.time(), {"username": "u", "password": "p"})
        orch.ladder_check.side_effect = OntapError("GET /cluster -> HTTP 500: busy")
        with mock.patch.object(handler, "_build", return_value=orch), self.assertRaises(OntapError):
            handler.lambda_handler({"action": "ladder_check"}, None)
        self.assertIn("arn:secret:a", handler._CACHE["secrets"])  # any other error keeps it


if __name__ == "__main__":
    unittest.main()
