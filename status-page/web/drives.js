/* Pure logic behind the instance drive panel: which drives an instance has, how full each is, how they group, and which
 * expected drives did not come back. No DOM access, so it is unit-tested with node (tests/test_drives_js.py).
 * Browser global: Drives. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Drives = api;
})(typeof self !== "undefined" ? self : this, () => {
  "use strict";
  const WARN = 0.75, CRIT = 0.9;
  const TABLE_MAX = 6;           // up to this many drives a compact table reads best; more get the tile map
  const STALE_MIN = 60;          // the guest report is published by an SSM association every 30 min: two missed cycles is stale
  const LIVE_WF = /InProgress|Pending|Waiting/;

  const level = (p) => (p >= CRIT ? "crit" : p >= WARN ? "warn" : "ok");
  const first = (letter) => String(letter || "").split(",")[0];
  const keyOf = (x) => first(x.letter) || x.label || x.lun || "";

  // how full a drive is under the chosen measure: "windows" = what NTFS has allocated (falls back to ONTAP when the guest
  // has not reported), "storage" = what ONTAP has actually written to the thin LUN
  function measure(l, mode) {
    if (mode !== "storage" && l.fsSizeGiB) return { pct: Math.min(1, l.fsUsedGiB / l.fsSizeGiB), src: "ntfs" };
    return { pct: l.sizeGiB ? Math.min(1, (l.usedGiB || 0) / l.sizeGiB) : 0, src: "ontap" };
  }

  const byLetter = (a, b) => (a.letter === "") - (b.letter === "") || a.letter.localeCompare(b.letter) || String(a.lun).localeCompare(String(b.lun));

  function model(inst, expected, volumes, now, mode) {
    const luns = (inst && inst.luns) || [];
    const parent = Object.fromEntries((volumes || []).map((v) => [v.name, v.parent || v.name]));
    const base = (vol) => parent[vol] || vol;
    const tiles = luns.map((l) => {
      const m = measure(l, mode), o = measure(l, "storage"), w = measure(l, "windows");
      return { key: keyOf(l), letter: first(l.letter), label: l.label || "", lun: l.lun, volume: base(l.volume), short: `${base(l.volume)}/${String(l.lun || "").split("/").pop()}`, kind: l.kind, sizeGiB: l.sizeGiB, usedGiB: l.usedGiB,
        fsSizeGiB: l.fsSizeGiB, fsUsedGiB: l.fsUsedGiB, pct: m.pct, src: m.src, level: level(m.pct), winPct: w.pct, ontapPct: o.pct, missing: false };
    }).sort(byLetter);

    // drives the instance should have: a live, unfenced instance is expected to carry all of its host's production drives
    const live = inst && !inst.fenced && ["running", "pending"].includes(inst.state);
    const want = live ? expected || [] : [];
    const have = new Set(tiles.map((t) => t.key));
    const missing = want.filter((e) => !have.has(keyOf(e))).map((e) => ({ key: keyOf(e), letter: first(e.letter), label: e.label || "", lun: e.lun, volume: base(e.volume), short: `${base(e.volume)}/${String(e.lun || "").split("/").pop()}`, missing: true }))
      .sort(byLetter);
    const missingState = !missing.length ? null : LIVE_WF.test((inst.workflow && inst.workflow.status) || "") ? "pending" : "missing";

    const groups = new Map();
    for (const t of [...tiles, ...missing]) {
      if (!groups.has(t.volume)) groups.set(t.volume, { name: t.volume, tiles: [], sizeGiB: 0, usedGiB: 0, count: 0 });
      const g = groups.get(t.volume);
      g.tiles.push(t);
      if (!t.missing) { g.sizeGiB += t.sizeGiB || 0; g.usedGiB += t.usedGiB || 0; g.count++; }
    }
    const grouped = [...groups.values()].map((g) => ({ ...g, tiles: g.tiles.sort(byLetter) })).sort((a, b) => byLetter(a.tiles[0], b.tiles[0]));

    const at = inst && inst.diskReportAt ? Date.parse(inst.diskReportAt) : NaN;
    const ageMin = Number.isFinite(at) ? Math.max(0, Math.round((now - at) / 60000)) : null;
    return {
      mode, tiles, missing, missingState, groups: grouped,
      layout: tiles.length + missing.length > TABLE_MAX ? "map" : "table",
      attached: tiles.length, expected: want.length,
      over: tiles.filter((t) => t.level !== "ok").sort((a, b) => b.pct - a.pct),
      totalGiB: tiles.reduce((a, t) => a + (t.sizeGiB || 0), 0),
      report: { has: ageMin != null, ageMin, stale: ageMin != null && ageMin > STALE_MIN },
    };
  }

  // ONTAP tiering policies, in the page's short words. Unknown policies are shown as ONTAP names them.
  const POLICY = { none: "SSD only", "snapshot-only": "Snapshots → pool", auto: "Auto → pool", all: "All → pool" };
  const POLICY_TIP = {
    none: "Data stays on the SSD tier", "snapshot-only": "Only snapshot blocks move to the capacity pool",
    auto: "Cold data, including snapshot blocks, moves to the capacity pool", all: "All data moves to the capacity pool",
  };

  // where a volume's data lives; has=false when ONTAP did not report footprints (no made-up split)
  function tier(v) {
    const t = v && v.tier;
    if (!t) return { has: false, ssdGiB: null, poolGiB: null, totalGiB: null, poolPct: null, policy: null, policyLabel: null, policyTip: null };
    const total = (t.ssdGiB || 0) + (t.poolGiB || 0);
    return { has: true, ssdGiB: t.ssdGiB || 0, poolGiB: t.poolGiB || 0, totalGiB: total, poolPct: total ? (t.poolGiB || 0) / total : 0,
      policy: t.policy || null, policyLabel: t.policy ? POLICY[t.policy] || t.policy : null, policyTip: t.policy ? POLICY_TIP[t.policy] || "" : null };
  }

  // the same split for a whole file system: SSD tier against its provisioned size, and the capacity pool (which has no size)
  function fsTier(cap) {
    const c = cap || {}, ssd = c.usedGiB || 0, pool = typeof c.poolUsedGiB === "number" ? c.poolUsedGiB : null;
    return { ssdUsedGiB: ssd, ssdTotalGiB: c.totalGiB || 0, ssdPct: c.totalGiB ? ssd / c.totalGiB : 0, poolUsedGiB: pool,
      dataGiB: ssd + (pool || 0), poolShare: pool == null ? null : ssd + pool ? pool / (ssd + pool) : 0 };
  }

  return { model, measure, level, tier, fsTier, WARN, CRIT, TABLE_MAX, STALE_MIN };
});
