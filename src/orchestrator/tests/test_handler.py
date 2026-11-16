import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn import handler  # noqa: E402

LAB_EVENTS = [
    {"action": "lab_setup", "iqn": "iqn.x:a", "igroup": "g1", "luns": []},
    {"action": "lab_cleanup", "consistencyGroup": "cg_app01"},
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
            orch.lab_setup.assert_not_called()
            orch.lab_cleanup.assert_not_called()

    def test_refused_unless_exactly_true(self):
        for flag in ("false", "", "True", "1"):
            for ev in LAB_EVENTS:
                _, res = self._call(ev, flag)
                self.assertIsInstance(res, ValueError, flag)

    def test_allowed_when_enabled(self):
        orch, _ = self._call(LAB_EVENTS[0], "true")
        orch.lab_setup.assert_called_once()
        orch, _ = self._call(LAB_EVENTS[1], "true")
        orch.lab_cleanup.assert_called_once_with("cg_app01")

    def test_other_actions_unaffected(self):
        orch, _ = self._call({"action": "sweep"}, None)
        orch.sweep.assert_called_once()
        orch, _ = self._call({"action": "teardown", "instanceId": "i-0aaaaaaaaaaaaaaaa"}, "false")
        orch.teardown.assert_called_once_with("i-0aaaaaaaaaaaaaaaa")


if __name__ == "__main__":
    unittest.main()
