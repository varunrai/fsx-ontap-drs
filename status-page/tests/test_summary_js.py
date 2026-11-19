"""Unit tests for web/summary.js (pure logic behind the state strip, attention list and chart text)."""

import json
import os
import shutil
import subprocess
import unittest

SUMMARY = os.path.join(os.path.dirname(__file__), "..", "web", "summary.js")


def run(expr):
    """Evaluate a JS expression with Summary in scope and return its JSON value."""
    script = "const S=require(process.argv[1]);console.log(JSON.stringify(%s))" % expr
    out = subprocess.run(["node", "-e", script, os.path.abspath(SUMMARY)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


HOST = "{hostname:'APP01',state:'protected',health:'ok',readiness:{state:'ready',checks:[]},instances:[]}"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class StateLineTest(unittest.TestCase):
    def test_all_ready(self):
        got = run("S.stateLine({hosts:[%s,%s,%s]})" % (HOST, HOST, HOST))
        self.assertEqual(got["tone"], "ok")
        self.assertIn("3 of 3 hosts ready", got["text"])
        self.assertIsNone(got["phase"])

    def test_no_hosts_does_not_throw(self):
        got = run("S.stateLine({hosts:[]})")
        self.assertEqual(got["tone"], "warn")
        self.assertEqual(got["text"], "No protected hosts yet.")
        self.assertEqual(run("S.stateLine({})")["text"], "No protected hosts yet.")

    def test_critical_host_is_not_all_clear(self):
        bad = "{hostname:'SQL01',state:'protected',health:'crit',readiness:{state:'drift',checks:[]},instances:[]}"
        got = run("S.stateLine({hosts:[%s,%s]})" % (HOST, bad))
        self.assertEqual(got["tone"], "crit")
        self.assertIn("1 needs attention", got["text"])

    def test_syncing_host_is_not_a_problem_and_plural_agrees(self):
        syncing = "{hostname:'W',state:'protected',health:'ok',readiness:{state:'syncing',checks:[]},instances:[]}"
        bad = "{hostname:'S',state:'protected',health:'crit',readiness:{state:'drift',checks:[]},instances:[]}"
        got = run("S.stateLine({hosts:[%s,%s,%s,%s]})" % (HOST, syncing, bad, bad))
        self.assertIn("1 of 4 hosts ready", got["text"])
        self.assertIn("2 need attention", got["text"])
        self.assertIn("1 still setting up", got["text"])
        only = run("S.stateLine({hosts:[%s,%s]})" % (HOST, syncing))
        self.assertEqual(only["tone"], "ok")
        self.assertNotIn("attention", only["text"].replace("nothing needs attention", ""))

    def test_unprotected_host_is_critical(self):
        un = "{hostname:'X',state:'unprotected',health:'ok',instances:[]}"
        self.assertEqual(run("S.stateLine({hosts:[%s]})" % un)["tone"], "crit")

    def test_recovery_phase_counts_steps(self):
        wf = ("{status:'InProgress',trigger:'Success',steps:[{name:'WaitForSsmOnline',status:'Success'},"
              "{name:'Prepare',status:'InProgress'},{name:'Finalize',status:'Pending'}]}")
        h = ("{hostname:'APP01',state:'recovered',health:'warn',instances:[{instanceId:'i-1',role:'recovery',"
             "state:'running',workflow:%s}]}" % wf)
        got = run("S.stateLine({hosts:[%s]})" % h)
        self.assertEqual(got["phase"]["kind"], "recovery")
        self.assertEqual(got["phase"]["host"], "APP01")
        self.assertEqual((got["phase"]["step"], got["phase"]["total"]), (3, 4))  # trigger + 3 steps, 3rd in progress
        self.assertEqual(got["phase"]["status"], "running")

    def test_running_workflow_shows_even_while_host_still_reads_protected(self):
        """Seen in the failover demo: the host stays `protected` until the run ends, but a recovery run is in flight."""
        wf = "{status:'InProgress',trigger:'Success',steps:[{name:'Prepare',status:'InProgress'}]}"
        h = "{hostname:'APP01',state:'protected',health:'ok',instances:[{instanceId:'i',role:'recovery',state:'running',workflow:%s}]}" % wf
        got = run("S.stateLine({hosts:[%s]})" % h)
        self.assertEqual(got["phase"]["kind"], "recovery")
        self.assertIn("Recovery on APP01 is running", got["text"])

    def test_old_finished_workflow_on_a_protected_host_is_ignored(self):
        wf = "{status:'Success',trigger:'Success',steps:[{name:'Prepare',status:'Success'}]}"
        h = "{hostname:'A',state:'protected',health:'ok',readiness:{state:'ready',checks:[]},instances:[{instanceId:'i',role:'drill',state:'terminated',workflow:%s}]}" % wf
        self.assertIsNone(run("S.stateLine({hosts:[%s]})" % h)["phase"])

    def test_finished_workflow_is_done_not_step_zero(self):
        wf = "{status:'Success',trigger:'Success',steps:[{name:'Prepare',status:'Success'},{name:'Finalize',status:'Success'}]}"
        h = "{hostname:'A',state:'drill',health:'ok',instances:[{instanceId:'i',role:'drill',state:'running',workflow:%s}]}" % wf
        got = run("S.stateLine({hosts:[%s]})" % h)
        self.assertEqual(got["phase"]["status"], "done")
        self.assertEqual(got["phase"]["step"], got["phase"]["total"])

    def test_failed_workflow_is_failed_and_critical(self):
        wf = "{status:'Failed',trigger:'Success',steps:[{name:'Prepare',status:'Failed'},{name:'Finalize',status:'Pending'}]}"
        h = "{hostname:'A',state:'drill',health:'ok',instances:[{instanceId:'i',role:'drill',state:'running',workflow:%s}]}" % wf
        got = run("S.stateLine({hosts:[%s]})" % h)
        self.assertEqual(got["phase"]["status"], "failed")
        self.assertEqual(got["tone"], "crit")


def fleet(*hosts):
    return "{thresholds:{lagSeconds:300,drillMaxAgeDays:30},hosts:[%s]}" % ",".join(hosts)


def host(name, up=2, exp=2, lag=3, age=3, state="protected", health="ok", rd="ready", alerts="[]"):
    drill = "{id:'lastDrill',status:'pass',metric:{ageDays:%s,limitDays:30}}" % age if age is not None else "{id:'lastDrill',status:'untested'}"
    return ("{hostname:'%s',state:'%s',health:'%s',alerts:%s,replication:{lagSeconds:%s},readiness:{state:'%s',checks:[%s]},"
            "instances:[{production:true,luns:[{}],paths:[{sessions:%s,expected:%s,state:'up'}]}]}") % (
        name, state, health, alerts, "null" if lag is None else lag, rd, drill, up, exp)


def by_id(got):
    return {k["id"]: k for k in got}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class KpiTest(unittest.TestCase):
    """Known totals: the expected answers are worked out here, by hand, not by the code under test."""

    def test_healthy_fleet(self):
        got = by_id(run("S.kpis(%s)" % fleet(host("A"), host("B", age=12), host("C", lag=40))))
        self.assertEqual((got["hosts"]["value"], got["hosts"]["goal"], got["hosts"]["status"]), (3, 3, "ok"))
        self.assertEqual((got["paths"]["value"], got["paths"]["goal"], got["paths"]["status"]), (6, 6, "ok"))
        self.assertEqual((got["drill"]["value"], got["drill"]["goal"], got["drill"]["status"]), (12, 30, "ok"))  # the oldest drill
        self.assertEqual((got["lag"]["value"], got["lag"]["goal"], got["lag"]["status"]), (40, 300, "ok"))  # the worst lag

    def test_a_host_running_a_drill_is_still_ready_but_one_that_is_syncing_is_not(self):
        got = by_id(run("S.kpis(%s)" % fleet(host("A"), host("B", rd="drilling"), host("C", rd="syncing"), host("D", rd="onboarding"))))
        self.assertEqual((got["hosts"]["value"], got["hosts"]["goal"]), (2, 4))
        self.assertEqual(got["hosts"]["status"], "ok")  # setting up is not a problem

    def test_a_critical_host_is_never_counted_ready_even_while_drilling(self):
        """The incident demo drew '3 of 3' in red: a host whose post-launch run failed is not ready, whatever its readiness says."""
        got = by_id(run("S.kpis(%s)" % fleet(host("A"), host("B", rd="drilling"), host("C", rd="drilling", health="crit"))))
        self.assertEqual((got["hosts"]["value"], got["hosts"]["goal"], got["hosts"]["status"]), (2, 3, "crit"))

    def test_problems_move_the_status(self):
        got = by_id(run("S.kpis(%s)" % fleet(host("A", up=2, exp=4, age=41, lag=431, rd="drift", health="crit"), host("B"))))
        self.assertEqual((got["hosts"]["value"], got["hosts"]["status"]), (1, "crit"))
        self.assertEqual((got["paths"]["value"], got["paths"]["goal"], got["paths"]["status"]), (4, 6, "warn"))
        self.assertEqual((got["drill"]["value"], got["drill"]["status"]), (41, "warn"))
        self.assertEqual((got["lag"]["value"], got["lag"]["status"]), (431, "warn"))

    def test_all_paths_down_is_critical(self):
        got = by_id(run("S.kpis(%s)" % fleet(host("A", up=0, exp=2))))
        self.assertEqual(got["paths"]["status"], "crit")

    def test_missing_data_is_a_dash_never_a_fake_zero(self):
        got = by_id(run("S.kpis(%s)" % fleet(host("A", lag=None, age=None))))
        self.assertIsNone(got["drill"]["value"])
        self.assertIsNone(got["lag"]["value"])
        self.assertEqual(got["drill"]["status"], "none")
        none = by_id(run("S.kpis({hosts:[]})"))
        self.assertIsNone(none["hosts"]["value"])

    def test_no_thresholds_in_the_payload_means_no_goal_not_a_made_up_one(self):
        d = "{hosts:[%s]}" % host("A", lag=999)
        got = by_id(run("S.kpis(%s)" % d))
        self.assertEqual(got["lag"]["value"], 999)
        self.assertIsNone(got["lag"]["goal"])
        self.assertEqual(got["lag"]["status"], "none")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ProblemsTest(unittest.TestCase):
    def test_every_active_problem_not_just_the_first(self):
        a = "[{level:'warn',text:'i-1: MPIO 2/4 paths'}]"
        b = "[{level:'crit',text:'i-2: post-launch failed (fail-closed)'},{level:'warn',text:'replication lag 431s'}]"
        got = run("S.problems(%s)" % fleet(host("APP01", alerts=a), host("FILE01", alerts=b), host("SQL01")))
        self.assertEqual([(p["host"], p["level"]) for p in got], [("FILE01", "crit"), ("APP01", "warn"), ("FILE01", "warn")])
        self.assertEqual(got[0]["text"], "post-launch failed (fail-closed)")  # the host is named already: no instance id in the chip
        self.assertEqual(got[1]["text"], "MPIO 2/4 paths")

    def test_none(self):
        self.assertEqual(run("S.problems(%s)" % fleet(host("A"))), [])
        self.assertEqual(run("S.problems({})"), [])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class AttentionTest(unittest.TestCase):
    def test_worst_first_and_skips_passing(self):
        hosts = ("[{hostname:'A',readiness:{checks:[{id:'agent',label:'DRS agent',status:'pass',text:'ok'},"
                 "{id:'tag',label:'Fencing tag',status:'warn',text:'missing',fix:'aws ec2 create-tags'}]}},"
                 "{hostname:'B',readiness:{checks:[{id:'replication',label:'Replication',status:'crit',text:'stalled'},"
                 "{id:'lastDrill',label:'Last drill',status:'untested',text:'never'},"
                 "{id:'x',label:'X',status:'running',text:'..'},{id:'y',label:'Y',status:'na',text:''}]}}]")
        got = run("S.attention(%s)" % hosts)
        self.assertEqual([(g["host"], g["check"]["id"]) for g in got], [("B", "replication"), ("A", "tag")])

    def test_hosts_without_readiness_are_ignored(self):
        self.assertEqual(run("S.attention([{hostname:'A'}])"), [])
        self.assertEqual(run("S.attention(undefined)"), [])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class DescribeSeriesTest(unittest.TestCase):
    def test_skips_nulls_and_has_no_nan(self):
        text = run("S.describeSeries('Throughput',[1,null,3],'MBps')")
        self.assertNotIn("NaN", text)
        self.assertIn("now 3", text)
        self.assertIn("min 1", text)
        self.assertIn("max 3", text)

    def test_too_few_samples(self):
        self.assertIn("no data", run("S.describeSeries('IOPS',[null],'')"))
        self.assertIn("no data", run("S.describeSeries('IOPS',undefined,'')"))


if __name__ == "__main__":
    unittest.main()
