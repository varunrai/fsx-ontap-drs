"""Unit tests for web/topology.js (pure models behind the lanes and the drills panel)."""
import datetime as dt
import json
import os
import shutil
import subprocess
import unittest

TOPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "web", "topology.js"))
T0 = dt.datetime(2026, 12, 14, 12, tzinfo=dt.timezone.utc)
MS = int(T0.timestamp() * 1000)
FS = "fs-0cccccccccccccccc"
OLD, NEW = "i-0dddddddddddddddd", "i-06666666666666666"


def at(hours):
    return (T0 + dt.timedelta(hours=hours)).isoformat()


def run(expr, d):
    script = "const T=require(process.argv[1]);const d=JSON.parse(process.argv[2]);console.log(JSON.stringify(%s))" % expr
    out = subprocess.run(["node", "-e", script, TOPO, json.dumps(d)], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def vol(name, svm="svm1", parent=None, host=None, owner=None, created=None, expires=None, luns=("lun0",)):
    return {"name": name, "svm": svm, "kind": "clone" if parent else "prod", "parent": parent, "host": host,
            "owner": owner, "createdAt": created, "expiresAt": expires, "sizeGiB": 100, "usedGiB": 10, "qos": None,
            "luns": [{"lun": f"/vol/{name}/{x}", "name": x} for x in luns]}


def clone(parent, owner, created=-2, expires=70, host="APP01", svm="svm1", **kw):
    return vol(f"drl_{owner[2:]}_{parent}", svm, parent, host, owner,
               None if created is None else at(created), None if expires is None else at(expires), **kw)


def host(name="APP01", svm="svm1", volumes=("data",), instances=(), health="ok"):
    return {"hostname": name, "svm": svm, "volumes": list(volumes), "instances": list(instances), "health": health,
            "productionInstanceId": None}


def lif(ip, svm, home="n1", node=None, state="up"):
    return {"ip": ip, "svm": svm, "homeNode": home, "node": node or home, "home": (node or home) == home, "state": state}


def payload(volumes=(), hosts=(), lifs=(), unread=()):
    return {"fsxn": {"id": FS, "lifs": list(lifs),
                     "nodes": [{"name": "n1", "state": "up"}, {"name": "n2", "state": "up"}],
                     "svms": [{"name": n, "backend": n, "readFailed": n in unread} for n in ("svm1", "svm2")]},
            "volumes": list(volumes), "hosts": list(hosts)}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class IdentityAndDrillTest(unittest.TestCase):
    def test_same_name_on_two_svms_is_two_volumes(self):
        d = payload([vol("data", "svm1"), vol("data", "svm2")], [host()])
        self.assertEqual(run("T.hostVolumes(d,d.hosts[0]).map(v=>v.svm)", d), ["svm1"])
        self.assertEqual(len(set(run("d.volumes.map(v=>T.volKey(v,d))", d))), 2)

    def test_drills_are_numbered_per_host_oldest_first(self):
        d = payload([clone("data", NEW), clone("logs", NEW), clone("data", OLD, -75, -3), clone("logs", OLD, -75, -3)],
                    [host(volumes=("data", "logs"))])
        got = run("T.drills(d,d.hosts[0],%d).map(x=>[x.id,x.n,x.pastTtl,Object.keys(x.clones).sort()])" % MS, d)
        self.assertEqual(got, [[OLD, 1, True, ["data", "logs"]], [NEW, 2, False, ["data", "logs"]]])

    def test_a_drill_reports_its_instance_or_says_gone(self):
        inst = {"instanceId": NEW, "state": "running", "paths": [{"sessions": 2, "expected": 2, "state": "up"}] * 2}
        d = payload([clone("data", OLD), clone("data", NEW, -1)], [host(instances=[inst])])
        got = run("T.drills(d,d.hosts[0],%d).map(x=>[x.instanceState,x.mpio])" % MS, d)
        self.assertEqual(got, [["gone", None], ["running", {"up": 4, "exp": 4}]])

    def test_a_clone_without_times_is_not_past_ttl(self):
        d = payload([clone("data", OLD, None, None)], [host()])
        self.assertEqual(run("T.drills(d,d.hosts[0],%d).map(x=>[x.n,x.pastTtl,x.expiresAt])" % MS, d), [[1, False, None]])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LaneTest(unittest.TestCase):
    def test_a_lif_sits_under_the_node_it_is_on(self):
        d = payload(lifs=[lif("10.0.0.1", "svm1", "n2", "n1")])
        cells = run("T.endpoints(d.fsxn).rows[0].cells", d)
        self.assertEqual(cells, [[{"ip": "10.0.0.1", "state": "up", "home": False}], []])

    def test_the_hosts_svm_is_first_and_problems_are_named(self):
        d = payload(hosts=[host("SQL01", "svm2")], lifs=[lif("10.0.0.3", "svm2", "n2", state="down")], unread=("svm1",))
        got = run("T.lanes(d,d.fsxn,d.hosts[0]).map(l=>[l.name,l.selected,l.problems])", d)
        self.assertEqual(got, [["svm2", True, ["1 endpoint down"]], ["svm1", False, ["could not be read"]]])

    def test_hosts_needing_attention_are_one_problem_however_many(self):
        many = payload(hosts=[host(f"H{i:02}", health="warn") for i in range(12)])
        self.assertEqual(run("T.lanes(d,d.fsxn,null).map(l=>[l.problems,l.attention.length])", many)[0], [["12 hosts need attention"], 12])
        one = payload(hosts=[host("APP01", health="crit"), host("APP02")])
        self.assertEqual(run("T.lanes(d,d.fsxn,null)[0].problems", one), ["APP01 needs attention"])


def model(d, scope="all", selected="APP01"):
    return run("T.panel(d,{selected:'%s',scope:'%s',fsId:null,now:%d})" % (selected, scope, MS), d)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PanelModelTest(unittest.TestCase):
    def test_three_columns_at_most_and_a_past_ttl_drill_is_never_folded(self):
        ids = ["i-0%s" % (c * 16) for c in "12345"]
        vols = [vol("data")] + [clone("data", ids[0], -90, -18)] + [clone("data", o, -40 + i, 30) for i, o in enumerate(ids[1:])]
        table = model(payload(vols, [host()]))["groups"][0]["hosts"][0]
        self.assertEqual([c["n"] for c in table["columns"]], [1, 4, 5])
        self.assertEqual(table["older"], 2)

    def test_selected_and_past_ttl_hosts_are_open(self):
        d = payload([vol("data"), vol("b"), vol("c"), clone("c", OLD, -75, -3, host="C01")],
                    [host(), host("B01", volumes=("b",)), host("C01", volumes=("c",))])
        got = {t["hostname"]: t["open"] for t in model(d)["groups"][0]["hosts"]}
        self.assertEqual(got, {"APP01": True, "B01": False, "C01": True})

    def test_a_volume_added_after_the_drill_is_not_cloned(self):
        d = payload([vol("data"), vol("tempdb"), clone("data", NEW)], [host(volumes=("data", "tempdb"))])
        rows = {r["name"]: r["cells"] for r in model(d)["groups"][0]["hosts"][0]["rows"]}
        self.assertIsNotNone(rows["data"][0])
        self.assertEqual(rows["tempdb"], [None])

    def test_a_shared_volume_lists_each_hosts_own_luns(self):
        inst = lambda lun: {"instanceId": "i-0" + lun[-1] * 16, "role": "source", "state": "running",
                            "luns": [{"lun": "/vol/data/" + lun, "volume": "data"}], "paths": []}
        d = payload([vol("data", luns=("lun0", "lun1"))],
                    [host(instances=[inst("lun0")]), host("B01", instances=[inst("lun1")])])
        got = [[x["name"] for x in t["rows"][0]["luns"]] for t in model(d)["groups"][0]["hosts"]]
        self.assertEqual(got, [["lun0"], ["lun1"]])

    def test_a_clone_of_no_listed_host_is_under_other_and_opens_when_past_ttl(self):
        d = payload([vol("data"), vol("gone"), clone("gone", OLD, -75, -3, host="GONE")], [host()])
        other = model(d)["groups"][0]["other"]
        self.assertEqual([r["name"] for r in other["rows"]], ["gone"])
        self.assertTrue(other["open"])
        self.assertIsNotNone(other["rows"][0]["cells"][0])


def timeline(d):
    return run("T.timeline(d,{selected:'APP01',scope:'host',fsId:null,now:%d})" % MS, d)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TimelineModelTest(unittest.TestCase):
    def test_spans_the_oldest_clone_to_the_latest_ttl(self):
        got = timeline(payload([vol("data"), clone("data", OLD, -75, -3), clone("data", NEW, -2, 70)], [host()]))
        self.assertEqual((got["start"], got["end"]), (MS - 75 * 3600000, MS + 70 * 3600000))
        self.assertAlmostEqual(got["nowPct"], 75 / 145 * 100, places=3)
        self.assertEqual([x["pastTtl"] for x in got["rows"][0]["drills"]], [True, False])

    def test_is_at_least_a_day_each_way(self):
        got = timeline(payload([vol("data"), clone("data", NEW, -2, 10)], [host()]))
        self.assertEqual((got["start"], got["end"], got["nowPct"]), (MS - 86400000, MS + 86400000, 50))

    def test_a_clone_without_times_forks_at_now_with_no_end(self):
        got = timeline(payload([vol("data"), clone("data", NEW, None, None)], [host()]))
        drill = got["rows"][0]["drills"][0]
        self.assertEqual((drill["fromPct"], drill["toPct"]), (got["nowPct"], None))

    def test_no_clones_is_empty(self):
        self.assertTrue(timeline(payload([vol("data")], [host()]))["empty"])

    def test_a_folded_drill_gets_its_column_back_when_selected(self):
        ids = ["i-0%s" % (c * 16) for c in "12345"]
        vols = [vol("data")] + [clone("data", o, -40 + i, 30) for i, o in enumerate(ids)]
        got = run("T.panel(d,{selected:'APP01',scope:'host',fsId:null,drill:'%s',now:%d})" % (ids[0], MS), payload(vols, [host()]))
        self.assertEqual([c["n"] for c in got["groups"][0]["hosts"][0]["columns"]], [1, 4, 5])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LocateTest(unittest.TestCase):
    def test_the_selected_hosts_table_else_the_first_that_claims_it_else_other(self):
        d = payload([vol("data"), vol("b"), vol("free")], [host(), host("B01", volumes=("b", "data"))])
        at_ = lambda name, selected: run("T.locate(d,'%s|svm1|%s','%s')" % (FS, name, selected), d)
        self.assertEqual(at_("data", "B01")["table"], "B01")
        self.assertEqual(at_("b", "APP01"), {"hostKey": "B01", "fsId": FS, "svm": "svm1", "table": "B01"})
        self.assertEqual(at_("free", "APP01"), {"hostKey": None, "fsId": FS, "svm": "svm1", "table": "other|%s|svm1" % FS})


if __name__ == "__main__":
    unittest.main()
