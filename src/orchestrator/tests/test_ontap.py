import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drs_fsxn.ontap import OntapClient, OntapConnectionError, OntapError  # noqa: E402


class FakeTime:
    """Deterministic clock: sleeping advances it, nothing really waits."""
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def client(t, responses, connect_wait=150):
    """OntapClient whose HTTP layer replays `responses` (an exception is raised, anything else returned)."""
    c = OntapClient("example.com", "u", "p", connect_wait=connect_wait, sleep=t.sleep, clock=t.clock)
    queue = list(responses)
    c.requests = []

    def once(method, path, params=None, body=None):
        c.requests.append((method, path))
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item
    c._request_once = once
    return c


class ConnectionRetryTests(unittest.TestCase):
    def test_get_waits_for_the_endpoint_then_succeeds(self):
        t = FakeTime()
        c = client(t, [OntapConnectionError("down"), OntapConnectionError("down"), {"records": [1]}])
        self.assertEqual(c.records("/x"), [1])
        self.assertEqual(len(t.sleeps), 2)

    def test_get_gives_up_after_connect_wait(self):
        t = FakeTime()
        c = client(t, [OntapConnectionError("down")], connect_wait=30)
        with self.assertRaises(OntapConnectionError):
            c.get("/x")
        self.assertLessEqual(t.now, 40)

    def test_an_endpoint_waited_for_in_vain_is_not_waited_for_again_at_once(self):  # #290
        t = FakeTime()
        c = client(t, [OntapConnectionError("down")], connect_wait=150)
        with self.assertRaises(OntapConnectionError):
            c.get("/a")
        waited, sent = t.now, len(c.requests)
        for path in ("/b", "/c"):
            with self.assertRaisesRegex(OntapConnectionError, "still unreachable"):
                c.get(path)
        self.assertEqual((t.now, len(c.requests)), (waited, sent))  # no wait, no request
        t.now += 151  # after connect_wait it is tried (and waited for) again
        with self.assertRaises(OntapConnectionError):
            c.get("/d")
        self.assertGreater(len(c.requests), sent)

    def test_a_success_clears_the_unreachable_mark(self):  # #290
        t = FakeTime()
        c = client(t, [OntapConnectionError("down")], connect_wait=20)
        with self.assertRaises(OntapConnectionError):
            c.get("/a")
        t.now += 21
        c._request_once = lambda *a, **k: {"records": [1]}
        self.assertEqual(c.records("/b"), [1])
        self.assertIsNone(c._down_until)

    def test_mutation_never_retries(self):
        t = FakeTime()
        c = client(t, [OntapConnectionError("down"), {}])
        with self.assertRaises(OntapConnectionError):
            c.post("/x", {})
        self.assertEqual(len(c.requests), 1)
        self.assertEqual(t.sleeps, [])

    def test_http_errors_are_not_connection_errors(self):
        t = FakeTime()
        c = client(t, [OntapError("HTTP 400")])
        with self.assertRaises(OntapError) as ctx:
            c.get("/x")
        self.assertNotIsInstance(ctx.exception, OntapConnectionError)
        self.assertEqual(t.sleeps, [])


class FenceRequestTests(unittest.TestCase):
    def test_the_fence_removes_the_initiator_even_while_luns_are_mapped(self):  # #328: allow_delete_while_mapped
        c = OntapClient("example.com", "u", "p")
        seen = []
        c._request_once = lambda method, path, params=None, body=None: seen.append((method, path, params)) or {}
        c.remove_igroup_initiator("ig-uuid", "iqn.1991-05.com.microsoft:app01")
        self.assertEqual(seen, [("DELETE", "/protocols/san/igroups/ig-uuid/initiators/iqn.1991-05.com.microsoft%3Aapp01",
                                 {"allow_delete_while_mapped": "true"})])


