import base64
import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from drs_fsxn import logic  # noqa: E402
from drs_fsxn.logic import FailClosed, SafetyError  # noqa: E402
from drs_fsxn.ontap import OntapConnectionError, OntapError  # noqa: E402
from drs_fsxn.workflows import Config, Orchestrator  # noqa: E402
from fakes import FakeAws, FakeOntap  # noqa: E402

SRC = "i-0aaaaaaaaaaaaaaaa"
DR = "i-0bbbbbbbbbbbbbbbb"
PROD_IQN = "iqn.1991-05.com.microsoft:app01"
HOST_PARAM = "/drs-fsxn/host/APP01"


class HelperTests(unittest.TestCase):
    def test_instance_id_round_trips_through_the_drill_tag(self):
        self.assertEqual(logic.instance_id_from_tag(logic.drill_tag(DR)), DR)

    def test_validate_instance_id_rejects_garbage(self):
        logic.validate_instance_id(DR)
        for bad in (None, "", "vol-0123456789abcdef0", "i-xyz"):
            with self.assertRaises(ValueError):
                logic.validate_instance_id(bad)

    def test_clone_name_is_capped_at_the_ontap_limit(self):
        self.assertEqual(len(logic.clone_name(DR, "v" * 300)), logic.MAX_VOLUME_NAME_LENGTH)

    def test_config_empty_numbers_fall_back_to_defaults(self):
        cfg = Config.from_env({"SVM_NAME": "svm1", "DRILL_TTL_HOURS": "", "SESSION_RECHECK_SECONDS": "",
                               "QOS_MAX_IOPS": "500"})
        self.assertEqual((cfg.drill_ttl_hours, cfg.session_recheck_seconds, cfg.qos_max_iops), (72, 5, 500))

    def test_register_source_rejects_unknown_settings_before_touching_ontap(self):
        orch, ontap, _ = build(drill=True)
        with self.assertRaises(ValueError):
            orch.register_source("app01", DR, settings={"nope": 1})
        self.assertEqual(ontap.calls, [])

    def test_noop_prepare_has_the_same_response_shape(self):
        orch, _, aws = build(drill=True)
        aws.jobs[aws.ri[DR]["jobID"]]["initiatedBy"] = "DIAGNOSTIC"
        aws.ri[DR]["isDrill"] = False
        self.assertIn("notes", orch.prepare(DR))


class LockRuleTests(unittest.TestCase):
    """#180: lock cap and lock reading rules."""
    NOW = logic.parse_iso("2026-12-08T10:00:00Z")

    def test_capped_expiry_clips_to_cap(self):
        expiry, clipped = logic.capped_expiry(self.NOW, 10 * 3600, 3)
        self.assertEqual((expiry, clipped), (logic.parse_iso("2026-12-08T13:00:00Z"), True))

    def test_capped_expiry_under_cap_unchanged(self):
        expiry, clipped = logic.capped_expiry(self.NOW, 3600, 3)
        self.assertEqual((expiry, clipped), (logic.parse_iso("2026-12-08T11:00:00Z"), False))

    def test_lock_expiry_missing_is_none(self):
        self.assertIsNone(logic.lock_expiry({"name": "s"}))

    def test_is_locked_future_and_past(self):
        self.assertTrue(logic.is_locked({"snaplock_expiry_time": "2026-12-08T11:00:00Z"}, self.NOW))
        self.assertFalse(logic.is_locked({"snaplock_expiry_time": "2026-12-08T09:00:00Z"}, self.NOW))
        self.assertTrue(logic.may_delete({"snaplock_expiry_time": "2026-12-08T09:00:00Z"}, self.NOW))
        self.assertTrue(logic.may_delete({"name": "s"}, self.NOW))

    def test_lock_time_without_offset_is_unreadable(self):
        snap = {"snaplock_expiry_time": "2026-12-08T11:00:00"}
        self.assertIsNone(logic.lock_expiry(snap))
        self.assertFalse(logic.is_locked(snap, self.NOW))
        self.assertFalse(logic.may_delete(snap, self.NOW))

    def test_duration_hours_reads_ontap_retention(self):
        self.assertEqual([logic.duration_hours(x) for x in ("PT24H", "P7D", "P1DT2H", "PT90M", "", "garbage", "P")],
                         [24, 168, 26, 1.5, None, None, None])
        self.assertEqual(logic.hours_duration(24), "PT24H")

    def test_iso_utc_formats_for_ontap(self):
        self.assertEqual(logic.iso_utc(self.NOW), "2026-12-08T10:00:00Z")

    def test_unparsable_lock_is_not_locked_but_not_deletable(self):
        snap = {"snaplock_expiry_time": "garbage"}
        self.assertFalse(logic.is_locked(snap, self.NOW))
        self.assertFalse(logic.may_delete(snap, self.NOW))


class LockedSnapshotSafetyTests(unittest.TestCase):
    """#180: locked snapshots are never deleted, by the fake (like ONTAP) or by teardown."""
    def test_fake_refuses_deleting_locked_snapshot_and_its_volume(self):
        ontap = FakeOntap()
        v = ontap.add_volume("app01_data")
        snap = ontap.add_snapshot("app01_data", "drsfsxn_hourly.1", "2026-12-08T09:00:00Z",
                                  lock="2099-01-01T00:00:00Z")
        with self.assertRaisesRegex(RuntimeError, "locked"):
            ontap.delete_snapshot(v["uuid"], snap["uuid"])
        with self.assertRaisesRegex(OntapError, "525058"):
            ontap.delete_volume(v["uuid"])

    def test_teardown_never_deletes_a_locked_snapshot(self):
        orch, ontap, _ = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        u = ontap.vols["app01_data"]["uuid"]
        ontap.snaps[u][0]["snaplock_expiry_time"] = "2099-01-01T00:00:00Z"
        out = orch.teardown(DR)
        self.assertFalse([r for r in out["removed"] if r.startswith("snapshot")])
        self.assertEqual(ontap.snaps[u][0]["name"], logic.drill_tag(DR))

    def test_teardown_never_deletes_a_snapshot_with_unreadable_lock(self):
        orch, ontap, _ = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        u = ontap.vols["app01_data"]["uuid"]
        ontap.snaps[u][0]["snaplock_expiry_time"] = "garbage"
        out = orch.teardown(DR)
        self.assertFalse([r for r in out["removed"] if r.startswith("snapshot")])

    def _cg_drill(self, locked_volume):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), locked=False,
                               rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        u = ontap.vols[locked_volume]["uuid"]
        next(sn for sn in ontap.snaps[u] if sn["name"] == tag)["snaplock_expiry_time"] = "2099-01-01T00:00:00Z"
        return orch, ontap, tag

    def test_cg_snapshot_kept_when_a_member_not_passed_in_is_locked(self):
        orch, ontap, tag = self._cg_drill("app01_log")
        removed = orch._delete_drill_snapshots(tag, ["app01_data"])  # the orphan sweep passes one volume
        self.assertFalse([r for r in removed if "snapshot" in r])
        self.assertEqual(len(ontap.cgs["cg_app01"]["snaps"]), 1)
        for v in ("app01_data", "app01_log"):
            self.assertTrue(any(sn["name"] == tag for sn in ontap.snaps[ontap.vols[v]["uuid"]]))

    def test_teardown_with_one_locked_cg_copy_keeps_all_copies_and_does_not_fail(self):
        orch, ontap, tag = self._cg_drill("app01_log")
        out = orch.teardown(DR)
        self.assertFalse([r for r in out["removed"] if "snapshot" in r])
        self.assertTrue(any(sn["name"] == tag for sn in ontap.snaps[ontap.vols["app01_data"]["uuid"]]))

    def test_fake_refuses_deleting_a_cg_snapshot_with_a_locked_copy(self):
        orch, ontap, tag = self._cg_drill("app01_log")
        cg = ontap.cgs["cg_app01"]
        with self.assertRaisesRegex(RuntimeError, "locked"):
            ontap.delete_cg_snapshot(cg["uuid"], cg["snaps"][0]["uuid"])

    def test_config_lock_max_hours_default_and_env(self):
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).lock_max_hours, 840)
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "LOCK_MAX_HOURS": "3"}).lock_max_hours, 3)

    def test_config_verified_lock_hours_default_and_env(self):
        # review of #194: longer than the 30-day drill limit, so a host drilled on time always has a locked verified point
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).verified_lock_hours, 840)
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "VERIFIED_LOCK_HOURS": "24"}).verified_lock_hours, 24)


    def test_config_verified_warn_hours_default_and_env(self):
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).verified_warn_hours, 48)
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "VERIFIED_WARN_HOURS": "1"}).verified_warn_hours, 1)

class LadderDriftLogicTests(unittest.TestCase):
    """#202: what counts as a weakened, detached or stalled ladder."""
    NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    HOURLY = [{"schedule": "hourly", "count": 24, "retentionHours": 24}]

    def _policy(self, **copy):
        c = {"schedule": {"name": "hourly"}, "count": 24, "retention_period": "PT24H", **copy}
        return {"name": logic.LADDER_POLICY, "enabled": True, "copies": [c]}

    def _vol(self, **kw):
        return {"name": "app01_data", "snapshot_policy": {"name": logic.LADDER_POLICY},
                "snapshot_locking_enabled": True, **kw}

    def _snaps(self, age_hours=0.5):
        created = self.NOW - logic.timedelta(hours=age_hours)
        return [{"name": "drsfsxn_hourly.x", "create_time": logic.iso_utc(created),
                 "snaplock_expiry_time": logic.iso_utc(created + logic.timedelta(hours=24))}]

    def _problems(self, policy=None, baseline=None, vol=None, snaps=None, cap=840):
        return logic.ladder_drift_problems(self._policy() if policy is None else policy,
                                           self.HOURLY if baseline is None else baseline,
                                           vol or self._vol(), self._snaps() if snaps is None else snaps,
                                           self.NOW, cap)

    def _one(self, fragment, **kw):
        problems = self._problems(**kw)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(fragment, problems[0])

    def test_healthy_ladder_has_no_problem(self):
        self.assertEqual(self._problems(), [])

    def test_missing_policy(self):
        problems = logic.ladder_drift_problems(None, self.HOURLY, self._vol(), self._snaps(), self.NOW, 840)
        self.assertTrue(any("missing" in p for p in problems), problems)

    def test_disabled_policy(self):
        self._one("disabled", policy={**self._policy(), "enabled": False})

    def test_baseline_schedule_missing(self):
        self._one("hourly: missing", policy=self._policy(schedule={"name": "daily"}),
                  baseline=self.HOURLY)

    def test_lowered_count(self):
        self._one("count 12", policy=self._policy(count=12))

    def test_shortened_retention(self):
        self._one("retention 1 h", policy=self._policy(retention_period="PT1H"))

    def test_unreadable_retention(self):
        self._one("unreadable", policy=self._policy(retention_period="P1Y"))

    def test_retention_over_the_cap(self):
        self._one("longer than", policy=self._policy(retention_period="PT48H"), cap=30)

    def test_volume_detached_from_the_policy(self):
        self._one("not on", vol=self._vol(snapshot_policy={"name": "none"}))

    def test_locking_off(self):
        self._one("locking off", vol=self._vol(snapshot_locking_enabled=False))

    def test_stalled_ladder(self):
        self._one("no ladder snapshot within 2 h", snaps=self._snaps(age_hours=3))

    def test_no_locked_snapshot_is_a_stall(self):
        self._one("no ladder snapshot within 2 h", snaps=[])

    def test_retention_shorter_than_the_interval_is_not_a_stall(self):
        # #202 review: daily:7:12 leaves no locked snapshot for half of each day; the ladder still runs.
        baseline = [{"schedule": "daily", "count": 7, "retentionHours": 12}]
        policy = self._policy(schedule={"name": "daily"}, count=7, retention_period="PT12H")
        created = self.NOW - logic.timedelta(hours=13)
        snaps = [{"name": "drsfsxn_daily.x", "create_time": logic.iso_utc(created),
                  "snaplock_expiry_time": logic.iso_utc(created + logic.timedelta(hours=12))}]
        self.assertEqual(self._problems(policy=policy, baseline=baseline, snaps=snaps), [])

    def test_five_minute_ladder_has_a_one_hour_floor(self):
        baseline = [{"schedule": "5min", "count": 12, "retentionHours": 1}]
        policy = self._policy(schedule={"name": "5min"}, count=12, retention_period="PT1H")
        self.assertEqual(self._problems(policy=policy, baseline=baseline, snaps=self._snaps(age_hours=50 / 60)), [])

    def test_baseline_from_policy_copies(self):
        copies = [{"schedule": {"name": "hourly"}, "count": 24, "retention_period": "PT24H"},
                  {"schedule": {"name": "daily"}, "count": 7, "retention_period": "P7D"}, {"count": 1}]
        self.assertEqual(logic.ladder_baseline(copies),
                         [{"schedule": "hourly", "count": 24, "retentionHours": 24},
                          {"schedule": "daily", "count": 7, "retentionHours": 168}])


class LadderTests(unittest.TestCase):
    """#180: ensure_ladder sets a locked snapshot policy on the host's volumes, never lowering one."""
    HOURLY = [{"schedule": "hourly", "count": 24, "retentionHours": 24}]

    def test_ensure_ladder_single_volume_sets_policy_locking_and_first_snapshot(self):
        orch, ontap, _ = build(locked=False)
        out = orch.ensure_ladder("APP01", self.HOURLY)
        vol = ontap.vols["app01_data"]
        self.assertEqual((vol["snapshot_policy"]["name"], vol["snapshot_locking_enabled"]), (logic.LADDER_POLICY, True))
        pol = ontap.policies[logic.LADDER_POLICY]
        self.assertEqual([(c["schedule"]["name"], c["count"], c["retention_period"]) for c in pol["copies"]],
                         [("hourly", 24, "PT24H")])
        first = [sn for sn in ontap.snaps[vol["uuid"]] if sn["name"].startswith("drsfsxn_onboard_")]
        self.assertEqual(len(first), 1)
        self.assertTrue(logic.is_locked(first[0], orch._now()))
        self.assertEqual((out["target"], out["firstSnapshot"]), ("volume", first[0]["name"]))

    def test_first_snapshot_lock_is_capped(self):
        orch, ontap, _ = build(locked=False)
        orch.cfg.lock_max_hours = 30
        orch.ensure_ladder("APP01", [{"schedule": "daily", "count": 2, "retentionHours": 30}])
        first = ontap.snaps[ontap.vols["app01_data"]["uuid"]][-1]
        self.assertEqual(logic.lock_expiry(first), orch._now() + logic.timedelta(hours=30))

    def test_first_snapshot_missing_after_create_fails_closed(self):
        # #215: the snapshot just taken cannot be found: a clear FailClosed naming it and the volume, not StopIteration
        orch, ontap, _ = build(locked=False)
        ontap.create_snapshot = lambda volume_uuid, name, comment="": None
        with self.assertRaisesRegex(FailClosed, r"drsfsxn_onboard_\d+ .*app01_data"):
            orch.ensure_ladder("APP01", self.HOURLY)

    def test_a_rerun_locks_the_onboard_snapshot_a_failed_lock_left_instead_of_taking_another(self):
        # #222: a failed set_snapshot_expiry left an unlocked onboard snapshot, and every rerun added one more
        orch, ontap, _ = build(locked=False)
        real = ontap.set_snapshot_expiry

        def failing(*a):
            raise OntapError("HTTP 503")
        ontap.set_snapshot_expiry = failing
        with self.assertRaises(OntapError):
            orch.ensure_ladder("APP01", self.HOURLY)
        ontap.set_snapshot_expiry = real
        orch.sleep(600)
        out = orch.ensure_ladder("APP01", self.HOURLY)
        vol = ontap.vols["app01_data"]
        onboard = [sn for sn in ontap.snaps[vol["uuid"]] if sn["name"].startswith("drsfsxn_onboard_")]
        self.assertEqual(len(onboard), 1)
        self.assertEqual(out["firstSnapshot"], onboard[0]["name"])
        self.assertTrue(logic.is_locked(onboard[0], orch._now()))
        self.assertEqual(len([c for c in ontap.calls if c[0] == "create_snapshot"]), 1)

    def test_ensure_ladder_refuses_retention_over_cap_before_any_write(self):
        orch, ontap, _ = build(locked=False)
        orch.cfg.lock_max_hours = 3
        with self.assertRaisesRegex(ValueError, "lock_max_hours"):
            orch.ensure_ladder("APP01", self.HOURLY)
        self.assertEqual([c for c in ontap.calls if c[0] != "cli_sessions"], [])

    def test_ensure_ladder_refuses_unknown_schedule(self):
        orch, _, _ = build(locked=False)
        with self.assertRaisesRegex(ValueError, "schedule"):
            orch.ensure_ladder("APP01", [{"schedule": "minutely", "count": 1, "retentionHours": 1}])

    def test_ensure_ladder_never_lowers_existing_policy(self):
        orch, ontap, _ = build(locked=False)
        ontap.create_snapshot_policy("svm1", logic.LADDER_POLICY,
                                     [{"schedule": {"name": "hourly"}, "count": 48, "retention_period": "PT48H",
                                       "prefix": "drsfsxn_hourly"}])
        orch.ensure_ladder("APP01", self.HOURLY)
        c = ontap.policies[logic.LADDER_POLICY]["copies"][0]
        self.assertEqual((c["count"], c["retention_period"]), (48, "PT48H"))

    def test_ensure_ladder_lengthens_a_shorter_policy_and_keeps_other_schedules(self):
        orch, ontap, _ = build(locked=False)
        ontap.create_snapshot_policy("svm1", logic.LADDER_POLICY, [
            {"schedule": {"name": "hourly"}, "count": 6, "retention_period": "PT6H", "prefix": "drsfsxn_hourly"},
            {"schedule": {"name": "weekly"}, "count": 2, "retention_period": "P14D", "prefix": "drsfsxn_weekly"}])
        orch.ensure_ladder("APP01", self.HOURLY)
        copies = {c["schedule"]["name"]: (c["count"], c["retention_period"])
                  for c in ontap.policies[logic.LADDER_POLICY]["copies"]}
        self.assertEqual(copies, {"hourly": (24, "PT24H"), "weekly": (2, "P14D")})

    # #196: ONTAP refuses snapshot locking on a volume in a consistency group (code 918636), so a multi-volume
    # host cannot have a locked ladder: refused before anything is written.
    def test_ensure_ladder_multi_volume_with_cg_fails_closed_before_any_write(self):
        orch, ontap, _ = build(locked=False, volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "one volume.*--no-ladder.*snapshotSelection=latest"):
            orch.ensure_ladder("APP01", self.HOURLY)
        self.assertNotIn(logic.LADDER_POLICY, ontap.policies)
        self.assertEqual([c for c in ontap.calls if c[0].startswith(("set_", "create_"))], [])
        for v in ("app01_data", "app01_log"):
            self.assertIsNot(ontap.vols[v].get("snapshot_locking_enabled"), True)

    def test_ensure_ladder_multi_volume_without_cg_fails_closed(self):
        orch, _, _ = build(locked=False, volumes=("app01_data", "app01_log"))
        with self.assertRaisesRegex(FailClosed, "one volume"):
            orch.ensure_ladder("APP01", self.HOURLY)

    def test_ensure_ladder_single_volume_in_a_cg_fails_closed_before_any_write(self):  # #196
        orch, ontap, _ = build(locked=False, rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data"])
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "app01_data is in consistency group cg_app01"):
            orch.ensure_ladder("APP01", self.HOURLY)
        self.assertNotIn(logic.LADDER_POLICY, ontap.policies)
        self.assertEqual([c for c in ontap.calls if c[0].startswith(("set_", "create_"))], [])

    def test_ensure_ladder_asks_ontap_for_the_cg_membership(self):
        self.assertIn("consistency_group", orch_fields())

    def test_fake_refuses_locking_on_a_cg_member_like_ontap(self):
        _, ontap, _ = build(locked=False, volumes=("app01_data", "app01_log"))
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        with self.assertRaisesRegex(OntapError, "918636"):
            ontap.set_volume_snapshot_policy(ontap.vols["app01_data"]["uuid"], "none", enable_locking=True)

    def test_ensure_ladder_is_idempotent(self):
        orch, ontap, _ = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        n = len(ontap.calls)
        out = orch.ensure_ladder("APP01", self.HOURLY)
        self.assertEqual(ontap.calls[n:], [])
        self.assertIsNone(out["firstSnapshot"])

    def test_ensure_ladder_fails_closed_when_locking_does_not_stick(self):
        orch, ontap, _ = build(locked=False)
        ontap.ignore_locking = True
        with self.assertRaisesRegex(FailClosed, "locking"):
            orch.ensure_ladder("APP01", self.HOURLY)


    # review #191
    def test_existing_policy_copy_over_cap_fails_closed_before_any_write(self):
        orch, ontap, _ = build(locked=False)
        orch.ensure_ladder("APP01", [{"schedule": "daily", "count": 7, "retentionHours": 168}])
        orch.cfg.lock_max_hours = 72
        ontap.calls.clear()
        with self.assertRaisesRegex(ValueError, "daily.*lock_max_hours"):
            orch.ensure_ladder("APP01", self.HOURLY)
        self.assertEqual([c for c in ontap.calls if c[0] != "cli_sessions"], [])

    def test_existing_unreadable_retention_fails_closed(self):
        orch, ontap, _ = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        ontap.policies[logic.LADDER_POLICY]["copies"][0]["retention_period"] = "P1Y"
        with self.assertRaisesRegex(ValueError, "P1Y"):
            orch.ensure_ladder("APP01", self.HOURLY)

    def test_output_lists_the_policy_copies_in_effect(self):
        orch, _, _ = build(locked=False)
        orch.ensure_ladder("APP01", [{"schedule": "daily", "count": 7, "retentionHours": 168}])
        out = orch.ensure_ladder("APP01", self.HOURLY)
        self.assertEqual(out["policyCopies"], [{"schedule": "daily", "count": 7, "retentionHours": 168},
                                               {"schedule": "hourly", "count": 24, "retentionHours": 24}])

    def test_disabled_policy_is_enabled(self):
        orch, ontap, _ = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        ontap.policies[logic.LADDER_POLICY]["enabled"] = False
        orch.ensure_ladder("APP01", self.HOURLY)
        self.assertIs(ontap.policies[logic.LADDER_POLICY]["enabled"], True)

    def test_policy_that_stays_disabled_fails_closed(self):
        orch, ontap, _ = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        ontap.policies[logic.LADDER_POLICY]["enabled"] = False
        ontap.enable_snapshot_policy = lambda uuid: None
        with self.assertRaisesRegex(FailClosed, "disabled"):
            orch.ensure_ladder("APP01", self.HOURLY)

    def test_ensure_ladder_records_the_baseline(self):
        # #202: ladder_check compares the policy with what the host was onboarded with.
        orch, ontap, aws = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        self.assertEqual(rec_of(aws)["ladder"], {"copies": self.HOURLY, "setAt": logic.iso_utc(orch._now())})
        daily = [{"schedule": "daily", "count": 7, "retentionHours": 168}]
        orch.ensure_ladder("APP01", daily)
        self.assertEqual(rec_of(aws)["ladder"]["copies"], daily)

    def test_a_ladder_that_did_not_take_keeps_the_old_baseline(self):
        orch, ontap, aws = build(locked=False)
        orch.ensure_ladder("APP01", self.HOURLY)
        ontap.policies[logic.LADDER_POLICY]["enabled"] = False
        ontap.enable_snapshot_policy = lambda uuid: None
        with self.assertRaises(FailClosed):
            orch.ensure_ladder("APP01", [{"schedule": "daily", "count": 7, "retentionHours": 168}])
        self.assertEqual(rec_of(aws)["ladder"]["copies"], self.HOURLY)

    def test_ladder_reads_volumes_with_the_locking_fields(self):
        orch, ontap, _ = build(locked=False)
        asked = []
        orig = ontap.volume

        def volume(svm, name, fields=None):
            asked.append(fields)
            return orig(svm, name, fields)
        ontap.volume = volume
        orch.ensure_ladder("APP01", self.HOURLY)
        self.assertTrue(asked)
        self.assertTrue(all(f and "snapshot_locking_enabled" in f and "snapshot_policy" in f for f in asked))


