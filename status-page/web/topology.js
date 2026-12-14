/* Identity, drills, SVM lanes and endpoint cells: the models behind the diagram and the drills panel. A file system
 * can hold several SVMs, and a volume name repeats across SVMs and file systems, so a volume is always matched by all
 * three. No DOM access, so it is unit-tested with node (tests/test_topology_js.py). Browser global: Topology. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Topology = api;
})(typeof self !== "undefined" ? self : this, () => {
  "use strict";
  const fileSystemsOf = (d) => (d.fileSystems && d.fileSystems.length ? d.fileSystems : d.fsxn ? [d.fsxn] : []);
  const fsIdsOf = (h, d) => (h.fsIds && h.fsIds.length ? h.fsIds : [fileSystemsOf(d)[0]?.id]);
  const volFs = (v, d) => v.fsId || fileSystemsOf(d)[0]?.id;
  const volKey = (v, d) => `${volFs(v, d)}|${v.svm || ""}|${v.name}`;
  const sameSvm = (a, b) => !a.svm || !b.svm || a.svm === b.svm;  // an older payload names no SVM
  const svmsOf = (fs) => (fs.svms && fs.svms.length ? fs.svms : [{ name: fs.svm || "", backend: fs.backend || "", readFailed: false }]);
  const short = (id) => `${String(id).slice(0, 2)}…${String(id).slice(-5)}`;
  const expired = (v, now) => !!v.expiresAt && Date.parse(v.expiresAt) < now;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

  function hostVolumes(d, host) {
    const names = new Set(host.volumes);
    (host.instances || []).forEach((i) => (i.luns || []).forEach((l) => l.volume && names.add(l.volume)));
    const ids = fsIdsOf(host, d);
    return (d.volumes || []).filter((v) => ids.includes(volFs(v, d)) && sameSvm(v, host) && (names.has(v.name) || (v.kind === "clone" && v.host === host.hostname)));
  }

  // A drill is the clones of one host that share an owner (the drill instance), numbered oldest first.
  function drillsFrom(clones, instances, now) {
    const byOwner = new Map();
    clones.forEach((v) => {
      const id = v.owner || "unknown";
      if (!byOwner.has(id)) byOwner.set(id, []);
      byOwner.get(id).push(v);
    });
    const earliest = (list, key) => list.map((v) => v[key]).filter(Boolean).sort((a, b) => Date.parse(a) - Date.parse(b))[0] || null;
    const made = (x) => (x.createdAt ? Date.parse(x.createdAt) : Infinity);
    return [...byOwner].map(([id, list]) => {
      const inst = (instances || []).find((i) => i.instanceId === id);
      const gone = !inst || ["terminated", "shutting-down"].includes(inst.state);
      const paths = gone ? [] : inst.paths || [];
      return {
        id, createdAt: earliest(list, "createdAt"), expiresAt: earliest(list, "expiresAt"),
        pastTtl: list.some((v) => expired(v, now)), instanceState: gone ? "gone" : inst.state,
        mpio: paths.length ? { up: paths.filter((p) => p.state === "up").reduce((a, p) => a + p.sessions, 0), exp: paths.reduce((a, p) => a + p.expected, 0) } : null,
        qos: list.find((v) => v.qos)?.qos || null,
        clones: Object.fromEntries(list.map((v) => [v.parent || v.name, v])),
      };
    }).sort((a, b) => (made(a) === made(b) ? a.id.localeCompare(b.id) : made(a) - made(b)))
      .map((x, i) => ({ ...x, n: i + 1 }));
  }

  const drills = (d, host, now) => drillsFrom(hostVolumes(d, host).filter((v) => v.kind === "clone" && v.host === host.hostname), host.instances, now);

  // One lane per SVM of a file system, the selected host's first; a lane names everything wrong with it.
  function lanes(d, fs, host) {
    const svms = svmsOf(fs), now = Date.now();
    const mine = host && fsIdsOf(host, d).includes(fs.id) ? host.svm || svms[0].name : null;
    const down = (l) => l.state !== "up" || (fs.nodes || []).some((n) => n.name === (l.node || l.homeNode) && n.state && n.state !== "up");
    return svms.map((s) => {
      const lane = { svm: s.name };
      const ports = (fs.lifs || []).filter((l) => sameSvm(l, lane));
      const volumes = (d.volumes || []).filter((v) => volFs(v, d) === fs.id && sameSvm(v, lane));
      const hosts = (d.hosts || []).filter((h) => fsIdsOf(h, d).includes(fs.id) && sameSvm(h, lane));
      const dead = ports.filter(down).length, away = ports.filter((l) => l.home === false).length;
      const past = volumes.filter((v) => v.kind === "clone" && expired(v, now)).length;
      const attention = hosts.filter((h) => h.health && h.health !== "ok").map((h) => h.hostname);
      const problems = [
        ...(s.readFailed ? ["could not be read"] : []),
        ...(dead ? [plural(dead, "endpoint down", "endpoints down")] : []),
        ...(away ? [plural(away, "endpoint away from home", "endpoints away from home")] : []),
        ...(past ? [plural(past, "clone past TTL", "clones past TTL")] : []),
        // hosts are one problem however many there are: a lane has room for a handful of lines
        ...(attention.length ? [attention.length === 1 ? `${attention[0]} needs attention` : `${attention.length} hosts need attention`] : []),
      ];
      return { name: s.name, backend: s.backend, readFailed: !!s.readFailed, selected: s.name === mine, ports,
        volumeCount: volumes.filter((v) => v.kind !== "clone").length, hostCount: hosts.length, problems, attention };
    }).sort((a, b) => b.selected - a.selected);
  }

  // SVM rows by node columns. A LIF sits under the node it is on now, which is not always its home node.
  function endpoints(fs) {
    const nodes = (fs.nodes || []).map((n) => ({ name: n.name, state: n.state }));
    const rows = svmsOf(fs).map((s) => ({
      svm: s.name, readFailed: !!s.readFailed,
      cells: nodes.map((n) => (fs.lifs || []).filter((l) => sameSvm(l, { svm: s.name }) && (l.node || l.homeNode) === n.name)
        .map((l) => ({ ip: l.ip, state: l.state, home: l.home !== false }))),
    }));
    return { nodes, rows };
  }

  // Up to three drill columns; beyond that the two newest, every past-TTL one and the selected one, oldest first.
  function shown(list, selected) {
    const columns = list.length <= 3 ? list : list.filter((x, i) => x.pastTtl || x.id === selected || i >= list.length - 2);
    return { columns, older: list.length - columns.length };
  }

  // a LUN is the same LUN in a clone when its path below the volume is the same
  const lunId = (l) => String(l.lun || l.name).replace(/^\/vol\/[^/]+\//, "");
  const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true });

  // The production volumes of a table: the ones listed, plus the parent of every clone (not in the payload: volume null).
  function parentsOf(d, volumes) {
    const out = new Map(volumes.filter((v) => v.kind !== "clone").map((v) => [volKey(v, d), { key: volKey(v, d), name: v.name, volume: v }]));
    volumes.filter((v) => v.kind === "clone").forEach((v) => {
      const name = v.parent || v.name, key = volKey({ ...v, name }, d);
      if (!out.has(key)) out.set(key, { key, name, volume: (d.volumes || []).find((p) => p.kind !== "clone" && volKey(p, d) === key) || null });
    });
    return [...out.values()].sort(byName);
  }

  // One row per production volume: its clone in each drill column, then its LUNs. `mapped(name)` is the LUN paths the
  // host maps of that volume; when it reports none, every LUN of the volume is listed.
  function rowsOf(parents, columns, mapped) {
    return parents.map(({ key, name, volume }) => {
      const cells = columns.map((c) => c.clones[name] || null);
      const mine = mapped(name), all = volume?.luns || [], known = new Set(all.map(lunId));
      const listed = new Map(all.filter((l) => !mine.size || mine.has(l.lun)).map((l) => [lunId(l), l]));
      cells.forEach((v) => (v?.luns || []).forEach((l) => { if (!known.has(lunId(l))) listed.set(lunId(l), l); }));  // a LUN only a clone has
      const luns = [...listed].map(([id, l]) => ({
        id, name: l.name || id, letter: String(l.letter || "").split(",")[0], prod: known.has(id) ? l : null,
        cells: cells.map((v) => (v?.luns || []).find((x) => lunId(x) === id) || null),
      }));
      return { key, name, volume, cells, luns };
    });
  }

  function tableOf(d, key, volumes, instances, numbers, { now, drill }, mapped) {
    const list = drillsFrom(volumes.filter((v) => v.kind === "clone"), instances, now).map((x) => ({ ...x, n: numbers?.get(x.id) ?? x.n }));
    const { columns, older } = shown(list, drill);
    return { key, pastTtl: list.some((x) => x.pastTtl), drillCount: list.length, drills: list, columns, older, rows: rowsOf(parentsOf(d, volumes), columns, mapped) };
  }

  const hostKey = (h) => h.key || h.hostname;
  // what a host's table lists: its production volumes and its own clones
  const claims = (d, h) => hostVolumes(d, h).filter((v) => v.kind !== "clone" || v.host === h.hostname);

  // the parent keys of everything a host's tables list
  const claimedKeys = (d, h) => new Set(parentsOf(d, claims(d, h)).map((p) => p.key));
  const tableKey = (d, h, fsId) => (fsIdsOf(h, d).length > 1 ? `${hostKey(h)}|${fsId}` : hostKey(h));

  // Where a volume (by the key of its production volume) is compared: the selected host's table if it is theirs, else the
  // first host's that claims it, else the SVM's "Other volumes".
  function locate(d, key, selected) {
    const [fsId, svm] = key.split("|"), hosts = d.hosts || [], mine = (h) => claimedKeys(d, h).has(key);
    const sel = hosts.find((h) => hostKey(h) === selected) || hosts.find((h) => h.hostname === selected);
    const h = sel && mine(sel) ? sel : hosts.find(mine);
    return { hostKey: h ? hostKey(h) : null, fsId, svm, table: h ? tableKey(d, h, fsId) : `other|${fsId}|${svm}` };
  }

  function hostTable(d, h, fsId, selected, opts) {
    const own = (h.instances || []).filter((i) => i.role !== "drill");  // a drill maps clones, not the production LUNs
    const mapped = (name) => new Set(own.flatMap((i) => i.luns || []).filter((l) => l.volume === name).map((l) => l.lun));
    const numbers = new Map(drills(d, h, opts.now).map((x) => [x.id, x.n]));  // one numbering per host, over all its file systems
    const t = tableOf(d, tableKey(d, h, fsId), claims(d, h).filter((v) => volFs(v, d) === fsId), h.instances, numbers, opts, mapped);
    const prod = (h.instances || []).find((i) => i.production);
    return { ...t, open: selected || t.pastTtl, hostname: h.hostname, volumeCount: t.rows.length,
      production: prod ? { instanceId: prod.instanceId, role: prod.role } : null };
  }

  // the volumes and clones of an SVM that no listed host claims (a removed host record leaves its clones behind)
  function otherTable(d, fsId, svm, hosts, opts) {
    const claimed = new Set(hosts.flatMap((h) => claims(d, h)));
    const volumes = (d.volumes || []).filter((v) => volFs(v, d) === fsId && sameSvm(v, { svm }) && !claimed.has(v));
    if (!volumes.length) return null;
    const t = tableOf(d, `other|${fsId}|${svm}`, volumes, [], null, opts, () => new Set());
    return { ...t, open: t.pastTtl };
  }

  // The drills panel: per file system and SVM, a table per host. Scope "host" is the selected host; "all" every host.
  function panel(d, opts) {
    const { selected, scope, fsId } = opts;
    const hosts = d.hosts || [], fss = fileSystemsOf(d);
    const sel = hosts.find((h) => hostKey(h) === selected) || hosts.find((h) => h.hostname === selected) || hosts[0];
    const all = scope === "all" || !sel;
    const ids = all && fsId ? [fsId] : sel ? fsIdsOf(sel, d) : fss.slice(0, 1).map((f) => f.id);
    const groups = fss.filter((f) => ids.includes(f.id)).flatMap((fs) => svmsOf(fs).map((s) => {
      const here = hosts.filter((h) => fsIdsOf(h, d).includes(fs.id) && sameSvm(h, { svm: s.name }) && (all || h === sel));
      if (!all && !here.length) return null;
      const tables = here.map((h) => hostTable(d, h, fs.id, h === sel, opts));
      const other = all ? otherTable(d, fs.id, s.name, here, opts) : null;
      return tables.length || other || s.readFailed ? { fsId: fs.id, svm: s.name, readFailed: !!s.readFailed, hosts: tables, other } : null;
    }));
    return { groups: groups.filter(Boolean) };
  }

  // When each drill cloned each volume and when that clone's TTL ends, as percentages of one shared time axis.
  function timeline(d, opts) {
    const { now } = opts, DAY = 86400000, all = opts.scope === "all";
    const rows = [];
    const line = (kind, label, marks = []) => rows.push({ kind, label, marks });
    const volume = (t, name) => line("volume", name, t.drills.filter((x) => x.clones[name]).map((x) => ({ id: x.id, n: x.n, clone: x.clones[name] })));
    panel(d, opts).groups.forEach((g) => {
      if (all) line("svm", g.svm);
      g.hosts.forEach((t) => {
        if (all) line("host", t.drillCount ? t.hostname : `${t.hostname} · no drills`);
        if (!all || t.drillCount) t.rows.forEach((r) => volume(t, r.name));
      });
      const cloned = g.other ? g.other.rows.filter((r) => g.other.drills.some((x) => x.clones[r.name])) : [];
      if (cloned.length) {
        line("host", "Other volumes");
        cloned.forEach((r) => volume(g.other, r.name));
      }
    });
    const at = (iso) => (iso ? Date.parse(iso) : NaN);
    const clones = rows.flatMap((r) => r.marks.map((m) => m.clone));
    const start = Math.min(now - DAY, ...clones.map((c) => at(c.createdAt)).filter(Number.isFinite));
    const end = Math.max(now + DAY, ...clones.map((c) => at(c.expiresAt)).filter(Number.isFinite));
    const pct = (t) => Math.max(0, Math.min(100, ((t - start) / (end - start)) * 100));
    const mark = ({ id, n, clone }) => {
      const from = at(clone.createdAt), to = at(clone.expiresAt);
      return { id, n, fromPct: pct(Number.isFinite(from) ? from : now), toPct: Number.isFinite(to) ? pct(to) : null, pastTtl: expired(clone, now) };
    };
    return { empty: !clones.length, start, end, nowPct: pct(now), rows: rows.map((r) => ({ kind: r.kind, label: r.label, drills: r.marks.map(mark) })) };
  }

  return { fileSystemsOf, fsIdsOf, volFs, volKey, sameSvm, svmsOf, short, hostVolumes, drills, drillsFrom, lanes, endpoints, shown, panel, timeline, parents: parentsOf, claimedKeys, locate };
});
