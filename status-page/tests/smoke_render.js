// Renders the page against every demo scenario in node with a fake DOM, so a reference to something that no longer exists
// (a deleted helper, a renamed field) fails a test instead of leaving a blank panel in the browser.
const fs = require("fs"), path = require("path"), vm = require("vm");
const WEB = path.join(__dirname, "..", "web");
const store = {};
const el = (name) => store[name] || (store[name] = new Proxy({ innerHTML: "", textContent: "", hidden: false, dataset: {}, style: {}, className: "", classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
  addEventListener() {}, querySelectorAll: () => [], querySelector: () => el("x"), setAttribute() {}, getBoundingClientRect: () => ({}), contains: () => false, checked: false, value: "" },
  { get: (t, k) => (k in t ? t[k] : typeof k === "symbol" ? undefined : () => el("fn")), set: (t, k, v) => { t[k] = v; return true; } }));
const doc = { getElementById: (s) => el("#" + s), createElement: () => el("c"), querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {}, body: { dataset: {} }, activeElement: null, contains: () => false };
let tick = null;
const ctx = { document: doc, location: { search: "?demo=1", hash: "", pathname: "/" }, history: { replaceState() {} }, CSS: { escape: (s) => s }, URLSearchParams, Date, Math, JSON, console,
  setInterval: (fn) => { tick = fn; }, setTimeout() {}, clearTimeout() {}, fetch() {}, getSelection() {}, navigator: {}, innerWidth: 1500, innerHeight: 900, addEventListener() {} };
ctx.window = ctx; ctx.self = ctx; vm.createContext(ctx);
// keep the payload app.js rendered (wrapped before app.js loads), to check the bell against it
let last = null, fixed = null;
for (const f of ["demo.js", "summary.js", "drives.js", "app.js"]) {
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
  if (failures.length) { console.log(failures.join("\n")); process.exit(1); }
  console.log(`rendered ${ctx.Demo.scenarios.length} scenarios`);
})();