class PaginationTests(unittest.TestCase):
    """#280: ONTAP returns a partial page with _links.next past max_records or when return_timeout runs out."""
    NEXT = {"next": {"href": "/api/protocols/san/iscsi/sessions?start.tsih=7&max_records=1000"}}

    def test_records_follow_every_page(self):
        c = client(FakeTime(), [{"records": [1, 2], "num_records": 2, "_links": self.NEXT},
                                {"records": [3], "num_records": 1, "_links": {"self": {"href": "/api/x"}}}])
        self.assertEqual(c.records("/protocols/san/iscsi/sessions"), [1, 2, 3])
        self.assertEqual(c.requests, [("GET", "/protocols/san/iscsi/sessions"),
                                      ("GET", "/protocols/san/iscsi/sessions?start.tsih=7&max_records=1000")])

    def test_get_merges_the_pages_of_a_collection(self):
        c = client(FakeTime(), [{"records": [1], "num_records": 1, "_links": self.NEXT}, {"records": [2]}])
        self.assertEqual(c.get("/x"), {"records": [1, 2], "num_records": 2})

    def test_a_single_object_is_returned_as_it_is(self):
        c = client(FakeTime(), [{"uuid": "u1", "_links": {"self": {"href": "/api/x/u1"}}}])
        self.assertEqual(c.get("/x/u1"), {"uuid": "u1", "_links": {"self": {"href": "/api/x/u1"}}})

    def test_endless_pages_fail_instead_of_returning_a_partial_list(self):
        c = client(FakeTime(), [{"records": [1], "_links": self.NEXT}])  # the replay repeats the last answer
        with self.assertRaisesRegex(OntapError, "pages; refusing a partial list"):
            c.records("/x")

    def test_a_next_link_off_the_api_is_refused(self):
        c = client(FakeTime(), [{"records": [1], "_links": {"next": {"href": "https://elsewhere/api/x"}}}])
        with self.assertRaisesRegex(OntapError, "unexpected next-page link"):
            c.records("/x")

    def test_a_later_page_waits_for_the_endpoint_like_the_first(self):
        t = FakeTime()
        c = client(t, [{"records": [1], "_links": self.NEXT}, OntapConnectionError("down"), {"records": [2]}])
        self.assertEqual(c.records("/x"), [1, 2])
        self.assertEqual(len(t.sleeps), 1)


class WaitAndPurgeTests(unittest.TestCase):
    def test_job_that_never_finishes_times_out_without_real_waiting(self):
        t = FakeTime()
        c = client(t, [{"state": "running"}])
        with self.assertRaisesRegex(OntapError, "timed out"):
            c._wait_job({"job": {"uuid": "j1"}}, timeout=10)
        self.assertTrue(t.sleeps)

    def test_job_failure_is_reported(self):
        c = client(FakeTime(), [{"state": "failure", "message": "boom", "code": 7}])
        with self.assertRaisesRegex(OntapError, "boom"):
            c._wait_job({"job": {"uuid": "j1"}})

    def test_purge_that_never_drains_times_out_without_real_waiting(self):
        t = FakeTime()
        c = client(t, [{"records": [{"volume": "drl_x_vol"}]}])
        with self.assertRaisesRegex(OntapError, "did not complete"):
            c.purge_recovery_queue("svm1", "drl_x_*")
        self.assertTrue(t.sleeps)


