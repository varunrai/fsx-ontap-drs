/* Pure logic behind the state strip, the readiness attention list and the chart text alternatives.
 * No DOM access, so it is unit-tested with node (tests/test_summary_js.py). Browser global: Summary. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Summary = api;
})(typeof self !== "undefined" ? self : this, () => {
  "use strict";
  const isReady = (h) => h.health !== "crit" && (h.readiness ? ["ready", "drilling"].includes(h.readiness.state) : h.state === "protected" && h.health === "ok");
  const isCritical = (h) => h.health === "crit" || h.state === "unprotected" || ["drift", "failed"].includes(h.readiness?.state);

  // The strip's one-sentence summary. It is read aloud (aria-label), not drawn. It does not describe runs in flight: several
  // drills can run at once, and each host card and the post-launch pipeline already show their own.
  function stateLine(d) {
    const hosts = (d && d.hosts) || [];
    if (!hosts.length) return { tone: "warn", text: "No protected hosts yet." };
    const ready = hosts.filter(isReady).length, needs = hosts.filter(needsAttention).length;
    const busy = hosts.filter((h) => !isReady(h) && !isCritical(h) && h.health !== "warn" && ["syncing", "onboarding", "drilling"].includes(h.readiness?.state)).length;
    const tone = hosts.some(isCritical) ? "crit"
      : hosts.some((h) => h.health === "warn" || (h.readiness && !["ready", "failed-over", "syncing", "drilling"].includes(h.readiness.state))) ? "warn" : "ok";
    const text = `${ready} of ${hosts.length} host${hosts.length === 1 ? "" : "s"} ready`
      + (needs ? `, ${needs} need${needs === 1 ? "s" : ""} attention` : busy ? "" : ", nothing needs attention") + (busy ? `, ${busy} still setting up` : "") + ".";
    return { tone, text };
  }

  const needsAttention = (h) => isCritical(h) || h.health === "warn" || h.readiness?.state === "warn";

  // every active problem across the hosts, worst first (the host cards show their own; this is the page-level list)
  function problems(d) {
    const out = [];
    for (const h of (d && d.hosts) || []) for (const a of h.alerts || []) out.push({ host: h.hostname, key: h.key || h.hostname, level: a.level, text: String(a.text).replace(/^i-[0-9a-f]+: /, "") });
    return out.sort((a, b) => (a.level === "crit" ? 0 : 1) - (b.level === "crit" ? 0 : 1) || a.host.localeCompare(b.host));
  }

  const RANK = { crit: 0, warn: 1, unknown: 1 };
  function attention(hosts) {
    const out = [];
    for (const h of hosts || []) {
      for (const c of (h.readiness && h.readiness.checks) || []) {
        if (c.status in RANK) out.push({ host: h.hostname, key: h.key || h.hostname, check: c, rank: RANK[c.status] });
      }
    }
    return out.sort((a, b) => a.rank - b.rank || a.host.localeCompare(b.host));
  }

  function describeSeries(label, values, unit) {
    const v = (values || []).filter((x) => typeof x === "number" && Number.isFinite(x));
    if (v.length < 2) return `${label}: no data yet`;
    const r = (n) => (Math.abs(n) >= 100 ? Math.round(n) : Math.round(n * 100) / 100);
    const u = unit ? ` ${unit}` : "";
    return `${label}: now ${r(v[v.length - 1])}${u}, min ${r(Math.min(...v))}, max ${r(Math.max(...v))} over the last ${v.length} samples`;
  }

  return { stateLine, problems, attention, describeSeries };
});