class SelectionTests(unittest.TestCase):
    """#180: drills clone the newest locked restore point by default."""
    def test_pick_locked_snapshot_rules(self):
        now = logic.parse_iso("2026-12-08T10:00:00Z")
        snap = lambda n, t, lock: {"name": n, "create_time": t, **({"snaplock_expiry_time": lock} if lock else {})}  # noqa: E731
        by_vol = {"a": [snap("x1", "2026-12-08T08:00:00Z", "2026-12-09T00:00:00Z"),
                        snap("x2", "2026-12-08T09:00:00Z", "2026-12-09T00:00:00Z"),
                        snap("x3", "2026-12-08T09:30:00Z", None),
                        snap("drl_0abc", "2026-12-08T09:40:00Z", "2026-12-09T00:00:00Z")],
                  "b": [snap("x1", "2026-12-08T08:00:00Z", "2026-12-09T00:00:00Z"),
                        snap("x2", "2026-12-08T09:00:00Z", "2026-12-08T09:59:00Z")]}
        self.assertEqual(logic.pick_locked_snapshot(by_vol, now), "x1")  # x2 expired on b, x3 unlocked, drl_ excluded
        self.assertEqual(logic.pick_locked_snapshot({"a": by_vol["a"]}, now), "x2")
        self.assertIsNone(logic.pick_locked_snapshot({"a": by_vol["a"]}, now, not_after=logic.parse_iso("2026-12-08T07:00:00Z")))
        self.assertIsNone(logic.pick_locked_snapshot({}, now))
        # #222: an anomaly bound is strict: a snapshot taken exactly at `since` may hold damage
        at_x2 = logic.parse_iso("2026-12-08T09:00:00Z")
        self.assertEqual(logic.pick_locked_snapshot({"a": by_vol["a"]}, now, not_after=at_x2), "x2")
        self.assertEqual(logic.pick_locked_snapshot({"a": by_vol["a"]}, now, before=at_x2), "x1")
        self.assertEqual(logic.pick_locked_snapshot({"a": by_vol["a"]}, now, not_after=at_x2, before=at_x2), "x1")

    def test_default_selection_clones_newest_locked(self):
        orch, ontap, _ = build(drill=True)
        plan = plan_of(orch.prepare(DR))
        self.assertEqual(plan["snapshot"], LOCKED)
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_snapshot", "create_cg_snapshot")])
        self.assertIn(("create_flexclone", f"{logic.drill_tag(DR)}_app01_data", "app01_data", LOCKED), ontap.calls)

    def test_no_locked_snapshot_fails_closed_before_any_clone(self):
        orch, ontap, _ = build(drill=True, locked=False)
        with self.assertRaisesRegex(FailClosed, "no locked restore point"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_flexclone", "create_igroup", "create_snapshot")])

    def test_multi_volume_locked_selection_fails_closed_before_any_clone(self):  # #196
        for sel in ("newestLocked", "matchDrsPit", "lastVerifiedGood"):
            orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"),
                                   rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": sel,
                                              "lastVerifiedGood": {"snapshot": LOCKED}})
            ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
            with self.assertRaisesRegex(FailClosed, "one volume.*snapshotSelection=latest"):
                orch.prepare(DR)
            self.assertFalse([c for c in ontap.calls if c[0] in ("create_flexclone", "create_cg_snapshot")])

    def test_default_takes_the_newer_locked_point(self):
        orch, ontap, _ = build(drill=True)
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.later", "2026-11-14T03:00:00Z", lock=LOCK_UNTIL)
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], "drsfsxn_hourly.later")

    def test_last_verified_good_selection(self):
        orch, ontap, _ = build(drill=True, rec_extra={"snapshotSelection": "lastVerifiedGood",
                                                      "lastVerifiedGood": {"snapshot": LOCKED}})
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.later", "2026-11-14T03:00:00Z", lock=LOCK_UNTIL)
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)

    def test_last_verified_good_missing_fails_closed(self):
        orch, _, _ = build(drill=True, rec_extra={"snapshotSelection": "lastVerifiedGood",
                                                  "lastVerifiedGood": {"snapshot": "drsfsxn_gone"}})
        with self.assertRaisesRegex(FailClosed, "no locked restore point"):
            orch.prepare(DR)

    def _last_verified(self, **rec):
        orch, ontap, aws = build(drill=True, rec_extra={"snapshotSelection": "lastVerifiedGood",
                                                        "lastVerifiedGood": {"snapshot": LOCKED}, **rec})
        return orch, ontap, aws

    def _no_clone(self, ontap):
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_flexclone", "create_igroup", "create_snapshot")])

    def test_last_verified_good_with_an_expired_lock_fails_closed(self):  # #275
        orch, ontap, _ = self._last_verified()
        orch.sleep(2 * 86400)  # LOCK_UNTIL is one day after the test clock
        with self.assertRaisesRegex(FailClosed, "not locked on app01_data"):
            orch.prepare(DR)
        self._no_clone(ontap)

    def test_last_verified_good_never_locked_fails_closed(self):  # #275
        orch, ontap, _ = self._last_verified()
        for snaps in ontap.snaps.values():
            for snap in snaps:
                snap.pop("snaplock_expiry_time", None)
        with self.assertRaisesRegex(FailClosed, "not locked"):
            orch.prepare(DR)
        self._no_clone(ontap)

    def test_last_verified_good_from_the_anomaly_on_fails_closed(self):  # #275
        for since in ("2026-11-14T00:30:00Z", "2026-11-14T01:00:00Z"):  # LOCKED was taken at 01:00
            orch, ontap, _ = self._last_verified(anomaly={"since": since})
            with self.assertRaisesRegex(FailClosed, "not taken before the anomaly"):
                orch.prepare(DR)
            self._no_clone(ontap)

    def test_last_verified_good_older_than_the_anomaly_is_drilled(self):  # #275
        orch, ontap, _ = self._last_verified(anomaly={"since": "2026-11-14T02:00:00Z"})
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)

    def test_anomaly_since_caps_selection(self):
        orch, ontap, _ = build(drill=True, rec_extra={"anomaly": {"since": "2026-11-14T02:30:00Z"}})
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.later", "2026-11-14T03:00:00Z", lock=LOCK_UNTIL)
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)

    def test_a_snapshot_taken_exactly_at_the_anomaly_is_not_drilled(self):
        # #222: selection used <= while _mark_verified refuses >=, so this point was drilled but never marked
        orch, ontap, _ = build(drill=True, rec_extra={"anomaly": {"since": "2026-11-14T01:00:00Z"}})
        with self.assertRaisesRegex(FailClosed, "no locked restore point"):
            orch.prepare(DR)
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.earlier", "2026-11-14T00:00:00Z", lock=LOCK_UNTIL)
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], "drsfsxn_hourly.earlier")

    def test_register_source_refuses_settings_of_the_wrong_type(self):  # #327
        orch, _, _ = build(drill=True)
        for bad in ({"bootLogin": "false"}, {"allowInconsistentSnapshots": "false"}, {"allowFenceStop": 1},
                    {"sessionsPerTarget": True}, {"sessionsPerTarget": "2"}, {"sessionsPerTarget": 0},
                    {"services": "MSSQLSERVER"}, {"volumes": ["D"]}):
            with self.assertRaisesRegex(ValueError, "setting", msg=str(bad)):
                orch.register_source("app01", SRC, settings=bad)
        orch.register_source("app01", SRC, settings={"bootLogin": True, "sessionsPerTarget": 4, "services": []})

    def test_a_stored_string_flag_does_not_turn_boot_login_on(self):  # #327
        orch, _, aws = build(drill=True, rec_extra={"bootLogin": "false"})
        self.assertIs(plan_of(orch.prepare(DR))["bootLogin"], False)

    def test_register_source_rejects_unknown_selection(self):
        orch, _, _ = build(drill=True)
        with self.assertRaisesRegex(ValueError, "snapshotSelection"):
            orch.register_source("app01", SRC, settings={"snapshotSelection": "newest"})

    def test_naive_anomaly_since_fails_closed(self):
        orch, ontap, _ = build(drill=True, rec_extra={"anomaly": {"since": "2026-11-14T02:30:00"}})
        with self.assertRaisesRegex(FailClosed, "anomaly"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "create_flexclone"])

    def test_no_locked_point_error_names_the_remedy(self):
        orch, _, _ = build(drill=True, locked=False)
        with self.assertRaisesRegex(FailClosed, "ensure_ladder.*snapshotSelection=latest"):
            orch.prepare(DR)

    def test_register_inconsistent_multi_volume_needs_latest(self):
        orch, _, aws = build(volumes=("app01_data", "app01_log"))
        del aws.params[HOST_PARAM]
        with self.assertRaisesRegex(ValueError, "snapshotSelection=latest"):
            orch.register_source("APP01", SRC, settings={"allowInconsistentSnapshots": True})
        orch.register_source("APP01", SRC, settings={"allowInconsistentSnapshots": True, "snapshotSelection": "latest"})


