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
            await p.tick();p.click('document','tip','vol|app01_logs');console.log(JSON.stringify(p.html('#tip')));""")
        self.assertIn("APP01 source", tip)
        self.assertNotIn("SQL01 source", tip)


if __name__ == "__main__":
    unittest.main()