class SnapshotLockTests(unittest.TestCase):
    """#180: a lock can only be extended, never shortened."""
    def test_set_snapshot_expiry_refuses_shortening(self):
        t = FakeTime()
        c = client(t, [{"uuid": "s1", "snaplock_expiry_time": "2026-12-09T00:00:00Z"}])
        with self.assertRaises(ValueError):
            c.set_snapshot_expiry("v1", "s1", "2026-12-08T12:00:00Z")
        self.assertEqual([m for m, _ in c.requests], ["GET"])

    def test_set_snapshot_expiry_extends(self):
        t = FakeTime()
        c = client(t, [{"uuid": "s1", "snaplock_expiry_time": "2026-12-09T00:00:00Z"}, {}])
        c.set_snapshot_expiry("v1", "s1", "2026-12-10T00:00:00Z")
        self.assertEqual(c.requests[-1], ("PATCH", "/storage/volumes/v1/snapshots/s1"))

    def test_snapshots_read_the_lock_field(self):
        t = FakeTime()
        c = client(t, [{"records": []}])
        seen = {}
        orig = c._request_once

        def spy(method, path, params=None, body=None):
            seen.update(params or {})
            return orig(method, path, params, body)
        c._request_once = spy
        c.snapshots("v1")
        self.assertIn("snaplock_expiry_time", seen["fields"])

    def test_volume_default_fields_leave_out_the_locking_fields(self):
        """review #191: drills read volumes too; an ONTAP without these fields must not fail them."""
        t = FakeTime()
        c = client(t, [{"records": []}])
        seen = {}
        orig = c._request_once

        def spy(method, path, params=None, body=None):
            seen.update(params or {})
            return orig(method, path, params, body)
        c._request_once = spy
        c.volume("svm1", "app01_data")
        self.assertNotIn("snapshot_locking_enabled", seen["fields"])
        self.assertNotIn("snapshot_policy", seen["fields"])


def qos_client(policies):
    """OntapClient over an in-memory QoS policy list [{name, svm}] (GET filters by name and svm.name; POST adds)."""
    c = OntapClient("example.com", "u", "p", sleep=lambda s: None, clock=lambda: 0.0)
    c.posted = []

    def once(method, path, params=None, body=None):
        assert path == "/storage/qos/policies", path
        if method == "GET":
            params = params or {}
            hits = [p for p in policies if p["name"] == params.get("name")
                    and params.get("svm.name") in (None, p["svm"])]
            return {"records": [{"name": p["name"], "svm": {"name": p["svm"]}} for p in hits]}
        c.posted.append(body)
        policies.append({"name": body["name"], "svm": body["svm"]["name"]})
        return {}
    c._request_once = once
    return c


class QosPolicyTests(unittest.TestCase):
    """#248: QoS policy-group names are unique across the cluster, so a second SVM needs its own name."""

    def test_free_name_is_created_in_the_svm(self):
        c = qos_client([])
        self.assertEqual(c.ensure_qos_policy("svm_drs", "drs_drill_qos", 5000, 50), "drs_drill_qos")
        self.assertEqual([(b["name"], b["svm"]["name"]) for b in c.posted], [("drs_drill_qos", "svm_drs")])

    def test_existing_policy_of_the_svm_is_used(self):
        c = qos_client([{"name": "drs_drill_qos", "svm": "svm_drs"}])
        self.assertEqual(c.ensure_qos_policy("svm_drs", "drs_drill_qos", 5000, 50), "drs_drill_qos")
        self.assertEqual(c.posted, [])

    def test_name_taken_by_another_svm_gets_a_name_of_its_own(self):
        c = qos_client([{"name": "drs_drill_qos", "svm": "svm_drs"}])
        self.assertEqual(c.ensure_qos_policy("svm_test", "drs_drill_qos", 5000, 50), "drs_drill_qos_svm_test")
        self.assertEqual([(b["name"], b["svm"]["name"], b["fixed"]["max_throughput_iops"]) for b in c.posted],
                         [("drs_drill_qos_svm_test", "svm_test", 5000)])

    def test_own_name_made_earlier_is_reused(self):
        c = qos_client([{"name": "drs_drill_qos", "svm": "svm_drs"},
                        {"name": "drs_drill_qos_svm_test", "svm": "svm_test"}])
        self.assertEqual(c.ensure_qos_policy("svm_test", "drs_drill_qos", 5000, 50), "drs_drill_qos_svm_test")
        self.assertEqual(c.posted, [])


if __name__ == "__main__":
    unittest.main()