class LabToolsTests(unittest.TestCase):
    def test_release_ladder_detaches_policy_from_volumes_and_cgs_only(self):
        orch, ontap, _ = build(volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        ontap.set_cg_snapshot_policy(ontap.cgs["cg_app01"]["uuid"], logic.LADDER_POLICY)  # e.g. set by hand
        other = ontap.add_volume("other_data")
        other["snapshot_policy"] = {"name": "default"}
        ontap.vols["app01_log"]["snapshot_policy"] = {"name": logic.LADDER_POLICY}  # as if a volume carried it
        out = orch.lab.lab_release_ladder()
        self.assertEqual(out["released"], ["cg:cg_app01", "volume:app01_log"])
        self.assertEqual(ontap.cgs["cg_app01"]["snapshot_policy"]["name"], "none")
        self.assertEqual(ontap.vols["app01_log"]["snapshot_policy"]["name"], "none")
        self.assertEqual(other["snapshot_policy"]["name"], "default")
        self.assertEqual(orch.lab.lab_release_ladder()["released"], [])

    def test_setup_is_idempotent_and_cleanup_reports_the_group(self):
        orch, ontap, _ = build()
        luns = [{"volume": "v1", "name": "lun0", "sizeGb": 1}, {"volume": "v2", "name": "lun1", "sizeGb": 1}]
        before = len(ontap.luns_)
        first = orch.lab.lab_setup(PROD_IQN, "g_lab", luns, "cg_lab")
        self.assertEqual(first["luns"], ["/vol/v1/lun0", "/vol/v2/lun1"])
        after_first = (len(ontap.luns_), len(ontap.maps))
        self.assertEqual(after_first[0], before + 2)
        orch.lab.lab_setup(PROD_IQN, "g_lab", luns, "cg_lab")
        self.assertEqual((len(ontap.luns_), len(ontap.maps)), after_first)
        self.assertEqual(list(ontap.cgs), ["cg_lab"])
        self.assertEqual(orch.lab.lab_cleanup("nope"), {"deletedConsistencyGroup": False, "purgedRecoveryQueue": []})

    def test_lab_cleanup_purges_drill_clones_and_scratch_volumes_from_the_recovery_queue(self):
        # #210: a deleted drill clone stays in the SVM recovery queue for 12 h and still counts as a clone of its
        # parent, so FSx refuses to delete the parent volume and terraform destroy fails.
        orch, ontap, _ = build()
        ontap.recovery_queue = ["drl_0abc_1", "drsfsxn_rt_app01_2", "app01_data_3"]
        out = orch.lab.lab_cleanup("nope")
        self.assertEqual(ontap.recovery_queue, ["app01_data_3"])
        self.assertEqual(out, {"deletedConsistencyGroup": False, "purgedRecoveryQueue": ["drl_*", "drsfsxn_rt_*"]})
        self.assertEqual(orch.lab.lab_cleanup("nope")["purgedRecoveryQueue"], [])


class DecideModeTests(unittest.TestCase):
    def test_drill(self):
        self.assertEqual(logic.decide_mode(True, "START_DRILL")[0], "drill")

    def test_recovery_and_failback(self):
        self.assertEqual(logic.decide_mode(False, "START_RECOVERY")[0], "recovery")
        self.assertEqual(logic.decide_mode(False, "FAILBACK")[0], "recovery")

    def test_diagnostic_is_noop(self):
        self.assertEqual(logic.decide_mode(False, "DIAGNOSTIC")[0], "noop")

    def test_disagreement_fails_closed(self):
        for args in [(True, "START_RECOVERY"), (False, "START_DRILL"), (True, "FAILBACK")]:
            with self.assertRaises(FailClosed):
                logic.decide_mode(*args)

    def test_missing_signals_fail_closed_without_override(self):
        with self.assertRaises(FailClosed):
            logic.decide_mode(None, "START_DRILL")
        with self.assertRaises(FailClosed):
            logic.decide_mode(True, None)

    def test_override_contradicting_single_signal_fails_closed(self):
        for args in [(True, None, "recovery"), (False, None, "drill"),
                     (None, "START_DRILL", "recovery"),
                     (None, "START_RECOVERY", "drill"), (None, "FAILBACK", "drill"),
                     (None, "DIAGNOSTIC", "drill"), (None, "DIAGNOSTIC", "recovery")]:
            with self.subTest(args=args), self.assertRaises(FailClosed):
                logic.decide_mode(*args)

    def test_override_consistent_with_single_signal_is_used(self):
        for args, mode in [((True, None, "drill"), "drill"), ((False, None, "recovery"), "recovery"),
                           ((None, "START_DRILL", "drill"), "drill"),
                           ((None, "START_RECOVERY", "recovery"), "recovery"),
                           ((None, "FAILBACK", "recovery"), "recovery"),
                           ((None, None, "drill"), "drill"), ((None, None, "recovery"), "recovery")]:
            with self.subTest(args=args):
                self.assertEqual(logic.decide_mode(*args)[0], mode)

    def test_override_used_only_when_signals_missing(self):
        self.assertEqual(logic.decide_mode(True, None, "drill")[0], "drill")
        with self.assertRaises(FailClosed):
            logic.decide_mode(True, "START_DRILL", "recovery")
        with self.assertRaises(FailClosed):
            logic.decide_mode(None, None, "bogus")


class NamingAndGuardTests(unittest.TestCase):
    def test_iqns_unique(self):
        self.assertNotEqual(logic.drill_iqn(DR), logic.recovery_iqn("APP01", DR))
        self.assertEqual(logic.recovery_iqn("APP01", DR), "iqn.1991-05.com.microsoft:app01-0bbbbbbbbbbbbbbbb")
        with self.assertRaises(ValueError):
            logic.drill_tag("not-an-id")

    def test_guard_refuses_production_volume(self):
        with self.assertRaises(SafetyError):
            logic.assert_drill_owned_volume({"name": "app01_data", "comment": "", "clone": {"is_flexclone": False}})
        with self.assertRaises(SafetyError):
            logic.assert_drill_owned_volume({"name": "drl_x", "comment": "drs-fsxn-drill instance=i-1",
                                             "clone": {"is_flexclone": False}})
        with self.assertRaises(SafetyError):
            logic.assert_drill_owned_volume({"name": "drl_x", "comment": f"drs-fsxn-drill instance={SRC}",
                                             "clone": {"is_flexclone": True}}, DR)

    def test_unexpected_sessions_allows_assigned_iqn(self):
        s = [{"initiator": {"name": "iqn.x:drill-1"}, "connections": [{"initiator_address": {"address": "10.0.2.5"}}]},
             {"initiator": {"name": PROD_IQN}, "connections": [{"initiator_address": {"address": "10.0.1.5"}}]}]
        self.assertEqual(logic.unexpected_sessions(s, ["10.0.2.5"], ["iqn.x:drill-1"]), [])
        self.assertEqual(len(logic.unexpected_sessions(s, ["10.0.2.5"], ["iqn.x:other"])), 1)


class OntapDiscoveryTests(unittest.TestCase):
    def test_luns_for_iqn_filters_serials_client_side(self):
        ontap = FakeOntap()
        ontap.add_volume("v")
        ontap.create_igroup("svm1", "ig", [PROD_IQN])
        lun = ontap.add_lun("/vol/v/lun0", serial="ab*|!cd")  # ONTAP query operators in a serial
        ontap.add_lun("/vol/v/unmapped")
        ontap.map_lun("svm1", lun["name"], "ig", 3)
        out = ontap.luns_for_iqn("svm1", PROD_IQN)
        self.assertEqual([(l["name"], l["serial_number"], l["igroup"], l["lunId"]) for l in out],
                         [("/vol/v/lun0", "ab*|!cd", "ig", 3)])
        self.assertEqual(ontap.luns_for_iqn("svm1", "iqn.none"), [])


LOCKED = "drsfsxn_hourly.2026-11-14_0100"
LOCK_UNTIL = "1970-01-13T13:46:40Z"  # one day after the test clock (1_000_000 s)


def build(drill=True, volumes=("app01_data",), rec_extra=None, locked=True):
    """locked: every volume gets the locked ladder snapshot LOCKED (a CG snapshot when the record names a CG)."""
    ontap, aws = FakeOntap(), FakeAws()
    cfg = Config(svm="svm1", qos_policy="drs-drill", qos_max_iops=5000, qos_max_mbps=100,
                 isolated_sg_ids=["sg-iso"], drill_sg_ids=["sg-iso", "sg-drill-iscsi"],
                 recovery_sg_ids=["sg-prod"], sns_topic="arn:sns", fence_wait_seconds=30, poll_seconds=10)
    ontap.create_igroup("svm1", "ig_app01", [PROD_IQN])
    for i, v in enumerate(volumes):
        ontap.add_volume(v)
        lun = ontap.add_lun(f"/vol/{v}/lun0")
        ontap.map_lun("svm1", lun["name"], "ig_app01", i)
    if locked:
        cg = (rec_extra or {}).get("consistencyGroup")
        for v in volumes:
            ontap.add_snapshot(v, LOCKED, "2026-11-14T01:00:00Z", lock=LOCK_UNTIL, cg="ladder-cg" if cg else None)
    ontap.calls.clear()
    aws.ri[DR] = {"recoveryInstanceID": DR, "isDrill": drill, "jobID": "drsjob-1", "sourceServerID": "s-1",
                  "pointInTimeSnapshotDateTime": "2026-11-14T02:00:00Z"}
    aws.jobs["drsjob-1"] = {"initiatedBy": "START_DRILL" if drill else "START_RECOVERY"}
    aws.sources["s-1"] = {"sourceProperties": {"identificationHints": {"hostname": "app01.corp.local",
                                                                       "awsInstanceID": SRC}}}
    aws.params[HOST_PARAM] = json.dumps({"hostname": "APP01", "iqn": PROD_IQN, "instanceId": SRC,
                                         "services": ["MSSQLSERVER"], **(rec_extra or {})})
    aws.states[SRC] = "running"
    aws.states[DR] = "running"
    aws.ips[DR] = ["10.0.2.50"]
    t = [1_000_000.0]

    def sleep(s):
        t[0] += s

    ontap.lock_now = lambda: datetime.fromtimestamp(t[0], timezone.utc)  # locks follow the test clock
    return Orchestrator(cfg, ontap, aws, sleep=sleep, clock=lambda: t[0]), ontap, aws


def orch_fields():
    from drs_fsxn.restore_points import RestorePointsMixin
    return RestorePointsMixin.VOLUME_FIELDS.split(",")


def plan_of(result):
    return json.loads(base64.b64decode(result["planB64"]))


def rec_of(aws):
    return json.loads(aws.params[HOST_PARAM])


PROD_MUTATIONS = {"remove_initiator", "add_initiator", "delete_volume", "delete_igroup", "unmap_lun",
                  "delete_snapshot"}
SESSION_PROD_FROM_SRC = {"initiator": {"name": PROD_IQN}, "connections": [{"initiator_address": {"address": "10.0.1.20"}}]}


class DrillTests(unittest.TestCase):
    def test_drill_sets_the_qos_policy_name_the_client_ensured(self):  # #248: a second SVM gets its own name
        orch, ontap, _ = build(drill=True)
        ontap.qos_name_for_svm = {orch.cfg.svm: "drs-drill_svm_x"}
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        self.assertIn(("set_volume_qos", f"{tag}_app01_data", "drs-drill_svm_x"), ontap.calls)

    def test_drill_uses_clones_and_never_touches_production(self):
        orch, ontap, aws = build(drill=True)
        res = orch.prepare(DR)
        plan = plan_of(res)
        tag = logic.drill_tag(DR)
        self.assertEqual(res["mode"], "drill")
        self.assertIn(f"{tag}_app01_data", ontap.vols)
        self.assertEqual(ontap.igroups[tag]["initiators"], [{"name": logic.drill_iqn(DR)}])
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": PROD_IQN}])
        self.assertFalse({c[0] for c in ontap.calls} & PROD_MUTATIONS)
        clone_serial = ontap.luns_[f"/vol/{tag}_app01_data/lun0"]["serial_number"]
        self.assertEqual(plan["disks"][0]["serial"], clone_serial)
        self.assertEqual(plan["iqn"], logic.drill_iqn(DR))
        self.assertEqual(plan["targets"], ["10.0.1.10", "10.0.2.10"])
        self.assertTrue(plan["disableDnsRegistration"])
        self.assertEqual(plan["diskReportParam"], f"/drs-fsxn/disks/{DR}")
        self.assertIn(("create_flexclone", f"{tag}_app01_data", "app01_data", LOCKED), ontap.calls)
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_snapshot", "create_cg_snapshot")])
        self.assertIn(("set_volume_qos", f"{tag}_app01_data", "drs-drill"), ontap.calls)
        self.assertNotIn(DR, aws.sgs)  # network stays isolated until open_network
        self.assertEqual(rec_of(aws)["instanceId"], SRC)

    def _ladder_parent(self, ontap, name="app01_data"):
        """The parent as onboarding leaves it (#180): the ladder policy with snapshot locking on."""
        ontap.vols[name]["snapshot_policy"] = {"name": logic.LADDER_POLICY}
        ontap.vols[name]["snapshot_locking_enabled"] = True

    def test_fake_clone_inherits_ladder_and_locking_like_ontap(self):
        # #201, lab run 9: ONTAP gives a FlexClone its parent's snapshot policy and snapshot locking.
        _, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        ontap.create_flexclone("svm1", "c1", "app01_data", LOCKED, "")
        self.assertEqual(ontap.vols["c1"]["snapshot_policy"], {"name": logic.LADDER_POLICY})
        self.assertTrue(ontap.vols["c1"]["snapshot_locking_enabled"])

    def test_drill_clone_drops_ladder_policy_and_locking(self):
        # #201: an inherited ladder makes the clone take locked snapshots that block its teardown.
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        orch.prepare(DR)
        cname = f"{logic.drill_tag(DR)}_app01_data"
        clone = ontap.vols[cname]
        self.assertEqual(clone["snapshot_policy"], {"name": "none"})
        self.assertFalse(clone["snapshot_locking_enabled"])
        parent = ontap.vols["app01_data"]
        self.assertEqual(parent["snapshot_policy"], {"name": logic.LADDER_POLICY})  # production untouched
        self.assertTrue(parent["snapshot_locking_enabled"])
        ontap.run_ladder_schedule(LOCK_UNTIL)  # #222: a clone that kept the ladder would now hold a lock
        orch.teardown(DR)
        self.assertNotIn(cname, ontap.vols)

    def test_drill_clone_unlock_refused_is_noted_not_fatal(self):
        # A scheduled snapshot can land on the clone between creation and the PATCH; ONTAP then refuses
        # turning locking off (524849). The policy change still stops further snapshots; the drill goes on.
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        ontap.refuse_unlock = True
        res = orch.prepare(DR)
        clone = ontap.vols[f"{logic.drill_tag(DR)}_app01_data"]
        self.assertEqual(clone["snapshot_policy"], {"name": "none"})
        self.assertTrue(clone["snapshot_locking_enabled"])
        self.assertTrue(any("#201" in n and "locking stays on" in n for n in res["notes"]))

    def test_drill_clone_unlock_lost_connection_but_took_is_not_called_stays_on(self):
        # #222: an OntapConnectionError after ONTAP applied the change said "locking stays on"
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        real = ontap.disable_snapshot_locking

        def lost(volume_uuid):
            real(volume_uuid)
            raise OntapConnectionError("connection reset")
        ontap.disable_snapshot_locking = lost
        res = orch.prepare(DR)
        self.assertFalse(ontap.vols[f"{logic.drill_tag(DR)}_app01_data"]["snapshot_locking_enabled"])
        self.assertFalse(any("stays on" in n for n in res["notes"]))
        self.assertTrue(any("#201" in n and "connection reset" in n and "is off" in n for n in res["notes"]))

    def test_drill_clone_policy_that_does_not_change_fails_closed(self):
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        ontap.policy_patch_ignored.add(f"{logic.drill_tag(DR)}_app01_data")
        with self.assertRaises(FailClosed) as cm:
            orch.prepare(DR)
        self.assertIn("#201", str(cm.exception))

    def test_drill_retry_drops_ladder_on_an_existing_clone(self):
        # A retried prepare finds the clone from the first attempt (which may have died before the PATCH).
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        cname = f"{logic.drill_tag(DR)}_app01_data"
        ontap.create_flexclone("svm1", cname, "app01_data", LOCKED, "")
        orch.prepare(DR)
        self.assertEqual(ontap.vols[cname]["snapshot_policy"], {"name": "none"})
        self.assertFalse(ontap.vols[cname]["snapshot_locking_enabled"])

    def test_a_drill_retry_keeps_the_snapshot_its_clones_came_from(self):
        # #328: a newer locked snapshot taken between the attempts must not be named in the plan of the reused clones
        orch, ontap, _ = build(drill=True)
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.2026-11-14_0200", "2026-11-14T02:00:00Z", lock=LOCK_UNTIL)
        ontap.calls.clear()
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)
        self.assertNotIn("create_flexclone", [c[0] for c in ontap.calls])

    MULTI = {"snapshotSelection": "latest", "allowInconsistentSnapshots": True}  # #196: no ladder on two volumes

    def test_a_retry_clones_a_missing_volume_from_the_same_snapshot(self):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), rec_extra=self.MULTI, locked=False)
        tag = logic.drill_tag(DR)
        for v in ("app01_data", "app01_log"):
            ontap.add_snapshot(v, tag, "2026-11-14T01:00:00Z")
        ontap.create_flexclone("svm1", f"{tag}_app01_data", "app01_data", tag, "")  # the first attempt died here
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], tag)
        self.assertIn(("create_flexclone", f"{tag}_app01_log", "app01_log", tag), ontap.calls)

    def test_clones_from_different_snapshots_fail_closed(self):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), rec_extra=self.MULTI, locked=False)
        tag = logic.drill_tag(DR)
        ontap.create_flexclone("svm1", f"{tag}_app01_data", "app01_data", tag, "")
        ontap.create_flexclone("svm1", f"{tag}_app01_log", "app01_log", "something_else", "")
        with self.assertRaisesRegex(FailClosed, "no common snapshot"):
            orch.prepare(DR)

    def test_drill_clone_whose_policy_patch_fails_is_removed(self):
        # PR #203 review: a failed policy step must not leave a new clone that keeps taking locked snapshots.
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        cname = f"{logic.drill_tag(DR)}_app01_data"
        ontap.policy_patch_error[cname] = OntapError("ONTAP job failed: boom (code 1)")
        with self.assertRaises(OntapError):
            orch.prepare(DR)
        self.assertNotIn(cname, ontap.vols)
        self.assertIn("app01_data", ontap.vols)

    def test_drill_clone_whose_policy_does_not_take_is_removed(self):
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        cname = f"{logic.drill_tag(DR)}_app01_data"
        ontap.policy_patch_ignored.add(cname)
        with self.assertRaises(FailClosed):
            orch.prepare(DR)
        self.assertNotIn(cname, ontap.vols)

    def test_teardown_holds_a_clone_with_a_running_lock_and_finishes_the_rest(self):
        # PR #203 review: a clone that kept one locked snapshot (the unlock race) must not stop the teardown halfway
        # or turn every sweep into an error; it is reported as held until its lock expires.
        orch, ontap, aws = build(drill=True, volumes=("app01_data", "app01_log"),
                                 rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"},
                                 locked=False)
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        ontap.add_snapshot(f"{tag}_app01_data", "drsfsxn_5min.x", "2026-11-14T01:00:00Z", lock=LOCK_UNTIL)
        res = orch.teardown(DR)
        self.assertIn(f"{tag}_app01_data", ontap.vols)
        self.assertNotIn(f"{tag}_app01_log", ontap.vols)
        self.assertNotIn(tag, ontap.igroups)
        self.assertEqual(list(res["held"]), [f"{tag}_app01_data"])
        aws.states[DR] = "terminated"
        report = orch.sweep()
        self.assertEqual(report["errors"], [])
        self.assertEqual(list(report["held"]), [DR])

    def test_teardown_releases_a_clone_whose_lock_expired_but_delete_is_refused(self):
        # Lab run 9: an offline clone whose only lock had expired was still refused (525058); online + policy none +
        # locking off (accepted only without a running lock) then let it delete.
        orch, ontap, _ = build(drill=True)
        self._ladder_parent(ontap)
        orch.prepare(DR)
        cname = f"{logic.drill_tag(DR)}_app01_data"
        ontap.vols[cname]["snapshot_locking_enabled"] = True
        ontap.refuse_delete_while_locking.add(cname)
        res = orch.teardown(DR)
        self.assertNotIn(cname, ontap.vols)
        self.assertNotIn("held", res)

    def test_open_network_drill_after_prepare_only(self):
        orch, _, aws = build(drill=True)
        with self.assertRaises(FailClosed):
            orch.open_network(DR)
        orch.prepare(DR)
        orch.open_network(DR)
        self.assertEqual(aws.sgs[DR], ["sg-iso", "sg-drill-iscsi"])

    def test_drill_retry_is_idempotent_even_with_own_sessions(self):
        orch, ontap, _ = build(drill=True)
        orch.prepare(DR)
        ontap.sessions = [{"initiator": {"name": logic.drill_iqn(DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        n = len(ontap.calls)
        orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls[n:] if c[0] in ("create_flexclone", "create_igroup", "map_lun")])

    def test_multi_volume_without_cg_fails_closed(self):
        orch, _, _ = build(drill=True, volumes=("app01_data", "app01_log"))
        with self.assertRaisesRegex(FailClosed, "one volume"):
            orch.prepare(DR)
        orch, _, _ = build(drill=True, volumes=("app01_data", "app01_log"), rec_extra={"snapshotSelection": "latest"})
        with self.assertRaisesRegex(FailClosed, "G-09"):
            orch.prepare(DR)

    def test_multi_volume_with_cg_uses_cg_snapshot(self):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), locked=False,
                               rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.prepare(DR)
        self.assertIn(("create_cg_snapshot", "cg_app01", logic.drill_tag(DR)), ontap.calls)
        self.assertFalse([c for c in ontap.calls if c[0] == "create_snapshot"])

    def test_cg_that_does_not_hold_every_volume_is_named_before_anything_is_taken(self):
        # #148: a LUN mapped to the host from a volume outside its consistency group
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log", "scratch"), locked=False,
                               rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        with self.assertRaisesRegex(FailClosed, r"consistency group cg_app01 does not hold \['scratch'\]"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_cg_snapshot", "create_flexclone")])

    def test_match_drs_pit_single_volume_ignores_unlocked_snapshots(self):
        orch, ontap, _ = build(drill=True, rec_extra={"snapshotSelection": "matchDrsPit"})
        ontap.snaps[ontap.vols["app01_data"]["uuid"]].append(
            {"uuid": "s1", "name": "hourly.0130", "create_time": "2026-11-14T01:30:00Z"})
        self.assertEqual(plan_of(orch.prepare(DR))["snapshot"], LOCKED)

    def test_g01_session_with_foreign_iqn_fails_closed(self):
        orch, ontap, aws = build(drill=True)
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        with self.assertRaisesRegex(FailClosed, "G-01"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "create_flexclone"])

    def test_finalize_contains_unexpected_session(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        with self.assertRaises(FailClosed):
            orch.finalize(DR, "drill", "APP01")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("Contained", aws.notifications[-1][0])

    def test_verify_sessions_isolates_on_production_iqn_login(self):
        # Lab incident L-17: a queued login with the old IQN reached production after OpenNetwork.
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        with self.assertRaisesRegex(FailClosed, "G-01"):
            orch.verify_sessions(DR)
        self.assertEqual(aws.sgs[DR], ["sg-iso"])

    def test_verify_sessions_reads_the_session_list_once(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        aws.ips[DR] = ["10.0.2.50"]
        ontap.sessions = [{"initiator": {"name": logic.drill_iqn(DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        reads = []
        real = ontap.iscsi_sessions
        ontap.iscsi_sessions = lambda svm: reads.append(svm) or real(svm)
        orch.verify_sessions(DR)
        self.assertEqual(len(reads), 1)

    def test_verify_sessions_passes_with_drill_iqn(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        ontap.sessions = [{"initiator": {"name": logic.drill_iqn(DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        self.assertEqual(orch.verify_sessions(DR)["sessions"], 1)
        with self.assertRaisesRegex(FailClosed, "no iSCSI session"):
            ontap.sessions = []
            orch.verify_sessions(DR)

    def test_failure_never_isolates_a_non_drs_instance(self):
        # B-22: AttachLuns started by mistake for a production server must not swap its SGs.
        orch, ontap, aws = build(drill=True)
        with self.assertRaises(FailClosed):
            orch.prepare(SRC)
        n = len(ontap.calls)
        orch.finalize(SRC, "unknown", "", status="Failed", detail="prepare failed")
        self.assertNotIn(SRC, aws.sgs)
        self.assertEqual(len(ontap.calls), n)
        self.assertIn("not a DRS recovery instance", aws.notifications[-1][1])

    def test_failed_drill_is_always_reisolated(self):
        orch, _, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("isolated (drill)", aws.notifications[-1][1])

    # #276: a security group change leaves tracked connections up, so containment also ends the sessions
    @staticmethod
    def _logged_in(ontap, iqn, ip="10.0.2.50", tsihs=(1, 2)):
        ontap.sessions.append({"initiator": {"name": iqn}, "connections": [{"initiator_address": {"address": ip}}]})
        ontap.cli_sessions += [{"initiator_name": iqn, "tpgroup": f"lif{t}", "tsih": t} for t in tsihs]

    def test_containment_shuts_down_the_drill_iqn_sessions(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        self._logged_in(ontap, logic.drill_iqn(DR))
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual([c for c in ontap.calls if c[0] == "shutdown_session"],
                         [("shutdown_session", "lif1", 1), ("shutdown_session", "lif2", 2)])
        self.assertEqual(ontap.sessions, [])
        self.assertTrue(aws.sg_all_interfaces[DR])
        self.assertEqual(aws.stopped, [])
        self.assertIn("isolated (drill); 2 iSCSI session(s) shut down", aws.notifications[-1][1])

    def test_containment_never_shuts_down_a_foreign_iqn_and_stops_the_instance_instead(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        self._logged_in(ontap, PROD_IQN)  # G-01: the drill logged in as production
        self._logged_in(ontap, PROD_IQN, ip="10.0.1.20", tsihs=(7,))  # the real production server
        with self.assertRaisesRegex(FailClosed, "G-01"):
            orch.verify_sessions(DR)
        self.assertFalse([c for c in ontap.calls if c[0] in ("shutdown_session", "cli_sessions")])
        self.assertEqual(aws.stopped, [DR])
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("instance is being stopped", aws.notifications[-1][1])

    def test_containment_stops_an_instance_whose_sessions_come_back(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.open_network(DR)
        self._logged_in(ontap, logic.drill_iqn(DR), tsihs=(1,))
        ontap.relogin_after_shutdown = logic.drill_iqn(DR)
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.stopped, [DR])
        self.assertIn("remain, so the instance is being stopped", aws.notifications[-1][1])

    def test_containment_says_when_it_cannot_reach_ontap(self):
        orch, ontap, aws = build(drill=True)

        def unreachable(svm):
            raise OntapConnectionError("ONTAP endpoint not reachable")
        ontap.iscsi_sessions = unreachable
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("iSCSI sessions not cut (OntapConnectionError", aws.notifications[-1][1])

    def test_containment_without_an_isolated_group_fails_closed_and_says_so(self):
        orch, _, aws = build(drill=True)
        orch.cfg.isolated_sg_ids = []
        with self.assertRaisesRegex(FailClosed, "no isolated security group"):
            orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertNotIn(DR, aws.sgs)
        self.assertIn("containment: FAILED", aws.notifications[-1][1])

    def test_contain_isolates_when_drs_lookup_raises(self):
        # M-1: deliberate fail-safe; if DRS cannot be queried the instance is treated as possibly ours.
        orch, _, aws = build(drill=True)

        def boom(iid):
            raise RuntimeError("drs throttled")

        aws.recovery_instance = boom
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])

    def test_failed_recovery_with_only_its_own_sessions_stays_open(self):
        orch, ontap, aws = build(drill=False)
        ontap.sessions = [{"initiator": {"name": logic.recovery_iqn("APP01", DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertNotIn(DR, aws.sgs)
        self.assertIn("no containment needed", aws.notifications[-1][1])

    def test_failed_recovery_with_a_foreign_iqn_session_is_isolated(self):
        orch, ontap, aws = build(drill=False)
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("isolated (unexpected sessions)", aws.notifications[-1][1])

    def test_failed_recovery_is_isolated_when_ontap_is_unreachable(self):  # #277
        orch, ontap, aws = build(drill=False)

        def unreachable(svm):
            raise OntapConnectionError("ONTAP endpoint not reachable after 150 s")
        ontap.iscsi_sessions = unreachable
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertEqual(aws.sgs[DR], ["sg-iso"])
        self.assertIn("isolated (sessions could not be checked)", aws.notifications[-1][1])

    def test_failed_recovery_is_isolated_when_its_host_is_unknown(self):  # #277
        for break_it in ("record", "hint"):
            orch, _, aws = build(drill=False)
            if break_it == "record":
                del aws.params[HOST_PARAM]
            else:
                aws.sources["s-1"]["sourceProperties"]["identificationHints"].pop("hostname")
            orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
            self.assertEqual(aws.sgs[DR], ["sg-iso"], break_it)
            self.assertIn("isolated (host unknown", aws.notifications[-1][1])

    def test_a_containment_failure_is_still_notified_then_raised(self):  # #277
        orch, _, aws = build(drill=True)

        def ec2_down(iid, groups, all_interfaces=False):
            raise RuntimeError("EC2 throttled")
        aws.set_security_groups = ec2_down
        with self.assertRaisesRegex(FailClosed, "containment of .* failed: EC2 throttled"):
            orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertIn("containment: FAILED (RuntimeError: EC2 throttled)", aws.notifications[-1][1])

    # #316: who started the attach Automation
    ROLE_ARN = "arn:aws:sts::123456789012:assumed-role/drs-fsxn-recovery/{}"

    def _started_by(self, drill, session, **params):
        orch, ontap, aws = build(drill=drill)
        orch.cfg.recovery_role_name = "drs-fsxn-recovery"
        aws.executed_by["exec-1"] = self.ROLE_ARN.format(session)
        ontap.calls.clear()
        return orch, ontap, aws

    def test_an_instance_may_start_the_attach_only_for_itself(self):
        for drill in (True, False):
            orch, ontap, aws = self._started_by(drill, "i-0eeeeeeeeeeeeeeee")
            aws.states[SRC] = "stopped"
            with self.assertRaisesRegex(FailClosed, "#316: instance i-0eeeeeeeeeeeeeeee started the attach for another"):
                orch.prepare(DR, execution_id="exec-1")
            self.assertEqual(ontap.calls, [], drill)

    def test_an_instance_may_not_set_a_break_glass_parameter(self):
        for kw in ({"allow_fence_stop": "true"}, {"mode_override": "recovery"}):
            orch, ontap, aws = self._started_by(False, DR)
            with self.assertRaisesRegex(FailClosed, "break-glass parameter"):
                orch.prepare(DR, execution_id="exec-1", **kw)
            self.assertEqual(ontap.calls, [], kw)

    def test_an_instance_starting_its_own_attach_with_defaults_proceeds(self):
        orch, _, aws = self._started_by(True, DR)
        out = orch.prepare(DR, execution_id="exec-1", mode_override="auto", allow_fence_stop="default")
        self.assertEqual(plan_of(out)["mode"], "drill")
        self.assertTrue(any("#316: started by the instance itself" in n for n in out["notes"]))

    def test_an_operator_or_the_early_trigger_is_not_limited(self):
        orch, _, aws = self._started_by(False, DR)
        aws.states[SRC] = "stopped"
        aws.executed_by["exec-1"] = "arn:aws:sts::123456789012:assumed-role/Admin/someone"
        self.assertEqual(plan_of(orch.prepare(DR, execution_id="exec-1", allow_fence_stop="true"))["mode"], "recovery")

    def test_an_unreadable_starter_fails_closed(self):
        orch, ontap, _ = self._started_by(True, DR)
        with self.assertRaisesRegex(FailClosed, "could not read who started Automation exec-gone"):
            orch.prepare(DR, execution_id="exec-gone")
        self.assertEqual(ontap.calls, [])

    def test_a_drill_igroup_with_another_initiator_fails_closed(self):  # #328: _ensure_drill_igroup
        orch, ontap, _ = build(drill=True)
        ontap.create_igroup("svm1", logic.drill_tag(DR), [logic.drill_iqn(DR), "iqn.1991-05.com.microsoft:app01"])
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "unexpected initiators"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "map_lun"])  # checked before any LUN is mapped

    def test_the_drill_iqn_in_another_igroup_fails_closed(self):  # #328: _ensure_drill_igroup
        orch, ontap, _ = build(drill=True)
        ontap.create_igroup("svm1", "ig_other", [logic.drill_iqn(DR)])
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "present in non-drill igroups"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "map_lun"])

    def test_unregistered_host_fails_closed(self):
        orch, _, aws = build(drill=True)
        del aws.params[HOST_PARAM]
        with self.assertRaisesRegex(FailClosed, "not registered"):
            orch.prepare(DR)

    # #318: app01.dev and app01.prod share the short name APP01, and so the host record
    def test_a_source_server_of_another_instance_with_the_same_short_name_fails_closed(self):
        for drill in (True, False):
            orch, ontap, aws = build(drill=drill)
            aws.sources["s-1"]["sourceProperties"]["identificationHints"] = {
                "hostname": "app01.prod.example.com", "awsInstanceID": "i-0eeeeeeeeeeeeeeee"}
            ontap.calls.clear()
            with self.assertRaisesRegex(FailClosed, "replicates i-0eeeeeeeeeeeeeeee.*same short name"):
                orch.prepare(DR)
            self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS | {"create_flexclone"}], [], drill)

    def test_a_drill_after_a_recovery_launches_from_the_previous_instance(self):
        orch, _, aws = build(drill=True)
        rec = rec_of(aws)
        rec.update({"instanceId": "i-0eeeeeeeeeeeeeeee", "previousInstanceId": SRC})
        aws.params[HOST_PARAM] = json.dumps(rec)
        self.assertEqual(plan_of(orch.prepare(DR))["mode"], "drill")

    def test_a_second_and_third_recovery_pass_every_step(self):
        # lab run 12: DRS keeps replicating the original source after a recovery. The second recovery's rotation moved
        # it out of instanceId/previousInstanceId, and open_network then failed closed and contained the new server.
        for old_record in (False, True):  # True: the first recovery was recorded before sourceInstanceId existed
            orch, _, aws = build(drill=False)
            aws.states[SRC] = "stopped"
            orch.prepare(DR)
            orch.open_network(DR)
            self.assertEqual(rec_of(aws)["sourceInstanceId"], SRC)
            if old_record:
                rec = rec_of(aws)
                rec.pop("sourceInstanceId")
                aws.params[HOST_PARAM] = json.dumps(rec)
            prev = DR
            for n, iid in enumerate(("i-0dddddddddddddddd", "i-0eeeeeeeeeeeeeeee"), start=2):
                aws.ri[iid] = {**aws.ri[DR], "recoveryInstanceID": iid, "jobID": f"drsjob-{n}"}
                aws.jobs[f"drsjob-{n}"] = {"initiatedBy": "START_RECOVERY"}
                aws.ips[iid] = [f"10.0.2.6{n}"]
                aws.states[iid] = "running"
                aws.states[prev] = "terminated"  # DRS terminated the earlier recovery instance
                orch.prepare(iid)
                orch.open_network(iid)
                rec = rec_of(aws)
                self.assertEqual((rec["instanceId"], rec["previousInstanceId"], rec["sourceInstanceId"]),
                                 (iid, prev, SRC), (old_record, n))
                prev = iid

    def test_a_source_without_an_instance_hint_is_not_checked(self):
        orch, _, aws = build(drill=True)
        aws.sources["s-1"]["sourceProperties"]["identificationHints"].pop("awsInstanceID")
        self.assertEqual(plan_of(orch.prepare(DR))["mode"], "drill")


def inject_anomaly_during(aws, obj, method):
    """Simulate ladder_check writing an anomaly while another writer is between its read and its write (review #195)."""
    orig = getattr(obj, method)

    def hooked(*a, **kw):
        out = orig(*a, **kw)
        rec = json.loads(aws.params[HOST_PARAM])
        rec["anomaly"] = json.loads('{"since": "1970-01-01T00:00:00Z", "volume": "app01_data", "signal": "snapshot-growth", "pct": 50.0}')
        aws.params[HOST_PARAM] = json.dumps(rec)
        return out
    setattr(obj, method, hooked)


class RecoveryTests(unittest.TestCase):
    def test_recovery_keeps_an_anomaly_written_while_it_ran(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        inject_anomaly_during(aws, ontap, "add_igroup_initiator")
        orch.prepare(DR)
        rec = rec_of(aws)
        self.assertEqual(rec["instanceId"], DR)
        self.assertEqual(rec["anomaly"]["signal"], "snapshot-growth")

    def test_recovery_rotates_iqn_and_updates_host_record(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        res = orch.prepare(DR)
        plan = plan_of(res)
        new_iqn = logic.recovery_iqn("APP01", DR)
        self.assertEqual(res["mode"], "recovery")
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": new_iqn}])
        rec = rec_of(aws)
        self.assertEqual((rec["iqn"], rec["instanceId"], rec["previousInstanceId"]), (new_iqn, DR, SRC))
        self.assertEqual(plan["iqn"], new_iqn)
        self.assertFalse(plan["disableDnsRegistration"])
        self.assertNotIn(DR, aws.sgs)
        orch.open_network(DR)
        self.assertEqual(aws.sgs[DR], ["sg-prod"])
        self.assertFalse([c for c in ontap.calls if c[0] in ("create_flexclone", "create_snapshot")])

    def test_open_network_recovery_requires_prepare(self):
        orch, _, _ = build(drill=False)
        with self.assertRaisesRegex(FailClosed, "not prepared"):
            orch.open_network(DR)

    def test_live_sessions_without_permission_fail_closed(self):
        orch, ontap, aws = build(drill=False)
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        with self.assertRaisesRegex(FailClosed, "allowFenceStop"):
            orch.prepare(DR)
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": PROD_IQN}])
        self.assertEqual(aws.stopped, [])
        self.assertEqual(rec_of(aws)["instanceId"], SRC)

    def test_stale_sessions_of_terminating_source_do_not_block_recovery(self):
        # Failback: DRS CLEANUP terminates the previous recovery instance at launch.
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "shutting-down"
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [])

    def test_stale_sessions_of_stopped_source_do_not_block_recovery(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [])
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", DR)}])

    def test_fence_permission_from_host_record(self):
        orch, ontap, aws = build(drill=False, rec_extra={"allowFenceStop": True})
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [SRC])
        self.assertNotIn(PROD_IQN, [i["name"] for i in ontap.igroups["ig_app01"]["initiators"]])

    def test_automation_parameter_overrides_host_record(self):
        orch, ontap, aws = build(drill=False, rec_extra={"allowFenceStop": True})
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        with self.assertRaises(FailClosed):
            orch.prepare(DR, allow_fence_stop="false")

    def test_partition_without_sessions_rotates_without_stop(self):
        orch, ontap, aws = build(drill=False)
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [])
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", DR)}])

    def test_retry_after_success_is_idempotent(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        orch.prepare(DR)
        ontap.sessions = [{"initiator": {"name": logic.recovery_iqn("APP01", DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        n = len(ontap.calls)
        plan = plan_of(orch.prepare(DR))
        self.assertEqual(ontap.calls[n:], [])
        self.assertEqual(plan["iqn"], logic.recovery_iqn("APP01", DR))

    def test_retry_after_rotation_before_record_update(self):
        orch, ontap, aws = build(drill=False)
        g = ontap.igroups["ig_app01"]
        g["initiators"] = [{"name": logic.recovery_iqn("APP01", DR)}]  # rotated, record not yet written
        orch.prepare(DR)
        self.assertEqual(rec_of(aws)["instanceId"], DR)

    def test_failback_rotates_again(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        orch.prepare(DR)
        fb = "i-0ccccccccccccccccc"[:19]
        aws.ri[fb] = {**aws.ri[DR], "recoveryInstanceID": fb, "jobID": "drsjob-2"}
        aws.jobs["drsjob-2"] = {"initiatedBy": "START_RECOVERY"}
        aws.states[DR] = "stopped"
        orch.prepare(fb)
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", fb)}])
        self.assertEqual(rec_of(aws)["previousInstanceId"], DR)

    def test_foreign_initiator_in_igroup_fails_closed_without_changes(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        ontap.igroups["ig_app01"]["initiators"].append({"name": "iqn.other:foreign"})
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "unexpected initiator"):
            orch.prepare(DR)
        self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS], [])
        self.assertEqual(rec_of(aws)["instanceId"], SRC)

    def test_a_lun_also_mapped_to_a_foreign_igroup_fails_closed_without_changes(self):  # #278
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        ontap.create_igroup("svm1", "ig_other", ["iqn.1991-05.com.microsoft:app02"])
        ontap.map_lun("svm1", "/vol/app01_data/lun0", "ig_other", 0)
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "igroup ig_other holds unexpected initiator.*app02.*nothing was changed"):
            orch.prepare(DR)
        self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS], [])
        self.assertEqual(rec_of(aws)["instanceId"], SRC)

    def _half_rotated(self):
        """#291: a first recovery (DR) swapped the IQN in the igroup, then its record write failed: the igroup holds
        DR's IQN, the record still names the old source, and pendingIqn says what was being rotated in."""
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        real = aws.put_param

        def fail_the_owner_write(name, value, *a, **kw):
            if name == HOST_PARAM and json.loads(value).get("instanceId") == DR:
                raise RuntimeError("SSM throttled")
            return real(name, value, *a, **kw)
        aws.put_param = fail_the_owner_write
        with self.assertRaisesRegex(RuntimeError, "SSM throttled"):
            orch.prepare(DR)
        aws.put_param = real
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", DR)}])
        rec = rec_of(aws)
        self.assertEqual((rec["instanceId"], rec["pendingIqn"], rec["pendingInstanceId"]),
                         (SRC, logic.recovery_iqn("APP01", DR), DR))
        dr2 = "i-0dddddddddddddddd"
        aws.ri[dr2] = {**aws.ri[DR], "recoveryInstanceID": dr2}
        aws.ips[dr2] = ["10.0.2.60"]
        aws.states[dr2] = "running"
        return orch, ontap, aws, dr2

    def test_a_relaunch_after_a_half_finished_rotation_takes_over(self):  # #291
        orch, ontap, aws, dr2 = self._half_rotated()
        aws.states[DR] = "terminated"
        plan = plan_of(orch.prepare(dr2))
        self.assertEqual(plan["iqn"], logic.recovery_iqn("APP01", dr2))
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", dr2)}])
        rec = rec_of(aws)
        self.assertEqual((rec["instanceId"], rec["previousInstanceId"]), (dr2, SRC))
        self.assertNotIn("pendingIqn", rec)
        self.assertNotIn("pendingInstanceId", rec)

    def test_a_half_finished_rotation_whose_instance_still_runs_is_fenced(self):  # #291
        orch, ontap, aws, dr2 = self._half_rotated()
        ontap.sessions = [{"initiator": {"name": logic.recovery_iqn("APP01", DR)},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, f"old source {DR} still has 1 iSCSI session.*allowFenceStop"):
            orch.prepare(dr2)
        self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS], [])

    def test_a_same_instance_retry_after_a_half_finished_rotation_completes(self):  # #291
        orch, ontap, aws, _ = self._half_rotated()
        self.assertEqual(plan_of(orch.prepare(DR))["iqn"], logic.recovery_iqn("APP01", DR))
        rec = rec_of(aws)
        self.assertEqual(rec["instanceId"], DR)
        self.assertNotIn("pendingIqn", rec)

    def test_interleaved_recoveries_second_fails_closed(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        dr2 = "i-0ddddddddddddddd"
        aws.ri[dr2] = {**aws.ri[DR], "recoveryInstanceID": dr2}
        # first recovery has added its IQN but not yet removed the old one when the second reads the igroup
        ontap.igroups["ig_app01"]["initiators"].append({"name": logic.recovery_iqn("APP01", DR)})
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "unexpected initiator"):
            orch.prepare(dr2)
        self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS], [])
        self.assertEqual(rec_of(aws)["instanceId"], SRC)

    def test_rotation_verified_after_the_fact(self):
        orch, ontap, aws = build(drill=False)
        aws.states[SRC] = "stopped"
        real = ontap.add_igroup_initiator

        def racing_add(u, iqn):  # another writer sneaks an initiator in during rotation
            real(u, iqn)
            ontap.igroups["ig_app01"]["initiators"].append({"name": "iqn.other:racer"})

        ontap.add_igroup_initiator = racing_add
        with self.assertRaisesRegex(FailClosed, "concurrent"):
            orch.prepare(DR)
        self.assertEqual(rec_of(aws)["instanceId"], SRC)
        # rolled back: our IQN is gone, the old IQN was never removed, the other writer is untouched
        names = {i["name"] for i in ontap.igroups["ig_app01"]["initiators"]}
        self.assertNotIn(logic.recovery_iqn("APP01", DR), names)
        self.assertIn("iqn.other:racer", names)
        removed = [c[2] for c in ontap.calls if c[0] == "remove_initiator"]
        self.assertEqual(removed, [logic.recovery_iqn("APP01", DR)])  # only our own add, never the old IQN

    def test_retry_after_full_rotation_is_idempotent_before_record_update(self):
        orch, ontap, aws = build(drill=False)
        ontap.igroups["ig_app01"]["initiators"] = [{"name": logic.recovery_iqn("APP01", DR)}]
        ontap.calls.clear()
        orch.prepare(DR)
        self.assertEqual([c for c in ontap.calls if c[0] in PROD_MUTATIONS], [])
        self.assertEqual(rec_of(aws)["instanceId"], DR)

    def test_retry_after_partial_multi_igroup_rotation_keeps_all_luns(self):
        orch, ontap, aws = build(drill=False, volumes=("app01_data", "app01_log"))
        aws.states[SRC] = "stopped"
        new_iqn = logic.recovery_iqn("APP01", DR)
        # second LUN lives in its own igroup; only the first igroup was rotated before the failure
        ontap.maps = [m for m in ontap.maps if m["lun"]["name"] != "/vol/app01_log/lun0"]
        ontap.create_igroup("svm1", "ig_app01_log", [PROD_IQN])
        ontap.map_lun("svm1", "/vol/app01_log/lun0", "ig_app01_log", 1)
        ontap.igroups["ig_app01"]["initiators"] = [{"name": new_iqn}]
        plan = plan_of(orch.prepare(DR))
        self.assertEqual(sorted(d["lun"] for d in plan["disks"]),
                         ["/vol/app01_data/lun0", "/vol/app01_log/lun0"])
        for g in ("ig_app01", "ig_app01_log"):
            self.assertEqual(ontap.igroups[g]["initiators"], [{"name": new_iqn}])

    def test_drill_clone_never_selected_during_recovery(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)  # drill clones exist
        rec_id = "i-0dddddddddddddddd"
        aws.ri[rec_id] = {**aws.ri[DR], "recoveryInstanceID": rec_id, "isDrill": False, "jobID": "drsjob-3"}
        aws.jobs["drsjob-3"] = {"initiatedBy": "START_RECOVERY"}
        aws.states[SRC] = "stopped"
        plan = plan_of(orch.prepare(rec_id))
        self.assertEqual([d["lun"] for d in plan["disks"]], ["/vol/app01_data/lun0"])


class _FakeClientError(Exception):
    """Same shape as botocore.exceptions.ClientError (botocore is not installed in CI)."""

    def __init__(self, code, message="denied"):
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code, "Message": message}}


class FenceFailureTests(unittest.TestCase):
    def _denied(self, aws, code="UnauthorizedOperation"):
        def stop(iid, force=True):
            raise _FakeClientError(code)
        aws.stop_instance = stop

    def _live(self, **kw):
        orch, ontap, aws = build(drill=False, rec_extra={"allowFenceStop": True}, **kw)
        ontap.sessions = [SESSION_PROD_FROM_SRC]
        return orch, ontap, aws

    def test_denied_stop_fails_closed_without_changes(self):
        orch, ontap, aws = self._live()
        self._denied(aws)
        with self.assertRaises(FailClosed) as cm:
            orch.prepare(DR)
        msg = str(cm.exception)
        for part in (SRC, "StopInstances", "UnauthorizedOperation", "drs-fsxn:host"):
            self.assertIn(part, msg)
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": PROD_IQN}])
        self.assertFalse([c for c in ontap.calls if c[0] in PROD_MUTATIONS | {"map_lun"}])
        self.assertEqual(rec_of(aws)["instanceId"], SRC)
        self.assertNotIn(DR, aws.tags)

    def test_describe_failure_fails_closed(self):
        orch, ontap, aws = self._live()

        def state(iid):
            raise _FakeClientError("UnauthorizedOperation")
        aws.instance_state = state
        with self.assertRaisesRegex(FailClosed, "DescribeInstances"):
            orch.prepare(DR)
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": PROD_IQN}])

    def test_non_aws_errors_are_not_converted(self):
        orch, _, aws = self._live()

        def stop(iid, force=True):
            raise RuntimeError("boom")
        aws.stop_instance = stop
        with self.assertRaises(RuntimeError):
            orch.prepare(DR)

    def test_stop_succeeds_still_works(self):
        orch, ontap, aws = self._live()
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [SRC])
        self.assertNotIn(PROD_IQN, [i["name"] for i in ontap.igroups["ig_app01"]["initiators"]])

    def test_handler_sends_one_failed_closed_notice(self):
        import types
        from unittest import mock
        from drs_fsxn import handler
        orch, ontap, aws = self._live()
        self._denied(aws)
        with mock.patch.object(handler, "_build", return_value=orch), \
                self.assertRaises(FailClosed):
            handler.lambda_handler({"action": "prepare", "instanceId": DR}, types.SimpleNamespace())
        self.assertEqual(len(aws.notifications), 1)
        self.assertIn("FAILED CLOSED", aws.notifications[0][0])
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": PROD_IQN}])


class FenceNoWaitTests(unittest.TestCase):
    """#152: no wait for old sessions; shut them down after the forced removal and alert if they come back."""

    def _orch(self, live=True):
        orch, ontap, aws = build(drill=False, rec_extra={"allowFenceStop": True})
        orch.cfg.fence_wait_seconds = 0
        if live:
            ontap.sessions = [SESSION_PROD_FROM_SRC]
        self.t0 = orch.clock()
        return orch, ontap, aws

    @staticmethod
    def _cli(iqn, tsih):
        return {"initiator_name": iqn, "tpgroup": "iscsi_1", "tsih": tsih}

    def test_default_config_has_no_fence_wait(self):
        self.assertEqual(Config(svm="s").fence_wait_seconds, 0)
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).fence_wait_seconds, 0)
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "FENCE_WAIT_SECONDS": "240"}).fence_wait_seconds, 240)

    def test_live_old_server_is_stopped_and_fenced_without_waiting(self):
        orch, ontap, aws = self._orch()
        ontap.cli_sessions = [self._cli(PROD_IQN, 1), self._cli(PROD_IQN, 2)]
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [SRC])
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", DR)}])
        # only the 5 s recheck after the shutdown, no 240 s (or 30 s) wait
        self.assertEqual(orch.clock() - self.t0, orch.cfg.session_recheck_seconds)
        self.assertEqual([c for c in ontap.calls if c[0] == "shutdown_session"],
                         [("shutdown_session", "iscsi_1", 1), ("shutdown_session", "iscsi_1", 2)])
        # the shutdown runs after the forced removal (the fence), never before it
        names = [c[0] for c in ontap.calls]
        self.assertLess(names.index("remove_initiator"), names.index("shutdown_session"))
        self.assertEqual(aws.notifications, [])

    def test_no_sessions_means_no_shutdown_and_no_alert(self):
        orch, ontap, aws = self._orch(live=False)
        orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "shutdown_session"])
        self.assertEqual(aws.notifications, [])

    def test_stale_sessions_of_stopped_old_server_are_cleared(self):
        orch, ontap, aws = self._orch()
        aws.states[SRC] = "stopped"
        ontap.cli_sessions = [self._cli(PROD_IQN, 7)]
        orch.prepare(DR)
        self.assertEqual(aws.stopped, [])
        self.assertEqual(ontap.cli_sessions, [])
        self.assertEqual(aws.notifications, [])
        self.assertTrue(any("cleared" in n for n in orch.log))

    def test_sessions_that_come_back_raise_an_alert_but_do_not_fail(self):
        orch, ontap, aws = self._orch()
        ontap.cli_sessions = [self._cli(PROD_IQN, 3)]
        ontap.relogin_after_shutdown = PROD_IQN
        aws.stop_instance = lambda iid, force=True: aws.stopped.append(iid)  # stop accepted, server keeps running
        res = orch.prepare(DR)
        self.assertEqual(res["mode"], "recovery")
        self.assertEqual(len(aws.notifications), 1)
        self.assertIn("old server still running", aws.notifications[0][0])
        self.assertIn(SRC, aws.notifications[0][1])
        self.assertEqual(rec_of(aws)["instanceId"], DR)

    def test_no_alert_while_the_fencing_stop_is_in_progress(self):
        # #160 (lab run 6): the forced stop was still running when the recheck saw the sessions again
        orch, ontap, aws = self._orch()
        ontap.cli_sessions = [self._cli(PROD_IQN, 3)]
        ontap.relogin_after_shutdown = PROD_IQN
        orch.prepare(DR)
        self.assertEqual(aws.states[SRC], "stopping")
        self.assertEqual(aws.notifications, [])
        self.assertTrue(any("end with it" in n for n in orch.log))

    def test_alert_when_the_old_server_state_cannot_be_read(self):
        orch, ontap, aws = self._orch()
        ontap.cli_sessions = [self._cli(PROD_IQN, 3)]
        ontap.relogin_after_shutdown = PROD_IQN
        calls = {"n": 0}
        real = aws.instance_state

        def state(iid):
            calls["n"] += 1
            if calls["n"] > 1:  # the fence's own lookup works; the recheck's fails
                raise RuntimeError("throttled")
            return real(iid)
        aws.instance_state = state
        orch.prepare(DR)
        self.assertEqual(len(aws.notifications), 1)

    def test_failed_session_listing_or_shutdown_never_fails_the_recovery(self):
        orch, ontap, aws = self._orch()
        ontap.cli_sessions_error = RuntimeError("HTTP 403")
        res = orch.prepare(DR)
        self.assertEqual(res["mode"], "recovery")
        self.assertEqual(ontap.igroups["ig_app01"]["initiators"], [{"name": logic.recovery_iqn("APP01", DR)}])
        self.assertTrue(any("skipped" in n for n in orch.log))

    def test_other_initiators_are_never_shut_down(self):
        orch, ontap, aws = self._orch()
        ontap.cli_sessions = [self._cli("iqn.1991-05.com.microsoft:app02", 9)]
        orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] == "shutdown_session"])

    def test_retry_after_success_does_not_shut_down_again(self):
        orch, ontap, aws = self._orch(live=False)
        orch.prepare(DR)
        ontap.calls.clear()
        orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] in ("cli_sessions", "shutdown_session")])

    def test_ontap_client_filters_cli_rows_by_initiator(self):
        from drs_fsxn.ontap import OntapClient
        c = OntapClient.__new__(OntapClient)
        rows = [{"initiator_name": PROD_IQN, "tpgroup": "t", "tsih": 1},
                {"initiator_name": "iqn.other", "tpgroup": "t", "tsih": 2},
                {"initiator_name": PROD_IQN.upper(), "tpgroup": "t", "tsih": 3},
                {"initiator_name": PROD_IQN, "tpgroup": None, "tsih": 4}]
        seen = {}

        def records(path, **params):
            seen.update(params, path=path)
            return rows
        c.records = records
        self.assertEqual([r["tsih"] for r in c.iscsi_cli_sessions("svm1", PROD_IQN)], [1, 3])
        self.assertEqual(seen["path"], "/private/cli/vserver/iscsi/session")
        self.assertEqual(seen["initiator-name"], PROD_IQN)
