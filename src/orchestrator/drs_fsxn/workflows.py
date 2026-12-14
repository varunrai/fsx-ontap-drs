"""Drill / recovery / teardown workflows. Dependencies (ONTAP client, AWS adapter) are injected.

Safety model (see docs/validation/evidence.md):
  1. Every DRS-launched instance boots in an ISOLATED security group with no iSCSI egress.
  2. prepare      - decide mode (fail closed), build drill clones or fence + rotate the production IQN.
  3. guest        - set the unique IQN the orchestrator assigned (drill-<id> / <host>-<id>).
  4. open_network - only now allow iSCSI (drill: drill SG, recovery: production SG).
  5. guest        - log in, online disks, restart services.
  6. finalize     - verify no session uses an unexpected IQN, otherwise re-isolate (containment).
"""

import base64
import json

from .base import OrchestratorBase
from .config import Config, normalize_host  # noqa: F401 - re-exported
from .drill import DrillMixin
from .lab import LabTools
from .launch import LaunchMixin
from . import logic
from .logic import DRILL, NOOP, FailClosed
from .onboarding import OnboardingMixin
from .recovery import RecoveryMixin
from .ladder_check import LadderCheckMixin
from .restore import RestoreMixin
from .restore_points import RestorePointsMixin


def _as_bool(value):
    """Host-record and Automation values arrive as bool or as the string 'true'/'false'."""
    return str(value).lower() == "true"


def encode_plan(plan):
    return base64.b64encode(json.dumps(plan, separators=(",", ":")).encode()).decode()


def _option(explicit, record, key, default):
    """Automation parameter 'default' (or None) defers to the host record."""
    if explicit in (None, "", "default"):
        return record.get(key, default)
    return explicit


class Orchestrator(DrillMixin, RecoveryMixin, LaunchMixin, OnboardingMixin, LadderCheckMixin, RestoreMixin,
                   RestorePointsMixin, OrchestratorBase):
    """The workflows, one mixin per concern (drill.py, recovery.py, launch.py, onboarding.py, ladder_check.py, restore.py,
    restore_points.py) on the shared base."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lab = LabTools(self.cfg, self.ontap)

    def prepare(self, instance_id, mode_override="auto", allow_fence_stop=None, snapshot_selection=None,
                execution_id=None):
        self._assert_starter(instance_id, execution_id, mode_override, allow_fence_stop)
        mode, reason, ri = self._detect(instance_id, mode_override)
        self._note(f"mode={mode} ({reason})")
        if mode == NOOP:
            return {"mode": NOOP, "reason": reason, "hostname": "", "planB64": "", "notes": self.log}
        host, rec, hints = self._host_of(ri)
        expected_iqn = self._expected_iqn(mode, host, instance_id)
        self._instance_sessions(instance_id, expected_iqn)

        targets = self.ontap.iscsi_lifs(self.cfg.svm)
        if not targets:
            raise FailClosed(f"no iSCSI LIFs on SVM {self.cfg.svm}")
        ctx = {"instance_id": instance_id, "job_id": ri.get("jobID"), "host": host, "rec": rec,
               "ri": ri, "hints": hints, "targets": targets}
        if mode == DRILL:
            sel = _option(snapshot_selection, rec, "snapshotSelection", logic.DEFAULT_SELECTION)
            plan = self._prepare_drill(ctx, sel)
        else:
            fence = _as_bool(_option(allow_fence_stop, rec, "allowFenceStop", False))
            plan = self._prepare_recovery(ctx, fence)
        return {"mode": mode, "reason": reason, "hostname": host, "planB64": encode_plan(plan), "notes": self.log}
