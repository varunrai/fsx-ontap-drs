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
            orch.lab.lab_setup.assert_not_called()
            orch.lab.lab_cleanup.assert_not_called()

    def test_refused_unless_exactly_true(self):
        for flag in ("false", "", "True", "1"):
            for ev in LAB_EVENTS:
                _, res = self._call(ev, flag)
                self.assertIsInstance(res, ValueError, flag)

    def test_allowed_when_enabled(self):
        orch, _ = self._call(LAB_EVENTS[0], "true")
        orch.lab.lab_setup.assert_called_once()
        orch, _ = self._call(LAB_EVENTS[1], "true")
        orch.lab.lab_cleanup.assert_called_once_with("cg_app01")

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
        orch.restore_luns.assert_called_once_with("APP01", None, "APP01", True)
        orch, _ = self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01"})
        orch.restore_luns.assert_called_once_with("APP01", None, "APP01", False)

    def test_restore_luns_dry_run_must_be_a_boolean(self):
        """review #193: a quoted "true" must not become a real restore."""
        for bad in ("true", "false", 1, None):
            with self.assertRaisesRegex(ValueError, "dryRun"):
                self._call({"action": "restore_luns", "hostname": "APP01", "confirmHostname": "APP01", "dryRun": bad})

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
        orch.ontap.get.assert_called_once_with("/x", a=1)
        orch = mock.MagicMock()
        orch.ontap.get.side_effect = ["r1", "r2"]
        _, res = self._call({"action": "ontap_get", "requests": [{"path": "/x"}, {"path": "/y"}]}, orch)
        self.assertEqual(res, ["r1", "r2"])


if __name__ == "__main__":
    unittest.main()