class PostConvertPlanTests(unittest.TestCase):
    """#244: the plan bounds the guest's wait for DRS post-convert (OPTIMAL launches restart once after boot)."""

    def test_plan_carries_the_post_convert_wait_bound(self):
        orch, _, _ = build(drill=True)
        self.assertEqual(plan_of(orch.prepare(DR))["postConvertWaitSeconds"], 900)


class BootLoginPlanTests(unittest.TestCase):
    """#153: the plan tells the guest to log in without persistence when the source uses boot login."""

    def test_plan_flag_follows_the_host_record(self):
        orch, _, aws = build(drill=True)
        self.assertFalse(plan_of(orch.prepare(DR))["bootLogin"])
        orch, _, aws = build(drill=False, rec_extra={"bootLogin": True})
        aws.states[SRC] = "stopped"
        plan = plan_of(orch.prepare(DR))
        self.assertTrue(plan["bootLogin"])
        self.assertEqual(plan["instanceId"], DR)
        self.assertTrue(rec_of(aws)["bootLogin"])  # kept for the next recovery (the new source)

    def test_register_accepts_boot_login_setting(self):
        orch, _, aws = build()
        out = orch.register_source("app01", SRC, PROD_IQN, {"bootLogin": True})
        self.assertTrue(out["host"]["bootLogin"])


