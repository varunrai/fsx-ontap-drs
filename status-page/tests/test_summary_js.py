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

    def test_a_failed_read_never_says_nothing_needs_attention(self):  # #286
        got = run("S.stateLine({hosts:[%s], errors:['ontap: timed out']})" % HOST)
        self.assertEqual(got["tone"], "warn")
        self.assertNotIn("nothing needs attention", got["text"])
        self.assertIn("some data could not be read", got["text"])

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



def fleet(*hosts):
    return "{thresholds:{lagSeconds:300,drillMaxAgeDays:30},hosts:[%s]}" % ",".join(hosts)


def host(name, up=2, exp=2, lag=3, age=3, state="protected", health="ok", rd="ready", alerts="[]"):
    drill = "{id:'lastDrill',status:'pass',metric:{ageDays:%s,limitDays:30}}" % age if age is not None else "{id:'lastDrill',status:'untested'}"
    return ("{hostname:'%s',state:'%s',health:'%s',alerts:%s,replication:{lagSeconds:%s},readiness:{state:'%s',checks:[%s]},"
            "instances:[{production:true,luns:[{}],paths:[{sessions:%s,expected:%s,state:'up'}]}]}") % (
        name, state, health, alerts, "null" if lag is None else lag, rd, drill, up, exp)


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


