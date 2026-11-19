"""Unit tests for web/drives.js (pure logic behind the instance drive panel)."""

import json
import os
import shutil
import subprocess
import unittest

DRIVES = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "web", "drives.js"))


def run(expr):
    script = "const D=require(process.argv[1]);console.log(JSON.stringify(%s))" % expr
    out = subprocess.run(["node", "-e", script, DRIVES], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def lun(letter, vol="share", used=50, size=300, fs=True, kind="prod", label=None, n=0):
    fields = "lun:'%s/lun%d',volume:'%s',kind:'%s',letter:'%s',label:'%s',sizeGiB:%s,usedGiB:%s" % (
        vol, n, vol, kind, letter, label or ("L" + letter), size, used)
    if fs:
        fields += ",fsSizeGiB:%s,fsUsedGiB:%s" % (size - 1, used)
    return "{%s}" % fields


def inst(luns, **kw):
    base = {"state": "'running'", "fenced": "false", "role": "'source'", "production": "true", "diskReportAt": "null"}
    base.update({k: v for k, v in kw.items()})
    return "{%s,luns:[%s]}" % (",".join("%s:%s" % kv for kv in base.items()), ",".join(luns))


def expected(*letters, vol="share"):
    return "[%s]" % ",".join("{letter:'%s',label:'L%s',lun:'%s/lun%d',volume:'%s'}" % (l, l, vol, i, vol) for i, l in enumerate(letters))


NOW = "Date.parse('2026-11-19T12:00:00Z')"
AT = lambda mins: "'%s'" % __import__("datetime").datetime(2026, 11, 19, 12, 0, 0, tzinfo=__import__("datetime").timezone.utc).__sub__(
    __import__("datetime").timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LayoutTest(unittest.TestCase):
    def test_six_or_fewer_drives_get_a_table_more_get_the_map(self):
        for n, want in ((1, "table"), (6, "table"), (7, "map"), (22, "map")):
            luns = [lun(chr(68 + i), n=i) for i in range(n)]
            got = run("D.model(%s,[],[],%s,'windows')" % (inst(luns), NOW))
            self.assertEqual(got["layout"], want, n)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class GroupingTest(unittest.TestCase):
    def test_groups_by_volume_in_letter_order_and_clones_group_under_their_parent(self):
        luns = [lun("E", vol="drl_x_share", kind="clone", n=1), lun("D", vol="drl_x_share", kind="clone", n=0), lun("O", vol="drl_x_arch", kind="clone", n=0)]
        vols = "[{name:'drl_x_share',parent:'share'},{name:'drl_x_arch',parent:'arch'}]"
        got = run("D.model(%s,[],%s,%s,'windows')" % (inst(luns), vols, NOW))
        self.assertEqual([(g["name"], [t["letter"] for t in g["tiles"]]) for g in got["groups"]], [("share", ["D", "E"]), ("arch", ["O"])])

    def test_the_short_lun_path_is_the_parent_volume_and_lun_name(self):
        """A clone's volume name is long (drl_<instance>_<volume>); the panel shows <volume>/lunN so a row fits."""
        luns = ["{lun:'/vol/drl_x_share/lun7',volume:'drl_x_share',kind:'clone',letter:'D',label:'A',sizeGiB:10,usedGiB:1}"]
        got = run("D.model(%s,[],[{name:'drl_x_share',parent:'share'}],%s,'windows')" % (inst(luns), NOW))
        self.assertEqual(got["tiles"][0]["short"], "share/lun7")

    def test_a_drive_with_no_letter_is_kept_and_sorted_last(self):
        luns = [lun("", n=0, label="X"), lun("D", n=1)]
        got = run("D.model(%s,[],[],%s,'windows')" % (inst(luns), NOW))
        self.assertEqual([t["letter"] for t in got["tiles"]], ["D", ""])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MeasureTest(unittest.TestCase):
    def test_thresholds_are_75_warn_and_90_crit_and_over_is_worst_first(self):
        # fsSize = size - 1 = 299, so used 224 -> 74.9%, 225 -> 75.3%, 270 -> 90.3%, 290 -> 97%
        luns = [lun("D", used=224, n=0), lun("E", used=225, n=1), lun("F", used=270, n=2), lun("G", used=290, n=3), lun("H", used=10, n=4)]
        got = run("D.model(%s,[],[],%s,'windows')" % (inst(luns), NOW))
        self.assertEqual({t["letter"]: t["level"] for t in got["tiles"]}, {"D": "ok", "E": "warn", "F": "crit", "G": "crit", "H": "ok"})
        self.assertEqual([o["letter"] for o in got["over"]], ["G", "F", "E"])

    def test_the_switch_changes_which_measure_drives_the_fill(self):
        # NTFS 10% full, but ONTAP has 95% of the LUN written (a thin LUN that was filled once, then cleaned up)
        l = "{lun:'v/lun0',volume:'v',kind:'prod',letter:'D',label:'X',sizeGiB:100,usedGiB:95,fsSizeGiB:99,fsUsedGiB:10}"
        win = run("D.model(%s,[],[],%s,'windows')" % (inst([l]), NOW))["tiles"][0]
        sto = run("D.model(%s,[],[],%s,'storage')" % (inst([l]), NOW))["tiles"][0]
        self.assertAlmostEqual(win["pct"], 10 / 99, places=3)
        self.assertEqual(win["level"], "ok")
        self.assertAlmostEqual(sto["pct"], 0.95, places=3)
        self.assertEqual(sto["level"], "crit")

    def test_without_a_guest_report_windows_falls_back_to_ontap_and_says_so(self):
        l = "{lun:'v/lun0',volume:'v',kind:'prod',letter:'',label:'',sizeGiB:100,usedGiB:60}"
        got = run("D.model(%s,[],[],%s,'windows')" % (inst([l]), NOW))
        self.assertEqual(got["tiles"][0]["src"], "ontap")
        self.assertAlmostEqual(got["tiles"][0]["pct"], 0.6, places=3)
        self.assertFalse(got["report"]["has"])

    def test_zero_size_never_divides_by_zero(self):
        l = "{lun:'v/lun0',volume:'v',kind:'prod',letter:'D',label:'',sizeGiB:0,usedGiB:0}"
        t = run("D.model(%s,[],[],%s,'windows')" % (inst([l]), NOW))["tiles"][0]
        self.assertEqual(t["pct"], 0)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class MissingDrivesTest(unittest.TestCase):
    def test_a_drive_that_did_not_come_back_is_a_missing_tile_and_the_count_says_so(self):
        luns = [lun(chr(68 + i), n=i) for i in range(20)]
        exp = expected(*[chr(68 + i) for i in range(22)])
        got = run("D.model(%s,%s,[],%s,'windows')" % (inst(luns, role="'recovery'"), exp, NOW))
        self.assertEqual((got["attached"], got["expected"]), (20, 22))
        self.assertEqual([m["letter"] for m in got["missing"]], ["X", "Y"])
        self.assertEqual(got["missingState"], "missing")  # nothing is attaching, so this is a problem

    def test_while_the_post_launch_run_is_attaching_missing_is_pending_not_a_problem(self):
        got = run("D.model(%s,%s,[],%s,'windows')" % (inst([], role="'drill'", workflow="{status:'InProgress'}"), expected("D", "E"), NOW))
        self.assertEqual((got["attached"], got["expected"], got["missingState"]), (0, 2, "pending"))

    def test_a_fenced_or_stopped_instance_is_not_expected_to_have_drives(self):
        for kw in ({"fenced": "true"}, {"state": "'stopped'"}):
            got = run("D.model(%s,%s,[],%s,'windows')" % (inst([], **kw), expected("D", "E"), NOW))
            self.assertEqual((got["expected"], got["missing"]), (0, []), kw)

    def test_everything_attached_means_no_missing(self):
        got = run("D.model(%s,%s,[],%s,'windows')" % (inst([lun("D", n=0), lun("E", n=1)]), expected("D", "E"), NOW))
        self.assertEqual((got["attached"], got["expected"], got["missing"], got["missingState"]), (2, 2, [], None))

    def test_matching_falls_back_to_label_then_lun_when_there_is_no_letter(self):
        got = run("D.model(%s,[{letter:'',label:'DATA',lun:'a/lun0',volume:'a'}],[],%s,'windows')"
                  % (inst(["{lun:'b/lun0',volume:'b',kind:'clone',letter:'',label:'DATA',sizeGiB:10,usedGiB:1}"]), NOW))
        self.assertEqual(got["missing"], [])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class FreshnessTest(unittest.TestCase):
    """The guest report is published by an SSM association every 30 minutes (docs/architecture.md): two missed cycles is stale."""

    def test_fresh_stale_and_absent(self):
        for at, want in ((AT(4), (True, False)), (AT(59), (True, False)), (AT(61), (True, True)), ("null", (False, False))):
            got = run("D.model(%s,[],[],%s,'windows')" % (inst([lun("D")], diskReportAt=at), NOW))["report"]
            self.assertEqual((got["has"], got["stale"]), want, at)

    def test_age_in_minutes(self):
        got = run("D.model(%s,[],[],%s,'windows')" % (inst([lun("D")], diskReportAt=AT(4)), NOW))["report"]
        self.assertEqual(got["ageMin"], 4)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TierTest(unittest.TestCase):
    """Where a volume's data lives (SSD vs capacity pool) and the same split for a whole file system."""

    def test_volume_split_and_share(self):
        got = run("D.tier({tier:{ssdGiB:30,poolGiB:10,policy:'auto'}})")
        self.assertEqual((got["has"], got["totalGiB"], got["poolPct"], got["policy"]), (True, 40, 0.25, "auto"))
        self.assertEqual(got["policyLabel"], "Auto → pool")

    def test_every_ontap_policy_has_a_short_label_and_unknown_ones_pass_through(self):
        labels = run("['none','snapshot-only','auto','all','custom'].map((p) => D.tier({tier:{ssdGiB:1,poolGiB:1,policy:p}}).policyLabel)")
        self.assertEqual(labels, ["SSD only", "Snapshots → pool", "Auto → pool", "All → pool", "custom"])

    def test_no_tier_data_is_not_a_zero_split(self):
        for v in ("{}", "{tier:null}", "undefined"):
            got = run("D.tier(%s)" % v)
            self.assertFalse(got["has"], v)
            self.assertIsNone(got["poolPct"])

    def test_everything_on_ssd_is_zero_percent_pool_and_an_empty_volume_never_divides_by_zero(self):
        self.assertEqual(run("D.tier({tier:{ssdGiB:40,poolGiB:0,policy:'none'}})")["poolPct"], 0)
        self.assertEqual(run("D.tier({tier:{ssdGiB:0,poolGiB:0,policy:'auto'}})")["poolPct"], 0)

    def test_file_system_split(self):
        got = run("D.fsTier({totalGiB:4096,usedGiB:1100,poolUsedGiB:2300})")
        self.assertEqual((got["ssdUsedGiB"], got["ssdTotalGiB"], got["poolUsedGiB"], got["dataGiB"]), (1100, 4096, 2300, 3400))
        self.assertAlmostEqual(got["poolShare"], 2300 / 3400, places=4)
        self.assertAlmostEqual(got["ssdPct"], 1100 / 4096, places=4)

    def test_file_system_without_a_capacity_pool(self):
        for cap in ("{totalGiB:1024,usedGiB:200,poolUsedGiB:null}", "{totalGiB:1024,usedGiB:200}", "undefined"):
            got = run("D.fsTier(%s)" % cap)
            self.assertIsNone(got["poolUsedGiB"], cap)
            self.assertIsNone(got["poolShare"], cap)

    def test_ssd_level_follows_the_backends_health_lines(self):
        """collector.fs_health: SSD at 70% is a warning and at 85% critical. The pool has no size, so it has no level."""
        for used, want in ((699, "ok"), (700, "warn"), (849, "warn"), (850, "crit"), (990, "crit")):
            got = run("D.fsTier({totalGiB:1000,usedGiB:%d,poolUsedGiB:50000})" % used)
            self.assertEqual(got["ssdLevel"], want, used)

    def test_fleet_totals(self):
        fss = "[{id:'a',capacity:{totalGiB:4096,usedGiB:1100,poolUsedGiB:2300}},{id:'b',capacity:{totalGiB:2048,usedGiB:1800,poolUsedGiB:null}},{id:'c',capacity:{totalGiB:1024,usedGiB:900,poolUsedGiB:100}}]"
        got = run("D.fleetTier(%s)" % fss)
        self.assertEqual((got["count"], got["ssdUsedGiB"], got["ssdTotalGiB"], got["poolUsedGiB"], got["poolCount"]), (3, 3800, 7168, 2400, 2))
        self.assertEqual(got["over"], ["b", "c"])  # at or over the 85% critical line
        self.assertAlmostEqual(got["ssdPct"], 3800 / 7168, places=4)

    def test_fleet_with_no_pool_data_has_a_null_pool_and_an_empty_fleet_is_safe(self):
        got = run("D.fleetTier([{id:'a',capacity:{totalGiB:100,usedGiB:10,poolUsedGiB:null}}])")
        self.assertIsNone(got["poolUsedGiB"])
        self.assertEqual(got["poolCount"], 0)
        empty = run("D.fleetTier([])")
        self.assertEqual((empty["count"], empty["ssdPct"], empty["over"]), (0, 0, []))

    def test_pool_layer_is_the_pooled_share_of_the_volume_size_and_never_taller_than_the_liquid(self):
        """The tank fills to used/size; the pale pool layer is poolGiB/size of the same height, capped at the liquid level."""
        self.assertAlmostEqual(run("D.poolLayer({sizeGiB:200,usedGiB:100,tier:{ssdGiB:60,poolGiB:40,policy:'auto'}})"), 0.2, places=4)
        self.assertEqual(run("D.poolLayer({sizeGiB:100,usedGiB:30,tier:{ssdGiB:0,poolGiB:90,policy:'all'}})"), 0.3)  # capped at used/size
        for v in ("{sizeGiB:100,usedGiB:30}", "{sizeGiB:100,usedGiB:30,tier:null}", "{sizeGiB:0,usedGiB:0,tier:{ssdGiB:1,poolGiB:1}}",
                  "{sizeGiB:100,usedGiB:30,tier:{ssdGiB:30,poolGiB:0,policy:'none'}}", "undefined"):
            self.assertEqual(run("D.poolLayer(%s)" % v), 0, v)

    def test_a_pool_with_nothing_in_it_is_zero_not_missing(self):
        got = run("D.fsTier({totalGiB:1024,usedGiB:200,poolUsedGiB:0})")
        self.assertEqual((got["poolUsedGiB"], got["poolShare"]), (0, 0))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class FormatTest(unittest.TestCase):
    def test_sizes_keep_a_decimal_below_ten_gib_so_small_drives_do_not_read_as_zero(self):
        got = run("[0, 0.04, 0.3, 2, 2.04, 9.96, 10, 14.3, 1023.6, 1024, 2560, null, undefined].map((v) => D.fmtGiB(v))")
        self.assertEqual(got, ["0 GiB", "0 GiB", "0.3 GiB", "2 GiB", "2 GiB", "10 GiB", "10 GiB", "14 GiB", "1024 GiB", "1.0 TiB", "2.5 TiB", "—", "—"])

    def test_lun_names_sort_by_number_not_as_text(self):
        got = run("['lun10','lun2','lun0','lun1','lun9'].sort(D.byLunName)")
        self.assertEqual(got, ["lun0", "lun1", "lun2", "lun9", "lun10"])


if __name__ == "__main__":
    unittest.main()
