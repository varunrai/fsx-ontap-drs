// Renders the page against every demo scenario in node with a fake DOM, so a reference to something that no longer exists
// (a deleted helper, a renamed field) fails a test instead of leaving a blank panel in the browser.
const fs = require("fs"), path = require("path"), vm = require("vm");
const WEB = path.join(__dirname, "..", "web");
const store = {};
// each element keeps its classes and listeners, so a test can dispatch a click to a handler and see what it marked
const classes = () => { const s = new Set(); return { add: (c) => s.add(c), remove: (c) => s.delete(c), toggle() {}, contains: (c) => s.has(c) }; };
function listen(type, fn) { (this._l[type] || (this._l[type] = [])).push(fn); }
const el = (name) => store[name] || (store[name] = new Proxy({ innerHTML: "", textContent: "", hidden: false, dataset: {}, style: {}, className: "", classList: classes(), _l: {},
  addEventListener: listen, querySelectorAll: () => [], querySelector: () => el("x"), setAttribute() {}, getBoundingClientRect: () => ({}), contains: () => false, checked: false, value: "" },
  { get: (t, k) => (k in t ? t[k] : typeof k === "symbol" ? undefined : () => el("fn")), set: (t, k, v) => { t[k] = v; return true; } }));
const doc = { getElementById: (s) => el("#" + s), createElement: () => el("c"), querySelector: (s) => el(s), querySelectorAll: () => [], _l: {}, addEventListener: listen, body: { dataset: {} }, activeElement: null, contains: () => false };
const urls = [], rootProps = {};
doc.documentElement = { style: { setProperty: (k, v) => { rootProps[k] = v; } } };
let tick = null;
const ctx = { document: doc, location: { search: "?demo=1", hash: "", pathname: "/" }, history: { replaceState: (st, t, url) => urls.push(url) }, CSS: { escape: (s) => s }, URLSearchParams, Date, Math, JSON, console,
  setInterval: (fn) => { tick = fn; }, setTimeout() {}, clearTimeout() {}, fetch() {}, getSelection() {}, navigator: {}, innerWidth: 1500, innerHeight: 900, _l: {}, addEventListener: listen };
