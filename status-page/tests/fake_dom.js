// Boots the real page in node with a fake DOM: the web assets run in a vm context and every element keeps its markup,
// classes and listeners, so a test can read what was drawn and dispatch events to the page's own handlers.
// boot(search) returns the page; search is the URL query, for example "?demo=1&scenario=svms&host=APP01".
const fs = require("fs"), path = require("path"), vm = require("vm");
const WEB = path.join(__dirname, "..", "web");
// in load order, as index.html has them
const ASSETS = ["demo.js", "summary.js", "drives.js", "topology.js", "diagram.js", "panel.js", "app.js"];
const camel = (s) => s.replace(/-(\w)/g, (m, c) => c.toUpperCase());

module.exports = function boot(search = "?demo=1") {
  const store = {};
  const classes = () => { const s = new Set(); return { add: (c) => s.add(c), remove: (c) => s.delete(c), toggle() {}, contains: (c) => s.has(c) }; };
  function listen(type, fn) { (this._l[type] || (this._l[type] = [])).push(fn); }
  const el = (name) => store[name] || (store[name] = new Proxy({ innerHTML: "", textContent: "", hidden: false, dataset: {}, style: {}, className: "", classList: classes(), _l: {},
    addEventListener: listen, querySelectorAll: () => [], querySelector: () => el("x"), setAttribute() {}, getBoundingClientRect: () => ({}), contains: () => false, checked: false, value: "" },
    { get: (t, k) => (k in t ? t[k] : typeof k === "symbol" ? undefined : () => el("fn")), set: (t, k, v) => { t[k] = v; return true; } }));
  const doc = { getElementById: (s) => el("#" + s), createElement: () => el("c"), querySelector: (s) => el(s), querySelectorAll: () => [], _l: {}, addEventListener: listen, body: { dataset: {} }, activeElement: null, contains: () => false };
  const urls = [], rootProps = {};
  doc.documentElement = { style: { setProperty: (k, v) => { rootProps[k] = v; } } };
  let poll = null;
  const ctx = { document: doc, location: { search, hash: "", pathname: "/" }, history: { replaceState: (st, t, url) => urls.push(url) }, CSS: { escape: (s) => s }, URLSearchParams, Date, Math, JSON, console,
    setInterval: (fn) => { poll = fn; }, setTimeout() {}, clearTimeout() {}, fetch() {}, getSelection() {}, navigator: {}, innerWidth: 1500, innerHeight: 900, _l: {}, addEventListener: listen };
  ctx.window = ctx; ctx.self = ctx; vm.createContext(ctx);
  // keep the payload app.js rendered (wrapped before app.js loads), so a test can check what was drawn against it
  let last = null, fixed = null, patch = null;
  for (const f of ASSETS) {
    vm.runInContext(fs.readFileSync(path.join(WEB, f), "utf8"), ctx, { filename: f });
    if (f === "demo.js") {
      const status = ctx.Demo.status;
      ctx.Demo.status = () => (last = fixed ? fixed() : patch ? patch(JSON.parse(JSON.stringify(status()))) : status());
    }
  }

  const dispatch = (listeners, target, extra = {}) => {
    const event = { target, preventDefault() {}, stopPropagation() {}, composedPath: () => [], detail: 1, ...extra };
    (listeners || []).forEach((fn) => fn(event));
    return event;
  };
  // an event target inside `selector` whose closest [data-<attr>] ancestor carries `value`
  const inside = (attr, value) => {
    const hit = { dataset: { [camel(attr)]: value }, getAttribute: () => null, getBoundingClientRect: () => ({}), focus() {} };
    return { dataset: {}, isConnected: true, closest: (s) => (s === `[data-${attr}]` ? hit : null) };
  };
  const on = (selector) => (selector === "document" ? doc : el(selector));
  return {
    ctx, store, el, urls, rootProps,
    // one poll; waits first, so a poll the page itself started is over and this one is not skipped
    tick: async () => { await new Promise((done) => setImmediate(done)); await poll(); },
    get last() { return last; },
    set fixed(fn) { fixed = fn; },
    patch: (fn) => { patch = fn; },
    html: (selector) => (store[selector] ? store[selector].innerHTML : ""),
    // a click or a key press on the element (or the document) whose closest [data-<attr>] ancestor carries `value`
    click(selector, attr, value) { dispatch(on(selector)._l.click, inside(attr, value)); },
    press(selector, attr, value, key) { dispatch(on(selector)._l.keydown, inside(attr, value), { key }); },
    key(name) {
      const target = { dataset: {}, closest: () => null };
      (doc._l.keydown || []).forEach((fn) => fn({ key: name, target, preventDefault() {}, stopPropagation() {} }));
    },
  };
};