def alert(level, text, kind=None, ref=None, view="host", focus="x"):
    """JS source for one alert carrying the Task 1-2 fields (kind, ref, target); omit kind for a legacy alert."""
    parts = ["level:'%s'" % level, "text:'%s'" % text]
    if kind:
        parts.append("kind:'%s'" % kind)
        parts.append("ref:%s" % ("null" if ref is None else "'%s'" % ref))
        parts.append("target:{view:'%s',focus:'%s'}" % (view, focus))
    return "{" + ",".join(parts) + "}"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NotificationsTest(unittest.TestCase):
    def n(self, hosts, seen="undefined"):
        return run("S.notifications(%s,%s)" % (fleet(*hosts), seen))

    def test_sorted_worst_first_and_counts(self):
        hosts = [
            host("B", alerts="[%s]" % alert("warn", "replication lag 431s", "lag")),
            host("C", alerts="[%s]" % alert("crit", "i-9: post-launch failed", "postlaunch", "i-9")),
            host("A", alerts="[%s]" % alert("warn", "i-1: MPIO 2/4 paths", "mpio", "i-1")),
        ]
        got = self.n(hosts)
        self.assertEqual(got["count"], 3)
        self.assertEqual(got["worst"], "crit")
        self.assertEqual([(i["level"], i["host"]) for i in got["items"]], [("crit", "C"), ("warn", "A"), ("warn", "B")])
        self.assertEqual(got["items"][1]["text"], "MPIO 2/4 paths")

    def test_same_kind_across_hosts_groups(self):
        hosts = [host("H%d" % n, alerts="[%s]" % alert("warn", "i-%d: MPIO 2/4 paths" % n, "mpio", "i-%d" % n)) for n in range(4)]
        got = self.n(hosts)
        self.assertEqual(len(got["items"]), 1)
        g = got["items"][0]
        self.assertEqual(g["type"], "group")
        self.assertEqual(g["count"], 4)
        self.assertEqual(g["label"], "MPIO degraded")
        self.assertEqual(len(g["members"]), 4)
        self.assertEqual(got["count"], 4)

    def test_two_instances_one_host_do_not_group(self):
        a = "[%s,%s]" % (alert("warn", "i-1: MPIO 2/4", "mpio", "i-1"), alert("warn", "i-2: MPIO 2/4", "mpio", "i-2"))
        got = self.n([host("A", alerts=a)])
        self.assertEqual([i["type"] for i in got["items"]], ["alert", "alert"])
        self.assertEqual(got["count"], 2)

    def test_instance_alerts_carry_the_instance_role(self):
        """#137: two MPIO rows on one host differ only by instance; the entry carries that instance's role (source,
        drill, recovery) so the bell can say which. Alerts not about an instance (lag, readiness, legacy) carry none."""
        a = "[%s,%s,%s,%s,%s]" % (alert("warn", "i-1: MPIO 1/2 paths", "mpio", "i-1"), alert("warn", "i-2: MPIO 1/2 paths", "mpio", "i-2"),
                                  alert("warn", "replication lag 431s", "lag"), alert("crit", "readiness: Tag: missing", "readiness", "tag"),
                                  alert("warn", "i-1: something old"))
        h = ("{hostname:'SQL01',state:'drill',health:'warn',alerts:%s,readiness:{state:'ready',checks:[]},"
             "instances:[{instanceId:'i-1',role:'source',production:true},{instanceId:'i-2',role:'drill'}]}") % a
        got = run("S.notifications({hosts:[%s]},[])" % h)
        roles = {(i["kind"], i["ref"]): i.get("role") for i in got["items"]}
        self.assertEqual(roles[("mpio", "i-1")], "source")
        self.assertEqual(roles[("mpio", "i-2")], "drill")
        self.assertIsNone(roles[("lag", None)])
        self.assertIsNone(roles[("readiness", "tag")])
        self.assertIsNone(roles[("other", "something old")])
        self.assertEqual(got["items"][0]["text"], "Tag: missing")  # the text itself is unchanged; the role is its own field
        unknown = run("S.notifications({hosts:[{hostname:'A',alerts:[%s]}]},[])" % alert("warn", "i-9: MPIO 1/2 paths", "mpio", "i-9"))
        self.assertIsNone(unknown["items"][0]["role"])  # an instance missing from instances[]: no role, no throw

    def test_id_survives_text_change(self):
        one = self.n([host("A", alerts="[%s]" % alert("warn", "i-1: MPIO 2/4 paths", "mpio", "i-1"))])
        two = self.n([host("A", alerts="[%s]" % alert("warn", "i-1: MPIO 3/4 paths", "mpio", "i-1"))])
        self.assertEqual(one["items"][0]["id"], two["items"][0]["id"])
        self.assertEqual(one["items"][0]["id"], "A|mpio|i-1")

    def test_unseen_counts_only_new_ids(self):
        hosts = [host("A", alerts="[%s]" % alert("warn", "i-1: MPIO", "mpio", "i-1")),
                 host("B", alerts="[%s]" % alert("warn", "replication lag", "lag"))]
        self.assertEqual(self.n(hosts)["unseen"], 2)
        got = self.n(hosts, "['A|mpio|i-1']")
        self.assertEqual(got["unseen"], 1)
        self.assertEqual([i["seen"] for i in got["items"]], [True, False])
        self.assertEqual(self.n(hosts, "'nope'")["unseen"], 2)

    def test_group_seen_only_when_all_members_seen(self):
        hosts = [host(n, alerts="[%s]" % alert("warn", "x", "lag")) for n in ("A", "B")]
        self.assertFalse(self.n(hosts, "['A|lag|']")["items"][0]["seen"])
        self.assertTrue(self.n(hosts, "['A|lag|','B|lag|']")["items"][0]["seen"])

    def test_legacy_alert_without_kind(self):
        got = self.n([host("A", alerts="[%s]" % alert("warn", "something odd"))])
        self.assertEqual(got["items"][0]["kind"], "other")
        self.assertEqual(got["items"][0]["ref"], "something odd")
        self.assertEqual(got["count"], 1)

    def test_legacy_alerts_with_different_text_do_not_group(self):
        got = self.n([host("A", alerts="[%s]" % alert("warn", "disk nearly full")),
                      host("B", alerts="[%s]" % alert("warn", "clock skew detected"))])
        self.assertEqual([i["type"] for i in got["items"]], ["alert", "alert"])
        self.assertEqual(got["count"], 2)

    def test_group_hosts_counts_distinct_hosts(self):
        a = "[%s,%s]" % (alert("warn", "i-1: MPIO 2/4", "mpio", "i-1"), alert("warn", "i-2: MPIO 2/4", "mpio", "i-2"))
        got = self.n([host("A", alerts=a), host("B", alerts="[%s]" % alert("warn", "i-3: MPIO 2/4", "mpio", "i-3"))])
        self.assertEqual(len(got["items"]), 1)
        g = got["items"][0]
        self.assertEqual((g["type"], g["count"], g["hosts"]), ("group", 3, 2))
        self.assertEqual(got["count"], 3)

    def test_readiness_groups_are_labelled_by_check(self):
        def rd(level, label, ref):
            return alert(level, "readiness: %s: something is off" % label, "readiness", ref, "readiness", "check")
        hosts = [host(n, alerts="[%s,%s]" % (rd("warn", "Last drill", "lastDrill"), rd("crit", "Launch template", "launchTemplate"))) for n in ("A", "B")]
        got = self.n(hosts)
        self.assertEqual([(i["type"], i["label"]) for i in got["items"]], [("group", "Launch template"), ("group", "Last drill")])

    def test_single_readiness_item_has_no_prefix(self):
        a = alert("crit", "readiness: Launch template: security groups sg-1", "readiness", "launchTemplate", "readiness", "check")
        got = self.n([host("A", alerts="[%s]" % a)])
        self.assertEqual(got["items"][0]["text"], "Launch template: security groups sg-1")

    def lag_items(self, seconds):
        a = alert("warn", "replication lag %ds" % seconds, "lag", None, "status", "replication")
        return self.n([host("A", alerts="[%s]" % a.replace("}", ",since:'2026-11-19T10:00:00+00:00'}", 1))])["items"]

    def test_lag_text_is_coarse_and_stable_within_a_minute(self):
        """#132: the bell panel is rebuilt only when its markup changes; per-second lag text rebuilt it every poll."""
        a, b = self.lag_items(500), self.lag_items(520)
        self.assertEqual(a[0]["text"], "replication lag ~8m")
        self.assertEqual(a, b)
        self.assertEqual(a[0]["id"], "A|lag|")
        self.assertEqual(self.lag_items(470)[0]["text"], "replication lag ~7m")  # across a minute boundary it changes
        self.assertEqual(self.lag_items(45)[0]["text"], "replication lag <1m")
        self.assertEqual(self.lag_items(2 * 3600 + 5)[0]["text"], "replication lag ~2h")

    def test_lag_text_without_seconds_is_left_alone(self):
        got = self.n([host("A", alerts="[%s]" % alert("warn", "replication lag", "lag"))])
        self.assertEqual(got["items"][0]["text"], "replication lag")

    def test_healthy_and_empty(self):
        for got in (run("S.notifications({})"), self.n([host("A"), host("B")])):
            self.assertEqual((got["count"], got["worst"], got["items"], got["unseen"]), (0, None, [], 0))

    def test_setup_hosts_not_counted(self):
        got = self.n([host("A", rd="syncing"), host("B", alerts="[%s]" % alert("warn", "lag", "lag"))])
        self.assertEqual([(s["host"], s["state"]) for s in got["setup"]], [("A", "syncing")])
        self.assertEqual(got["count"], 1)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class BellAgeTest(unittest.TestCase):
    T = "Date.parse('2026-11-19T10:00:00Z')"

    def age(self, offset_s):
        return run("S.bellAge('2026-11-19T10:00:00Z', %s + %d)" % (self.T, offset_s * 1000))

    def test_under_a_minute_is_coarse(self):
        self.assertEqual([self.age(s) for s in (0, 5, 59)], ["<1m"] * 3)
        self.assertEqual(self.age(-30), "<1m")  # a since slightly ahead of this clock

    def test_stable_within_a_minute(self):
        self.assertEqual(self.age(7 * 60 + 2), self.age(7 * 60 + 7))
        self.assertEqual(self.age(7 * 60 + 2), "7m")
        self.assertEqual(self.age(3 * 3600 + 100), "3h")
        self.assertEqual(self.age(2 * 86400 + 100), "2d")

    def test_missing_or_bad_time(self):
        self.assertEqual(run("S.bellAge(null, 0)"), "")
        self.assertEqual(run("S.bellAge('nope', 0)"), "")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SeenIdsTest(unittest.TestCase):
    """#137: the pure half of the bell's seen-id storage; app.js only reads and writes localStorage around these."""

    def test_parse_is_defensive(self):
        self.assertEqual(run("S.parseSeen('[\"a|mpio|i-1\",\"b|lag|\"]')"), ["a|mpio|i-1", "b|lag|"])
        for raw in ("null", "undefined", "''", "'{not json'", "'{\"a\":1}'", "'\"a\"'", "'42'", "'null'"):
            self.assertEqual(run("S.parseSeen(%s)" % raw), [], raw)
        self.assertEqual(run("S.parseSeen('[\"a\",1,null,{\"x\":1},\"b\"]')"), ["a", "b"])  # only strings survive

    def test_merge_is_the_union_without_duplicates(self):
        self.assertEqual(run("S.mergeSeen(['a','b'],['b','c'])"), ["a", "b", "c"])
        self.assertEqual(run("S.mergeSeen([],['m'])"), ["m"])  # storage refused writes: memory still counts
        self.assertEqual(run("S.mergeSeen(null,undefined)"), [])

    def test_prune_keeps_only_active_ids_deduplicated(self):
        self.assertEqual(run("S.pruneSeen(['a','x','b','a'],['a','b','c'],500)"), ["a", "b"])
        self.assertEqual(run("S.pruneSeen(['a'],[],500)"), [])
        self.assertEqual(run("S.pruneSeen(['a','b'],new Set(['b']),500)"), ["b"])  # a Set of active ids works too

    def test_prune_caps_to_the_newest(self):
        got = run("S.pruneSeen(Array.from({length:600},(_, i)=>'id'+i),Array.from({length:600},(_, i)=>'id'+i),500)")
        self.assertEqual(len(got), 500)
        self.assertEqual(got[0], "id100")  # the oldest are dropped, the newest (last) kept
        self.assertEqual(got[-1], "id599")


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
