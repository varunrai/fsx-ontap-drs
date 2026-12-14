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


if __name__ == "__main__":
    unittest.main()
