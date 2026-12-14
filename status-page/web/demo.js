/* Demo engine: scripted, time-driven scenarios that emit the same JSON schema as server.py.
 * Exposes window.Demo = { scenarios, current(), set(id), tour(on), onChange(fn), status() }. */
window.Demo = (() => {
  "use strict";
  const AZ = ["ap-southeast-1a", "ap-southeast-1b"];
  const NODES = ["FsxId0c4a9e1b7d5f-01", "FsxId0c4a9e1b7d5f-02"];
  const LIF = ["10.20.1.45", "10.20.2.87"];
  const SVM = "svm_dr", SVM2 = "svm_sql", LIF2 = ["10.20.1.46", "10.20.2.88"];  // ⑨ ⑩ put a second SVM on the file system
  const SPT = 2; // sessions per target
  const STEP_S = 3, TRIGGER_S = 6;
  const STEPS = ["WaitForSsmOnline", "Prepare", "GuestIdentity", "OpenNetwork", "GuestLogin", "VerifySessions", "GuestAttach", "Finalize"];
  const IQN = (s) => `iqn.1991-05.com.microsoft:${s}`;
  const HOSTS = {
    APP01: { src: "i-0aaaaaaaaaaaaaaaa", ip: "10.20.1.21", cg: "cg_app01", vols: [["app01_data", 200, 124], ["app01_logs", 100, 31]] },
    SQL01: { src: "i-0bbbbbbbbbbbbbbbb", ip: "10.20.1.22", cg: "cg_sql01", spt: 1, vols: [["sql01_data", 500, 312], ["sql01_log", 150, 48], ["sql01_tempdb", 100, 22]] },
    FILE01: { src: "i-0cccccccccccccccc", ip: "10.20.1.23", cg: "cg_file01", spt: 4, vols: [["file01_share", 4096, 2610], ["file01_arch", 2048, 1310]] },
    // only in scenario 7 (several file systems); the other scenarios do not list it
    WEB01: { src: "i-04444444444444444", ip: "10.20.1.25", cg: "cg_web01", extra: true, vols: [["web01_data", 150, 52]] },
  };
  // LUN layout per host: [volume, lun, letter, label, sizeGiB, NTFS fullness]. FILE01 shows the 22-disk case.
  const LUNS = {
    APP01: [["app01_data", "lun0", "D", "DATA", 150, 0.62], ["app01_logs", "lun0", "E", "LOGS", 80, 0.31]],
    SQL01: [["sql01_data", "lun0", "F", "SQLDATA1", 200, 0.71], ["sql01_data", "lun1", "G", "SQLDATA2", 200, 0.58],
      ["sql01_log", "lun0", "L", "SQLLOG", 120, 0.36], ["sql01_tempdb", "lun0", "T", "TEMPDB", 80, 0.88]],
    FILE01: "DEFGHIJKLMNOPQRSTUVWXY".split("").map((l, i) => [i < 11 ? "file01_share" : "file01_arch", `lun${i % 11}`, l,
      i < 11 ? `SHARE${String(i + 1).padStart(2, "0")}` : `ARCH${String(i - 10).padStart(2, "0")}`, i < 11 ? 300 : 150,
      [0.42, 0.67, 0.91, 0.23, 0.55, 0.78, 0.12, 0.84, 0.49, 0.97, 0.61][i % 11]]),
    WEB01: [["web01_data", "lun0", "D", "WEBDATA", 120, 0.35]],
  };
  const serial = (h, i, clone, owner) => `lWB1g+${clone ? (owner === DRILL[h] ? "c" : "d") : "p"}${h.slice(0, 3)}${String(i).padStart(2, "0")}`;
  const DRILL = { APP01: "i-0dddddddddddddddd", SQL01: "i-0eeeeeeeeeeeeeeee", FILE01: "i-0ffffffffffffffff", WEB01: "i-05555555555555555" };
  const DRILL2 = "i-06666666666666666";  // ⑨ ⑩: APP01's second, newer drill
  const REC = "i-01111111111111111", FB = "i-02222222222222222";
  const SCENARIOS = [
    { id: "steady", title: "① Steady state", dur: 25 },
    { id: "drill", title: "② Drill with FlexClones", dur: 55 },
    { id: "failover", title: "③ Recovery (failover)", dur: 50 },
    { id: "failback", title: "④ Failback", dur: 70 },
    { id: "incident", title: "⑤ Incident: node/AZ down (LIF unreachable) / fail-closed", dur: 35 },
    { id: "onboarding", title: "⑥ Onboarding and drift", dur: 60 },
    { id: "fleet", title: "⑦ Several file systems", dur: 40 },
    { id: "fleetmany", title: "⑧ Many file systems (14)", dur: 30 },
    { id: "svms", title: "⑨ Two SVMs on one file system", dur: 40 },
    { id: "svmsdown", title: "⑩ Two SVMs, node/AZ down", dur: 35 },
  ];
  let cur = "steady", t0 = Date.now(), touring = false;
  const listeners = [];

  const iso = (secAgo) => new Date(Date.now() - secAgo * 1000).toISOString();
  const wobble = (seed, amp) => amp * Math.sin(Date.now() / 4000 + seed) + (amp / 3) * Math.sin(Date.now() / 1300 + seed * 2);

  // ---------------------------------------------------------------- builders
  function workflow(t, { failAt } = {}) {
    if (t < 0) return { wf: null, done: -1 };
    const k = t < TRIGGER_S ? -1 : Math.floor((t - TRIGGER_S) / STEP_S);
    const fi = failAt ? STEPS.indexOf(failAt) : -1;
    const failed = fi >= 0 && k > fi;
    const steps = STEPS.map((name, i) => {
      let status = k < 0 ? "Pending" : i < k ? "Success" : i === k ? "InProgress" : "Pending";
      if (failed && i === fi) status = "Failed";
      if (failed && i > fi) status = "Skipped";
      return { name, status };
    });
    const done = failed ? fi : Math.max(0, Math.min(k, STEPS.length));
    let status = k < 0 ? "Pending" : k >= STEPS.length ? "Success" : "InProgress";
    if (failed) { status = "Failed"; steps.push({ name: "FailClosed", status: "Failed" }); }
    if (status === "Success") steps.forEach((s) => { s.status = "Success"; });
    return {
      wf: { executionId: `demo-${Math.round(t0 / 1000)}`, status, started: iso(t), trigger: k < 0 ? "InProgress" : "Success", steps },
      done: status === "Success" ? STEPS.length : done,
    };
  }

  function inst(o) {
    return {
      role: "source", name: null, state: "running", diskReportAt: iso(240), az: AZ[0], ips: [], iqn: null, network: "prod",
      production: false, fenced: false, paths: [], luns: [], workflow: null,
      ebs: [{ id: "vol-0eeeeeeeeeeeeeeee", device: "/dev/sda1", sizeGiB: 80, type: "gp3" }], ...o,
    };
  }
  // spt = sessions per target (host record); lost = {lifIndex: sessions lost}
  const paths = (fsxn, on, spt = SPT, lost = {}) => fsxn.lifs.map((l, i) => {
    const n = on && l.state === "up" ? Math.max(0, spt - (lost[i] || 0)) : 0;
    return { lif: l.ip, sessions: n, expected: spt, state: n ? "up" : "down" };
  });
  const sptOf = (h) => HOSTS[h].spt || SPT;
  function lunsOf(h, kind, igroup, owner = DRILL[h]) {
    return LUNS[h].map(([vol, lun, letter, label, size, full], i) => {
      const v = kind === "clone" ? cloneName(h, vol, owner) : vol;
      const f = Math.min(0.99, full + (kind === "clone" ? 0.01 : 0));
      return { lun: `/vol/${v}/${lun}`, volume: v, kind, igroup, serial: serial(h, i, kind === "clone", owner),
        sizeGiB: size, usedGiB: +(size * f * 1.02).toFixed(1), letter, label, diskNumber: i + 1,
        fsSizeGiB: size - 1, fsUsedGiB: +((size - 1) * f).toFixed(1) };
    });
  }
  // volume -> LUN list (drive letters as the guest reports them)
  const volLuns = (h, vol, kind, owner = DRILL[h]) => lunsOf(h, kind, kind === "clone" ? `drl_${owner.slice(2)}` : h.toLowerCase(), owner)
    .filter((l) => l.volume === vol).map((l) => ({ ...l, name: l.lun.split("/").pop(), igroups: [l.igroup] }));
  const prodNames = (h) => HOSTS[h].vols.map((v) => v[0]);
  const cloneName = (h, v, owner = DRILL[h]) => `drl_${owner.slice(2)}_${v}`;
  const rep = (h, o = {}) => ({ sourceServerId: `s-${HOSTS[h].src.slice(2, 19)}`, state: "CONTINUOUS", lagSeconds: 2 + Math.abs(wobble(h.length, 2)),
    lastSnapshot: iso(600), direction: "failover", stagingAz: AZ[1], replicatingInstanceId: HOSTS[h].src, ...o });

  function sourceInst(h, fsxn, o = {}) {
    return inst({ instanceId: HOSTS[h].src, name: h, ips: [HOSTS[h].ip], iqn: IQN(h.toLowerCase()), production: true,
      paths: paths(fsxn, true, sptOf(h)), luns: lunsOf(h, "prod", h.toLowerCase()), ...o });
  }

  function drillInst(h, fsxn, t, extra = {}, owner = DRILL[h]) {
    const { wf, done } = typeof t === "number" ? workflow(t, extra) : { wf: t, done: STEPS.length };
    const failed = wf?.status === "Failed";
    return inst({
      role: "drill", instanceId: owner, name: `${h}-drill`, az: AZ[1], ips: ["10.20.2.31"],
      state: typeof t === "number" && t < 2 ? "pending" : "running",
      iqn: done >= 3 ? IQN(`drill-${owner.slice(2)}`) : IQN(h.toLowerCase()),
      network: failed ? "isolated" : done >= 4 ? "drill" : "isolated",
      paths: !failed && done >= 5 ? paths(fsxn, true, sptOf(h)) : [],
      luns: !failed && done >= 7 ? lunsOf(h, "clone", `drl_${owner.slice(2)}`, owner) : [],
      workflow: wf, _done: done,
    });
  }

  // where a volume's data lives: tiering policy and the share that has cooled into the capacity pool
  const TIERING = { file01_arch: ["auto", 0.65], file01_share: ["auto", 0.25], web01_data: ["auto", 0.3], app01_data: ["snapshot-only", 0.1], app01_logs: ["snapshot-only", 0.05] };
  const tierOf = (v, used) => { const [policy, share] = TIERING[v] || ["none", 0]; return { ssdGiB: +(used * (1 - share)).toFixed(1), poolGiB: +(used * share).toFixed(1), policy }; };
  function clones(h, ageSec, ttlH = 72, owner = DRILL[h], svm = SVM) {
    return HOSTS[h].vols.map(([v, size, used]) => ({
      name: cloneName(h, v, owner), svm, kind: "clone", parent: v, sizeGiB: size, usedGiB: +(used * 0.02 + ageSec / 36000).toFixed(1),
      tier: { ssdGiB: +(used * 0.02 + ageSec / 36000).toFixed(1), poolGiB: 0, policy: "none" },
      iops: Math.round(150 + Math.abs(wobble(v.length, 120))), latencyMs: +(0.5 + Math.abs(wobble(v.length, 0.2))).toFixed(2),
      throughputMBps: 4, qos: "drs-fsxn-drill", owner, host: h,
      createdAt: iso(ageSec), expiresAt: iso(ageSec - ttlH * 3600), luns: volLuns(h, cloneName(h, v, owner), "clone", owner),
    }));
  }

  function prodVolumes(withExtra = false, svmOf = () => SVM) {
    return Object.entries(HOSTS).filter(([, d]) => withExtra || !d.extra).flatMap(([h, d]) => d.vols.map(([v, size, used], i) => ({
      name: v, svm: svmOf(h), kind: "prod", parent: null, sizeGiB: size, usedGiB: used, tier: tierOf(v, used),
      iops: Math.round(800 + Math.abs(wobble(i + h.length, 600))), latencyMs: +(0.35 + Math.abs(wobble(i, 0.15))).toFixed(2),
      throughputMBps: +(20 + Math.abs(wobble(i, 15))).toFixed(1), qos: null, owner: null, host: null, createdAt: iso(90 * 86400), expiresAt: null,
      luns: volLuns(h, v, "prod"),
    })));
  }

  // svms = [[name, backend, [LIF IP on node 01, on node 02]]]: each SVM has its own iSCSI LIF on both nodes
  function fsxnBase(svms = [[SVM, "drs-fsxn", LIF]]) {
    return {
      id: "fs-0cccccccccccccccc", name: "drs-fsxn-lab", svms: svms.map(([name, backend]) => ({ name, backend, readFailed: false })),
      deployment: "MULTI_AZ_1", lifecycle: "AVAILABLE", azs: AZ,
      nodes: NODES.map((n, i) => ({ name: n, az: AZ[i], state: "up", takeover: "not_attempted" })),
      lifs: svms.flatMap(([svm, , ips]) => ips.map((ip, i) => ({ ip, name: `iscsi_${i + 1}`, svm, homeNode: NODES[i], node: NODES[i], az: AZ[i], state: "up", home: true }))),
      capacity: { totalGiB: 4096, usedGiB: 1148, poolUsedGiB: 2380 }, throughputCapMBps: 256, metrics: {},
    };
  }

  function metrics(load = 1, latBump = 0, ssdNow = 1148, poolNow = 2380) {
    const n = 24, now = Date.now() / 1000;
    const series = (base, amp, f) => Array.from({ length: n }, (_, i) => Math.max(0, base + amp * Math.sin((now / 60 + i) * f) + amp * 0.4 * Math.sin(i * 1.7 + now / 7)));
    const thr = series(110, 30, 0.45).map((v, i) => (i > n - 6 ? v * load : v));
    const iops = series(3600, 700, 0.5).map((v, i) => (i > n - 6 ? v * load : v));
    const lat = series(0.55, 0.12, 0.6).map((v, i) => (i > n - 4 ? v + latBump : v));
    // two hours of each tier ending at today's figure: the SSD tier drifts down as data cools, the capacity pool grows
    const ssdUsed = Array.from({ length: n }, (_, i) => +(ssdNow + (n - 1 - i) * ssdNow * 0.0012).toFixed(1));
    const poolUsed = poolNow == null ? [] : Array.from({ length: n }, (_, i) => +(poolNow - (n - 1 - i) * poolNow * 0.0014).toFixed(1));
    return { throughput: thr.map((v) => +v.toFixed(1)), iops: iops.map((v) => Math.round(v)), latency: lat.map((v) => +v.toFixed(2)), ssdUsed, poolUsed };
  }

  // ---------------------------------------------------------------- readiness (Onboarding & readiness tab)
  const RD = [["preflight", "Preflight", "all checks passed"], ["agent", "DRS agent", "boot disk only"],
    ["replication", "Replication", "continuous"], ["tag", "Fencing tag", "drs-fsxn:host set"],
    ["record", "Host record", "IQN and instance match"],
    ["launchTemplate", "Launch template", "isolated SG, DR subnet, recovery profile, IMDSv2"],
    ["launchConfig", "Launch configuration", "post-launch enabled, started, no IP copy"],
    ["postLaunch", "Post-launch action", "runs drs-fsxn-PostLaunchTrigger"], ["lastDrill", "Last drill", "succeeded 3 d ago"],
    ["ladder", "Locked snapshots", "newest locked snapshot 20 min ago or less on 2 volumes"],
    ["verified", "Verified restore point", "drsfsxn_ladder.2026-01-07_0100, verified 3 d ago, locked for another 4 d"],
    ["backup", "Backup restore test", "restored and checked 6 d ago or less"], ["anomaly", "Anomaly", "none"]];
  const RD_NA = ["replication", "launchTemplate", "launchConfig", "postLaunch", "lastDrill", "verified"];
  function readiness(state, over = {}, progress = null) {
    return { state, progress, checks: RD.map(([id, label, text]) => ({ id, label, status: "pass", text, fix: "", ...(over[id] || {}) })) };
  }
  const done = (daysAgo) => ({ status: "done", step: 4, stepName: "launch", startedAt: iso(daysAgo * 86400 + 1500),
    updatedAt: iso(daysAgo * 86400), error: null, stale: false });
  const fix = (h, script) => `DRS_FSXN_HOST=${h} DRS_FSXN_SRC=${HOSTS[h]?.src || "i-03333333333333333"} scripts/${script}`;
  function readinessFor(h, state) {
    if (state === "drill") {
      return readiness("drilling", { lastDrill: { status: "running", text: "drill in progress: running the post-launch action (attaching the LUNs), 6 min elapsed, about 22 min left (usually about 28 min in all)",
        progress: { pct: null, etaMinutes: 22, phase: "running the post-launch action (attaching the LUNs)", elapsedMinutes: 6 } } }, done(9));
    }
    if (state === "recovered" || state === "failback") {
      return readiness("failed-over", Object.fromEntries(RD_NA.map((id) => [id, { status: "na", text: "host is failed over" }])), done(9));
    }
    return readiness("ready", {}, done(9));
  }

  function finishHost(hostname, state, instances, replication, volumes, nowIso, rd, svm = SVM) {
    const alerts = [];
    const alert = (level, text, kind, ref, view, focus, since) => ({
      level, text, kind, ref: ref ?? null, target: { view: view || "status", focus: focus || "instance" }, ...(since ? { since } : {}),
    });
    rd = rd || readinessFor(hostname, state);
    instances.filter((i) => i.state === "running" || i.state === "pending").forEach((i) => {
      if ((i.production || i.role === "drill") && !/InProgress|Pending/.test(i.workflow?.status || "")) {
        const up = i.paths.filter((p) => p.state === "up").reduce((a, p) => a + p.sessions, 0);
        const exp = i.paths.reduce((a, p) => a + p.expected, 0);
        if (i.luns.length && up < exp) alerts.push(alert(up ? "warn" : "crit", `${i.instanceId}: MPIO ${up}/${exp} paths`, "mpio", i.instanceId));
      }
      if (["Failed", "TimedOut"].includes(i.workflow?.status)) alerts.push(alert("crit", `${i.instanceId}: post-launch failed (fail-closed)`, "postlaunch", i.instanceId, null, null, i.workflow.started));
      delete i._done;
    });
    if (replication?.lagSeconds > 300) {
      alerts.push(alert("warn", `replication lag ${Math.round(replication.lagSeconds)}s`, "lag", null, null, "replication",
        new Date(Math.floor((Date.parse(nowIso) - replication.lagSeconds * 1000) / 60000) * 60000).toISOString()));  // to the minute, like the collector
    }
    const expiredAt = volumes.filter((v) => v.kind === "clone" && v.host === hostname && v.expiresAt < nowIso).map((v) => v.expiresAt);
    if (expiredAt.length) alerts.push(alert("warn", `${expiredAt.length} drill clone(s) past TTL`, "clones", null, null, "clones", expiredAt.sort()[0]));
    rd.checks.forEach((c) => {
      if (c.status === "crit" || (c.status === "warn" && c.id === "lastDrill")) alerts.push(alert(c.status, `readiness: ${c.label}: ${c.text}`, "readiness", c.id, "readiness", "check"));
    });
    const prod = instances.find((i) => i.production);
    return {
      hostname, svm, iqn: prod?.iqn || IQN(hostname.toLowerCase()), state, alerts,
      health: alerts.some((a) => a.level === "crit") ? "crit" : alerts.length ? "warn" : "ok",
      consistencyGroup: HOSTS[hostname]?.cg ?? null, productionInstanceId: prod?.instanceId,
      volumes: HOSTS[hostname] ? prodNames(hostname) : [], replication, instances, readiness: rd,
    };
  }

  // ---------------------------------------------------------------- scenarios
  // Scenario 7: three file systems, one deployment each. Shared (APP01, SQL01), dedicated and nearly full (FILE01),
  // dedicated (WEB01, still syncing). SQL01 keeps its tempdb on the second file system: the "spans 2 FS" case.
  function buildFleet(many) {
    const mkFs = (c, name, backend, ips, used, total, health) => {
      const fs = fsxnBase([[SVM, backend, ips]]);
      const id = `fs-0${c.repeat(16)}`, node = `FsxId0${c.repeat(12)}`;
      Object.assign(fs, { id, name, backend, health,
        nodes: [1, 2].map((n, i) => ({ name: `${node}-0${n}`, az: AZ[i], state: "up", takeover: "not_attempted" })),
        capacity: { totalGiB: total, usedGiB: used, poolUsedGiB: used > 500 ? Math.round(used * 0.8) : null } });
      fs.lifs = fs.lifs.map((l, i) => ({ ...l, homeNode: fs.nodes[i].name, node: fs.nodes[i].name }));
      fs.metrics = metrics(1, backend === "drs-fsxn-files" ? 0.4 : 0, used, fs.capacity.poolUsedGiB);
      return fs;
    };
    const A = mkFs("a", "fsx-shared", "drs-fsxn-shared", ["10.20.1.45", "10.20.2.87"], 1500, 4096, "ok");
    const B = mkFs("b", "fsx-files", "drs-fsxn-files", ["10.20.1.46", "10.20.2.88"], 1650, 2048, "warn");
    const C = mkFs("c", "fsx-web", "drs-fsxn-web", ["10.20.1.47", "10.20.2.89"], 220, 1024, "ok");
    const volFsId = { app01_data: A.id, app01_logs: A.id, sql01_data: A.id, sql01_log: A.id, sql01_tempdb: B.id,
      file01_share: B.id, file01_arch: B.id, web01_data: C.id };
    const volumes = prodVolumes(true).map((v) => ({ ...v, fsId: volFsId[v.name] }));
    const nowIso = new Date().toISOString();
    const spanning = { lifs: [...A.lifs, ...B.lifs] };
    const sqlSrc = sourceInst("SQL01", spanning, { paths: paths(spanning, true, 1) });
    const rd = (h) => readiness("drift", {
      launchTemplate: { status: "crit", fix: fix(h, "configure-drs.sh"), text: "security groups sg-0ffffffffffffffff, expected only the isolated SG (a drill could boot with network access)" },
      lastDrill: { status: "warn", text: "drill overdue: last drill 41 d ago (limit 30 d)", fix: fix(h, "drs-test.sh drill") },
    }, done(60));
    const sync = Math.min(99, 40 + Math.round(((Date.now() / 1000) % 120) / 2));
    const webRd = readiness("syncing", { replication: { status: "running", text: `transferring data, ${sync}%`, progress: { pct: sync, etaMinutes: 12, phase: "transferring data" } },
      lastDrill: { status: "pending", text: "waiting for replication to finish" } }, done(0));
    const web = sourceInst("WEB01", C);
    const rows = [
      ["APP01", A, ["protected", [sourceInst("APP01", A)], rep("APP01")], A.backend],
      ["SQL01", A, ["protected", [sqlSrc], rep("SQL01")], A.backend, [A.id, B.id]],
      ["FILE01", B, ["protected", [sourceInst("FILE01", B)], rep("FILE01"), rd("FILE01")], B.backend],
      ["WEB01", C, ["protected", [web], rep("WEB01", { state: "INITIAL_SYNC", lagSeconds: null }), webRd], C.backend],
    ];
    const hosts = rows.map(([h, fs, [state, insts, r, rdv], backend, ids]) => ({
      ...finishHost(h, state, insts, r, volumes, nowIso, rdv), key: `${backend}/${h}`, fsIds: ids || [fs.id],
    }));
    const events = [
      { time: iso(40), level: "warn", text: "fsx-files at 81% capacity: FILE01 volumes growing" },
      { time: iso(600), level: "info", text: "WEB01: onboard.sh finished, initial DRS sync running" },
      { time: iso(86400 * 0.9), level: "info", text: "DRS drill job drsjob-5c1 (user) completed" },
    ];
    // ⑧: five more file systems without hosts, to show the problems-first header (one unreachable, one nearly full)
    const extra = many ? [
      mkFs("d", "fsx-archive", "drs-fsxn-archive", ["10.20.1.48", "10.20.2.90"], 880, 2048, "ok"),
      mkFs("e", "fsx-logs", "drs-fsxn-logs", ["10.20.1.49", "10.20.2.91"], 940, 1024, "warn"),
      mkFs("f", "fsx-dr3", "drs-fsxn-dr3", ["10.20.1.50", "10.20.2.92"], 0, 1024, "unknown"),
      mkFs("1", "fsx-analytics", "drs-fsxn-analytics", ["10.20.1.51", "10.20.2.93"], 300, 4096, "ok"),
      mkFs("2", "fsx-home", "drs-fsxn-home", ["10.20.1.52", "10.20.2.94"], 410, 2048, "ok"),
      mkFs("3", "fsx-erp", "drs-fsxn-erp", ["10.20.1.53", "10.20.2.95"], 1500, 2048, "ok"),
      mkFs("4", "fsx-crm", "drs-fsxn-crm", ["10.20.1.54", "10.20.2.96"], 620, 1024, "ok"),
      mkFs("5", "fsx-build", "drs-fsxn-build", ["10.20.1.55", "10.20.2.97"], 1900, 2048, "crit"),
      mkFs("6", "fsx-media", "drs-fsxn-media", ["10.20.1.56", "10.20.2.98"], 3100, 8192, "ok"),
      mkFs("7", "fsx-test", "drs-fsxn-test", ["10.20.1.57", "10.20.2.99"], 90, 512, "ok"),
      mkFs("8", "fsx-backup", "drs-fsxn-backup", ["10.20.1.58", "10.20.2.100"], 5200, 8192, "ok"),
    ] : [];
    const out = { generatedAt: nowIso, source: "demo", region: "ap-southeast-1",
      errors: many ? ["drs-fsxn-dr3: ONTAP unreachable (demo)"] : [], fsxn: A, fileSystems: [A, B, C, ...extra],
      volumes, hosts, events };
    out.readiness = { counts: out.hosts.reduce((c, h) => ({ ...c, [h.readiness.state]: (c[h.readiness.state] || 0) + 1 }), {}) };
    return out;
  }

  function build(id, t) {
    if (id === "fleet" || id === "fleetmany") return buildFleet(id === "fleetmany");
    const twoSvms = id === "svms" || id === "svmsdown";
    const fsxn = twoSvms ? fsxnBase([[SVM, "drs-fsxn-dr", LIF], [SVM2, "drs-fsxn-sql", LIF2]]) : fsxnBase();
    let volumes = prodVolumes();
    const events = [
      { time: iso(86400 * 0.9), level: "info", text: "DRS drill job drsjob-5c1 (user) completed" },
      { time: iso(86400 * 0.85), level: "info", text: "drill teardown APP01: FlexClones, igroup and CG snapshot removed" },
    ];
    const hosts = {};
    const steady = (h) => [sourceInst(h, fsxn)];
    let load = 1, latBump = 0;

    if (id === "steady") {
      Object.keys(HOSTS).filter((h) => !HOSTS[h].extra).forEach((h) => { hosts[h] = ["protected", steady(h), rep(h)]; });
    }

    if (id === "drill") {
      const d = drillInst("APP01", fsxn, t - 1);
      if (d._done >= 2) volumes = volumes.concat(clones("APP01", (t - 1 - TRIGGER_S - 2 * STEP_S)));
      hosts.APP01 = [t >= 1 ? "drill" : "protected", t >= 1 ? [...steady("APP01"), d] : steady("APP01"), rep("APP01")];
      const sqlWf = { executionId: "demo-sql", status: "Success", started: iso(20 * 3600), steps: STEPS.map((name) => ({ name, status: "Success" })) };
      hosts.SQL01 = ["drill", [...steady("SQL01"), drillInst("SQL01", fsxn, sqlWf)], rep("SQL01")];
      volumes = volumes.concat(clones("SQL01", 20 * 3600));
      hosts.FILE01 = ["protected", steady("FILE01"), rep("FILE01")];
      load = d._done >= 7 ? 1.25 : 1;
      events.push({ time: iso(20 * 3600), level: "info", text: "DRS drill job drsjob-7a2 (SQL01) completed · clones from CG snapshot" });
      if (t >= 1) events.push({ time: iso(t - 1), level: "info", text: "DRS drill job drsjob-9f3 (user) started for APP01" });
      if (d._done >= 2) events.push({ time: iso(t - 1 - TRIGGER_S - 2 * STEP_S), level: "info", text: "prepare: CG snapshot + 2 FlexClones + igroup drl_0d4e5f60718293a4b (QoS capped)" });
      if (d._done >= 8) events.push({ time: iso(t - 1 - TRIGGER_S - 8 * STEP_S), level: "info", text: "drill APP01 ready: 2 clone LUNs attached, 4/4 MPIO paths, prod untouched" });
    }

    if (id === "failover") {
      const { wf, done } = workflow(t - 1);
      const src = sourceInst("APP01", fsxn, {
        state: done >= 2 ? "stopped" : done >= 1 ? "stopping" : "running", production: done < 2, fenced: done >= 2,
        network: "prod", ...(done >= 1 ? { paths: [], luns: [] } : {}),
      });
      const recIqn = IQN(`app01-${REC.slice(2)}`);
      const rec = inst({
        role: "recovery", instanceId: REC, name: "APP01", az: AZ[1], ips: ["10.20.2.41"], state: t < 2 ? "pending" : "running",
        iqn: done >= 3 ? recIqn : IQN("app01"), network: done >= 4 ? "prod" : "isolated", production: done >= 2,
        paths: done >= 5 ? paths(fsxn, true) : [], luns: done >= 7 ? lunsOf("APP01", "prod", "app01") : [], workflow: wf,
      });
      hosts.APP01 = [done >= 2 ? "recovered" : "protected", t >= 1 ? [src, rec] : [src],
        rep("APP01", done >= 1 ? { state: "DISCONNECTED", lagSeconds: t } : {})];
      hosts.SQL01 = ["protected", steady("SQL01"), rep("SQL01")];
      hosts.FILE01 = ["protected", steady("FILE01"), rep("FILE01")];
      if (t >= 1) events.push({ time: iso(t - 1), level: "warn", text: "DRS RECOVERY job drsjob-b41 (user) started for APP01" });
      if (done >= 2) events.push({ time: iso(t - 1 - TRIGGER_S - 2 * STEP_S), level: "warn", text: "prepare: source i-0a1b… stopped (allowFenceStop), igroup app01 IQN rotated" });
      if (done >= 8) events.push({ time: iso(t - 1 - TRIGGER_S - 8 * STEP_S), level: "info", text: "APP01 recovered in AZ-B on production LUNs" });
    }

    if (id === "failback") {
      const recWf = { executionId: "demo-rec", status: "Success", started: iso(7200), steps: STEPS.map((name) => ({ name, status: "Success" })) };
      const tb = t - 22;
      const { wf, done } = workflow(tb);
      const oldSrc = sourceInst("APP01", fsxn, { state: "stopped", production: false, fenced: true, paths: [], luns: [] });
      const recIqn = IQN(`app01-${REC.slice(2)}`);
      const rec = inst({
        role: "recovery", instanceId: REC, name: "APP01", az: AZ[1], ips: ["10.20.2.41"], iqn: recIqn, workflow: recWf,
        state: done >= 2 ? "stopped" : done >= 1 ? "stopping" : "running", production: done < 2, fenced: done >= 2,
        paths: done >= 1 ? [] : paths(fsxn, true), luns: done >= 1 ? [] : lunsOf("APP01", "prod", "app01"),
      });
      const list = [oldSrc, rec];
      if (tb >= 0) {
        list.push(inst({
          role: "recovery", instanceId: FB, name: "APP01", az: AZ[0], ips: ["10.20.1.51"], state: tb < 2 ? "pending" : "running",
          iqn: done >= 3 ? IQN(`app01-${FB.slice(2)}`) : recIqn, network: done >= 4 ? "prod" : "isolated", production: done >= 2,
          paths: done >= 5 ? paths(fsxn, true) : [], luns: done >= 7 ? lunsOf("APP01", "prod", "app01") : [], workflow: wf,
        }));
        oldSrc.state = "terminated"; // replaced by the failback instance in AZ-A
      }
      const sync = t < 10;
      let replication = rep("APP01", { direction: "failback", replicatingInstanceId: REC, stagingAz: AZ[0],
        state: sync ? "INITIAL_SYNC" : "CONTINUOUS", lagSeconds: sync ? 900 - t * 85 : 2 + Math.abs(wobble(1, 2)) });
      if (done >= 1) replication = { ...replication, state: "DISCONNECTED" };
      if (done >= STEPS.length) replication = rep("APP01", { replicatingInstanceId: FB, state: "INITIAL_SYNC", lagSeconds: 30 });
      hosts.APP01 = [done >= STEPS.length ? "protected" : "failback", list, replication];
      hosts.SQL01 = ["protected", steady("SQL01"), rep("SQL01")];
      hosts.FILE01 = ["protected", steady("FILE01"), rep("FILE01")];
      events.push({ time: iso(7200), level: "warn", text: "APP01 recovered in AZ-B (drsjob-b41)" });
      events.push({ time: iso(t), level: "info", text: "reverse replication started: APP01 AZ-B → AZ-A (EBS boot disk only; FSxN LUNs excluded)" });
      if (tb >= 0) events.push({ time: iso(tb), level: "warn", text: "DRS RECOVERY job drsjob-c77 (failback launch into AZ-A)" });
      if (done >= 2) events.push({ time: iso(tb - TRIGGER_S - 2 * STEP_S), level: "warn", text: `prepare: ${REC} fenced, IQN rotated to …:app01-${FB.slice(2)}` });
      if (done >= 8) events.push({ time: iso(tb - TRIGGER_S - 8 * STEP_S), level: "info", text: "APP01 failed back to AZ-A; re-protecting" });
    }

    if (id === "incident") {
      // Node 02 (AZ-B) is down. Its iSCSI LIF IP lives in the AZ-B subnet, so it stays on its home node and is
      // unreachable; it does not move to node 01 (observed on a real FSx throughput-change failover, #130).
      // The hosts keep running on the node 01 LIFs (MPIO 2/4) until node 02 returns.
      fsxn.lifs[1] = { ...fsxn.lifs[1], state: "down" };
      fsxn.nodes[1] = { ...fsxn.nodes[1], state: "down", takeover: null };
      latBump = 1.6;
      hosts.APP01 = ["protected", steady("APP01"), rep("APP01")];
      volumes = volumes.concat(clones("SQL01", 75 * 3600));
      const sqlWf = { executionId: "demo-sql", status: "Success", started: iso(75 * 3600), steps: STEPS.map((name) => ({ name, status: "Success" })) };
      const sqlDrill = drillInst("SQL01", fsxn, sqlWf);
      sqlDrill.luns = sqlDrill.luns.filter((l) => l.letter !== "T");  // one drive did not attach: the drive panel shows the gap
      hosts.SQL01 = ["drill", [...steady("SQL01"), sqlDrill], rep("SQL01", { lagSeconds: 420 + t * 4 })];
      const fd = drillInst("FILE01", fsxn, 60, { failAt: "VerifySessions" });
      volumes = volumes.concat(clones("FILE01", 50)); // kept until teardown for investigation
      // FILE01 source lost 1 of 4 sessions to node 01: partial MPIO degradation (3/4)
      hosts.FILE01 = ["drill", [sourceInst("FILE01", fsxn, { paths: paths(fsxn, true, 4, { 0: 1 }) }), fd], rep("FILE01")];
      events.push({ time: iso(75 * 3600), level: "info", text: "DRS drill job drsjob-6d0 (SQL01) completed" });
      events.push({ time: iso(40), level: "error", text: `verify_sessions FILE01 drill: unexpected session from ${IQN("file01")} → re-isolated, FlexClones kept for forensics` });
      events.push({ time: iso(t), level: "error", text: `iSCSI LIF iscsi_2 (10.20.2.87) down: ${NODES[1]} (${AZ[1]}) unreachable, MPIO degraded to 2/4 paths` });
      events.push({ time: iso(t + 60), level: "warn", text: `${NODES[1]} down: its LIF stays in the ${AZ[1]} subnet and is unreachable; paths via ${NODES[0]} carry the I/O until it returns` });
      events.push({ time: iso(t - 2), level: "warn", text: "sweep: SQL01 drill clones past 72 h TTL" });
      events.push({ time: iso(95), level: "warn", text: "FILE01: 1 of 4 iSCSI sessions to node 01 lost (MPIO 7/8)" });
    }

    if (id === "onboarding") {
      hosts.APP01 = ["protected", steady("APP01"), rep("APP01")];
      hosts.SQL01 = ["protected", steady("SQL01"), rep("SQL01")];
      hosts.FILE01 = ["protected", steady("FILE01"), rep("FILE01"), readiness("drift", {
        launchTemplate: { status: "crit", fix: fix("FILE01", "configure-drs.sh"),
          text: "security groups sg-0ffffffffffffffff, expected only the isolated SG (a drill could boot with network access)" },
        lastDrill: { status: "warn", text: "drill overdue: last drill 41 d ago (limit 30 d)", fix: fix("FILE01", "drs-test.sh drill") },
      }, done(60))];
      // SQL02: a new server onboarded live. onboard.sh steps 1-4, then the initial sync.
      const STEP_AT = [0, 8, 20, 28, 36];  // seconds at which steps 1..4 start, and onboarding ends
      const step = t < STEP_AT[1] ? 1 : t < STEP_AT[2] ? 2 : t < STEP_AT[3] ? 3 : t < STEP_AT[4] ? 4 : null;
      const sid = "s-03333333333333333", sqlSrc = "i-03333333333333333";
      const sync = step ? 0 : Math.min(100, Math.round((t - STEP_AT[4]) * 5));
      const over = {};
      const pend = { status: "pending", text: "waiting for onboarding" };
      const order = [["agent", 2], ["replication", 5], ["tag", 3], ["record", 3], ["launchTemplate", 4], ["launchConfig", 4], ["postLaunch", 4], ["lastDrill", 5]];
      if (step) {
        if (step === 1) over.preflight = { status: "running", text: "onboard.sh step 1/4 in progress" };
        order.forEach(([cid, at]) => { if (at > step) over[cid] = pend; else if (at === step) over[cid] = { status: "running", text: `onboard.sh step ${step}/4 in progress` }; });
      } else {
        const syncing = sync < 100;
        const eta = Math.max(1, Math.round((100 - sync) / 2.5));
        over.replication = syncing
          ? { status: "running", text: `transferring data, ${sync}%, about ${eta} min left`, progress: { pct: sync, etaMinutes: eta, phase: "transferring data" } }
          : { status: "pass", text: "continuous" };
        over.lastDrill = syncing ? { status: "pending", text: "waiting for replication to finish" }
          : { status: "untested", text: "not drilled yet: start the first drill once replication is continuous (no drill in the DRS job history)", fix: `DRS_FSXN_HOST=SQL02 DRS_FSXN_SRC=${sqlSrc} scripts/drs-test.sh drill` };
      }
      const names = ["preflight", "agent", "record", "launch"];
      const progress = step
        ? { status: "running", step, stepName: names[step - 1], startedAt: iso(t + 5), updatedAt: iso(t - STEP_AT[step - 1]), error: null, stale: false }
        : { status: "done", step: 4, stepName: "launch", startedAt: iso(t + 5), updatedAt: iso(t - STEP_AT[4]), error: null, stale: false };
      const sqlRep = step && step < 3 ? null : { sourceServerId: sid, state: sync < 100 ? "INITIAL_SYNC" : "CONTINUOUS", lagSeconds: null,
        lastSnapshot: null, direction: "failover", stagingAz: AZ[1], replicatingInstanceId: sqlSrc };
      const sqlInst = inst({ instanceId: sqlSrc, name: "SQL02", ips: ["10.20.1.24"], iqn: IQN("sql02"), production: true, paths: paths(fsxn, true) });
      hosts.SQL02 = [sqlRep ? "protected" : "unprotected", [sqlInst], sqlRep, readiness(step ? "onboarding" : sync < 100 ? "syncing" : "untested", over, progress)];
      events.push({ time: iso(t + 5), level: "info", text: "onboard.sh started for SQL02 (progress record /drs-fsxn/onboarding/SQL02)" });
      if (!step) events.push({ time: iso(t - STEP_AT[4]), level: "info", text: "onboard.sh finished for SQL02; initial DRS sync running" });
      events.push({ time: iso(3600), level: "warn", text: "readiness: FILE01 launch template uses a non-isolated security group" });
    }

    // ⑨ ⑩: one file system read by two deployments, one per SVM. APP01 and FILE01 are on svm_dr, SQL01 on svm_sql,
    // and svm_sql has its own volume called app01_data that belongs to none of them.
    if (twoSvms) {
      const H = 3600, svmOf = (h) => (h === "SQL01" ? SVM2 : SVM);
      if (id === "svmsdown") { // node 02 (AZ-B) is down: each SVM's LIF on it stays there, unreachable
        fsxn.lifs = fsxn.lifs.map((l) => (l.node === NODES[1] ? { ...l, state: "down" } : l));
        fsxn.nodes[1] = { ...fsxn.nodes[1], state: "down", takeover: null };
        latBump = 1.6;
      }
      const mine = (h) => ({ lifs: fsxn.lifs.filter((l) => l.svm === svmOf(h)) });  // a host logs in to its SVM's LIFs only
      const ran = (executionId, ageSec) => ({ executionId, status: "Success", started: iso(ageSec), steps: STEPS.map((name) => ({ name, status: "Success" })) });
      const older = drillInst("APP01", mine("APP01"), ran("demo-app-1", 75 * H));
      const newer = drillInst("APP01", mine("APP01"), ran("demo-app-2", 2 * H), {}, DRILL2);
      newer.ips = ["10.20.2.32"];
      const sql = drillInst("SQL01", mine("SQL01"), ran("demo-sql", 20 * H));
      sql.luns = sql.luns.filter((l) => l.letter !== "T");  // sql01_tempdb was added after the drill
      volumes = [
        ...prodVolumes(false, svmOf),
        { name: "app01_data", svm: SVM2, kind: "prod", parent: null, sizeGiB: 100, usedGiB: 12, tier: { ssdGiB: 12, poolGiB: 0, policy: "none" },
          iops: 40, latencyMs: 0.4, throughputMBps: 1, qos: null, owner: null, host: null, createdAt: iso(30 * 86400), expiresAt: null,
          luns: [{ lun: "/vol/app01_data/lun0", volume: "app01_data", name: "lun0", kind: "prod", igroup: "analytics", igroups: ["analytics"],
            serial: "lWB1g+pxxx00", sizeGiB: 80, usedGiB: 10 }] },
        ...clones("APP01", 75 * H), ...clones("APP01", 2 * H, 72, DRILL2),
        ...clones("SQL01", 20 * H, 72, DRILL.SQL01, SVM2).filter((v) => v.parent !== "sql01_tempdb"),
      ];
      [["APP01", "drill", [older, newer]], ["SQL01", "drill", [sql]], ["FILE01", "protected", []]].forEach(([h, state, drills]) => {
        hosts[h] = [state, [sourceInst(h, mine(h)), ...drills], rep(h), readinessFor(h, "protected"), svmOf(h)];
      });
      events.length = 0;
      events.push({ time: iso(2 * H), level: "info", text: "DRS drill job drsjob-2b7 (APP01) completed" });
      events.push({ time: iso(3 * H), level: "warn", text: "sweep: APP01 drill clones past 72 h TTL" });
      events.push({ time: iso(20 * H), level: "info", text: "DRS drill job drsjob-7a2 (SQL01) completed" });
      if (id === "svmsdown") events.push({ time: iso(t), level: "error", text: `${NODES[1]} (${AZ[1]}) unreachable: iSCSI LIFs ${LIF[1]} (${SVM}) and ${LIF2[1]} (${SVM2}) down` });
    }

    const nowIso = new Date().toISOString();
    fsxn.metrics = metrics(load, latBump);
    fsxn.capacity.usedGiB = +(1148 + volumes.filter((v) => v.kind === "clone").reduce((a, v) => a + v.usedGiB, 0)).toFixed(1);
    const out = {
      generatedAt: nowIso, source: "demo", region: "ap-southeast-1", errors: [], fsxn, volumes,
      hosts: Object.entries(hosts).map(([h, [state, insts, r, rd, svm]]) => finishHost(h, state, insts, r, volumes, nowIso, rd, svm)),
      events: events.sort((a, b) => b.time.localeCompare(a.time)),
    };
    out.readiness = { counts: out.hosts.reduce((c, h) => ({ ...c, [h.readiness.state]: (c[h.readiness.state] || 0) + 1 }), {}) };
    return out;
  }

  function set(id) {
    cur = id; t0 = Date.now();
    listeners.forEach((fn) => fn(id));
  }

  return {
    scenarios: SCENARIOS,
    current: () => cur,
    set,
    tour: (on) => { touring = on; },
    onChange: (fn) => listeners.push(fn),
    status() {
      const t = (Date.now() - t0) / 1000;
      const sc = SCENARIOS.find((s) => s.id === cur);
      if (touring && t > sc.dur) set(SCENARIOS[(SCENARIOS.indexOf(sc) + 1) % SCENARIOS.length].id);
      return build(cur, (Date.now() - t0) / 1000);
    },
  };
})();
