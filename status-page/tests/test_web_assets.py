"""Static checks on the web assets (stdlib unittest; no browser)."""

import os
import json
import re
import shutil
import subprocess
import unittest

WEB = os.path.join(os.path.dirname(__file__), "..", "web")


def read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ScriptsParseTest(unittest.TestCase):
    def test_every_script_is_valid_javascript(self):
        """A duplicate declaration or a stray brace stops the whole page; no browser is needed to catch it."""
        for name in ("app.js", "demo.js", "summary.js", "drives.js"):
            out = subprocess.run(["node", "--check", os.path.join(WEB, name)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, f"{name}: {out.stderr}")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class RenderSmokeTest(unittest.TestCase):
    def test_every_demo_scenario_renders_without_a_runtime_error(self):
        """Syntax checks cannot see a call to a helper that was deleted; rendering every scenario can."""
        out = subprocess.run(["node", os.path.join(os.path.dirname(__file__), "smoke_render.js")], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class HiddenViewsTest(unittest.TestCase):
    def test_id_display_rules_cannot_override_the_hidden_attribute(self):
        """#106: `#view-readiness { display: flex }` beats `main[hidden] { display: none }` (an id outranks an
        attribute selector), so the hidden view was still drawn under the DR status tab. Any element that starts
        hidden and has an id-based display rule needs its own `#id[hidden] { display: none }`."""
        html, css = read("index.html"), read("style.css")
        hidden_ids = re.findall(r'<\w+\b(?=[^>]*\bhidden\b)[^>]*\bid="([^"]+)"', html)
        self.assertIn("view-readiness", hidden_ids)  # the test must be looking at the right elements
        for hid in hidden_ids:
            sets_display = re.search(r"(?:^|\})\s*#%s\s*\{[^}]*\bdisplay\s*:" % re.escape(hid), css)
            if sets_display:
                self.assertRegex(css, r"#%s\[hidden\]\s*\{[^}]*display\s*:\s*none" % re.escape(hid),
                                 f"#{hid} sets display but has no #{hid}[hidden] override")


class StateStripTest(unittest.TestCase):
    def test_strip_is_an_accessible_status_region_and_summary_loads_before_app(self):
        html, css, js = read("index.html"), read("style.css"), read("app.js")
        self.assertRegex(html, r'id="statebar"[^>]*role="status"')
        self.assertLess(html.index("summary.js"), html.index("app.js"))
        for needle in ("Summary.stateLine", "Summary.notifications"):
            self.assertIn(needle, js)
        self.assertNotIn("kpi", js + css)  # the headline tiles were removed
        self.assertRegex(css, r"\.host\.h-crit")

    def test_the_strip_shows_no_sentence_only_numbers_and_short_labels(self):
        """The full sentence is for screen readers (aria-label), not drawn on screen."""
        js = read("app.js")
        self.assertIn("aria-label", js[js.index("function renderStateBar"):js.index("function banner")])
        self.assertNotIn("class=\"sb-text\"", js)

    def test_the_status_region_holds_the_sentence_visually_hidden_not_display_none(self):
        """#137: a live region announces its text, not its aria-label, so the sentence is a visually hidden text node;
        the bar is never display:none (hidden content is not announced) and .sr-only clips rather than hides."""
        js, css = read("app.js"), read("style.css")
        body = js[js.index("function renderStateBar"):js.index("// ----", js.index("function renderStateBar"))]
        self.assertIn('class="sr-only"', body)
        self.assertIn("esc(s.text)", body)
        self.assertIn("dataset.sig === sig", body)  # unchanged sentence: no rewrite, no re-announcement
        self.assertNotRegex(css, r"#statebar:empty\s*\{[^}]*display\s*:\s*none")
        sr = re.search(r"\.sr-only\s*\{([^}]*)\}", css)
        self.assertTrue(sr, ".sr-only is missing")
        self.assertIn("clip", sr.group(1))
        self.assertNotRegex(sr.group(1), r"display\s*:\s*none|visibility\s*:\s*hidden")


class BellPanelTest(unittest.TestCase):
    def test_outside_click_ignores_clicks_from_inside_a_re_rendered_panel(self):
        """#132: "Mark all seen" re-renders the panel, so the clicked button is detached when the click reaches the
        document; panel.contains(target) is then false and the panel closed. The event path is fixed at dispatch time."""
        js = read("app.js")
        start = js.index("bellIsOpen() && ")
        handler = js[js.rindex("document.addEventListener(\"click\"", 0, start):js.index("});", start)]
        self.assertIn("composedPath()", handler)
        self.assertNotIn(".contains(e.target)", handler)


    def test_panel_is_a_non_modal_dialog_named_notifications(self):
        """#137: the panel is a dialog (not a region), named, non-modal; Escape still hands focus back to the bell."""
        html, js = read("index.html"), read("app.js")
        tag = re.search(r'<div id="bell-panel"[^>]*>', html).group(0)
        for attr in ('role="dialog"', 'aria-label="Notifications"', 'aria-modal="false"'):
            self.assertIn(attr, tag)
        self.assertIn('e.key === "Escape" && bellIsOpen()) { bellOpen(false); $("#bell").focus(); }', js)
        self.assertIn("e.detail === 0", js)
        self.assertIn('typeof matchMedia === "function"', js)  # guarded: no matchMedia in the node smoke harness
        self.assertNotIn('behavior: "smooth"', js)  # every scroll goes through the reduced-motion check

    def test_phone_panel_height_follows_the_real_header(self):
        """#137: the header wraps taller on a phone; the panel's height uses its measured height (--hdr-h) and dvh,
        with a vh rule first for browsers without dvh."""
        css, js = read("style.css"), read("app.js")
        phone = css[css.index("@media (max-width: 600px)", css.index(".bell-panel")):]
        phone = phone[:phone.index("\n}")]
        vh = phone.index("max-height: calc(100vh - var(--hdr-h, 70px) - 16px)")
        self.assertLess(vh, phone.index("max-height: calc(100dvh - var(--hdr-h, 70px) - 16px)"))
        self.assertNotIn("100vh - 70px", css)
        self.assertIn('"--hdr-h"', js)
        self.assertIn('addEventListener("resize"', js)

    def test_deep_links_share_the_host_card_click_path(self):
        """#137: a deep link updates ?host= and reopens the host's file-system panels exactly like a host-card click,
        through one function, keeping the tab in the URL; the spot pulse has keyframes no later rule can replace."""
        js, css = read("app.js"), read("style.css")
        open_alert = js[js.index("function openAlert"):js.index("$(\"#bell\")?.addEventListener")]
        self.assertIn("selectHost(entry.key", open_alert)
        cards = js[js.index('querySelectorAll(".host").forEach'):js.index("function selectHost")]
        self.assertIn("selectHost(el.dataset.host", cards)
        body = js[js.index("function selectHost"):js.index("// ----", js.index("function selectHost"))]
        for needle in ("ui.fsCollapsed.delete(id)", "delete ui.fsOpen[id]", 'p.set("host"', "${location.hash}"):
            self.assertIn(needle, body)
        self.assertIn('data-check="${esc(c.id)}"', js)
        self.assertRegex(css, r"\.pulse\s*\{[^}]*animation\s*:\s*spotpulse")
        self.assertEqual(len(re.findall(r"@keyframes spotpulse\b", css)), 1)


class DrivePanelTest(unittest.TestCase):
    def test_the_panel_uses_the_drive_model_and_has_its_controls(self):
        html, js, css = read("index.html"), read("app.js"), read("style.css")
        self.assertLess(html.index("drives.js"), html.index("app.js"))
        for needle in ("Drives.model", "expectedDrives", 'aria-pressed="${mode === k}"', "data-pick", 'aria-label="Close drive panel"',
                       "ArrowDown", "tip.anchor", "tip.html !== full", "dpReads"):
            self.assertIn(needle, js)
        for sel in (".dt.miss.missing", ".dt.miss.pending", ".dp-over", ".seg", ".fresh.warn", "#tip.live"):
            self.assertIn(sel, css)

    def test_the_card_strip_counts_attached_against_expected(self):
        js = read("app.js")
        self.assertIn("DATA DISKS", js[js.index("function diskStrip"):js.index("function card(")])
        self.assertIn("OF ${dm.expected}", js)

    def test_prod_volumes_are_found_through_the_host_record_not_an_owner_field(self):
        """Prod volumes carry no `host` (only clones do), so the expected drives come from host.volumes."""
        js = read("app.js")
        body = js[js.index("function expectedDrives"):js.index("const driveModel")]
        self.assertIn("host.volumes", body)
        self.assertNotIn("v.host ===", body)


class TierViewTest(unittest.TestCase):
    def test_volume_popup_uses_the_drive_panel_language_and_shows_the_tier_split(self):
        js, css = read("app.js"), read("style.css")
        body = js[js.index("function volTip"):js.index("function showTip")]
        for needle in ("Drives.tier", "dpSeg(mode)", "dp-x", "tsplit", "Capacity pool", "tr.policyLabel"):
            self.assertIn(needle, body)
        self.assertNotIn("LAYERS", body)  # the paragraph is gone: the switch's tooltips explain the two measures
        for sel in (".tsplit .ssd", ".tsplit .pool", ".tleg .pol", ".tsplit.mini", ".dp-meta"):
            self.assertIn(sel, css)

    def test_both_popups_sit_beside_what_opened_them_and_take_the_pointer(self):
        js = read("app.js")
        self.assertIn("tip.src", js)
        self.assertIn('kind === "inst" || kind === "vol"', js)

    def test_file_system_shows_the_capacity_pool_only_when_it_was_reported(self):
        js = read("app.js")
        body = js[js.index("function tiersCard"):js.index("function fsTip")]
        self.assertIn("t.poolUsedGiB != null", body)
        self.assertIn("${pool ? `<div class=", body)  # the pool row is drawn only when a figure exists
        self.assertIn("No capacity pool figure was reported", js)  # the hover says so instead of showing a zero

    def test_storage_tiers_card_replaces_the_donut_and_uses_an_honest_encoding_per_tier(self):
        js, css = read("app.js"), read("style.css")
        body = js[js.index("function tiersCard"):js.index("function fsTip")]
        for needle in ("Drives.fsTier", "SSD tier", "Capacity pool", "bullet", "Drives.SSD_CRIT", "no size limit", "zoom: true", "poolUsed", 'data-tip="fs|'):
            self.assertIn(needle, body)
        self.assertNotIn("donut", js + css)  # gauges are gone
        self.assertIn("${tiersCard(f)}", js)
        for sel in (".bullet .tick", ".bullet.warn i", ".bullet.crit i", ".fleet", ".thead"):
            self.assertIn(sel, css)

    def test_file_system_hover_details_exist(self):
        js = read("app.js")
        self.assertIn('kind === "fs"', js)
        self.assertIn("function fsTip", js)

    def test_many_file_systems_show_pool_in_the_headers_the_filter_and_a_fleet_total(self):
        js = read("app.js")
        self.assertIn("fleetStrip(fss)", js)
        self.assertIn("Drives.fleetTier", js)
        self.assertIn("data-fleet-over", js)
        self.assertRegex(js, r"SSD \$\{pct\.toFixed\(0\)\}%")  # the group header names the tier it reports
        self.assertIn("pool ${gib(f.capacity.poolUsedGiB)}", js)
        self.assertIn("f.capacity?.poolUsedGiB ?? null", js)  # the filter redraws when a pool figure changes

    def test_diagram_shows_the_pool_layer_in_tanks_and_a_tier_base_under_each_file_system(self):
        js, css = read("app.js"), read("style.css")
        self.assertIn("Drives.poolLayer(v)", js)
        self.assertIn("poolFrac = 0", js)
        body = js[js.index("function tierBase"):js.index("function tank(")]
        for needle in ("Drives.fsTier", "Drives.SSD_CRIT", 'data-tip="fs|', "linearGradient", "Capacity pool", "pool ? "):
            self.assertIn(needle, body)
        self.assertNotIn("poolUsedGiB)", body.replace("t.poolUsedGiB != null", ""))  # shape only: no numbers drawn in the diagram
        self.assertIn("tierBase(fsxn, FY)", js)
        self.assertIn("640 + BASE_H", js)  # the viewBox makes room for the base
        self.assertIn("FS_GAP = 298 + BASE_H", js)
        self.assertIn('height="${616 + BASE_H + extra}"', js)  # the VPC border encloses every file system's tier base, not just some
        self.assertIn("f.capacity]", js)  # the diagram redraws when a file system's capacity changes
        for sel in ("svg .tier-pool", "svg .tb-fill.crit", "svg .tb-tick", "svg .tierbase:hover"):
            self.assertIn(sel, css)

    def test_sizes_and_lun_order_come_from_the_tested_helpers(self):
        js = read("app.js")
        self.assertIn("Drives.fmtGiB(v)", js)
        self.assertGreaterEqual(js.count("Drives.byLunName(x.name, y.name)"), 2)  # the volume popup and the volume row chips

    def test_volume_rows_say_how_much_is_in_the_pool(self):
        self.assertIn("tierRow(v)", read("app.js"))


class PathColoursTest(unittest.TestCase):
    """The path colours were checked with the dataviz palette validator (dark surface #0b1322, all pairs): blue, pink and
    orange pass every check. Red is reserved for "down" and is never a path-type colour."""

    def test_tokens_and_no_violet(self):
        css = read("style.css")
        for token, value in (("--source", "#4f8cf0"), ("--drill", "#d65db1"), ("--recovery", "#dc6d32")):
            self.assertRegex(css, r"%s\s*:\s*%s" % (re.escape(token), value))
        for name in ("style.css", "app.js", "demo.js", "index.html"):
            text = read(name).lower()
            for violet in ("a78bfa", "8b5cf6", "4c1d95", "--violet"):
                self.assertNotIn(violet, text, f"{violet} still in {name}")

    def test_path_types_differ_by_line_style_not_only_colour(self):
        css = read("style.css")
        patterns = {kind: re.search(r"svg \.path-flow\.%s\s*\{[^}]*stroke-dasharray\s*:\s*([^;}]+)" % kind, css) for kind in ("p-source", "p-drill", "p-recovery")}
        self.assertTrue(all(patterns.values()), patterns)
        self.assertEqual(len({m.group(1).strip() for m in patterns.values()}), 3)


class TypeScaleTest(unittest.TestCase):
    def rules(self):
        css = re.sub(r"/\*.*?\*/", "", read("style.css"), flags=re.S)
        return [(m.group(1).strip(), m.group(2)) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css)]

    def test_no_text_under_12px_outside_the_diagram(self):
        """Diagram (svg) text scales with the viewBox; everything else is real screen size and must stay readable."""
        small = []
        for sel, body in self.rules():
            if sel.lstrip().startswith("svg") or sel.startswith("@"):
                continue
            for m in re.finditer(r"font(?:-size)?\s*:\s*(?:[a-z0-9 ]*?\s)?(\d+(?:\.\d+)?)px", body):
                if float(m.group(1)) < 12:
                    small.append((sel, m.group(1)))
        self.assertEqual(small, [])

    def test_no_uppercase_labels(self):
        self.assertNotIn("text-transform: uppercase", read("style.css"))
        self.assertNotIn("text-transform:uppercase", read("style.css"))

    def test_headline_numbers_are_large(self):
        css = read("style.css")
        self.assertRegex(css, r"\.tile \.v\s*\{[^}]*font:\s*700 2[4-9]px")


class ReadinessAttentionTest(unittest.TestCase):
    def test_attention_list_leads_and_matrix_is_collapsible(self):
        html, js = read("index.html"), read("app.js")
        view = html[html.index('<main id="view-readiness"'):]
        self.assertLess(view.index('id="rd-attention"'), view.index('id="rd-matrix"'))  # problems first, matrix after
        self.assertRegex(view, r'<details[^>]*id="rd-all"')
        self.assertIn("Summary.attention", js)
        self.assertIn("rdAllOpen", js)  # the reader's open/closed choice survives the 10 s refresh

    def test_nothing_wrong_says_so(self):
        self.assertIn("No failed or warning checks", read("app.js"))


class ChartHoverTest(unittest.TestCase):
    def test_sparklines_have_a_text_alternative_and_hover_values(self):
        js, css = read("app.js"), read("style.css")
        for needle in ("Summary.describeSeries", 'role="img"', "mousemove", "mouseleave", "ui.hov", "class=\"xh\""):
            self.assertIn(needle, js)


class SeveralFileSystemsTest(unittest.TestCase):
    def test_assets_versioned_together(self):
        html = read("index.html")
        for name in ("style.css", "demo.js", "app.js"):
            self.assertIn(f"{name}?v=27", html)
        self.assertIn("summary.js?v=27", html)
        self.assertNotIn("?v=23", html)

    def test_filter_is_in_the_dr_status_view_and_starts_hidden(self):
        html, css = read("index.html"), read("style.css")
        status = html[html.index('<main id="view-status"'):html.index('<main id="view-readiness"')]
        self.assertIn('id="fs-filter"', status)  # inside the DR status tab, not the header
        self.assertNotIn("fs-filter", html[html.index("<header>"):html.index("</header>")])
        self.assertRegex(html, r'id="fs-filter"[^>]*\bhidden\b')
        self.assertRegex(css, r"\.fsf\[hidden\]\s*\{[^}]*display\s*:\s*none")

    def test_app_uses_the_multi_file_system_payload(self):
        js = read("app.js")
        for needle in ("fileSystems", "fsIds", "hostsByFs", "renderFsFilter", 'p.set("fs"', 'params.get("fs")',
                       "hk(h)", "volFs("):
            self.assertIn(needle, js)

    def test_tabs_are_a_bar_under_the_header(self):
        html, css, js = read("index.html"), read("style.css"), read("app.js")
        self.assertNotIn("tablist", html[html.index("<header>"):html.index("</header>")])
        self.assertIn('class="viewbar"', html)
        for needle in ('role="tablist"', 'id="tab-status"', 'id="tab-readiness"', 'aria-controls="view-status"'):
            self.assertIn(needle, html)
        self.assertIn(".viewbar", css)
        self.assertRegex(css, r'\.tabs a\[aria-selected="true"\]')
        for needle in ("ArrowRight", "tabIndex"):  # roving tabindex + arrow keys
            self.assertIn(needle, js)

    def test_many_file_systems_use_a_popover_not_a_taller_panel(self):
        css, js = read("style.css"), read("app.js")
        for needle in ("FS_INLINE_MAX", "fs-toggle", "fsf-pop", "fsq.open", "if (list) list.scrollTop"):
            self.assertIn(needle, js)
        self.assertRegex(css, r"\.fsf-pop\s*\{[^}]*position\s*:\s*absolute")

    def test_matrix_progress_label_does_not_move_the_icon(self):
        css = read("style.css")
        self.assertRegex(css, r"\.rd-pct\s*\{[^}]*position\s*:\s*absolute")  # beside the icon, not under it
        self.assertRegex(css, r"\.rd-matrix td\s*\{[^}]*vertical-align\s*:\s*middle")

    def test_multi_select_filter(self):
        css, js = read("style.css"), read("app.js")
        for needle in ("ui.fsSel", "fsOn(", "setFsSel", "needsAttention", "FS_SEARCH_MIN", "type=\"checkbox\"", "aria-pressed",
                       "dataset.sig === sig", "fs-problems", "fs-clear"):
            self.assertIn(needle, js)
        for cls in (".fsf", ".fcell", ".fsr", ".fsq", ".fsf-list"):
            self.assertIn(cls, css)
        self.assertNotIn("fs-picker", read("index.html"))

    def test_group_chip_and_panel_styles_exist(self):
        css = read("style.css")
        for cls in (".fsgroup", ".fshead", ".fspanel", ".host.ghost", ".fsdot"):
            self.assertIn(cls, css)

    def test_reduced_motion_covers_the_diagram(self):
        css = read("style.css")
        self.assertRegex(css, r"prefers-reduced-motion:\s*reduce\)\s*\{[^}]*svg \*")

    def test_faded_volume_rule_is_kept_per_panel(self):
        self.assertIn("opacity:.55", read("app.js"))


class DemoParityTest(unittest.TestCase):
    def test_demo_post_launch_alert_fires_on_the_same_statuses_as_the_collector(self):
        """#137: the collector raises the post-launch alert for a Failed or TimedOut workflow; the demo mirrors it."""
        with open(os.path.join(WEB, "..", "collector.py"), encoding="utf-8") as f:
            py = f.read()
        self.assertIn('get("status") in ("Failed", "TimedOut"):\n                alerts.append(_alert("crit", f"{i[\'instanceId\']}: post-launch failed', py)
        line = next(l for l in read("demo.js").splitlines() if '"postlaunch"' in l)
        self.assertIn('["Failed", "TimedOut"].includes(i.workflow?.status)', line)


class FleetDemoTest(unittest.TestCase):
    def test_scenario_is_listed_and_default_unchanged(self):
        js = read("demo.js")
        self.assertIn("⑦ Several file systems", js)
        self.assertIn('let cur = "steady"', js)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_fleet_payload(self):
        script = (
            "const vm=require('vm'),fs=require('fs');const w={};"
            "vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{window:w,Date,Math,console});"
            "w.Demo.set('fleet');const d=w.Demo.status();"
            "console.log(JSON.stringify({n:d.fileSystems.length,health:d.fileSystems.map(f=>f.health),"
            "keys:d.hosts.map(h=>h.key),fsIds:d.hosts.map(h=>h.fsIds.length),"
            "vols:d.volumes.every(v=>v.fsId),perFs:d.fileSystems.map(f=>d.volumes.filter(v=>v.fsId===f.id).length),states:d.hosts.map(h=>h.readiness.state),"
            "default:w.Demo.scenarios[0].id}))")
        out = subprocess.run(["node", "-e", script, os.path.join(WEB, "demo.js")], capture_output=True, text=True, check=True)
        got = json.loads(out.stdout)
        self.assertEqual(got["n"], 3)
        self.assertIn("warn", got["health"])
        self.assertEqual(len(set(got["keys"])), 4)
        self.assertIn(2, got["fsIds"])  # a host that spans two file systems
        self.assertTrue(got["vols"])
        self.assertTrue(all(n > 0 for n in got["perFs"]))  # every file system has volumes
        self.assertIn("drift", got["states"])
        self.assertIn("syncing", got["states"])
        self.assertEqual(got["default"], "steady")

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_many_file_systems_payload(self):
        script = (
            "const vm=require('vm'),fs=require('fs');const w={};"
            "vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{window:w,Date,Math,console});"
            "w.Demo.set('fleetmany');const d=w.Demo.status();"
            "console.log(JSON.stringify({n:d.fileSystems.length,ids:new Set(d.fileSystems.map(f=>f.id)).size,"
            "health:d.fileSystems.map(f=>f.health),hosts:d.hosts.length}))")
        out = subprocess.run(["node", "-e", script, os.path.join(WEB, "demo.js")], capture_output=True, text=True, check=True)
        got = json.loads(out.stdout)
        self.assertEqual(got["n"], 14)
        self.assertEqual(got["ids"], 14)
        self.assertIn("unknown", got["health"])
        self.assertEqual(got["hosts"], 4)


if __name__ == "__main__":
    unittest.main()
