/* Pure logic behind the state strip, the readiness attention list and the chart text alternatives.
 * No DOM access, so it is unit-tested with node (tests/test_summary_js.py). Browser global: Summary. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Summary = api;
})(typeof self !== "undefined" ? self : this, () => {
  "use strict";
  const STEP_LABEL = {
    Trigger: "Trigger and reboot", WaitForSsmOnline: "Waiting for the server", Prepare: "Prepare", GuestIdentity: "Set the server's identity",
    OpenNetwork: "Open the network", GuestLogin: "Connect the disks", VerifySessions: "Verify the connections", GuestAttach: "Attach the disks",
    Finalize: "Finish up", FailClosed: "Fail closed",
  };
  const KIND_WORD = { drill: "Drill", recovery: "Recovery", failback: "Failback" };
  const BAD_WF = /Failed|TimedOut|Cancelled/;
  const LIVE_WF = /InProgress|Pending|Waiting/;

  // a host running a drill is still ready to recover (the drill never touches production); one that is still setting up is not
  const isReady = (h) => h.health !== "crit" && (h.readiness ? ["ready", "drilling"].includes(h.readiness.state) : h.state === "protected" && h.health === "ok");
  const isCritical = (h) => h.health === "crit" || h.state === "unprotected" || ["drift", "failed"].includes(h.readiness?.state);

  // the phase of a drill, recovery or failback in flight (or just finished): the host's newest post-launch workflow
  function phaseOf(hosts) {
    const found = [];
    for (const h of hosts) {
      const quiet = !h.state || h.state === "protected" || h.state === "unprotected";
      for (const inst of h.instances || []) {
        const wf = inst.workflow;
        if (!wf) continue;
        // a run in flight always counts (a host reads `protected` until its run ends); a finished one only while the host is not back to normal
        if (quiet && !LIVE_WF.test(wf.status || "")) continue;
        const items = [{ name: "Trigger", status: wf.trigger || "Success" }, ...(wf.steps || [])];
        const firstOpen = items.findIndex((s) => s.status !== "Success" && s.status !== "Skipped");
        const status = BAD_WF.test(wf.status || "") ? "failed" : wf.status === "Success" ? "done" : "running";
        const step = firstOpen < 0 ? items.length : firstOpen + 1;
        const kind = h.state === "failback" ? "failback" : inst.role === "drill" ? "drill" : "recovery";
        found.push({ kind, host: h.hostname, step, total: items.length, label: STEP_LABEL[items[Math.min(step, items.length) - 1].name] || items[Math.min(step, items.length) - 1].name, status,
          rank: status === "running" ? 0 : status === "failed" ? 1 : 2, started: wf.started || "" });
      }
    }
    found.sort((a, b) => a.rank - b.rank || b.started.localeCompare(a.started));
    if (!found.length) return null;
    const { rank, started, ...phase } = found[0];
    return phase;
  }

  function stateLine(d) {
    const hosts = (d && d.hosts) || [];
    if (!hosts.length) return { tone: "warn", text: "No protected hosts yet.", phase: null };
    const phase = phaseOf(hosts);
    const ready = hosts.filter(isReady).length;
    const needs = hosts.filter(needsAttention).length;
    const busy = hosts.filter((h) => !isReady(h) && !isCritical(h) && h.health !== "warn" && ["syncing", "onboarding", "drilling"].includes(h.readiness?.state)).length;
    let tone = hosts.some(isCritical) || (phase && phase.status === "failed") ? "crit"
      : hosts.some((h) => h.health === "warn" || (h.readiness && !["ready", "failed-over", "syncing", "drilling"].includes(h.readiness.state))) ? "warn" : "ok";
    if (phase && phase.status === "failed") tone = "crit";
    let text;
    if (phase) {
      const word = KIND_WORD[phase.kind];
      text = phase.status === "failed" ? `${word} on ${phase.host} failed at step ${phase.step} of ${phase.total} (${phase.label}).`
        : phase.status === "done" ? `${word} on ${phase.host} finished.`
        : `${word} on ${phase.host} is running: step ${phase.step} of ${phase.total}, ${phase.label.toLowerCase()}.`;
    } else {
      text = `${ready} of ${hosts.length} host${hosts.length === 1 ? "" : "s"} ready`
        + (needs ? `, ${needs} need${needs === 1 ? "s" : ""} attention` : busy ? "" : ", nothing needs attention") + (busy ? `, ${busy} still setting up` : "") + ".";
    }
    return { tone, text, phase };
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

  return { stateLine, problems, attention, describeSeries, STEP_LABEL };
});
