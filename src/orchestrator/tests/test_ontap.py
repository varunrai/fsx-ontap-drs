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


if __name__ == "__main__":
    unittest.main()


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