class EarlyTriggerTests(unittest.TestCase):
    """#150: start the attach Automation as soon as an isolated DRS launch is running."""

    def _orch(self, groups=("sg-iso",), tags=(("AWSElasticDisasterRecoveryManaged", "drs.amazonaws.com"),), doc="drs-fsxn-EarlyTrigger"):
        orch, ontap, aws = build(drill=True)
        orch.cfg.early_trigger_document = doc
        aws.instances[DR] = {"InstanceId": DR, "SecurityGroups": [{"GroupId": g} for g in groups],
                             "NetworkInterfaces": [{"Groups": [{"GroupId": g} for g in groups]}],
                             "Tags": [{"Key": k, "Value": v} for k, v in tags]}
        return orch, ontap, aws

    def test_isolated_drs_launch_starts_the_automation(self):
        orch, ontap, aws = self._orch()
        res = orch.early_trigger(DR)
        self.assertTrue(res["started"])
        self.assertEqual(aws.automations, [("drs-fsxn-EarlyTrigger", {"InstanceId": [DR]})])
        self.assertEqual(ontap.calls, [])          # nothing on ONTAP
        self.assertEqual((aws.sgs, aws.tags, aws.stopped), ({}, {}, []))  # nothing on the instance

    def test_a_second_running_event_starts_no_second_automation(self):
        # lab run 12: EC2 sent `running` twice per DRS launch; the second Automation raced the first on the guest
        orch, _, aws = self._orch()
        first, second = orch.early_trigger(DR), orch.early_trigger(DR)
        self.assertEqual(first["executionId"], second["executionId"])
        self.assertEqual(len(aws.automations), 1)
        other, _, other_aws = self._orch()
        other_aws.instances["i-0dddddddddddddddd"] = {**other_aws.instances[DR], "InstanceId": "i-0dddddddddddddddd"}
        other.early_trigger(DR), other.early_trigger("i-0dddddddddddddddd")
        self.assertEqual(len(other_aws.automations), 2)  # another instance gets its own run

    def test_copied_host_tag_is_enough(self):
        orch, _, aws = self._orch(tags=(("drs-fsxn:host", "APP01"),))
        self.assertTrue(orch.early_trigger(DR)["started"])

    def test_production_or_other_instances_are_ignored(self):
        for groups, tags in ((("sg-prod",), (("drs-fsxn:host", "APP01"),)),            # the source itself
                             (("sg-iso", "sg-drill-iscsi"), (("drs-fsxn:host", "APP01"),)),  # already opened
                             (("sg-iso",), (("Name", "something"),))):               # not a DRS launch
            orch, _, aws = self._orch(groups=groups, tags=tags)
            self.assertFalse(orch.early_trigger(DR)["started"], (groups, tags))
            self.assertEqual(aws.automations, [])

    def test_disabled_or_unknown_instance(self):
        orch, _, aws = self._orch(doc="")
        self.assertFalse(orch.early_trigger(DR)["started"])
        orch, _, aws = self._orch()
        self.assertEqual(orch.early_trigger("i-0cccccccccccccccc")["reason"], "instance not found")
        self.assertEqual(aws.automations, [])

    def test_config_from_env(self):
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).early_trigger_document, "")
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "EARLY_TRIGGER_DOCUMENT": "d"}).early_trigger_document, "d")

    def test_handler_routes_running_to_early_trigger_and_terminated_to_teardown(self):
        import types
        from unittest import mock
        from drs_fsxn import handler
        orch, _, aws = self._orch()
        ev = {"detail-type": "EC2 Instance State-change Notification", "detail": {"instance-id": DR, "state": "running"}}
        with mock.patch.object(handler, "_build", return_value=orch):
            self.assertTrue(handler.lambda_handler(ev, types.SimpleNamespace())["started"])
            ev["detail"]["state"] = "terminated"
            self.assertEqual(handler.lambda_handler(ev, types.SimpleNamespace())["instanceId"], DR)
        self.assertEqual(len(aws.automations), 1)


class OnboardingTests(unittest.TestCase):
    def test_register_validates_luns_and_settings(self):
        orch, _, aws = build()
        out = orch.register_source("app01", SRC, settings={"services": ["X"]})
        self.assertEqual(out["luns"], ["/vol/app01_data/lun0"])
        self.assertEqual(rec_of(aws)["services"], ["X"])
        with self.assertRaises(ValueError):
            orch.register_source("app01", SRC, settings={"bogus": 1})
        with self.assertRaisesRegex(FailClosed, "no production LUNs"):
            orch.register_source("app01", SRC, iqn="iqn.1991-05.com.microsoft:other")

    def test_register_multi_volume_requires_cg(self):
        orch, _, aws = build(volumes=("app01_data", "app01_log"))
        del aws.params[HOST_PARAM]
        with self.assertRaisesRegex(ValueError, "G-09"):
            orch.register_source("APP01", SRC)
        orch.register_source("APP01", SRC, settings={"consistencyGroup": "cg", "snapshotSelection": "latest"})

    def test_register_multi_volume_with_cg_needs_latest(self):  # #196: no locked restore points across volumes
        orch, _, aws = build(volumes=("app01_data", "app01_log"))
        del aws.params[HOST_PARAM]
        with self.assertRaisesRegex(ValueError, "one volume.*snapshotSelection=latest"):
            orch.register_source("APP01", SRC, settings={"consistencyGroup": "cg"})
        self.assertNotIn(HOST_PARAM, aws.params)


class RegisterDropTests(unittest.TestCase):
    """#252: a full onboarding describes the host as it is now; a consistency group it no longer has is dropped."""

    def test_register_drops_a_listed_consistency_group_and_keeps_the_rest(self):
        orch, _, aws = build(rec_extra={"consistencyGroup": "cg_old", "allowFenceStop": True})
        out = orch.register_source("APP01", SRC, drop=["consistencyGroup"])
        self.assertNotIn("consistencyGroup", rec_of(aws))
        self.assertNotIn("consistencyGroup", out["host"])
        self.assertTrue(rec_of(aws)["allowFenceStop"])

    def test_register_refuses_dropping_an_operator_setting(self):
        orch, _, aws = build(rec_extra={"allowFenceStop": True})
        with self.assertRaisesRegex(ValueError, "only consistencyGroup can be dropped"):
            orch.register_source("APP01", SRC, drop=["allowFenceStop"])
        self.assertTrue(rec_of(aws)["allowFenceStop"])

    def test_register_refuses_setting_and_dropping_the_same_key(self):
        orch, _, aws = build(rec_extra={"consistencyGroup": "cg_old"})
        with self.assertRaisesRegex(ValueError, "both set and dropped"):
            orch.register_source("APP01", SRC, settings={"consistencyGroup": "cg_new"}, drop=["consistencyGroup"])
        self.assertEqual(rec_of(aws)["consistencyGroup"], "cg_old")

    def test_a_multi_volume_host_cannot_drop_the_group_it_needs(self):
        orch, _, aws = build(volumes=("app01_data", "app01_log"),
                             rec_extra={"consistencyGroup": "cg_old", "snapshotSelection": "latest"})
        with self.assertRaisesRegex(ValueError, "G-09"):
            orch.register_source("APP01", SRC, drop=["consistencyGroup"])
        self.assertEqual(rec_of(aws)["consistencyGroup"], "cg_old")


class VerifiedTests(unittest.TestCase):
    """#180: a successful drill marks the locked snapshot it cloned as the last verified-good point."""
    NOW = datetime.fromtimestamp(1_000_000, timezone.utc)

    def _drill(self, **kw):
        orch, ontap, aws = build(drill=True, **kw)
        orch.prepare(DR)
        orch.open_network(DR)
        return orch, ontap, aws

    def _lock(self, ontap, vol="app01_data"):
        return next(sn for sn in ontap.snaps[ontap.vols[vol]["uuid"]] if sn["name"] == LOCKED)

    def test_an_anomaly_written_during_finalize_survives_and_blocks_the_mark(self):
        orch, ontap, aws = self._drill()
        inject_anomaly_during(aws, ontap, "set_snapshot_expiry")
        orch.finalize(DR, "drill", "APP01")
        rec = rec_of(aws)
        self.assertEqual(rec["anomaly"]["signal"], "snapshot-growth")
        self.assertNotIn("lastVerifiedGood", rec)

    def test_successful_drill_marks_snapshot_and_extends_lock(self):
        orch, ontap, aws = self._drill()
        orch.finalize(DR, "drill", "APP01")
        until = logic.iso_utc(self.NOW + logic.timedelta(hours=orch.cfg.verified_lock_hours))
        mark = rec_of(aws)["lastVerifiedGood"]
        self.assertEqual((mark["snapshot"], mark["instanceId"], mark["jobId"], mark["lockUntil"]),
                         (LOCKED, DR, "drsjob-1", until))
        self.assertEqual(mark["verifiedAt"], logic.iso_utc(self.NOW))
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"], until)
        self.assertEqual(rec_of(aws)["verifiedHistory"][0]["snapshot"], LOCKED)

    def test_successful_drill_records_its_attach(self):
        # lab run 12: DRS can report its post-launch action FAILED while the attach passed; the record says which
        orch, _, aws = self._drill()
        orch.finalize(DR, "drill", "APP01")
        self.assertEqual(rec_of(aws)["lastDrill"], {"jobId": "drsjob-1", "instanceId": DR, "status": "Success",
                                                   "at": logic.iso_utc(self.NOW)})

    def test_drill_attach_not_recorded_on_failure_or_without_a_job(self):
        orch, _, aws = self._drill()
        orch.finalize(DR, "unknown", "", status="Failed", detail="attach failed")
        self.assertNotIn("lastDrill", rec_of(aws))
        orch, _, aws = self._drill()
        aws.ri[DR] = {k: v for k, v in aws.ri[DR].items() if k != "jobID"}
        self.assertEqual(orch.finalize(DR, "drill", "APP01"), {"status": "Success"})  # the drill still passes
        self.assertNotIn("lastDrill", rec_of(aws))

    def test_a_failed_record_write_does_not_fail_the_drill(self):
        orch, _, aws = self._drill()
        real = orch._update_host_record

        def failing(host, changes, drop=()):
            if "lastDrill" in changes:
                raise RuntimeError("SSM throttled")
            return real(host, changes, drop)
        orch._update_host_record = failing
        self.assertEqual(orch.finalize(DR, "drill", "APP01"), {"status": "Success"})
        self.assertTrue(any("drill result not recorded" in n for n in orch.log))

    def test_finalize_twice_does_not_duplicate_history(self):
        orch, _, aws = self._drill()
        orch.finalize(DR, "drill", "APP01")
        orch.finalize(DR, "drill", "APP01")
        self.assertEqual(len(rec_of(aws)["verifiedHistory"]), 1)

    def test_history_keeps_five_newest(self):
        orch, _, aws = self._drill()
        rec = rec_of(aws)
        rec["verifiedHistory"] = [{"snapshot": f"old{i}", "instanceId": "i-old"} for i in range(5)]
        aws.params[HOST_PARAM] = json.dumps(rec)
        orch.finalize(DR, "drill", "APP01")
        hist = rec_of(aws)["verifiedHistory"]
        self.assertEqual([h["snapshot"] for h in hist], [LOCKED, "old0", "old1", "old2", "old3"])

    def test_failed_or_contained_drill_marks_nothing(self):
        orch, ontap, aws = self._drill()
        orch.finalize(DR, "drill", "APP01", status="Failed", detail="attach failed")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        orch, ontap, aws = self._drill()
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.2.50"}}]}]
        with self.assertRaises(FailClosed):
            orch.finalize(DR, "drill", "APP01")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"], LOCK_UNTIL)

    def test_recovery_marks_nothing(self):
        # #328: with drill clones in place, so a finalize that marked from them would be caught
        orch, ontap, aws = self._drill()
        self.assertTrue([v for v in ontap.vols if v.startswith(logic.drill_tag(DR))])
        orch.finalize(DR, "recovery", "APP01")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertFalse([c for c in ontap.calls if c[0] == "set_snapshot_expiry"])

    def test_latest_selection_marks_nothing(self):
        orch, ontap, aws = self._drill(rec_extra={"snapshotSelection": "latest"})
        orch.finalize(DR, "drill", "APP01")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertFalse([c for c in ontap.calls if c[0] == "set_snapshot_expiry"])
        self.assertTrue(any("not a locked restore point" in n for n in orch.log))
        finalize = json.loads(aws.notifications[-1][1])
        self.assertIsNone(finalize["verifiedGood"])
        self.assertIn("not a locked restore point", finalize["verifiedGoodNotMarked"])

    def test_finalize_names_the_verified_point(self):
        orch, _, aws = self._drill()
        orch.finalize(DR, "drill", "APP01")
        finalize = json.loads(aws.notifications[-1][1])
        self.assertEqual(finalize["verifiedGood"]["snapshot"], LOCKED)
        self.assertNotIn("verifiedGoodNotMarked", finalize)

    def test_extension_clipped_to_cap(self):
        orch, ontap, aws = build(drill=True)
        self._lock(ontap)["snaplock_expiry_time"] = logic.iso_utc(self.NOW + logic.timedelta(hours=1))
        orch.prepare(DR)
        orch.open_network(DR)
        orch.cfg.lock_max_hours = 3
        orch.finalize(DR, "drill", "APP01")
        until = logic.iso_utc(self.NOW + logic.timedelta(hours=3))
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"], until)
        self.assertEqual(rec_of(aws)["lastVerifiedGood"]["lockUntil"], until)

    def test_never_shortens_a_longer_lock(self):
        orch, ontap, aws = self._drill()
        orch.cfg.verified_lock_hours = 2
        orch.finalize(DR, "drill", "APP01")
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"], LOCK_UNTIL)
        self.assertEqual(rec_of(aws)["lastVerifiedGood"]["lockUntil"], LOCK_UNTIL)

    def test_anomaly_blocks_marking_newer_snapshot(self):
        orch, ontap, aws = self._drill()
        rec = rec_of(aws)
        rec["anomaly"] = {"since": "2026-11-14T00:30:00Z"}
        aws.params[HOST_PARAM] = json.dumps(rec)
        orch.finalize(DR, "drill", "APP01")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"], LOCK_UNTIL)

    def test_older_verified_point_does_not_replace_a_newer_one(self):
        orch, ontap, aws = self._drill()
        rec = rec_of(aws)
        newer = {"snapshot": "drsfsxn_hourly.newer", "createTime": "2026-11-14T05:00:00Z", "instanceId": "i-old"}
        rec["lastVerifiedGood"], rec["verifiedHistory"] = newer, [newer]
        aws.params[HOST_PARAM] = json.dumps(rec)
        orch.finalize(DR, "drill", "APP01")
        self.assertEqual(rec_of(aws)["lastVerifiedGood"], newer)
        self.assertEqual([h["snapshot"] for h in rec_of(aws)["verifiedHistory"]], [LOCKED, "drsfsxn_hourly.newer"])
        self.assertEqual(self._lock(ontap)["snaplock_expiry_time"],
                         logic.iso_utc(self.NOW + logic.timedelta(hours=orch.cfg.verified_lock_hours)))

    def test_mark_records_the_snapshot_time(self):
        orch, _, aws = self._drill()
        orch.finalize(DR, "drill", "APP01")
        self.assertEqual(rec_of(aws)["lastVerifiedGood"]["createTime"], "2026-11-14T01:00:00Z")

    def test_marking_error_alerts_but_drill_succeeds(self):
        orch, ontap, aws = self._drill()

        def boom(*a):
            raise RuntimeError("ONTAP said no")
        ontap.set_snapshot_expiry = boom
        self.assertEqual(orch.finalize(DR, "drill", "APP01")["status"], "Success")
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertTrue(any("verified-good" in subj and "not marked" in subj for subj, _ in aws.notifications))


