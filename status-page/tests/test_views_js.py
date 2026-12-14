"""Behaviour of the rendered page, driven through tests/fake_dom.js (node)."""
import json
import os
import re
import shutil
import subprocess
import unittest

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_dom.js")
FS = "fs-0cccccccccccccccc"
OLD, NEW = "i-0dddddddddddddddd", "i-06666666666666666"
APP = "?demo=1&scenario=svms&host=APP01"
PANEL = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "web", "panel.js"))
SQL = "?demo=1&scenario=svms&host=SQL01"
DOWN = "?demo=1&scenario=svmsdown&host=SQL01"


def page(search, body):
    """Boot the page at `search`, run `body` (JS, `p` is the page) and return what it logged."""
    script = ("const boot=require(process.argv[1]);(async()=>{const p=boot(process.argv[2]);await p.tick();" + body
              + "})().catch((e)=>{console.error(e.stack);process.exit(1)})")
    out = subprocess.run(["node", "-e", script, FAKE, search], capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def html(search, selector, before=""):
    return page(search, before + "console.log(JSON.stringify(p.html(%s)))" % json.dumps(selector))


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TwoSvmDemoTest(unittest.TestCase):
    def test_every_scenario_names_the_svm_of_everything(self):
        got = page("?demo=1", """
            const bad=[];for(const s of p.ctx.Demo.scenarios){p.ctx.Demo.set(s.id);const d=p.ctx.Demo.status();
            const fss=d.fileSystems||[d.fsxn];const names=new Set(fss.flatMap(f=>(f.svms||[]).map(x=>x.name)));
            for(const f of fss){if(!(f.svms||[]).length||f.svm!==undefined)bad.push(s.id+' fs');
              for(const l of f.lifs)if(!names.has(l.svm))bad.push(s.id+' lif');}
            for(const x of [...d.volumes,...d.hosts])if(!names.has(x.svm))bad.push(s.id+' '+(x.name||x.hostname));}
            console.log(JSON.stringify(bad));""")
        self.assertEqual(got, [])

    def test_the_two_svm_scenario_has_two_drills_one_past_ttl(self):
        got = page(APP, """const d=p.ctx.Demo.status(), now=new Date().toISOString(),
            c=d.volumes.filter(v=>v.kind==='clone'&&v.host==='APP01');
            console.log(JSON.stringify({owners:[...new Set(c.map(v=>v.owner))].sort(), past:c.some(v=>v.expiresAt<now)}));""")
        self.assertEqual(got, {"owners": sorted([OLD, NEW]), "past": True})

    def test_a_same_named_volume_of_another_svm_is_not_this_hosts(self):
        arch = html(APP, "#arch")
        self.assertEqual(arch.count('data-k="vol-app01_data"'), 1)
        self.assertIn("svm_sql", arch)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SvmIdentityViewTest(unittest.TestCase):
    def test_the_drive_panel_reads_volume_fill_from_the_hosts_svm(self):
        tip = page("?demo=1&scenario=svms&host=FILE01", """
            p.patch(d=>{d.volumes.unshift({name:'file01_share',svm:'svm_sql',kind:'prod',parent:null,sizeGiB:100,usedGiB:100,luns:[]});return d});
            await p.tick();p.click('document','tip','inst|i-0cccccccccccccccc');console.log(JSON.stringify(p.html('#tip')));""")
        self.assertIn('title="Volume 64% full"', tip)
        self.assertNotIn('title="Volume 100% full"', tip)

    def test_a_volume_popup_names_owners_of_its_own_svm_only(self):
        tip = page(APP, """
            p.patch(d=>{const h=d.hosts.find(x=>x.hostname==='SQL01'), l=h.instances[0].luns[0];
              h.instances[0].luns.push({...l,lun:'/vol/app01_logs/lun0',volume:'other'});return d});
            await p.tick();p.click('document','tip','vol|app01_logs|%s|svm_dr');console.log(JSON.stringify(p.html('#tip')));""" % FS)
        self.assertIn("APP01 source", tip)
        self.assertNotIn("SQL01 source", tip)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LaneDiagramTest(unittest.TestCase):
    def test_another_svm_is_one_line_that_opens_and_stays_open(self):
        got = page(APP, """const a=p.html('#arch'); p.click('#arch','lane','%s|svm_sql'); await p.tick(); await p.tick();
            console.log(JSON.stringify([a,p.html('#arch')]));""" % FS)
        closed, opened = got
        self.assertIn('data-lane="%s|svm_sql"' % FS, closed)
        self.assertIn('aria-expanded="false"', closed)
        self.assertNotIn('data-k="vol-sql01_data"', closed)
        self.assertIn("iSCSI 10.20.1.46", closed)
        self.assertIn('data-k="vol-sql01_data"', opened)
        self.assertIn('aria-expanded="true"', opened)
        self.assertEqual(opened.count('data-k="vol-app01_data"'), 2)  # one per SVM
        self.assertEqual(opened.count("mapped-source"), closed.count("mapped-source"))  # only the host's is mapped

    def test_enter_and_space_open_and_close_a_lane(self):
        got = page(APP, """const seen=[];for(const key of ['Enter',' ','x']){p.press('#arch','lane','%s|svm_sql',key);
            seen.push(p.html('#arch').includes('data-k="vol-sql01_data"'));}console.log(JSON.stringify(seen));""" % FS)
        self.assertEqual(got, [True, False, False])

    def test_a_node_down_reddens_its_column_and_every_port_in_it(self):
        arch = html(DOWN, "#arch")
        self.assertEqual(arch.count('class="node down"'), 1)
        self.assertEqual(arch.count('class="lif down"'), 2)  # one per SVM

    def test_session_badges_stay_clear_of_the_file_system_title(self):
        for search in (APP, DOWN):
            arch = html(search, "#arch")
            title = float(re.search(r'y="([\d.]+)" font-size="11" class="t-dim">FSx for NetApp ONTAP', arch).group(1))
            bottoms = [float(y) + 13 for y in re.findall(r'<g class="pcount[^>]*><title>[^<]*</title>\s*<rect x="[\d.]+" y="([\d.]+)"', arch)]
            self.assertTrue(bottoms)
            self.assertLessEqual(max(bottoms), title - 9, search)  # 9: the height of the title's letters

    def test_two_cards_in_one_az_move_its_name_out_of_their_way(self):
        arch = html(APP, "#arch")  # two drills in AZ-B, one source in AZ-A
        self.assertIn('y="66" text-anchor="end">ap-southeast-1b</text>', arch)
        self.assertIn('y="82">ap-southeast-1a</text>', arch)

    def test_an_open_lane_still_writes_its_problems(self):
        arch = html(DOWN, "#arch")
        self.assertEqual(arch.count(">1 endpoint down<"), 2)  # the host's open lane and the other, closed one

    def test_an_unread_svm_says_so_on_its_lane(self):
        arch = html(APP, "#arch", "p.patch(d=>{d.fsxn.svms[1].readFailed=true;d.volumes=d.volumes.filter(v=>v.svm!=='svm_sql');return d});await p.tick();")
        self.assertIn("could not be read", arch)

    def test_many_volumes_wrap_instead_of_overlapping(self):
        arch = html(APP, "#arch", """p.patch(d=>{const v=d.volumes.find(x=>x.svm==='svm_sql'&&x.kind==='prod');
            for(let i=0;i<12;i++)d.volumes.push({...v,name:'extra_'+i});return d});
            await p.tick();p.click('#arch','lane','%s|svm_sql');""" % FS)
        spots = re.findall(r'<text x="([\d.]+)" y="([\d.]+)" font-size="10" text-anchor="middle">extra_\d+</text>', arch)
        self.assertEqual(len(spots), 12)
        for i, (x, y) in enumerate(spots):
            for x2, y2 in spots[i + 1:]:
                self.assertTrue(abs(float(x) - float(x2)) >= 90 or abs(float(y) - float(y2)) >= 100, (x, y, x2, y2))

    def test_a_rows_clones_clear_the_row_below(self):
        arch = html(APP, "#arch", """p.patch(d=>{const v=d.volumes.find(x=>x.svm==='svm_sql'&&x.kind==='prod');
            const luns=[{lun:'/vol/x/lun0',name:'lun0',sizeGiB:1,usedGiB:0}];
            for(let i=0;i<12;i++){d.volumes.push({...v,name:'extra_'+i,luns});
              d.volumes.push({...v,name:'extra_'+i+'_drl_abcdef',kind:'clone',parent:'extra_'+i,luns})}return d});
            await p.tick();p.click('#arch','lane','%s|svm_sql');""" % FS)
        rows, boxes = {}, []
        for chunk in arch.split('<g data-k="')[1:]:
            name = re.match(r'vol-([^"]+)"', chunk)
            if not name:
                continue
            tank = re.search(r'<ellipse class="vol [^"]*" cx="([\d.]+)" cy="([\d.]+)" rx="([\d.]+)" ry="([\d.]+)"', chunk)
            cx, cy, rx, ry = map(float, tank.groups())
            mine = [(cx - rx, cy - ry, cx + rx, cy + 34)]
            for x, y, w in re.findall(r'<rect class="lunbadge [^"]*" x="([\d.]+)" y="([\d.]+)" width="(\d+)"', chunk):
                mine.append((float(x), float(y), float(x) + float(w), float(y) + 13))
            for x, y, size, text in re.findall(r'<text x="([\d.]+)" y="([\d.]+)" font-size="(10|9)" text-anchor="middle"(?: class="t-dim")?>([^<]*)</text>', chunk):
                half, x, y, size = len(text) * float(size) * 0.3, float(x), float(y), float(size)
                mine.append((x - half, y - 0.8 * size, x + half, y + 0.2 * size))
            prod = re.fullmatch(r"extra_(\d+)(_drl_abcdef)?", name[1])
            if prod:
                if not prod[2]:
                    rows[prod[1]] = cy
                boxes += [(prod[1], name[1], box) for box in mine]
        self.assertGreater(len(set(rows.values())), 1)  # they did wrap
        for i, (a, na, (x1, y1, x2, y2)) in enumerate(boxes):
            for b, nb, (u1, v1, u2, v2) in boxes[i + 1:]:
                if rows[a] != rows[b]:  # neighbours in one row crowd each other with or without rows below
                    self.assertFalse(x1 < u2 and u1 < x2 and y1 < v2 and v1 < y2, (na, nb))

    def test_many_hosts_needing_attention_stay_inside_their_lane(self):
        got = html(APP, "#arch", """p.patch(d=>{const h=d.hosts.find(x=>x.hostname==='APP01');
            for(let i=0;i<12;i++)d.hosts.push({...h,hostname:'WEB'+i,key:'WEB'+i,health:'warn',instances:[],volumes:[]});
            d.hosts.push({...h,hostname:'AVERYLONGHOSTNAMEINDEED',key:'long',svm:'svm_sql',health:'warn',instances:[],volumes:[]});return d});await p.tick();""")
        top, height = map(float, re.search(r'<rect class="lane mine [^"]*" x="[\d.]+" y="([\d.]+)" width="[\d.]+" height="([\d.]+)"', got).groups())
        lines = [float(y) for y in re.findall(r'<text x="70" y="([\d.]+)" font-size="8.5" class="lp-\w+">', got)]
        self.assertTrue(lines)
        self.assertLess(max(lines), top + height)
        self.assertRegex(got, r"<title>Need attention: [^<]*WEB11[^<]*</title>")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class CloneStackTest(unittest.TestCase):
    def test_two_clones_of_one_volume_are_one_tank_with_a_count(self):
        arch = html(APP, "#arch")
        self.assertEqual(arch.count('data-tip="stack|%s|svm_dr|app01_data"' % FS), 1)
        self.assertIn("×2", arch)
        self.assertIn('class="xn past"', arch)

    def test_the_count_badge_does_not_cover_a_volume_label(self):
        arch = html(APP, "#arch")
        labels = re.findall(r'<text x="([\d.]+)" y="([\d.]+)" font-size="9" text-anchor="middle" class="t-dim">([^<]+)</text>', arch)
        badges = re.findall(r'<g class="xn[^>]*><rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"', arch)
        self.assertTrue(labels and badges)
        for bx, by, bw, bh in [tuple(map(float, b)) for b in badges]:
            for lx, ly, text in labels:
                half = len(text) * 2.7  # 9px monospace
                apart = bx >= float(lx) + half or bx + bw <= float(lx) - half or by >= float(ly) + 2 or by + bh <= float(ly) - 7
                self.assertTrue(apart, (bx, by, lx, ly, text))

    def test_a_single_clone_keeps_its_own_popup(self):
        arch = html(SQL, "#arch")
        self.assertIn('data-tip="vol|drl_0eeeeeeeeeeeeeeee_sql01_data|%s|svm_sql"' % FS, arch)
        self.assertNotIn('data-tip="stack|', arch)

    def test_the_stack_popup_lists_each_drill(self):
        tip = html(APP, "#tip", "p.click('document','tip','stack|%s|svm_dr|app01_data');" % FS)
        for needle in ("#1", "#2", "past TTL"):
            self.assertIn(needle, tip)

    def test_a_volume_popup_opens_the_right_svms_volume(self):
        tip = html(APP, "#tip", "p.click('document','tip','vol|app01_data|%s|svm_sql');" % FS)
        self.assertIn("12 GiB of 100 GiB", tip)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class EndpointTableTest(unittest.TestCase):
    def test_marks_the_hosts_svm_and_the_down_cells(self):
        panel = html(DOWN, "#storage")
        self.assertRegex(panel, r'<tr class="sel"><th[^>]*>svm_sql')
        self.assertIn(">svm_dr<", panel)
        self.assertEqual(panel.count('<td class="down"'), 2)
        self.assertIn("10.20.2.88 down", panel)  # said in words, not by colour alone

    def test_an_unread_svm_says_so(self):
        panel = html(APP, "#storage", "p.patch(d=>{d.fsxn.svms[1].readFailed=true;d.fsxn.lifs=d.fsxn.lifs.slice(0,2);return d});await p.tick();")
        self.assertRegex(panel, r"svm_sql</th><td[^>]*>could not be read")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SidePanelTest(unittest.TestCase):
    def test_one_line_per_production_volume(self):
        panel = html(APP, "#storage")
        self.assertEqual(panel.count('class="vline"'), 8)
        self.assertIn("+2 clones", panel)
        self.assertIn("past TTL", panel)
        self.assertNotIn("lchip", panel)

    def test_choosing_another_hosts_volume_opens_it_in_the_panel(self):
        panel = html(APP, "#drills", "p.click('#storage','open-vol','%s|svm_sql|sql01_data');await p.tick();" % FS)
        self.assertRegex(panel, r'data-scope="all" aria-pressed="true"')
        self.assertRegex(panel, r'<details class="htable" data-host="SQL01" open')

    def test_a_same_named_volume_of_another_svm_is_dimmed(self):
        panel = html(APP, "#storage")
        self.assertIn('data-open-vol="%s|svm_sql|app01_data" style="opacity:.55"' % FS, panel)
        self.assertIn('data-open-vol="%s|svm_dr|app01_data" style=""' % FS, panel)

    def test_a_poll_keeps_the_keyboard_on_a_volume_line(self):
        got = page(APP, """const s=p.el('#storage');let focused=null;s.contains=()=>true;s.querySelector=(q)=>({focus:()=>{focused=q}});
            p.ctx.document.activeElement={dataset:{focus:'vol:%s|svm_dr|app01_data'}};await p.tick();
            console.log(JSON.stringify([focused,p.html('#storage')]));""" % FS)
        self.assertEqual(got[0], '[data-focus="vol:%s|svm_dr|app01_data"]' % FS)
        self.assertIn('data-focus="vol:%s|svm_dr|app01_data"' % FS, got[1])

    def test_a_clone_whose_volume_is_gone_keeps_its_line(self):
        panel = html(APP, "#storage", "p.patch(d=>{d.volumes=d.volumes.filter(v=>!(v.name==='sql01_log'&&v.kind!=='clone'));return d});await p.tick();")
        self.assertIn('data-open-vol="%s|svm_sql|sql01_log"' % FS, panel)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class DrillPanelTest(unittest.TestCase):
    def test_opens_on_the_selected_host(self):
        panel = html(APP, "#drills")
        for needle in ("Production", 'data-drill="%s"' % OLD, 'data-drill="%s"' % NEW, "past TTL", "ONTAP used"):
            self.assertIn(needle, panel)
        self.assertNotIn("sql01_data", panel)

    def test_picking_another_host_brings_the_panel_back_to_its_file_system(self):
        got = page("?demo=1&scenario=fleet", """
            p.patch(d=>{const b=d.fileSystems[1];d.volumes.push({name:'orphan',svm:b.svms[0].name,fsId:b.id,kind:'prod',luns:[],sizeGiB:1,usedGiB:0});return d});
            await p.tick();
            const d=p.last, a=d.fileSystems[0], b=d.fileSystems[1], host=d.hosts.find(h=>(h.fsIds||[a.id]).join()===a.id);
            p.click('#storage','open-vol',`${b.id}|${b.svms[0].name}|orphan`);await p.tick();
            const before=p.html('#drills').includes('orphan');
            // picking a host, here from a bell entry, which goes through the same selection as its card
            p.el('#bell-panel')._l.click.forEach(fn=>fn({target:{closest:()=>({dataset:{setup:host.key||host.hostname},getAttribute:()=>null})},stopPropagation(){},preventDefault(){}}));
            await p.tick();
            console.log(JSON.stringify([before,p.html('#drills').includes('orphan')]));""")
        self.assertEqual(got, [True, False])

    def test_all_on_this_file_system(self):
        panel = html(APP, "#drills", "p.click('#drills','scope','all');await p.tick();")
        for needle in ("sql01_data", "Other volumes", "not cloned", 'data-vol="%s|svm_sql|app01_data"' % FS):
            self.assertIn(needle, panel)

    def test_a_group_the_reader_opened_stays_open_over_a_poll(self):
        panel = html(APP, "#drills", "p.click('#drills','scope','all');await p.tick();"
                                     "p.click('#drills','host-toggle','SQL01');await p.tick();await p.tick();")
        self.assertRegex(panel, r'<details class="htable" data-host="SQL01" open')

    def test_an_unread_svm_says_so(self):
        panel = html(APP, "#drills", "p.patch(d=>{d.fsxn.svms[1].readFailed=true;d.volumes=d.volumes.filter(v=>v.svm!=='svm_sql');return d});"
                                     "p.click('#drills','scope','all');await p.tick();")
        self.assertIn("svm_sql could not be read", panel)

    def test_a_long_lun_list_is_a_strip_until_it_is_expanded(self):
        search = "?demo=1&scenario=steady&host=FILE01"
        before = html(search, "#drills")
        self.assertIn('class="strip"', before)
        self.assertNotIn('class="lr"', before)
        key = "FILE01|%s|svm_dr|file01_share" % FS
        self.assertIn('data-expand="%s" aria-expanded="false"' % key, before)
        after = html(search, "#drills", "p.click('#drills','expand','%s');await p.tick();" % key)
        self.assertIn('data-expand="%s" aria-expanded="true"' % key, after)
        self.assertEqual(after.count('class="lr"'), 11)

    def test_a_repaint_keeps_sideways_scroll_and_focus(self):
        script = """const P=require(process.argv[1]);let boxes=[{dataset:{scroll:'APP01'},scrollLeft:120}],focused=null;
          const root={querySelectorAll:()=>boxes,contains:()=>true,querySelector:(s)=>({focus:()=>{focused=s}})};
          P.keepPlace(root,()=>{boxes=[{dataset:{scroll:'APP01'},scrollLeft:0}]},{dataset:{focus:'drill:x'}});
          console.log(JSON.stringify([boxes[0].scrollLeft,focused]))"""
        out = subprocess.run(["node", "-e", script, PANEL], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), [120, '[data-focus="drill:x"]'])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TimelineViewTest(unittest.TestCase):
    def test_no_drills_is_one_line(self):
        self.assertIn("No drills running", html("?demo=1&scenario=steady", "#drills"))

    def test_selecting_a_drill_marks_it_in_both_views_and_escape_clears(self):
        got = page(APP, """p.click('#drills','drill','%s');await p.tick();const a=p.html('#drills');
            p.key('Escape');await p.tick();console.log(JSON.stringify([a,p.html('#drills')]));""" % OLD)
        picked, cleared = got
        self.assertIn("past TTL, still there", picked)
        self.assertRegex(picked, r'class="tl-drill past sel"[^>]*data-drill="%s"' % OLD)
        self.assertRegex(picked, r'<th class="dr sel"')
        self.assertNotRegex(cleared, r'class="(tl-drill past|tl-drill|dr) sel"')

    def test_missing_times_never_print_nan(self):
        got = page(APP, """p.patch(d=>{d.volumes.forEach(v=>{if(v.kind==='clone'){v.createdAt=null;v.expiresAt=null}});return d});
            await p.tick();console.log(JSON.stringify([p.html('#drills'),p.html('#arch'),p.html('#storage')]));""")
        for part in got:
            self.assertNotIn("NaN", part)

    def test_the_past_ttl_note_cannot_run_past_its_track(self):
        self.assertRegex(html(APP, "#drills"), r'class="tl-note" style="left:min\([\d.]+%, calc\(100% - \d+ch\)\)"')  # a narrow page cut it off

    def test_timeline_rows_are_not_host_cards(self):
        got = html(APP, "#drills", "p.click('#drills','scope','all');await p.tick();")
        self.assertNotRegex(got, r'class="([^"]* )?host( [^"]*)?"')  # app.js makes every .host a selectable host card

    def test_a_table_holding_the_selected_drill_opens(self):
        got = html(APP, "#drills", "p.click('#drills','scope','all');await p.tick();"
                                   "p.click('#drills','drill','i-0eeeeeeeeeeeeeeee');await p.tick();")
        self.assertRegex(got, r'<details class="htable" data-host="SQL01" open')


if __name__ == "__main__":
    unittest.main()
