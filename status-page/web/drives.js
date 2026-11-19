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

  // GiB for people: a decimal below 10 (a 0.3 GiB drive must not read as "0 GiB"), whole GiB up to a TiB, then TiB
  const fmtGiB = (v) => {
    if (v == null || !Number.isFinite(v)) return "—";
    if (v >= 1024) return `${(v / 1024).toFixed(1)} TiB`;
    return v >= 10 ? `${Math.round(v)} GiB` : `${Math.round(v * 10) / 10} GiB`;
  };
  // LUN names in number order (lun2 before lun10)
  const byLunName = (a, b) => String(a).localeCompare(String(b), undefined, { numeric: true });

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
  // The SSD tier rates like the backend's file system health (collector.fs_health): 70% warn, 85% critical. The pool has no level.
  const SSD_WARN = 0.7, SSD_CRIT = 0.85;
  const ssdLevel = (p) => (p >= SSD_CRIT ? "crit" : p >= SSD_WARN ? "warn" : "ok");
  function fsTier(cap) {
    const c = cap || {}, ssd = c.usedGiB || 0, pool = typeof c.poolUsedGiB === "number" ? c.poolUsedGiB : null;
    return { ssdUsedGiB: ssd, ssdTotalGiB: c.totalGiB || 0, ssdPct: c.totalGiB ? ssd / c.totalGiB : 0, ssdLevel: ssdLevel(c.totalGiB ? ssd / c.totalGiB : 0), poolUsedGiB: pool,
      dataGiB: ssd + (pool || 0), poolShare: pool == null ? null : ssd + pool ? pool / (ssd + pool) : 0 };
  }

  // how much of a volume's tank the capacity pool covers: the pooled share of the volume's size, never taller than the liquid itself
  function poolLayer(v) {
    const t = v && v.tier;
    if (!t || !v.sizeGiB || !(t.poolGiB > 0)) return 0;
    const used = Math.min(1, (v.usedGiB || 0) / v.sizeGiB);
    return Math.min(used, t.poolGiB / v.sizeGiB);
  }

  // totals over several file systems: SSD used of provisioned, the pool where it was reported, and which are at the critical line
  function fleetTier(fileSystems) {
    const list = fileSystems || [], tiers = list.map((f) => ({ id: f.id, ...fsTier(f.capacity) }));
    const ssdUsed = tiers.reduce((a, t) => a + t.ssdUsedGiB, 0), ssdTotal = tiers.reduce((a, t) => a + t.ssdTotalGiB, 0), pools = tiers.filter((t) => t.poolUsedGiB != null);
    return { count: list.length, ssdUsedGiB: ssdUsed, ssdTotalGiB: ssdTotal, ssdPct: ssdTotal ? ssdUsed / ssdTotal : 0,
      poolUsedGiB: pools.length ? pools.reduce((a, t) => a + t.poolUsedGiB, 0) : null, poolCount: pools.length,
      over: tiers.filter((t) => t.ssdPct >= SSD_CRIT).map((t) => t.id) };
  }

  return { model, measure, level, tier, fsTier, fleetTier, ssdLevel, poolLayer, fmtGiB, byLunName, WARN, CRIT, SSD_WARN, SSD_CRIT, TABLE_MAX, STALE_MIN };
});