ctx.window = ctx; ctx.self = ctx; vm.createContext(ctx);
// keep the payload app.js rendered (wrapped before app.js loads), to check the bell against it
let last = null, fixed = null;
for (const f of ["demo.js", "summary.js", "drives.js", "diagram.js", "app.js"]) {
  vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
  if (f === "demo.js") { const status = ctx.Demo.status; ctx.Demo.status = () => (last = fixed ? fixed() : status()); }
}
(async () => {
  const failures = [];
  for (const s of ctx.Demo.scenarios) {
    for (const host of ["APP01", "SQL01", "FILE01"]) {
      try {
        ctx.Demo.set(s.id);
        ctx.location.search = `?demo=1&host=${host}`;
        await tick();
        if (!store["#storage"] || !store["#storage"].innerHTML.length) failures.push(`${s.id}/${host}: the storage panel is empty`);
        if (!store["#arch"] || !store["#arch"].innerHTML.length) failures.push(`${s.id}/${host}: the diagram is empty`);
        const alerts = (last.hosts || []).reduce((n, h) => n + (h.alerts || []).length, 0);
        const panel = (store["#bell-panel"] || {}).innerHTML || "";
        if (alerts && !panel.length) failures.push(`${s.id}/${host}: the bell panel is empty with ${alerts} alerts`);
        if (!alerts && !panel.includes("Nothing needs attention")) failures.push(`${s.id}/${host}: the healthy bell panel does not say so`);
        const count = (store["#bell-count"] || {}).textContent;
        if (String(count) !== String(alerts)) failures.push(`${s.id}/${host}: the bell count is ${JSON.stringify(count)}, expected ${alerts}`);
        const sentence = ctx.Summary.stateLine(last).text, bar = (store["#statebar"] || {}).innerHTML;
        if (bar !== `<span class="sr-only">${sentence}</span>`) failures.push(`${s.id}/${host}: the status region holds ${JSON.stringify(bar)}, not the state sentence`);
        const notes = ctx.Summary.notifications(last, []);
        for (const it of notes.items.flatMap((i) => (i.type === "group" ? i.members : [i]))) {
          if (!it.target) throw new Error(`${it.id} has no target`);
        }
      } catch (e) { failures.push(`${s.id}/${host}: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
    }
  }
  // #132: the bell panel is only rebuilt when its markup changes (a rebuild mid-click loses the click). Two polls whose
  // replication lag differs by seconds within the same minute must give the same markup; across a minute it changes.
  try {
    ctx.Demo.set("incident");
    fixed = null;
    await tick();
    const base = JSON.stringify(last);
    const panelWith = async (sec) => {
      fixed = () => {
        const d = JSON.parse(base);
        const h = d.hosts.find((x) => (x.alerts || []).some((a) => a.kind === "lag"));
        h.replication.lagSeconds = sec;
        h.alerts.find((a) => a.kind === "lag").text = `replication lag ${sec}s`;
        return d;
      };
      await tick();
      return store["#bell-panel"].innerHTML;
    };
    const p500 = await panelWith(500), p520 = await panelWith(520), p440 = await panelWith(440);
    if (!p500.includes("replication lag ~8m")) failures.push("bell: lag 500s is not shown as ~8m");
    if (p500 !== p520) failures.push("bell: panel markup changed between lag 500s and 520s (same minute)");
    if (p500 === p440) failures.push("bell: panel markup did not change between lag 500s and 440s (different minutes)");
    fixed = null;
  } catch (e) { failures.push(`bell stability: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  // #137: the status region (role=status, aria-live) holds the state sentence as text, and is only rewritten when the
  // sentence changes: a rewrite with the same words is announced again by some screen readers on every poll.
  try {
    ctx.Demo.set("incident");
    fixed = null;
    await tick();
    const base = JSON.stringify(last);
    fixed = () => JSON.parse(base);
    await tick();
    const bar = store["#statebar"], first = bar.innerHTML;
    if (first !== `<span class="sr-only">${ctx.Summary.stateLine(JSON.parse(base)).text}</span>`) failures.push(`status region: ${JSON.stringify(first)} is not the sentence`);
    bar.innerHTML = "UNTOUCHED";  // a second poll with the same state must not write the region at all
    await tick();
    if (bar.innerHTML !== "UNTOUCHED") failures.push("status region: rewritten on a poll whose sentence did not change");
    bar.innerHTML = first;
    fixed = () => { const d = JSON.parse(base); d.hosts.forEach((h) => { h.health = "ok"; h.state = "protected"; h.readiness = { state: "ready", checks: [] }; h.alerts = []; }); return d; };
    await tick();
    const healthy = ctx.Summary.stateLine(last).text;
    if (bar.innerHTML !== `<span class="sr-only">${healthy}</span>` || healthy === ctx.Summary.stateLine(JSON.parse(base)).text) failures.push(`status region: did not follow a changed sentence (${JSON.stringify(bar.innerHTML)})`);
    fixed = null;
  } catch (e) { failures.push(`status region: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  // #137: a deep link from the bell behaves like a host-card click (?host= updated, the tab kept in the URL) and pulses the
  // exact spot when there is one: the instance in the diagram, the check row in the readiness detail.
  try {
    const clickNote = (id) => store["#bell-panel"]._l.click.forEach((fn) => fn({ target: { closest: () => ({ dataset: { nid: id }, getAttribute: () => null }) } }));
    const pulsed = (sel) => store[sel] && store[sel].classList.contains("pulse");
    const noteOf = (kind, ref) => ctx.Summary.notifications(last, []).items.flatMap((i) => (i.type === "group" ? i.members : [i])).find((a) => a.kind === kind && (ref === undefined || a.ref === ref));
    ctx.location.hash = "";
    ctx.Demo.set("incident");
    fixed = null;
    await tick();
    const mp = noteOf("mpio", "i-0eeeeeeeeeeeeeeee");
    // two MPIO rows on SQL01 (production and drill instance) say which instance each is about
    const sqlRows = store["#bell-panel"].innerHTML.split('class="bn-item').filter((r) => r.includes("<b>SQL01</b> MPIO"));
    if (sqlRows.length !== 2 || !sqlRows.some((r) => r.includes('<span class="bn-role">(drill)</span>')) || !sqlRows.some((r) => r.includes('<span class="bn-role">(source)</span>')))
      failures.push(`bell: SQL01's two MPIO rows do not name their instance roles (${sqlRows.length} rows)`);
    clickNote(mp.id);
    const u1 = urls[urls.length - 1] || "";
    if (!/[?&]host=SQL01(&|#|$)/.test(u1)) failures.push(`deep link (mpio): the URL ${JSON.stringify(u1)} does not select SQL01`);
    if (!pulsed('#arch [data-k="inst-i-0eeeeeeeeeeeeeeee"]')) failures.push("deep link (mpio): the drill instance in the diagram was not pulsed");
    let scrolled = null;
    el("#flow").scrollIntoView = (o) => { scrolled = o; };
    clickNote(noteOf("lag").id);
    if (!pulsed("#flow")) failures.push("deep link (lag): the replication panel was not pulsed");
    if (!scrolled || scrolled.behavior !== "smooth") failures.push(`deep link: scrolled ${JSON.stringify(scrolled)} without reduced motion, expected smooth`);
    ctx.matchMedia = (q) => ({ matches: q === "(prefers-reduced-motion: reduce)" });
    clickNote(noteOf("lag").id);
    if (!scrolled || scrolled.behavior !== "auto") failures.push(`deep link: scrolled ${JSON.stringify(scrolled)} under reduced motion, expected auto`);
    delete ctx.matchMedia;
    // #137: the bell opened from the keyboard (a click with detail 0) moves focus into the panel; a mouse click does not
    let focused = 0;
    el("x").focus = () => { focused++; };
    const bellClick = (detail) => store["#bell"]._l.click.forEach((fn) => fn({ detail, stopPropagation() {} }));
    store["#bell-panel"].hidden = true;
    bellClick(1);
    if (store["#bell-panel"].hidden || focused) failures.push(`bell: a mouse click did not open the panel or moved focus (${focused})`);
    bellClick(1);
    bellClick(0);
    if (store["#bell-panel"].hidden || focused !== 1) failures.push(`bell: opening from the keyboard did not move focus into the panel (${focused})`);
    store["#bell-panel"].hidden = true;
    ctx.Demo.set("fleet");
    await tick();
    const rd = noteOf("readiness", "launchTemplate");
    clickNote(rd.id);
    const u2 = urls[urls.length - 1] || "";
    if (ctx.location.hash !== "#readiness") failures.push(`deep link (readiness): the hash is ${JSON.stringify(ctx.location.hash)}`);
    if (!u2.includes(`host=${encodeURIComponent(rd.key)}`) || !u2.endsWith("#readiness")) failures.push(`deep link (readiness): the URL ${JSON.stringify(u2)} lost the host or the tab`);
    if (!pulsed('#rd-detail [data-check="launchTemplate"]')) failures.push("deep link (readiness): the check row was not pulsed");
    ctx.location.hash = "";
  } catch (e) { failures.push(`deep links: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  // #137: on a phone the panel's height comes from the real header height (it wraps taller), kept in --hdr-h
  try {
    if (rootProps["--hdr-h"] !== undefined) failures.push(`header height: set to ${rootProps["--hdr-h"]} from a header with no size`);
    el("header").getBoundingClientRect = () => ({ height: 96.4 });
    await tick();
    if (rootProps["--hdr-h"] !== "96px") failures.push(`header height: --hdr-h is ${JSON.stringify(rootProps["--hdr-h"])}, expected "96px"`);
    el("header").getBoundingClientRect = () => ({ height: 131 });
    (ctx._l.resize || []).forEach((fn) => fn({}));
    if (rootProps["--hdr-h"] !== "131px") failures.push(`header height: a resize left --hdr-h at ${JSON.stringify(rootProps["--hdr-h"])}`);
  } catch (e) { failures.push(`header height: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  // #328: behaviour these checks read from the rendered page (they were substring checks of app.js)
  const toView = (h) => { ctx.location.hash = h; (ctx._l.hashchange || []).forEach((fn) => fn({})); };
  try {
    // the readiness view: a healthy fleet says so; problems list their hosts and open the full matrix, and the reader's
    // open/closed choice survives the next poll
    toView("#readiness");
    ctx.Demo.set("fleet");
    fixed = null;
    await tick();
    const att = store["#rd-attention"].innerHTML, items = ctx.Summary.attention((last.hosts || []).filter((h) => h.readiness));
    if (!items.length) failures.push("readiness: the fleet scenario has nothing that needs attention");
    for (const it of items) if (!att.includes(`data-rd-host="${it.key}"`)) failures.push(`readiness: ${it.key} is not listed under attention`);
    if (store["#rd-all"].open !== true) failures.push("readiness: the matrix does not start open while something needs attention");
    const toggle = (open) => (store["#rd-all"]._l.toggle || []).forEach((fn) => fn({ target: { open } }));
    toggle(true);  // a browser fires toggle for the page's own open, too
    store["#rd-all"].open = false;
    toggle(false);  // the reader closes it
    await tick();
    if (store["#rd-all"].open !== false) failures.push("readiness: the reader's closed matrix reopened on the next poll");
    const base = JSON.stringify(last);
    fixed = () => { const d = JSON.parse(base); d.hosts.forEach((h) => { h.readiness = { state: "ready", checks: [] }; }); return d; };
    await tick();
    const n = JSON.parse(base).hosts.length;
    if (!store["#rd-attention"].innerHTML.includes(`No failed or warning checks across ${n} host`))
      failures.push(`readiness: a healthy fleet does not say so (${JSON.stringify(store["#rd-attention"].innerHTML.slice(0, 120))})`);
    fixed = null;
    toView("");
  } catch (e) { failures.push(`readiness view: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); toView(""); }
  try {
    // the file-system filter appears only with several file systems
    ctx.Demo.set("steady");
    await tick();
    if (store["#fs-filter"].hidden !== true) failures.push("filter: shown with one file system");
    ctx.Demo.set("fleet");
    await tick();
    const nfs = (last.fileSystems || []).length, f = store["#fs-filter"];
    if (nfs < 2 || f.hidden !== false) failures.push(`filter: hidden with ${nfs} file systems`);
    // every sparkline of the storage panel is an image with a text alternative that names what it shows
    const sparks = (store["#storage"].innerHTML.match(/<svg[^>]*data-spark="[^"]*"[^>]*>/g) || []);
    if (!sparks.length) failures.push("sparklines: none rendered in the storage panel");
    for (const s of sparks) if (!/role="img"/.test(s) || !/aria-label="[^"]{8,}"/.test(s)) failures.push(`sparklines: no text alternative in ${s.slice(0, 80)}`);
  } catch (e) { failures.push(`filter and sparklines: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  try {
    // a drill instance missing one of its drives says how many it has of how many it should have: the incident's SQL01
    // drill has 3 of its 4; its bell entry selects SQL01, as a host-card click would
    ctx.Demo.set("incident");
    fixed = null;
    await tick();
    const drill = ((last.hosts || []).find((h) => h.hostname === "SQL01").instances || []).find((i) => i.role === "drill");
    const note = ctx.Summary.notifications(last, []).items.flatMap((i) => (i.type === "group" ? i.members : [i]))
      .find((x) => x.kind === "mpio" && x.ref === drill.instanceId);
    store["#bell-panel"]._l.click.forEach((fn) => fn({ target: { closest: () => ({ dataset: { nid: note.id }, getAttribute: () => null }) } }));
    await tick();
    const strip = (store["#arch"].innerHTML.match(/\d+ OF \d+ DATA DISKS/) || [""])[0];
    if (strip !== `${drill.luns.length} OF 4 DATA DISKS`)
      failures.push(`disk strip: SQL01's drill with ${drill.luns.length} of 4 drives shows ${JSON.stringify(strip)}`);
  } catch (e) { failures.push(`disk strip: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  // a failed-over host's card says so once: the readiness pill would only repeat the DR state pill (the readiness view,
  // which has no DR state pill, keeps it)
  try {
    ctx.Demo.set("incident");
    fixed = null;
    await tick();
    const base = JSON.stringify(last);
    for (const state of ["recovered", "failback"]) {
      fixed = () => { const d = JSON.parse(base); d.hosts.forEach((h) => { h.state = state; h.readiness = { state: "failed-over", checks: [] }; }); return d; };
      await tick();
      const cards = store["#host-list"].innerHTML;
      if (!cards.includes(`chip st-${state}`)) failures.push(`host card (${state}): the DR state pill is missing`);
      if (cards.includes("rd-failed-over")) failures.push(`host card (${state}): a second "failed over" pill repeats the DR state`);
    }
    fixed = null;
  } catch (e) { failures.push(`host card pills: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
  if (failures.length) { console.log(failures.join("\n")); process.exit(1); }
  console.log(`rendered ${ctx.Demo.scenarios.length} scenarios`);
})();
