"""Tests for backend modelling and tag discovery (stdlib unittest)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import backends  # noqa: E402

TAGS = {"drs-fsxn:backend": "drs-fsxn-a", "drs-fsxn:fsx-id": "fs-0aaaaaaaaaaaaaaaaa", "drs-fsxn:svm": "svm1",
        "drs-fsxn:param-prefix": "/drs-fsxn-a", "drs-fsxn:automation-doc": "drs-fsxn-a-drill"}


def arn(name):
    return f"arn:aws:lambda:eu-west-1:ACCOUNT:function:{name}"


def entry(name, tags):
    return {"ResourceARN": arn(name), "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


class FakeCli:
    def __init__(self, entries=None, fail=False):
        self.entries, self.fail, self.calls = entries or [], fail, []

    def call(self, *args):
        self.calls.append(args)
        if self.fail:
            raise RuntimeError("boom")
        return {"ResourceTagMappingList": self.entries}


class BackendFromTags(unittest.TestCase):
    def test_complete(self):
        b = backends.backend_from_tags("drs-fsxn-a", {**TAGS, "drs-fsxn:ontap-host": "10.0.0.1"})
        self.assertEqual(b["name"], "drs-fsxn-a")
        self.assertEqual(b["function"], "drs-fsxn-a")
        self.assertEqual(b["fsxId"], "fs-0aaaaaaaaaaaaaaaaa")
        self.assertEqual(b["svm"], "svm1")
        self.assertEqual(b["paramPrefix"], "/drs-fsxn-a")
        self.assertEqual(b["automationDoc"], "drs-fsxn-a-drill")
        self.assertEqual(b["ontapHost"], "10.0.0.1")

    def test_launch_setup_tags(self):
        b = backends.backend_from_tags("drs-fsxn-a", {**TAGS, "drs-fsxn:isolated-sg": "sg-0iso", "drs-fsxn:recovery-profile": "p-rec",
                                                      "drs-fsxn:post-launch-doc": "d-pl", "drs-fsxn:dr-subnet": "subnet-0dr"})
        self.assertEqual((b["isolatedSg"], b["recoveryProfile"], b["postLaunchDoc"], b["drSubnetId"]),
                         ("sg-0iso", "p-rec", "d-pl", "subnet-0dr"))
        self.assertNotIn("isolatedSg", backends.backend_from_tags("drs-fsxn-a", TAGS))

    def test_backend_cfg_expected_launch_setup(self):
        base = {"function": "f", "securityGroups": {"isolated": ["sg-0first"], "drill": ["sg-0d"]},
                "recoveryProfile": "p-first", "postLaunchDoc": "d-first", "drSubnetId": "subnet-0first"}
        out = backends.backend_cfg(base, {"name": "n2", "isolatedSg": "sg-0iso2", "recoveryProfile": "p-2",
                                          "postLaunchDoc": "d-2", "drSubnetId": "subnet-0dr2"})
        self.assertEqual(out["securityGroups"], {"isolated": ["sg-0iso2"], "drill": ["sg-0d"]})
        self.assertEqual((out["recoveryProfile"], out["postLaunchDoc"], out["drSubnetId"]), ("p-2", "d-2", "subnet-0dr2"))
        self.assertEqual(base["securityGroups"]["isolated"], ["sg-0first"])  # the base is not modified
        # a backend without them keeps the page's own expectations
        same = backends.backend_cfg(base, {"name": "n3"})
        self.assertEqual((same["securityGroups"]["isolated"], same["postLaunchDoc"]), (["sg-0first"], "d-first"))

    def test_missing_svm(self):
        tags = {k: v for k, v in TAGS.items() if k != "drs-fsxn:svm"}
        self.assertIsNone(backends.backend_from_tags("x", tags))


class Discover(unittest.TestCase):
    def test_discover(self):
        bad = {k: v for k, v in TAGS.items() if k != "drs-fsxn:svm"}
        cli = FakeCli([entry("drs-fsxn-a", TAGS), entry("drs-fsxn-bad", bad), entry("other-x", TAGS)])
        found, errors = backends.discover(cli, "drs-fsxn")
        self.assertEqual([b["name"] for b in found], ["drs-fsxn-a"])
        self.assertEqual(len(errors), 1)
        self.assertIn("drs-fsxn-bad", errors[0])
        call = cli.calls[0]
        self.assertEqual(call[:3], ("resourcegroupstaggingapi", "get-resources", "--tag-filters"))
        self.assertIn("--resource-type-filters", call)
        self.assertIn("lambda:function", call)


class Resolve(unittest.TestCase):
    cfg = {"function": "f", "fsxId": "fs-0cccccccccccccccc", "svm": "s", "paramPrefix": "/p", "automationDoc": "d"}

    def disc(self, name, prefix):
        return {"name": name, "function": name, "paramPrefix": prefix}

    def test_primary_only(self):
        out = backends.resolve_backends(self.cfg, [])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "fs-0cccccccccccccccc")
        self.assertEqual(out[0]["paramPrefix"], "/p")

    def test_backend_name(self):
        out = backends.resolve_backends({**self.cfg, "backendName": "main"}, [])
        self.assertEqual(out[0]["name"], "main")

    def test_primary_and_discovered_sorted(self):
        out = backends.resolve_backends(self.cfg, [self.disc("b", "/b"), self.disc("a", "/a")])
        self.assertEqual([b["paramPrefix"] for b in out], ["/p", "/a", "/b"])

    def test_duplicate_primary_dropped(self):
        out = backends.resolve_backends(self.cfg, [self.disc("a", "/p")])
        self.assertEqual(len(out), 1)

    def test_explicit_ignores_discovery(self):
        cfg = {**self.cfg, "backends": [{"name": "x", "paramPrefix": "/x"}]}
        out = backends.resolve_backends(cfg, [self.disc("a", "/a")])
        self.assertEqual([b["name"] for b in out], ["x"])

    def test_backend_cfg_overlay(self):
        base = dict(self.cfg)
        out = backends.backend_cfg(base, {"name": "n", "function": "g", "fsxId": "fs-0d", "svm": "s2",
                                           "paramPrefix": "/q", "automationDoc": "d2", "ontapHost": "h",
                                           "secretArn": "arn"})
        self.assertEqual(base, self.cfg)
        self.assertEqual((out["function"], out["fsxId"], out["svm"], out["paramPrefix"], out["automationDoc"],
                          out["backendName"], out["ontapHost"], out["secretArn"]),
                         ("g", "fs-0d", "s2", "/q", "d2", "n", "h", "arn"))


    def test_backend_cfg_carries_the_registry_name_and_never_another_backends(self):
        # #245: readiness fixes name the file system by its registry name; a backend without one must not inherit it
        out = backends.backend_cfg(dict(self.cfg), {"name": "fs2", "registryName": "fs2"})
        self.assertEqual(out["registryName"], "fs2")
        out = backends.backend_cfg({**self.cfg, "registryName": "default"}, {"name": "n3"})
        self.assertNotIn("registryName", out)

    def test_backend_cfg_carries_disk_prefix(self):
        # #125 phase 2: one deployment, several prefixes; disk reports stay under the deployment prefix
        out = backends.backend_cfg(dict(self.cfg), {"name": "fs2", "paramPrefix": "/p-fs2", "diskPrefix": "/p"})
        self.assertEqual((out["paramPrefix"], out["diskPrefix"]), ("/p-fs2", "/p"))

    def test_backend_cfg_without_disk_prefix_reads_disks_under_its_own_prefix(self):
        base = {**self.cfg, "diskPrefix": "/p"}
        out = backends.backend_cfg(base, {"name": "other", "paramPrefix": "/q"})
        self.assertNotIn("diskPrefix", out)  # a discovered deployment's disk reports are under its own prefix


class Cache(unittest.TestCase):
    def test_ttl_and_fallback(self):
        now = [0.0]
        cli = FakeCli([entry("drs-fsxn-a", TAGS)])
        cache = backends.DiscoveryCache(cli, "drs-fsxn", 100, clock=lambda: now[0])
        self.assertEqual(len(cache.get()[0]), 1)
        cache.get()
        self.assertEqual(len(cli.calls), 1)
        now[0] = 200
        cli.fail = True
        found, errors = cache.get()
        self.assertEqual(len(found), 1)
        self.assertTrue(errors)

    def test_fail_first(self):
        cache = backends.DiscoveryCache(FakeCli(fail=True), "p", 10)
        found, errors = cache.get()
        self.assertEqual(found, [])
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