class RestorePointSweepTests(unittest.TestCase):
    """#180: sweep warns when a host's verified-good restore point is missing, about to lose its lock, or unlocked."""
    NOW = datetime.fromtimestamp(1_000_000, timezone.utc)

    def _hosts(self, aws, **records):
        for host, extra in records.items():
            aws.params[f"/drs-fsxn/host/{host}"] = json.dumps({"hostname": host, "iqn": f"iqn.{host}", **extra})

    def _mark(self, hours):
        return {"lastVerifiedGood": {"snapshot": LOCKED,
                                     "lockUntil": logic.iso_utc(self.NOW + logic.timedelta(hours=hours))}}

    def test_sweep_reports_missing_expiring_expired_verified_points(self):
        orch, _, aws = build(drill=True)
        aws.params.clear()
        self._hosts(aws, NEW={}, SOON=self._mark(47), GONE=self._mark(-1), FRESH=self._mark(49),
                    OPTOUT={"snapshotSelection": "latest"})
        report = orch.sweep()
        self.assertEqual(report["restorePoints"], {"missing": ["NEW"], "expiring": ["SOON"], "expired": ["GONE"]})
        self.assertIn("restorePoints", json.loads(aws.notifications[-1][1]))

    def test_a_record_that_is_not_an_object_does_not_stop_the_walk(self):  # #327
        orch, _, aws = build(drill=True)
        aws.params.clear()
        aws.params["/drs-fsxn/host/AAA"] = "[1, 2]"
        self._hosts(aws, ZZZ=self._mark(-1))
        self.assertEqual(orch.sweep()["restorePoints"]["expired"], ["AAA", "ZZZ"])

    def test_unreadable_lock_until_counts_as_expired(self):
        orch, _, aws = build(drill=True)
        aws.params.clear()
        self._hosts(aws, BAD={"lastVerifiedGood": {"snapshot": LOCKED, "lockUntil": "garbage"}})
        self.assertEqual(orch.sweep()["restorePoints"]["expired"], ["BAD"])

    def test_warn_window_is_never_wider_than_half_the_lock(self):
        orch, _, aws = build(drill=True)
        aws.params.clear()
        orch.cfg.lock_max_hours = 3  # lab: a verified lock lasts 3 h, so a 48 h window would always warn
        self._hosts(aws, FRESH=self._mark(3), LATE=self._mark(1))
        self.assertEqual(orch.sweep()["restorePoints"], {"missing": [], "expiring": ["LATE"], "expired": []})

    def test_expired_restore_point_alert_is_critical(self):
        orch, _, aws = build(drill=True)
        aws.params.clear()
        self._hosts(aws, GONE=self._mark(-1))
        orch.sweep()
        self.assertIn("CRITICAL", aws.notifications[-1][0])

    def test_sweep_quiet_when_all_fresh(self):
        orch, _, aws = build(drill=True)
        aws.params.clear()
        self._hosts(aws, FRESH=self._mark(49))
        report = orch.sweep()
        self.assertEqual(report["restorePoints"], {"missing": [], "expiring": [], "expired": []})
        self.assertEqual(aws.notifications, [])


