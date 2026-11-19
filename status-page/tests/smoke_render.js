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
for (const f of ["demo.js", "summary.js", "drives.js", "app.js"]) vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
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
      } catch (e) { failures.push(`${s.id}/${host}: ${e.stack.split("\n").slice(0, 3).join(" | ")}`); }
    }
  }
  if (failures.length) { console.log(failures.join("\n")); process.exit(1); }
  console.log(`rendered ${ctx.Demo.scenarios.length} scenarios`);
})();
