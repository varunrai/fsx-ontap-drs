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
      const problems = [
        ...(s.readFailed ? ["could not be read"] : []),
        ...(dead ? [plural(dead, "endpoint down", "endpoints down")] : []),
        ...(away ? [plural(away, "endpoint away from home", "endpoints away from home")] : []),
        ...(past ? [plural(past, "clone past TTL", "clones past TTL")] : []),
        ...hosts.filter((h) => h.health && h.health !== "ok").map((h) => `${h.hostname} needs attention`),
      ];
      return { name: s.name, backend: s.backend, readFailed: !!s.readFailed, selected: s.name === mine, ports,
        volumeCount: volumes.filter((v) => v.kind !== "clone").length, hostCount: hosts.length, problems };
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

  return { fileSystemsOf, fsIdsOf, volFs, volKey, sameSvm, svmsOf, short, hostVolumes, drills, drillsFrom, lanes, endpoints };
});
