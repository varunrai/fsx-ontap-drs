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
    // #286: while a read failed the page cannot say that nothing needs attention
    const partial = ((d && d.errors) || []).length > 0;
    const tone = hosts.some(isCritical) ? "crit"
      : partial || hosts.some((h) => h.health === "warn" || (h.readiness && !["ready", "failed-over", "syncing", "drilling"].includes(h.readiness.state))) ? "warn" : "ok";
    const text = `${ready} of ${hosts.length} host${hosts.length === 1 ? "" : "s"} ready`
      + (needs ? `, ${needs} need${needs === 1 ? "s" : ""} attention` : busy || partial ? "" : ", nothing needs attention") + (busy ? `, ${busy} still setting up` : "")
      + (partial ? ", some data could not be read" : "") + ".";
    return { tone, text };
  }

  const needsAttention = (h) => isCritical(h) || h.health === "warn" || h.readiness?.state === "warn";

  // every active problem across the hosts, worst first (the host cards show their own; this is the page-level list)
  function problems(d) {
    const out = [];
    for (const h of (d && d.hosts) || []) for (const a of h.alerts || []) out.push({ host: h.hostname, key: h.key || h.hostname, level: a.level, text: String(a.text).replace(/^i-[0-9a-f]+: /, "") });
    return out.sort((a, b) => (a.level === "crit" ? 0 : 1) - (b.level === "crit" ? 0 : 1) || a.host.localeCompare(b.host));
  }

  const GROUP_LABELS = { unread: "Status not fully read", mpio: "MPIO degraded", postlaunch: "Post-launch failed", fenced: "Old instance still running", lag: "Replication lag", clones: "Drill clones past TTL" };

  // The bell's list: every alert with a stable id, worst first, and the same problem on several hosts folded into one group.
  // count is alerts (group members), not entries; setup hosts are neutral and not counted; seenIds is an array or undefined.
  function notifications(d, seenIds) {
    const seen = new Set(Array.isArray(seenIds) ? seenIds : []);
    const alerts = [], setup = [];
    for (const h of (d && d.hosts) || []) {
      const key = h.key || h.hostname;
      const roleOf = new Map((h.instances || []).map((i) => [i.instanceId, i.role]));
      if (h.readiness && ["syncing", "onboarding"].includes(h.readiness.state)) setup.push({ host: h.hostname, key, state: h.readiness.state });
      for (const a of h.alerts || []) {
        const kind = a.kind || "other";
        // the host is named already (no instance id), and a readiness alert reads "<check>: <text>" (no "readiness: " prefix)
        let text = String(a.text).replace(/^i-[0-9a-f]+: /, "");
        if (kind === "readiness") text = text.replace(/^readiness: /, "");
        // the bell shows lag coarsely ("replication lag ~8m"), so its markup holds within a minute; the host card keeps the seconds
        if (kind === "lag") text = text.replace(/(\d+)s$/, (m, sec) => { const c = coarse(Number(sec)); return c === "<1m" ? c : `~${c}`; });
        // a legacy alert (no kind) has no ref, so its text stands in for one: its id then changes whenever the text does
        const ref = a.kind ? (a.ref == null ? null : a.ref) : text;
        const id = `${key}|${kind}|${ref ?? ""}`;
        // the role of the instance an instance alert is about, so two same-kind rows on one host can be told apart
        const role = a.kind && kind !== "readiness" && ref != null ? roleOf.get(ref) || null : null;
        alerts.push({ type: "alert", id, level: a.level, host: h.hostname, key, kind, ref, role, text, since: a.since == null ? null : a.since, target: a.target || null, seen: seen.has(id) });
      }
    }
    const lvl = (x) => (x === "crit" ? 0 : 1);
    const order = (a, b) => lvl(a.level) - lvl(b.level) || a.host.localeCompare(b.host);
    alerts.sort(order);
    const buckets = new Map();
    for (const a of alerts) {
      // readiness and legacy "other" alerts only fold when they are the same check or the same text, not just the same kind
      const gk = `${a.level}|${["readiness", "other"].includes(a.kind) ? `${a.kind}:${a.ref ?? ""}` : a.kind}`;
      if (!buckets.has(gk)) buckets.set(gk, []);
      buckets.get(gk).push(a);
    }
    const items = [];
    for (const [gk, members] of buckets) {
      const hosts = new Set(members.map((m) => m.key)).size;
      if (hosts < 2) { items.push(...members); continue; }
      const first = members[0];
      const label = first.kind === "readiness" ? first.text.split(":")[0] : first.kind === "other" ? first.text : GROUP_LABELS[first.kind] || first.kind;
      items.push({ type: "group", id: `group|${gk}`, level: first.level, kind: first.kind, label, count: members.length, hosts, members, seen: members.every((m) => m.seen), host: first.host });
    }
    items.sort(order);
    const worst = alerts.length ? (alerts.some((a) => a.level === "crit") ? "crit" : "warn") : null;
    for (const g of items) if (g.type === "group") delete g.host;
    return { items, setup, count: alerts.length, worst, unseen: alerts.filter((a) => !a.seen).length };
  }

  // The age shown on a bell item: whole minutes, hours or days, "<1m" under a minute, so the panel's markup only
  // changes once a minute (a rebuild between mousedown and mouseup loses the click). "" when the time is missing or bad.
  function bellAge(iso, nowMs) {
    const s = (nowMs - Date.parse(iso)) / 1000;
    return iso == null || !Number.isFinite(s) ? "" : coarse(s);
  }
  function coarse(s) {
    return s < 60 ? "<1m" : s < 3600 ? `${Math.floor(s / 60)}m` : s < 86400 ? `${Math.floor(s / 3600)}h` : `${Math.floor(s / 86400)}d`;
  }

  // The bell's seen ids, stored as a JSON array in this browser (app.js does the localStorage reads and writes).
  // Whatever was stored, parse to an array of strings: blocked, missing, corrupt or foreign values read as none seen.
  function parseSeen(raw) {
    try {
      const v = JSON.parse(raw == null || raw === "" ? "[]" : raw);
      return Array.isArray(v) ? v.filter((x) => typeof x === "string") : [];
    } catch { return []; }
  }
  // stored ids plus this visit's memory: storage may read but refuse writes (quota, policy), and then only memory has them
  const mergeSeen = (stored, mem) => [...new Set([...(stored || []), ...(mem || [])])];
  // what is worth keeping: ids of alerts still active, once each, the newest `cap` (later ids are newer)
  function pruneSeen(ids, activeIds, cap) {
    const active = activeIds instanceof Set ? activeIds : new Set(activeIds || []);
    return [...new Set(ids || [])].filter((id) => active.has(id)).slice(-cap);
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

  return { stateLine, problems, notifications, bellAge, parseSeen, mergeSeen, pruneSeen, attention, describeSeries };
});