class RestoreTests(unittest.TestCase):
    """#180 phase 5: an operator restores the host's LUNs in place from a locked snapshot (never automatic)."""
    WRITES = {"create_snapshot", "create_cg_snapshot", "restore_file", "set_lun_online", "set_lun_offline"}

    def _host(self, stopped=True, **kw):
        orch, ontap, aws = build(drill=False, **kw)
        rec = rec_of(aws)
        rec["lastVerifiedGood"] = {"snapshot": LOCKED}
        aws.params[HOST_PARAM] = json.dumps(rec)
        if stopped:
            aws.states[SRC] = "stopped"
        aws.ips[SRC] = ["10.0.1.20"]
        return orch, ontap, aws

    def _writes(self, ontap):
        return [c for c in ontap.calls if c[0] in self.WRITES]

    def test_a_restore_takes_a_new_ladder_sample_so_its_own_blocks_are_no_anomaly(self):
        # #222: pre_restore_* keeps the damaged blocks; the hour after a restore that read as fast growth
        gib = 1024 ** 3
        orch, ontap, aws = self._host()
        ontap.vols["app01_data"]["space"] = {"size": 100 * gib, "snapshot": {"used": 10 * gib}}
        orch.ladder_check()
        orch.sleep(1800)
        real = ontap.restore_file

        def restore_file(svm, volume, snapshot, path):
            real(svm, volume, snapshot, path)
            ontap.vols[volume]["space"]["snapshot"]["used"] = 50 * gib  # the replaced blocks now live in snapshots
        ontap.restore_file = restore_file
        orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(json.loads(aws.params["/drs-fsxn/ladder/app01_data"]),
                         {"used": 50 * gib, "at": logic.iso_utc(orch._now())})
        orch.sleep(3600)
        self.assertEqual(orch.ladder_check()["anomalies"], [])

    def test_restore_refuses_wrong_confirmation(self):
        orch, ontap, _ = self._host()
        with self.assertRaisesRegex(FailClosed, "confirm"):
            orch.restore_luns("APP01", confirm_hostname="APP02")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_refuses_running_instance_before_any_write(self):
        orch, ontap, _ = self._host(stopped=False)
        with self.assertRaisesRegex(FailClosed, "stopped"):
            orch.restore_luns("APP01", confirm_hostname="app01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_refuses_missing_snapshot(self):
        orch, ontap, _ = self._host()
        with self.assertRaisesRegex(FailClosed, "drsfsxn_gone"):
            orch.restore_luns("APP01", snapshot="drsfsxn_gone", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_refuses_without_snapshot_or_verified_point(self):
        orch, ontap, aws = self._host()
        rec = rec_of(aws)
        del rec["lastVerifiedGood"]
        aws.params[HOST_PARAM] = json.dumps(rec)
        with self.assertRaisesRegex(FailClosed, "lastVerifiedGood"):
            orch.restore_luns("APP01", confirm_hostname="APP01")

    def test_restore_refuses_a_session_from_another_machine(self):
        orch, ontap, _ = self._host()
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.9.9"}}]}]
        with self.assertRaisesRegex(FailClosed, "session"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_stale_sessions_of_the_stopped_host_do_not_block(self):
        orch, ontap, _ = self._host()
        ontap.sessions = [{"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.1.20"}}]}]
        self.assertEqual(orch.restore_luns("APP01", confirm_hostname="APP01")["snapshot"], LOCKED)

    def test_sessions_with_no_connections_do_not_block(self):  # #246: ONTAP keeps them after the stop
        orch, ontap, _ = self._host()
        ontap.sessions = [{"initiator": {"name": PROD_IQN}, "connections": []},
                          {"initiator": {"name": PROD_IQN}}]
        out = orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(out["snapshot"], LOCKED)
        self.assertTrue(any("2 stale session(s)" in n for n in out["notes"]))

    def test_a_connected_foreign_session_still_refuses_next_to_connection_less_ones(self):  # #246
        orch, ontap, _ = self._host()
        ontap.sessions = [{"initiator": {"name": PROD_IQN}, "connections": []},
                          {"initiator": {"name": PROD_IQN},
                           "connections": [{"initiator_address": {"address": "10.0.9.9"}}]}]
        with self.assertRaisesRegex(FailClosed, "1 iSCSI session"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_takes_pre_restore_snapshot_then_restores_each_lun(self):
        orch, ontap, aws = self._host()
        out = orch.restore_luns("APP01", confirm_hostname="APP01")
        u = ontap.vols["app01_data"]["uuid"]
        pre = f"pre_restore_{int(orch.clock())}"
        self.assertEqual(self._writes(ontap), [("set_lun_offline", "/vol/app01_data/lun0"), ("create_snapshot", u, pre),
                                               ("restore_file", "app01_data", LOCKED, "/lun0"),
                                               ("set_lun_online", "/vol/app01_data/lun0")])
        pre_snap = next(sn for sn in ontap.snaps[u] if sn["name"] == pre)
        self.assertNotIn("snaplock_expiry_time", pre_snap)  # the damaged state is kept, unlocked
        self.assertIn("drs-fsxn-pre-restore host=APP01", pre_snap["comment"])
        self.assertEqual((out["snapshot"], out["preRestoreSnapshot"], out["luns"], out["dryRun"]),
                         (LOCKED, pre, ["/vol/app01_data/lun0"], False))
        last = rec_of(aws)["lastRestore"]
        self.assertEqual((last["snapshot"], last["preRestoreSnapshot"]), (LOCKED, pre))
        self.assertTrue(any("restore" in subj.lower() for subj, _ in aws.notifications))

    def test_restore_brings_an_offline_lun_online(self):
        orch, ontap, _ = self._host()
        ontap.restore_leaves_offline = True
        orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertIn(("set_lun_online", "/vol/app01_data/lun0"), ontap.calls)
        self.assertTrue(ontap.luns_["/vol/app01_data/lun0"]["enabled"])

    def test_restore_multi_volume_uses_cg_snapshot(self):
        orch, ontap, _ = self._host(volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.restore_luns("APP01", confirm_hostname="APP01")
        kinds = [c[0] for c in self._writes(ontap) if c[0] not in ("set_lun_offline", "set_lun_online")]
        self.assertEqual(kinds, ["create_cg_snapshot", "restore_file", "restore_file"])

    def test_restore_multi_volume_refuses_a_snapshot_the_cg_did_not_take(self):
        orch, ontap, _ = self._host(volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"},
                                    locked=False)
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        for v in ("app01_data", "app01_log"):
            ontap.add_snapshot(v, LOCKED, "2026-11-14T01:00:00Z", lock=LOCK_UNTIL)
        with self.assertRaisesRegex(FailClosed, "consistency group"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_dry_run_writes_nothing(self):
        orch, ontap, aws = self._host()
        before = dict(aws.params)
        out = orch.restore_luns("APP01", confirm_hostname="APP01", dry_run=True)
        self.assertEqual(self._writes(ontap), [])
        self.assertEqual(aws.params, before)
        self.assertEqual((out["dryRun"], out["snapshot"], out["luns"], out["preRestoreSnapshot"]),
                         (True, LOCKED, ["/vol/app01_data/lun0"], None))
        self.assertEqual(out["instanceId"], SRC)  # the script tells the operator which instance to start

    def test_restore_failure_after_the_pre_restore_snapshot_alerts(self):
        orch, ontap, aws = self._host()

        def boom(*a):
            raise RuntimeError("ONTAP said no")
        ontap.restore_file = boom
        with self.assertRaisesRegex(FailClosed, "ONTAP said no.*kept as pre_restore_"):  # the operator sees what was kept
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertTrue(any("pre_restore_" in msg for _, msg in aws.notifications))
        self.assertFalse(ontap.luns_["/vol/app01_data/lun0"]["enabled"])  # left offline: fails closed

    # review #193
    def test_restore_refuses_when_the_cg_does_not_hold_every_volume(self):
        orch, ontap, _ = self._host(volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data"])
        with self.assertRaisesRegex(FailClosed, "app01_log"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_stops_when_the_kept_state_is_missing_on_a_volume(self):
        orch, ontap, _ = self._host()
        ontap.create_snapshot = lambda *a, **k: None  # accepted, nothing taken
        with self.assertRaisesRegex(FailClosed, "pre_restore_"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertFalse([c for c in ontap.calls if c[0] == "restore_file"])

    def test_restore_refuses_another_initiator_in_the_host_igroup(self):
        orch, ontap, _ = self._host()
        ontap.igroups["ig_app01"]["initiators"].append({"name": "iqn.1991-05.com.microsoft:intruder"})
        with self.assertRaisesRegex(FailClosed, "intruder"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_restore_refuses_a_lun_also_mapped_to_a_foreign_igroup(self):  # #278
        orch, ontap, _ = self._host()
        ontap.create_igroup("svm1", "ig_other", ["iqn.1991-05.com.microsoft:app02"])
        ontap.map_lun("svm1", "/vol/app01_data/lun0", "ig_other", 0)
        ontap.calls.clear()
        with self.assertRaisesRegex(FailClosed, "igroup ig_other also holds.*app02"):
            orch.restore_luns("APP01", confirm_hostname="APP01", dry_run=True)
        self.assertEqual(self._writes(ontap), [])

    def test_pruned_verified_point_says_expired_or_pruned(self):
        orch, ontap, aws = self._host()
        rec = rec_of(aws)
        rec["lastVerifiedGood"] = {"snapshot": "drsfsxn_gone"}
        aws.params[HOST_PARAM] = json.dumps(rec)
        with self.assertRaisesRegex(FailClosed, "drsfsxn_gone.*pruned"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        orch, ontap, aws = self._host(volumes=("app01_data", "app01_log"), rec_extra={"consistencyGroup": "cg_app01"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        with self.assertRaisesRegex(FailClosed, "drsfsxn_gone.*pruned"):
            orch.restore_luns("APP01", snapshot="drsfsxn_gone", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    # #274: an anomaly means snapshots from `since` on may hold the damage
    OLDER = "drsfsxn_hourly.2026-11-14_0000"

    def _anomaly_host(self, since, history=True, **kw):
        """A host with an anomaly since `since`: lastVerifiedGood LOCKED (01:00) and, with history, an older verified
        point OLDER (00:00) in verifiedHistory."""
        orch, ontap, aws = self._host(**kw)
        for volume in ontap.vols:
            ontap.add_snapshot(volume, self.OLDER, "2026-11-14T00:00:00Z", lock=LOCK_UNTIL)
        rec = rec_of(aws)
        rec["lastVerifiedGood"] = {"snapshot": LOCKED, "createTime": "2026-11-14T01:00:00Z"}
        if history:
            rec["verifiedHistory"] = [{"snapshot": LOCKED, "createTime": "2026-11-14T01:00:00Z"},
                                      {"snapshot": self.OLDER, "createTime": "2026-11-14T00:00:00Z"}]
        rec["anomaly"] = {"since": since, "frozen": True}
        aws.params[HOST_PARAM] = json.dumps(rec)
        return orch, ontap, aws

    def test_default_restore_skips_a_verified_point_from_the_anomaly_on(self):
        orch, ontap, _ = self._anomaly_host("2026-11-14T00:30:00Z")
        out = orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(out["snapshot"], self.OLDER)
        self.assertEqual([c[2] for c in ontap.calls if c[0] == "restore_file"], [self.OLDER])
        self.assertTrue(any("#274" in n and self.OLDER in n for n in out["notes"]))

    def test_default_restore_counts_a_snapshot_taken_at_since_as_after_it(self):
        orch, ontap, _ = self._anomaly_host("2026-11-14T01:00:00Z")
        self.assertEqual(orch.restore_luns("APP01", confirm_hostname="APP01", dry_run=True)["snapshot"], self.OLDER)

    def test_default_restore_refuses_when_no_verified_point_is_older_than_the_anomaly(self):
        orch, ontap, _ = self._anomaly_host("2026-11-13T23:00:00Z")
        with self.assertRaisesRegex(FailClosed, "no verified point older than the anomaly"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])
        orch, ontap, _ = self._anomaly_host("2026-11-14T00:30:00Z", history=False)
        with self.assertRaisesRegex(FailClosed, "no verified point older than the anomaly"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_default_restore_judges_by_the_ontap_time_not_the_recorded_one(self):
        orch, ontap, aws = self._anomaly_host("2026-11-14T00:30:00Z", history=False)
        rec = rec_of(aws)
        rec["lastVerifiedGood"]["createTime"] = "2026-11-13T00:00:00Z"  # wrong in the record; ONTAP says 01:00
        aws.params[HOST_PARAM] = json.dumps(rec)
        with self.assertRaisesRegex(FailClosed, "no verified point older than the anomaly"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_a_named_snapshot_from_the_anomaly_on_is_refused(self):
        orch, ontap, _ = self._anomaly_host("2026-11-14T00:30:00Z")
        with self.assertRaisesRegex(FailClosed, f"{LOCKED} was taken at 2026-11-14T01:00:00Z.*allowAfterAnomaly"):
            orch.restore_luns("APP01", snapshot=LOCKED, confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_a_named_snapshot_older_than_the_anomaly_is_restored(self):
        orch, ontap, aws = self._anomaly_host("2026-11-14T00:30:00Z", history=False)
        self.assertEqual(orch.restore_luns("APP01", snapshot=self.OLDER, confirm_hostname="APP01")["snapshot"],
                         self.OLDER)

    def test_allow_after_anomaly_restores_the_named_or_default_snapshot(self):
        for snapshot in (LOCKED, None):
            orch, ontap, _ = self._anomaly_host("2026-11-14T00:30:00Z")
            out = orch.restore_luns("APP01", snapshot=snapshot, confirm_hostname="APP01", allow_after_anomaly=True)
            self.assertEqual(out["snapshot"], LOCKED)
            self.assertTrue(any("allowAfterAnomaly" in n for n in out["notes"]))

    def test_an_unreadable_anomaly_time_refuses_the_restore(self):
        orch, ontap, _ = self._anomaly_host("yesterday")
        with self.assertRaisesRegex(FailClosed, "unreadable"):
            orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(self._writes(ontap), [])

    def test_a_named_snapshot_with_an_unreadable_ontap_time_is_refused_during_an_anomaly(self):
        orch, ontap, _ = self._anomaly_host("2026-11-14T00:30:00Z")
        for snaps in ontap.snaps.values():
            for snap in snaps:
                if snap["name"] == self.OLDER:
                    snap["create_time"] = ""
        with self.assertRaisesRegex(FailClosed, "unreadable time"):
            orch.restore_luns("APP01", snapshot=self.OLDER, confirm_hostname="APP01")

    def test_without_an_anomaly_the_default_is_still_last_verified_good(self):
        orch, ontap, aws = self._anomaly_host("2026-11-14T00:30:00Z")
        rec = rec_of(aws)
        del rec["anomaly"]
        aws.params[HOST_PARAM] = json.dumps(rec)
        self.assertEqual(orch.restore_luns("APP01", confirm_hostname="APP01")["snapshot"], LOCKED)

    def test_bookkeeping_error_after_the_restore_still_reports_success(self):
        orch, ontap, aws = self._host()

        def boom(*a):
            raise RuntimeError("SSM throttled")
        aws.put_param = boom
        out = orch.restore_luns("APP01", confirm_hostname="APP01")
        self.assertEqual(out["snapshot"], LOCKED)
        self.assertTrue(any("SSM throttled" in n for n in out["notes"]))


class TeardownTests(unittest.TestCase):
    def test_teardown_removes_only_drill_resources(self):
        orch, ontap, aws = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        aws.params[f"/drs-fsxn/disks/{DR}"] = "{}"
        aws.params[f"/drs-fsxn/disks/{SRC}"] = "{}"
        res = orch.teardown(DR)
        self.assertIn("disk-report", res["removed"])
        self.assertEqual(sorted(k for k in aws.params if "/disks/" in k), [f"/drs-fsxn/disks/{SRC}"])
        tag = logic.drill_tag(DR)
        self.assertNotIn(f"{tag}_app01_data", ontap.vols)
        self.assertNotIn(tag, ontap.igroups)
        self.assertIn("app01_data", ontap.vols)
        self.assertEqual(len(ontap.lun_maps("svm1", **{"igroup.name": "ig_app01"})), 1)
        self.assertEqual(ontap.snaps[ontap.vols["app01_data"]["uuid"]], [])

    def test_teardown_deletes_cg_snapshot_via_cg_api(self):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), locked=False,
                               rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.prepare(DR)
        out = orch.teardown(DR)
        self.assertIn(f"cg-snapshot:cg_app01@{logic.drill_tag(DR)}", out["removed"])
        for v in ("app01_data", "app01_log"):
            self.assertEqual(ontap.snaps[ontap.vols[v]["uuid"]], [])

    def test_sweep_removes_orphaned_drill_snapshot(self):
        orch, ontap, aws = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        for v in [n for n in list(ontap.vols) if n.startswith(tag)]:  # clones deleted, still in recovery queue
            ontap.recovery_queue.append(f"{v}_1029")
            del ontap.vols[v]
        aws.states[DR] = "terminated"
        report = orch.sweep()
        self.assertEqual(report["orphanSnapshots"], [f"recovery-queue:{tag}_*", f"snapshot:app01_data@{tag}"])
        self.assertEqual(ontap.recovery_queue, [])
        self.assertEqual(ontap.snaps[ontap.vols["app01_data"]["uuid"]], [])

    def test_sweep_keeps_the_snapshot_of_an_instance_still_running(self):  # #328: the instance-state check
        orch, ontap, aws = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        for v in [n for n in list(ontap.vols) if n.startswith(tag)]:  # clones gone, the instance still running
            del ontap.vols[v]
        aws.states[DR] = "running"
        self.assertEqual(orch.sweep()["orphanSnapshots"], [])
        self.assertTrue([s for s in ontap.snaps[ontap.vols["app01_data"]["uuid"]] if s["name"] == tag])

    def test_teardown_stops_on_a_clone_lun_mapped_to_a_foreign_igroup(self):  # #328
        orch, ontap, aws = build(drill=True, locked=False, rec_extra={"snapshotSelection": "latest"})
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        clone_lun = next(p for p in ontap.luns_ if p.startswith(f"/vol/{tag}"))
        ontap.map_lun("svm1", clone_lun, "ig_app01", 9)
        with self.assertRaisesRegex(SafetyError, "foreign igroup"):
            orch.teardown(DR)
        self.assertIn(f"{tag}_app01_data", ontap.vols)  # nothing was deleted

    def test_sweep_keeps_snapshot_of_running_drill_and_foreign_snapshots(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        u = ontap.vols["app01_data"]["uuid"]
        ontap.snaps[u].append({"uuid": "x", "name": "drl_0eeeeeeeeeeeeeeee", "create_time": "2026-11-14T00:00:00Z",
                               "comment": "not ours"})
        self.assertEqual(orch.sweep()["orphanSnapshots"], [])
        self.assertEqual(len(ontap.snaps[u]), 2)

    def test_teardown_keeps_unmarked_cg_and_volume_snapshots(self):
        orch, ontap, _ = build(drill=True, volumes=("app01_data", "app01_log"), locked=False,
                               rec_extra={"consistencyGroup": "cg_app01", "snapshotSelection": "latest"})
        ontap.create_cg("svm1", "cg_app01", ["app01_data", "app01_log"])
        orch.prepare(DR)
        tag = logic.drill_tag(DR)
        for c in ontap.cgs.values():
            for sn in c["snaps"]:
                sn["comment"] = "not ours"
        for lst in ontap.snaps.values():
            for sn in lst:
                sn["comment"] = "not ours"
        out = orch.teardown(DR)
        self.assertFalse([r for r in out["removed"] if r.startswith(("cg-snapshot", "snapshot"))])
        self.assertEqual(len(ontap.cgs["cg_app01"]["snaps"]), 1)
        self.assertEqual(ontap.snaps[ontap.vols["app01_data"]["uuid"]][0]["name"], tag)

    def test_teardown_keeps_unmarked_volume_snapshot(self):
        orch, ontap, _ = build(drill=True)
        orch.prepare(DR)
        u = ontap.vols["app01_data"]["uuid"]
        ontap.snaps[u][0]["comment"] = ""
        out = orch.teardown(DR)
        self.assertNotIn(f"snapshot:app01_data@{logic.drill_tag(DR)}", out["removed"])
        self.assertEqual(len(ontap.snaps[u]), 1)

    def test_teardown_refuses_tampered_clone(self):
        orch, ontap, _ = build(drill=True)
        orch.prepare(DR)
        ontap.vols[f"{logic.drill_tag(DR)}_app01_data"]["comment"] = "someone edited this"
        with self.assertRaises(SafetyError):
            orch.teardown(DR)

    def test_teardown_noop_when_nothing_exists(self):
        orch, ontap, _ = build(drill=True)
        self.assertEqual(orch.teardown(DR)["removed"], [])
        self.assertEqual(ontap.calls, [])

    def test_sweep(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        orch.clock = lambda: 10 ** 10  # far future, still a valid datetime
        self.assertEqual(orch.sweep()["expiredRunning"], [DR])
        aws.states[DR] = "terminated"
        self.assertEqual(orch.sweep()["tornDown"], [DR])
        self.assertFalse(ontap.volumes("svm1", "drl_*"))

    def test_sweep_continues_after_a_failing_teardown_and_reports_it(self):
        orch, ontap, aws = build(drill=True)
        orch.prepare(DR)
        other = "i-0cccccccccccccccc"
        ontap.add_volume(f"drl_{other[2:]}_app01_data", flexclone=True,
                         comment=logic.drill_comment(other, "job-2", "APP02", 72, 0))
        aws.states[DR] = aws.states[other] = "terminated"
        real = orch.teardown

        def teardown(iid):
            if iid == other:
                raise SafetyError("not ours")
            return real(iid)
        orch.teardown = teardown
        report = orch.sweep()
        self.assertEqual(report["tornDown"], [DR])
        self.assertEqual([e["subject"] for e in report["errors"]], [other])
        self.assertIn("SafetyError", report["errors"][0]["error"])
        self.assertTrue(any("needs attention" in subject for subject, _ in aws.notifications))


class LadderDriftTests(unittest.TestCase):
    """#202: ladder_check records a weakened, detached or stalled ladder, alerts once, and clears it with a notice."""
    GIB = 1024 ** 3
    HOURLY = [{"schedule": "hourly", "count": 24, "retentionHours": 24}]

    def _orch(self, ladder=True, rec_extra=None, locked=True):
        orch, ontap, aws = build(drill=False, rec_extra=rec_extra, locked=locked)
        if ladder:
            orch.ensure_ladder("APP01", self.HOURLY)
        ontap.vols["app01_data"]["space"] = {"size": 100 * self.GIB, "snapshot": {"used": 10 * self.GIB}}
        return orch, ontap, aws

    def _shorten(self, ontap, retention="PT1H"):
        ontap.policies[logic.LADDER_POLICY]["copies"][0]["retention_period"] = retention

    def _subjects(self, aws, word):
        return [subject for subject, _ in aws.notifications if word in subject]

    def _drift_alert(self, aws):
        return json.loads(next(body for subject, body in aws.notifications if "LADDER DRIFT" in subject))

    def test_healthy_ladder_is_quiet(self):
        orch, ontap, aws = self._orch()
        out = orch.ladder_check()
        self.assertEqual((out["drift"], out["driftCleared"], out["assumedBaselines"]), ([], [], []))
        self.assertEqual(aws.notifications, [])
        self.assertNotIn("ladderDrift", rec_of(aws))

    def test_shortened_retention_is_recorded_and_alerted_once(self):
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        out = orch.ladder_check()
        drift = rec_of(aws)["ladderDrift"]
        self.assertEqual(drift["since"], logic.iso_utc(orch._now()))
        self.assertEqual(drift["problems"], ["hourly: retention 1 h, baseline 24 h"])
        self.assertEqual([d["host"] for d in out["drift"]], ["APP01"])
        self.assertEqual(self._subjects(aws, "LADDER DRIFT"), ["DRS-FSxN LADDER DRIFT APP01"])
        self.assertIn("onboard.sh", aws.notifications[-1][1])
        self.assertIn("hourly:24:24", aws.notifications[-1][1])
        orch.sleep(3600)
        orch.ladder_check()
        self.assertEqual(len(self._subjects(aws, "LADDER DRIFT")), 1)
        self.assertEqual(rec_of(aws)["ladderDrift"]["since"], drift["since"])

    def test_a_changed_drift_alerts_again_and_keeps_since(self):
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        orch.ladder_check()
        since = rec_of(aws)["ladderDrift"]["since"]
        orch.sleep(3600)
        ontap.vols["app01_data"]["snapshot_policy"] = {"name": "none"}
        orch.ladder_check()
        drift = rec_of(aws)["ladderDrift"]
        self.assertEqual(drift["since"], since)
        self.assertEqual(len(drift["problems"]), 2)
        self.assertTrue(any("not on" in p for p in drift["problems"]))
        self.assertEqual(len(self._subjects(aws, "LADDER DRIFT")), 2)

    def test_repaired_ladder_clears_with_a_notice(self):
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        orch.ladder_check()
        orch.ensure_ladder("APP01", self.HOURLY)  # the fix: re-run onboarding, which lengthens the policy again
        out = orch.ladder_check()
        self.assertNotIn("ladderDrift", rec_of(aws))
        self.assertEqual(out["driftCleared"], ["APP01"])
        self.assertEqual(self._subjects(aws, "restored"), ["DRS-FSxN ladder restored APP01"])

    def test_a_record_without_a_baseline_gets_an_assumed_one_without_an_alert(self):
        orch, ontap, aws = self._orch()
        rec = rec_of(aws)
        del rec["ladder"]  # onboarded before #202
        aws.params[HOST_PARAM] = json.dumps(rec)
        out = orch.ladder_check()
        self.assertEqual(rec_of(aws)["ladder"]["copies"], self.HOURLY)
        self.assertIs(rec_of(aws)["ladder"]["assumed"], True)
        self.assertEqual(out["assumedBaselines"], ["APP01"])
        self.assertEqual(aws.notifications, [])

    def test_no_baseline_and_no_policy_is_drift_without_a_baseline(self):
        orch, ontap, aws = self._orch(ladder=False)
        orch.ladder_check()
        problems = rec_of(aws)["ladderDrift"]["problems"]
        self.assertTrue(any("missing" in p for p in problems), problems)
        self.assertNotIn("ladder", rec_of(aws))

    def test_a_policy_read_error_neither_records_nor_clears(self):
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        orch.ladder_check()
        before = rec_of(aws)["ladderDrift"]
        orch.ensure_ladder("APP01", self.HOURLY)  # repaired, but the next check cannot read the policy

        def broken(svm, name):
            raise OntapError("HTTP 500")
        ontap.snapshot_policy = broken
        out = orch.ladder_check()
        self.assertEqual(rec_of(aws)["ladderDrift"], before)
        self.assertEqual(out["driftCleared"], [])
        self.assertEqual(self._subjects(aws, "restored"), [])
        self.assertTrue(any("policy" in e for e in out["errors"]))
        self.assertTrue(self._subjects(aws, "needs attention"))

    def test_a_volume_read_error_is_a_run_error_for_that_host(self):
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        real = ontap.volume

        def volume(svm, name, fields=None):
            if fields == orch.DRIFT_FIELDS:
                raise OntapError("HTTP 500")
            return real(svm, name, fields)
        ontap.volume = volume
        out = orch.ladder_check()
        self.assertNotIn("ladderDrift", rec_of(aws))
        self.assertEqual([e.get("host") for e in out["errors"]], ["APP01"])

    def test_a_stalled_ladder_alerts_once_over_several_hours(self):
        # #202 review: the stall text must not carry the growing age, or every hourly run looks like a new drift.
        orch, ontap, aws = self._orch(locked=False)  # only the onboarding snapshot, taken now on the test clock
        ontap.vols["app01_data"]["snapshot_policy"] = {"name": "none"}  # detached: no new snapshots
        for _ in range(3):
            orch.sleep(3 * 3600)
            orch.ladder_check()
        problems = rec_of(aws)["ladderDrift"]["problems"]
        self.assertTrue(any("within 2 h" in p for p in problems), problems)
        self.assertEqual(len(self._subjects(aws, "LADDER DRIFT")), 1)

    def test_over_cap_drift_says_to_shorten_on_ontap_first(self):
        # #222: re-running onboard.sh alone is refused while a copy is over the cap
        orch, ontap, aws = self._orch()
        orch.cfg.lock_max_hours = 12
        orch.ladder_check()
        fix = self._drift_alert(aws)["fix"]
        self.assertIn("shorten", fix)
        self.assertIn("lock_max_hours", fix)

    def test_multi_volume_drift_says_to_move_to_one_volume(self):
        # #222: ensure_ladder refuses a host whose LUNs span volumes, so re-running onboard.sh is no fix
        orch, ontap, aws = build(drill=False, volumes=("app01_data", "app01_log"))
        orch.ladder_check()
        fix = self._drift_alert(aws)["fix"]
        self.assertIn("one volume", fix)
        self.assertIn("snapshotSelection=latest", fix)
        self.assertNotIn("onboard.sh for APP01 with --ladder", fix)

    def test_an_unreadable_retention_outside_the_baseline_is_drift(self):
        # #222: _check_policy_within_cap refuses it, so the drift check must not pass it either
        orch, ontap, aws = self._orch()
        ontap.policies[logic.LADDER_POLICY]["copies"].append(
            {"schedule": {"name": "daily", "uuid": "u-daily"}, "count": 2, "retention_period": "garbage"})
        orch.ladder_check()
        self.assertIn("daily: retention 'garbage' unreadable", rec_of(aws)["ladderDrift"]["problems"])

    def test_a_drift_an_overlapping_run_recorded_is_not_alerted_twice(self):
        # #222: the previous drift came from the record read at the start of the run
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        real = ontap.snapshots

        def overlapping(volume_uuid, name_glob="*"):  # another run records the same drift meanwhile
            rec = rec_of(aws)
            rec["ladderDrift"] = {"since": "1970-01-12T00:00:00Z", "problems": ["hourly: retention 1 h, baseline 24 h"]}
            aws.params[HOST_PARAM] = json.dumps(rec)
            return real(volume_uuid, name_glob)
        ontap.snapshots = overlapping
        orch.ladder_check()
        self.assertEqual(self._subjects(aws, "LADDER DRIFT"), [])
        self.assertEqual(rec_of(aws)["ladderDrift"]["since"], "1970-01-12T00:00:00Z")

    def test_a_host_switched_to_latest_drops_its_drift(self):
        # #222: a host on latest is skipped, so its old ladderDrift stayed forever
        orch, ontap, aws = self._orch()
        self._shorten(ontap)
        orch.ladder_check()
        rec = rec_of(aws)
        rec["snapshotSelection"] = "latest"
        aws.params[HOST_PARAM] = json.dumps(rec)
        out = orch.ladder_check()
        self.assertNotIn("ladderDrift", rec_of(aws))
        self.assertEqual(out["driftCleared"], [])
        self.assertEqual(self._subjects(aws, "restored"), [])

    def test_hosts_on_latest_are_skipped(self):
        orch, ontap, aws = self._orch(ladder=False, rec_extra={"snapshotSelection": "latest"})
        out = orch.ladder_check()
        self.assertEqual((out["drift"], aws.notifications), ([], []))


class AnomalyTests(unittest.TestCase):
    """#180 phase 7: an hourly ladder_check flags fast snapshot growth, freezes the verified point and alerts."""
    GIB = 1024 ** 3

    def _orch(self, rec_extra=None, size=100, used=10):
        orch, ontap, aws = build(drill=False, rec_extra=rec_extra)
        if (rec_extra or {}).get("snapshotSelection") != "latest":
            orch.ensure_ladder("APP01", LadderTests.HOURLY)  # a real ladder, so the #202 drift check stays quiet
        self._space(ontap, size, used)
        return orch, ontap, aws

    def _space(self, ontap, size, used, vol="app01_data"):
        ontap.vols[vol]["space"] = {"size": size * self.GIB, "snapshot": {"used": used * self.GIB}}

    def _verified(self):
        # created before the test clock's first sample, so it is older than any anomaly these tests raise
        return {"lastVerifiedGood": {"snapshot": LOCKED, "createTime": "1970-01-11T00:00:00Z",
                                     "verifiedAt": "1970-01-12T00:00:00Z", "lockUntil": LOCK_UNTIL}}

    def test_growth_anomaly_thresholds(self):
        self.assertTrue(logic.growth_anomaly(0, 20, 100, 1, 20))
        self.assertFalse(logic.growth_anomaly(0, 19, 100, 1, 20))
        self.assertFalse(logic.growth_anomaly(0, 20, 100, 2, 20))      # 10 % of the volume per hour
        self.assertTrue(logic.growth_anomaly(10, 50, 100, 2, 20))
        self.assertFalse(logic.growth_anomaly(50, 0, 100, 1, 20))      # snapshots deleted: shrinking is not growth
        self.assertFalse(logic.growth_anomaly(0, 50, 100, 0, 20))
        self.assertFalse(logic.growth_anomaly(0, 50, 0, 1, 20))
        self.assertFalse(logic.growth_anomaly(0, 50, 100, -1, 20))

    def test_config_anomaly_growth_pct_default_and_env(self):
        self.assertEqual(Config.from_env({"SVM_NAME": "s"}).anomaly_growth_pct, 20)
        self.assertEqual(Config.from_env({"SVM_NAME": "s", "ANOMALY_GROWTH_PCT": "5"}).anomaly_growth_pct, 5)

    def test_ladder_check_first_sample_never_alerts(self):
        orch, ontap, aws = self._orch(used=90)
        out = orch.ladder_check()
        self.assertEqual((out["checked"], out["anomalies"]), (1, []))
        self.assertEqual(aws.notifications, [])
        self.assertNotIn("anomaly", rec_of(aws))
        sample = json.loads(aws.params["/drs-fsxn/ladder/app01_data"])
        self.assertEqual(sample, {"used": 90 * self.GIB, "at": logic.iso_utc(orch._now())})

    def test_a_hit_stays_pending_while_a_host_lookup_failed(self):  # #327
        # APP02 shares the volume but its LUN lookup fails this hour: the hit must reach it on a later run
        orch, ontap, aws = self._orch(used=10)
        aws.params["/drs-fsxn/host/APP02"] = json.dumps({"hostname": "APP02", "iqn": "iqn.1991-05.com.microsoft:app02"})
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        out = orch.ladder_check()
        self.assertEqual([a["host"] for a in out["anomalies"]], ["APP01"])
        self.assertIn("APP02", json.dumps(out["errors"]))
        self.assertIn("pending", json.loads(aws.params["/drs-fsxn/ladder/app01_data"]))

    def test_ladder_check_sets_anomaly_freezes_and_alerts(self):
        orch, ontap, aws = self._orch(rec_extra=self._verified(), used=10)
        first = logic.iso_utc(orch._now())
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        out = orch.ladder_check()
        anomaly = rec_of(aws)["anomaly"]
        self.assertEqual(anomaly, {"since": first, "volume": "app01_data", "signal": "snapshot-growth", "pct": 30.0,
                                   "frozen": True})
        self.assertEqual([a["host"] for a in out["anomalies"]], ["APP01"])
        until = logic.iso_utc(orch._now() + logic.timedelta(hours=min(orch.cfg.verified_lock_hours,
                                                                       orch.cfg.lock_max_hours)))
        lock = next(sn for sn in ontap.snaps[ontap.vols["app01_data"]["uuid"]] if sn["name"] == LOCKED)
        self.assertEqual(lock["snaplock_expiry_time"], until)
        self.assertEqual(rec_of(aws)["lastVerifiedGood"]["lockUntil"], until)
        self.assertEqual([s for s, _ in aws.notifications], ["DRS-FSxN ANOMALY APP01"])
        self.assertIn("snapshot-growth", aws.notifications[0][1])

    def test_anomaly_without_a_verified_point_still_alerts(self):
        orch, ontap, aws = self._orch(used=0)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 25)
        orch.ladder_check()
        self.assertEqual(rec_of(aws)["anomaly"]["pct"], 25.0)
        self.assertNotIn("lastVerifiedGood", rec_of(aws))
        self.assertEqual(len(aws.notifications), 1)
        self.assertFalse(any(c[0] == "set_snapshot_expiry" for c in ontap.calls))

    def test_growth_below_the_threshold_is_quiet(self):
        orch, ontap, aws = self._orch(used=10)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 25)
        self.assertEqual(orch.ladder_check()["anomalies"], [])
        self.assertNotIn("anomaly", rec_of(aws))
        self.assertEqual(json.loads(aws.params["/drs-fsxn/ladder/app01_data"])["used"], 25 * self.GIB)

    def test_anomaly_is_not_overwritten_by_later_hit(self):
        earlier = {"since": "1970-01-12T00:00:00Z", "volume": "app01_data", "signal": "snapshot-growth", "pct": 50.0}
        orch, ontap, aws = self._orch(rec_extra={"anomaly": earlier}, used=0)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 60)
        orch.ladder_check()
        self.assertEqual(rec_of(aws)["anomaly"], earlier)
        self.assertEqual(aws.notifications, [])

    def test_hosts_on_latest_and_unreadable_records_do_not_stop_the_check(self):
        orch, ontap, aws = self._orch(used=0)
        aws.params["/drs-fsxn/host/BAD01"] = "{not json"
        aws.params["/drs-fsxn/host/OPT01"] = json.dumps({"hostname": "OPT01", "iqn": "iqn.x:opt01",
                                                         "snapshotSelection": "latest"})
        out = orch.ladder_check()
        self.assertEqual(out["checked"], 1)
        self.assertEqual([e["host"] for e in out["errors"]], ["BAD01"])

    # ---- review #195
    def test_a_failed_freeze_keeps_the_anomaly_and_is_retried_next_run(self):
        orch, ontap, aws = self._orch(rec_extra=self._verified(), used=10)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        real = ontap.set_snapshot_expiry
        ontap.set_snapshot_expiry = lambda *a: (_ for _ in ()).throw(RuntimeError("ONTAP 503"))
        out = orch.ladder_check()
        anomaly = rec_of(aws)["anomaly"]
        self.assertEqual((anomaly["pct"], anomaly["frozen"]), (30.0, False))
        self.assertTrue(out["errors"])
        self.assertIn("DRS-FSxN ANOMALY APP01", [s for s, _ in aws.notifications])
        ontap.set_snapshot_expiry = real
        orch.sleep(3600)
        out = orch.ladder_check()
        rec = rec_of(aws)
        self.assertTrue(rec["anomaly"]["frozen"])
        self.assertEqual(rec["anomaly"]["since"], anomaly["since"])
        until = logic.iso_utc(orch._now() + logic.timedelta(hours=min(orch.cfg.verified_lock_hours,
                                                                       orch.cfg.lock_max_hours)))
        self.assertEqual(rec["lastVerifiedGood"]["lockUntil"], until)
        self.assertEqual([s for s, _ in aws.notifications].count("DRS-FSxN ANOMALY APP01"), 1)
        orch.sleep(3600)
        calls = len(ontap.calls)
        orch.ladder_check()
        self.assertFalse(any(c[0] == "set_snapshot_expiry" for c in ontap.calls[calls:]))  # frozen once, not hourly

    def test_an_anomaly_cleared_during_the_freeze_stays_cleared(self):  # #292
        orch, ontap, aws = self._orch(rec_extra=self._verified(), used=10)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        real = ontap.set_snapshot_expiry

        def clear_meanwhile(*a, **kw):  # the operator clears the anomaly while the freeze extends the lock
            out = real(*a, **kw)
            orch.clear_anomaly("APP01", "APP01", "bulk load, checked")
            return out
        ontap.set_snapshot_expiry = clear_meanwhile
        orch.ladder_check()
        rec = rec_of(aws)
        self.assertNotIn("anomaly", rec)
        self.assertEqual(rec["anomalyHistory"][0]["reason"], "bulk load, checked")

    def test_a_hit_that_could_not_be_recorded_is_raised_again(self):
        orch, ontap, aws = self._orch(used=10)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        real = aws.put_param

        def failing(name, value, *a, **kw):
            if name == HOST_PARAM:
                raise RuntimeError("SSM throttled")
            return real(name, value, *a, **kw)
        aws.put_param = failing
        out = orch.ladder_check()
        self.assertNotIn("anomaly", rec_of(aws))
        self.assertTrue(out["errors"])
        aws.put_param = real
        orch.sleep(3600)  # no growth this hour: the pending hit is still raised
        out = orch.ladder_check()
        self.assertEqual(rec_of(aws)["anomaly"]["pct"], 30.0)
        self.assertEqual([a["host"] for a in out["anomalies"]], ["APP01"])

    def test_a_volume_shared_by_two_hosts_flags_both(self):
        orch, ontap, aws = self._orch(used=10)
        other = "iqn.1991-05.com.microsoft:b01"
        ontap.create_igroup("svm1", "ig_b01", [other])
        ontap.map_lun("svm1", "/vol/app01_data/lun0", "ig_b01", 0)
        aws.params["/drs-fsxn/host/B01"] = json.dumps({"hostname": "B01", "iqn": other, "instanceId": "i-0b"})
        self.assertEqual(orch.ladder_check()["checked"], 1)  # one sample per volume per run
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        out = orch.ladder_check()
        self.assertEqual(sorted(a["host"] for a in out["anomalies"]), ["APP01", "B01"])
        self.assertIn("anomaly", json.loads(aws.params["/drs-fsxn/host/B01"]))

    def test_a_rerun_minutes_later_neither_compares_nor_moves_the_sample(self):
        orch, ontap, aws = self._orch(used=10)
        orch.ladder_check()
        first = json.loads(aws.params["/drs-fsxn/ladder/app01_data"])
        orch.sleep(120)  # an EventBridge re-delivery or a Lambda retry
        self._space(ontap, 100, 11)  # 1 % in 2 minutes reads as 30 %/h
        self.assertEqual(orch.ladder_check()["anomalies"], [])
        self.assertNotIn("anomaly", rec_of(aws))
        self.assertEqual(json.loads(aws.params["/drs-fsxn/ladder/app01_data"]), first)

    def test_freeze_skips_a_verified_point_newer_than_the_anomaly(self):
        # #222: a point verified after `since` may hold damage; the newest older verified point is frozen instead
        newer = {"snapshot": "drsfsxn_hourly.newer", "createTime": "1970-01-12T13:50:00Z", "lockUntil": LOCK_UNTIL}
        older = {"snapshot": LOCKED, "createTime": "1970-01-11T00:00:00Z", "lockUntil": LOCK_UNTIL}
        orch, ontap, aws = self._orch(rec_extra={"lastVerifiedGood": newer, "verifiedHistory": [newer, older]})
        ontap.add_snapshot("app01_data", "drsfsxn_hourly.newer", "1970-01-12T13:50:00Z", lock=LOCK_UNTIL)
        orch.ladder_check()  # first sample at 13:46:40, before the newer point
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        orch.ladder_check()
        locks = {sn["name"]: sn.get("snaplock_expiry_time") for sn in ontap.snaps[ontap.vols["app01_data"]["uuid"]]}
        self.assertEqual(locks["drsfsxn_hourly.newer"], LOCK_UNTIL)  # not extended
        self.assertNotEqual(locks[LOCKED], LOCK_UNTIL)  # extended instead
        rec = rec_of(aws)
        self.assertTrue(rec["anomaly"]["frozen"])
        self.assertEqual(rec["lastVerifiedGood"], newer)  # its lockUntil is not moved: its lock was not extended
        self.assertTrue(any("drsfsxn_hourly.newer" in n and "not older than the anomaly" in n for n in orch.log))

    def test_a_run_reads_each_hosts_luns_once(self):
        # #328: the freeze looked the host's LUNs up again for every verified-point candidate (every LUN of the SVM)
        gone = [{"snapshot": f"drsfsxn_hourly.gone{i}", "createTime": "1970-01-10T00:00:00Z"} for i in range(3)]
        older = {"snapshot": LOCKED, "createTime": "1970-01-11T00:00:00Z", "lockUntil": LOCK_UNTIL}
        orch, ontap, aws = self._orch(rec_extra={"lastVerifiedGood": gone[0], "verifiedHistory": gone + [older]})
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        reads, real = [], ontap.luns
        ontap.luns = lambda svm, **f: reads.append(f) or real(svm, **f)
        orch.ladder_check()
        self.assertTrue(rec_of(aws)["anomaly"]["frozen"])  # it got through every candidate to the older point
        self.assertEqual(len(reads), 1)
        mapped = {lun["name"] for lun in ontap.luns_for_iqn("svm1", rec_of(aws)["iqn"])}
        self.assertEqual(set(reads[0]["name"].split("|")), mapped)  # the host's LUNs by path, not the whole SVM
        self.assertIsNone(orch._volumes_memo)  # nothing is kept past the run

    def test_a_pending_hit_recorded_in_a_short_rerun_does_not_come_back_after_a_clear(self):
        # #222: the rerun recorded the pending hit but kept the older sample with it, so it came back once
        orch, ontap, aws = self._orch(used=10)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        real = aws.put_param

        def failing(name, value, *a, **kw):
            if name == HOST_PARAM:
                raise RuntimeError("SSM throttled")
            return real(name, value, *a, **kw)
        aws.put_param = failing
        orch.ladder_check()
        aws.put_param = real
        orch.sleep(120)  # a retry minutes later: too soon to compare, but the pending hit is recorded
        self.assertEqual([a["host"] for a in orch.ladder_check()["anomalies"]], ["APP01"])
        self.assertNotIn("pending", json.loads(aws.params["/drs-fsxn/ladder/app01_data"]))
        orch.clear_anomaly("APP01", "APP01", "checked")
        orch.sleep(3600)
        self.assertEqual(orch.ladder_check()["anomalies"], [])
        self.assertNotIn("anomaly", rec_of(aws))

    def test_the_attention_alert_carries_each_error(self):
        # #222 test gap: the SNS body of a run with errors
        orch, ontap, aws = self._orch(used=0)
        aws.params["/drs-fsxn/host/BAD01"] = "{not json"
        orch.ladder_check()
        subject, body = aws.notifications[-1]
        self.assertEqual(subject, "DRS-FSxN: ladder check needs attention")
        errors = json.loads(body)["errors"]
        self.assertEqual([e["host"] for e in errors], ["BAD01"])
        self.assertIn("JSONDecodeError", errors[0]["error"])

    def test_a_host_on_two_volumes_takes_the_earliest_hit(self):
        # #222 test gap: the anomaly's since is the oldest hit over the host's volumes
        orch, ontap, aws = build(drill=False, volumes=("app01_data", "app01_log"))
        for vol in ("app01_data", "app01_log"):
            self._space(ontap, 100, 10, vol)
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40, "app01_data")
        log_sample = json.loads(aws.params["/drs-fsxn/ladder/app01_log"])
        log_sample["pending"] = {"since": "1970-01-12T00:00:00Z", "pct": 25.0}  # an earlier, unrecorded hit
        aws.params["/drs-fsxn/ladder/app01_log"] = json.dumps(log_sample)
        orch.ladder_check()
        anomaly = rec_of(aws)["anomaly"]
        self.assertEqual((anomaly["since"], anomaly["volume"], anomaly["pct"]),
                         ("1970-01-12T00:00:00Z", "app01_log", 25.0))

    def test_freeze_locks_a_verified_snapshot_that_has_no_lock_field(self):
        # #222 test gap: _hold_verified sets the lock when the snapshot carries none
        orch, ontap, aws = self._orch(rec_extra=self._verified(), used=10)
        snap = next(sn for sn in ontap.snaps[ontap.vols["app01_data"]["uuid"]] if sn["name"] == LOCKED)
        del snap["snaplock_expiry_time"]
        orch.ladder_check()
        orch.sleep(3600)
        self._space(ontap, 100, 40)
        orch.ladder_check()
        until = logic.iso_utc(orch._now() + logic.timedelta(hours=min(orch.cfg.verified_lock_hours,
                                                                       orch.cfg.lock_max_hours)))
        self.assertEqual(snap["snaplock_expiry_time"], until)
        self.assertEqual(rec_of(aws)["lastVerifiedGood"]["lockUntil"], until)

    def test_a_gap_over_two_hours_is_reported(self):
        # #222: growth averaged over a long gap hides a burst (50 % in one hour reads 2 %/h over a day)
        orch, ontap, aws = self._orch(used=10)
        orch.ladder_check()
        orch.sleep(24 * 3600)
        self._space(ontap, 100, 60)
        out = orch.ladder_check()
        self.assertEqual(out["anomalies"], [])
        self.assertEqual(out["gaps"], [{"volume": "app01_data", "hours": 24.0}])
        subject, body = aws.notifications[-1]
        self.assertEqual(subject, "DRS-FSxN: ladder check needs attention")
        self.assertEqual(json.loads(body)["gaps"], out["gaps"])
        orch.sleep(3600)
        self.assertEqual(orch.ladder_check()["gaps"], [])

    def test_clear_anomaly_requires_confirmation(self):
        anomaly = {"since": "1970-01-12T00:00:00Z", "volume": "app01_data", "signal": "snapshot-growth", "pct": 50.0}
        orch, ontap, aws = self._orch(rec_extra={"anomaly": anomaly})
        with self.assertRaisesRegex(FailClosed, "confirmHostname"):
            orch.clear_anomaly("APP01", "APP02", "checked, false positive")
        with self.assertRaisesRegex(FailClosed, "reason"):
            orch.clear_anomaly("APP01", "APP01", "  ")
        self.assertEqual(rec_of(aws)["anomaly"], anomaly)
        out = orch.clear_anomaly("app01", "APP01", "checked, false positive")
        rec = rec_of(aws)
        self.assertNotIn("anomaly", rec)
        self.assertEqual(rec["anomalyHistory"][0], {**anomaly, "clearedAt": logic.iso_utc(orch._now()),
                                                    "reason": "checked, false positive"})
        self.assertEqual(out["cleared"], anomaly)
        self.assertEqual(orch.clear_anomaly("APP01", "APP01", "again")["cleared"], None)


class OntapConnectWaitTests(unittest.TestCase):
    """L-33: GETs ride out the management endpoint moving during an FSxN failover; writes never retry."""

    def _client(self, failures, answers=None):
        """failures: requests that time out first. answers: what each later request gets: an int status, or an
        exception raised when the request is sent (default 200 with an empty record list)."""
        from unittest import mock
        from drs_fsxn.ontap import OntapClient
        t = [0.0]
        c = OntapClient("mgmt", "u", "p", sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        calls, conns, answers = [], [], list(answers or [])

        class Resp:
            def __init__(self, status):
                self.status, self.will_close = status, False

            def read(self):
                return b'{"records": []}' if self.status < 400 else b'{"error": {"message": "nope"}}'

        class Conn:
            def __init__(self, host, **kw):
                self.closed = False
                conns.append(self)

            def request(self, method, target, body=None, headers=None):
                calls.append(method)
                if len(calls) <= failures:
                    t[0] += 30  # connect timeout
                    raise TimeoutError("timed out")
                self.answer = answers.pop(0) if answers else 200
                if isinstance(self.answer, Exception):
                    raise self.answer

            def getresponse(self):
                return Resp(self.answer)

            def close(self):
                self.closed = True

        c.conns = conns
        return c, calls, mock.patch("http.client.HTTPSConnection", Conn)

    def test_get_waits_for_endpoint(self):
        c, calls, patch = self._client(failures=2)
        with patch:
            self.assertEqual(c.get("/cluster"), {"records": []})
        self.assertEqual(len(calls), 3)

    def test_get_gives_up_after_budget(self):
        from drs_fsxn.ontap import OntapError
        c, calls, patch = self._client(failures=99)
        with patch, self.assertRaises(OntapError):
            c.get("/cluster")
        self.assertLessEqual(len(calls), 5)

    def test_writes_are_never_retried(self):
        from drs_fsxn.ontap import OntapError
        c, calls, patch = self._client(failures=1)
        with patch, self.assertRaises(OntapError):
            c.delete("/storage/volumes/x")
        self.assertEqual(calls, ["DELETE"])

    def test_gets_share_one_kept_alive_connection(self):  # #328
        c, calls, patch = self._client(failures=0)
        with patch:
            c.get("/cluster")
            c.get("/storage/volumes")
        self.assertEqual((calls, len(c.conns)), (["GET", "GET"], 1))

    def test_a_closed_kept_alive_connection_is_replaced_once(self):
        import http.client
        c, calls, patch = self._client(failures=0, answers=[200, http.client.RemoteDisconnected("closed"), 200])
        with patch:
            c.get("/cluster")
            self.assertEqual(c.get("/cluster"), {"records": []})
        self.assertEqual((calls, len(c.conns), c.conns[0].closed), (["GET"] * 3, 2, True))

    def test_a_write_is_never_sent_twice_even_on_a_closed_connection(self):
        import http.client
        from drs_fsxn.ontap import OntapConnectionError
        c, calls, patch = self._client(failures=0, answers=[http.client.RemoteDisconnected("closed")])
        with patch, self.assertRaises(OntapConnectionError):
            c.delete("/storage/volumes/x")
        self.assertEqual(calls, ["DELETE"])

    def test_an_http_error_carries_the_answer(self):
        from drs_fsxn.ontap import OntapConnectionError, OntapError
        c, _, patch = self._client(failures=0, answers=[404])
        with patch, self.assertRaisesRegex(OntapError, "HTTP 404.*nope") as cm:
            c.get("/storage/volumes/x")
        self.assertNotIsInstance(cm.exception, OntapConnectionError)  # not retried as an unreachable endpoint


class BackendOwnershipTests(unittest.TestCase):
    """#125: one orchestrator per backend; a host record names its backend (absent: "default")."""

    def _set_backend(self, aws, host_param, backend):
        rec = json.loads(aws.params[host_param])
        aws.params[host_param] = json.dumps({**rec, "backend": backend})

    def test_prepare_refuses_a_host_of_another_backend(self):
        orch, ontap, aws = build()
        self._set_backend(aws, HOST_PARAM, "b")
        with self.assertRaisesRegex(FailClosed, "backend 'b'.*'default'"):
            orch.prepare(DR)
        self.assertFalse([c for c in ontap.calls if c[0] != "get"])  # nothing written to ONTAP

    def test_host_record_refuses_another_backend(self):
        orch, _, aws = build()
        self._set_backend(aws, HOST_PARAM, "b")
        with self.assertRaisesRegex(FailClosed, "backend 'b'"):
            orch.restore_luns("app01", confirm_hostname="APP01", dry_run=True)

    def test_a_record_of_this_backend_is_accepted(self):
        orch, _, aws = build()
        orch.cfg.backend = "b"
        self._set_backend(aws, HOST_PARAM, "b")
        self.assertEqual(orch.prepare(DR)["mode"], logic.DRILL)

    def test_walks_skip_other_backends(self):
        # Two backends may share a prefix: APP02 belongs to "b" and has no LUNs on this ONTAP.
        orch, _, aws = build()
        aws.params["/drs-fsxn/host/APP02"] = json.dumps({"hostname": "APP02", "iqn": "iqn.x:app02",
                                                         "instanceId": "i-0cccccccccccccccc", "backend": "b"})
        self.assertNotIn("APP02", json.dumps(orch.ladder_check()))
        self.assertNotIn("APP02", json.dumps(orch.sweep()))
        aws.params["/drs-fsxn/host/APP02"] = json.dumps({"hostname": "APP02", "iqn": "iqn.x:app02",
                                                         "instanceId": "i-0cccccccccccccccc"})
        self.assertIn("APP02", json.dumps(orch.sweep()))  # the same record on this backend is checked

    def test_register_writes_backend_only_when_not_default(self):
        orch, _, aws = build()
        orch.register_source("app01", SRC)
        self.assertNotIn("backend", json.loads(aws.params[HOST_PARAM]))
        orch.cfg.backend = "b"
        self._set_backend(aws, HOST_PARAM, "b")
        orch.register_source("app01", SRC)
        self.assertEqual(json.loads(aws.params[HOST_PARAM])["backend"], "b")
        aws.params.pop(HOST_PARAM)
        orch.register_source("app01", SRC)
        self.assertEqual(json.loads(aws.params[HOST_PARAM])["backend"], "b")

    def test_register_refuses_record_of_another_backend(self):
        orch, _, aws = build()
        self._set_backend(aws, HOST_PARAM, "b")
        with self.assertRaisesRegex(ValueError, "backend 'b'"):
            orch.register_source("app01", SRC)
        self.assertEqual(json.loads(aws.params[HOST_PARAM])["backend"], "b")

    def test_config_for_backend(self):
        from drs_fsxn.backends import Backend
        cfg = Config(svm="svm1", param_prefix="/drs-fsxn", sns_topic="arn:sns")
        copy = cfg.for_backend(Backend("b", "198.51.100.6", "arn:s", "svm2", "", "/drs-fsxn2"))
        self.assertEqual((copy.svm, copy.param_prefix, copy.backend, copy.sns_topic),
                         ("svm2", "/drs-fsxn2", "b", "arn:sns"))
        self.assertEqual((cfg.svm, cfg.backend), ("svm1", "default"))


class DeploymentPrefixTests(unittest.TestCase):
    """#125 phase 2: disk reports stay under the deployment prefix (the guest knows only that one)."""

    def test_disk_reports_stay_under_the_deployment_prefix(self):
        from drs_fsxn.backends import Backend
        cfg = Config(svm="s", param_prefix="/p", deployment_prefix="/p")
        backend = cfg.for_backend(Backend("b", "198.51.100.6", "arn:s", "s2", "", "/p-b"))
        self.assertEqual(backend.disk_report_param("i-1"), "/p/disks/i-1")
        self.assertEqual(backend.host_param("APP01"), "/p-b/host/APP01")

    def test_from_env_sets_the_deployment_prefix(self):
        cfg = Config.from_env({"SVM_NAME": "s", "PARAM_PREFIX": "/p/"})
        self.assertEqual((cfg.param_prefix, cfg.deployment_prefix), ("/p", "/p"))
        self.assertEqual(cfg.disk_report_param("i-1"), "/p/disks/i-1")

    def test_from_env_without_svm(self):
        self.assertEqual(Config.from_env({"PARAM_PREFIX": "/p"}).svm, "")


if __name__ == "__main__":
    unittest.main()
