/* DRS x FSxN status page renderer. Vanilla JS, no dependencies.
 * Data: GET api/status (server.py live mode) or Demo.status() (?demo=1). Schema: README.md. */
(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const params = new URLSearchParams(location.search);
  const isDemo = params.has("demo");
  // scrolling animates only when the reader allows motion (matchMedia is missing in the node smoke harness)
  const scrollMotion = () => (typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
  // AWS Architecture Icons (FSx for NetApp ONTAP, EC2 instance), inlined so the hosted page needs no extra static files (#139).
  const MONO_FSX = `<g stroke="none" stroke-width="1" fill="none" fill-rule="evenodd"> <g fill="none"> <rect x="0" y="0" width="80" height="80"></rect> </g> <g transform="translate(12.000000, 28.000000)" fill="#5fd0e6"> <path d="M42,24.932 L47.17,32.616 C47.415,32.98 47.868,33.142 48.292,33.015 C48.713,32.886 49,32.498 49,32.058 L49,20.07 L47,20.07 L47,28.78 L41.83,21.096 C41.584,20.731 41.13,20.568 40.708,20.698 C40.287,20.826 40,21.214 40,21.654 L40,33.07 L42,33.07 L42,24.932 Z M29.473,12.681 L30.459,14.073 L26.807,19.407 L24.617,19.407 L29.473,12.681 Z M32.577,11.243 L34.306,13.702 C33.972,14.398 33.713,15.128 33.552,15.888 L30.408,11.385 L31.513,9.854 L35.645,3.956 L37.804,3.956 L32.577,11.243 Z M29.446,10.077 L25.103,3.956 L27.382,3.956 L30.597,8.545 L29.446,10.077 Z M22.815,11.597 C23.413,12.332 23.712,13.252 23.712,14.357 C23.712,15.971 23.118,17.276 21.931,18.273 C20.744,19.27 19.18,19.769 17.241,19.769 C15.228,19.769 13.434,19.388 11.856,18.627 L11.856,17.24 C13.76,17.929 15.509,18.273 17.105,18.273 C18.609,18.273 19.81,17.92 20.708,17.213 C21.605,16.506 22.054,15.545 22.054,14.33 C22.054,13.587 21.809,12.953 21.319,12.427 C20.83,11.901 20.041,11.43 18.954,11.013 L15.799,9.789 C14.403,9.245 13.379,8.597 12.727,7.845 C12.074,7.093 11.748,6.164 11.748,5.058 C11.748,3.553 12.287,2.334 13.366,1.4 C14.444,0.467 15.863,-7.10542736e-15 17.621,-7.10542736e-15 C18.419,-7.10542736e-15 19.257,0.095 20.137,0.285 C21.016,0.476 21.845,0.743 22.625,1.087 L22.625,2.474 C20.776,1.822 19.135,1.495 17.703,1.495 C16.307,1.495 15.237,1.799 14.494,2.406 C13.751,3.014 13.379,3.879 13.379,5.003 C13.379,5.638 13.492,6.15 13.719,6.54 C13.946,6.93 14.317,7.283 14.834,7.6 C15.351,7.917 16.089,8.257 17.05,8.62 L19.96,9.735 C21.265,10.242 22.217,10.863 22.815,11.597 L22.815,11.597 Z M0,19.306 L1.604,19.306 L1.604,10.55 L9.191,10.55 L9.191,9.109 L1.604,9.109 L1.604,1.903 L10.578,1.903 L10.578,0.462 L0,0.462 L0,19.306 Z M51.708,26.767 L51.546,24.774 C51.841,24.746 54.478,24.419 54.478,21.579 C54.478,19.226 52.651,18.561 51.563,18.374 C51.05,18.286 50.696,17.823 50.734,17.315 C50.641,16.281 50.184,15.549 49.502,15.35 C48.954,15.189 48.379,15.402 48.007,15.906 C47.787,16.203 47.424,16.358 47.054,16.3 C46.688,16.245 46.382,15.993 46.259,15.644 C45.937,14.729 45.472,13.964 44.879,13.369 C44.158,12.646 42.18,11.093 39.394,12.273 C37.82,12.939 36.54,14.941 36.54,16.735 C36.54,16.942 36.553,17.146 36.576,17.347 C36.635,17.845 36.316,18.309 35.83,18.433 C34.728,18.714 33.414,19.482 33.414,21.544 C33.414,21.686 33.42,21.822 33.433,21.953 C33.58,23.522 35.004,24.754 36.675,24.755 L36.673,26.755 C33.981,26.753 31.684,24.724 31.44,22.138 C31.424,21.945 31.414,21.748 31.414,21.544 C31.414,19.297 32.567,17.558 34.54,16.755 L34.54,16.735 C34.54,14.125 36.291,11.415 38.614,10.431 C41.325,9.282 44.196,9.853 46.295,11.957 C46.794,12.457 47.222,13.037 47.576,13.691 C48.332,13.289 49.213,13.182 50.063,13.43 C51.415,13.826 52.351,14.979 52.649,16.577 C54.615,17.155 56.478,18.706 56.478,21.579 C56.478,25.377 53.357,26.634 51.708,26.767 L51.708,26.767 Z"></path> </g> </g>`, MONO_EC2 = `<g stroke="none" stroke-width="1" fill="none" fill-rule="evenodd"> <path d="M9,39 L39,39 L39,9 L9,9 L9,39 Z M46,13 L46,11 L41,11 L41,8 C41,7.448 40.552,7 40,7 L37,7 L37,2 L35,2 L35,7 L31,7 L31,2 L29,2 L29,7 L25,7 L25,2 L23,2 L23,7 L19,7 L19,2 L17,2 L17,7 L13,7 L13,2 L11,2 L11,7 L8,7 C7.447,7 7,7.448 7,8 L7,11 L2,11 L2,13 L7,13 L7,17 L2,17 L2,19 L7,19 L7,23 L2,23 L2,25 L7,25 L7,29 L2,29 L2,31 L7,31 L7,35 L2,35 L2,37 L7,37 L7,40 C7,40.553 7.447,41 8,41 L11,41 L11,46 L13,46 L13,41 L17,41 L17,46 L19,46 L19,41 L23,41 L23,46 L25,46 L25,41 L29,41 L29,46 L31,46 L31,41 L35,41 L35,46 L37,46 L37,41 L40,41 C40.552,41 41,40.553 41,40 L41,37 L46,37 L46,35 L41,35 L41,31 L46,31 L46,29 L41,29 L41,25 L46,25 L46,23 L41,23 L41,19 L46,19 L46,17 L41,17 L41,13 L46,13 Z" fill="#5fd0e6"></path> </g>`;
  const LIVE_MS = 10000, DEMO_MS = 1000;
  const ui = { drv: { mode: "windows", sel: null }, selected: params.get("host"), sig: "", keys: new Set(), lastOk: null, fsSel: new Set((params.get("fs") || "").split(",").filter((x) => x && x !== "all")), fsOpen: {}, fsCollapsed: new Set(), laneOpen: new Set(),  // laneOpen: "fsId|svm" of other SVMs' lanes the reader opened
    scope: "host", panelFs: null, hostOpen: new Map(), volOpen: new Set(), drillSel: null };  // the drills panel: what it lists, and what the reader opened
  // Several file systems: a host is addressed by its key (<backend>/<hostname>), because two backends may reuse a hostname.
  const hk = (h) => h.key || h.hostname;
  const findHost = (hosts, sel) => hosts.find((h) => hk(h) === sel) || hosts.find((h) => h.hostname === sel);
  const { fileSystemsOf, fsIdsOf, volFs, sameSvm, hostVolumes } = Topology;
  const fsPct = (f) => { const c = f.capacity || {}; return c.totalGiB ? Math.min(100, (c.usedGiB / c.totalGiB) * 100) : 0; };
  const fsName = (f) => f.name || f.backend || f.id || "file system";
  // groups for the host list: shared file systems (2+ hosts) first, then dedicated ones, each in payload order.
  // A host spanning several file systems is a normal row under its first and a ghost row under the others.
  function hostsByFs(d) {
    const groups = fileSystemsOf(d).map((fs, i) => ({ fs, i, rows: [] }));
    const byId = Object.fromEntries(groups.map((g) => [g.fs.id, g]));
    (d.hosts || []).forEach((h) => fsIdsOf(h, d).forEach((id, n) => (byId[id] || groups[0])?.rows.push({ h, ghost: n > 0 })));
    const shared = (g) => (g.rows.filter((r) => !r.ghost).length > 1 ? 0 : 1);
    return groups.sort((a, b) => shared(a) - shared(b) || a.i - b.i);
  }
  // File-system selection (DR status tab): an empty set means every file system; several can be selected.
  const fsOn = (id) => !ui.fsSel.size || ui.fsSel.has(id);
  function setFsSel(ids) {
    ui.fsSel = new Set(ids);
    const p = new URLSearchParams(location.search);
    if (ui.fsSel.size) p.set("fs", [...ui.fsSel].join(",")); else p.delete("fs");
    history.replaceState(null, "", p.toString() ? `?${decodeURIComponent(p.toString())}` : location.pathname);
    if (ui.data) render(ui.data);
  }

  const STATE_LABEL = { protected: "protected", drill: "drill active", recovered: "failed over", failback: "failback", unprotected: "unprotected", unknown: "state unknown" };
  const STEP_LABEL = {
    Trigger: "Trigger + reboot", WaitForSsmOnline: "SSM online", Prepare: "Prepare", GuestIdentity: "Set IQN",
    OpenNetwork: "Open SG", GuestLogin: "iSCSI login", VerifySessions: "Verify sessions", GuestAttach: "Attach disks",
    Finalize: "Finalize", FailClosed: "Fail-closed",
  };
  const live = (i) => i.state === "running" || i.state === "pending";
  const shortIqn = (iqn) => (iqn || "—").replace("iqn.1991-05.com.microsoft:", "…:");
  const dur = (sec) => {
    const s = Math.max(0, sec);
    return s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.round(s / 60)}m` : s < 86400 ? `${(s / 3600).toFixed(1)}h` : `${(s / 86400).toFixed(1)}d`;
  };
  const ago = (iso) => (iso ? dur((Date.now() - Date.parse(iso)) / 1000) : "—");
  const fit = (t, n) => { t = String(t ?? ""); return t.length > n ? `${t.slice(0, n - 1)}…` : t; };
  const gib = (v) => Drives.fmtGiB(v);
  // NTFS fullness from the guest report, else ONTAP thin usage of the LUN
  const fullness = (l) => (l.fsSizeGiB ? { pct: l.fsUsedGiB / l.fsSizeGiB, src: "ntfs" }
    : l.sizeGiB ? { pct: (l.usedGiB || 0) / l.sizeGiB, src: "ontap" } : { pct: 0, src: null });
  const LAYERS = `<div class="tip-note"><b>NTFS</b> = space the Windows file system has allocated (guest view) · <b>ONTAP</b> = blocks actually written to the thin LUN, i.e. what the FSxN volume consumes. They differ with thin provisioning.</div>`;
  const level = (p) => (p >= 0.9 ? "crit" : p >= 0.75 ? "warn" : "ok");
  const letterRuns = (letters) => {
    const c = [...new Set(letters.filter(Boolean))].sort().map((l) => l.charCodeAt(0));
    const out = [];
    for (let i = 0; i < c.length; i++) {
      let j = i;
      while (j + 1 < c.length && c[j + 1] === c[j] + 1) j++;
      out.push(j - i >= 2 ? `${String.fromCharCode(c[i])}–${String.fromCharCode(c[j])}` : c.slice(i, j + 1).map((x) => String.fromCharCode(x)).join(" "));
      i = j;
    }
    return out.join(" ");
  };
  const fmtLag = (s) => (s == null ? "—" : s < 60 ? `${Math.round(s)}s` : `${Math.round(s / 60)}m`);
  const mpio = (inst) => {
    const up = (inst.paths || []).filter((p) => p.state === "up").reduce((a, p) => a + p.sessions, 0);
    const exp = (inst.paths || []).reduce((a, p) => a + p.expected, 0);
    return { up, exp };
  };

  // ------------------------------------------------------------ readiness (Onboarding & readiness tab)
  const RD_LABEL = { ready: "ready", warn: "warn", drift: "drift", onboarding: "onboarding", syncing: "syncing", drilling: "drilling", untested: "not drilled", failed: "failed", "failed-over": "failed over" };
  const RD_ORDER = { drift: 0, failed: 1, onboarding: 2, syncing: 3, drilling: 3, warn: 4, untested: 5, ready: 6, "failed-over": 7 };
  const GLYPH = { pass: "✓", warn: "!", unknown: "!", crit: "✕", running: "●", pending: "·", untested: "○", na: "–" };
  const GLYPH_CLS = { unknown: "warn" };
  const WORST = ["crit", "warn", "unknown", "running", "pending", "untested", "pass", "na"];
  // stepper stages -> the checks each one summarises
  const STAGES = [["Preflight", ["preflight"]], ["DRS agent", ["agent"]], ["Replication", ["replication"]],
    ["Tag + record", ["tag", "record"]], ["Launch settings", ["launchTemplate", "launchConfig"]],
    ["Post-launch", ["postLaunch"]], ["First drill", ["lastDrill"]]];
  const glyph = (st) => `<i class="g ${GLYPH_CLS[st] || st}" title="${esc(st)}">${GLYPH[st] || "?"}</i>`;
  const worst = (sts) => WORST.find((w) => sts.includes(w)) || "pending";
  const hhmm = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—");

  function readinessBadge(h) {
    const r = h.readiness;
    if (!r) return "";
    const sync = r.checks.find((c) => c.id === "replication" && c.status === "running")?.progress;
    const drillMin = r.checks.find((c) => c.id === "lastDrill" && c.status === "running")?.progress?.elapsedMinutes;
    const txt = r.state === "onboarding" ? `onboarding ${r.progress?.step ?? "?"}/4`
      : r.state === "syncing" ? `syncing${sync?.pct != null ? ` ${sync.pct}%` : ""}`
      : r.state === "drilling" ? `drilling${drillMin != null ? ` ${drillMin} min` : ""}` : RD_LABEL[r.state] || r.state;
    return ` <span class="chip rd rd-${esc(r.state)}" title="readiness">${esc(txt)}</span>`;
  }

  function progressBar(p) {
    if (!p) return "";
    const pct = p.pct == null ? null : Math.max(0, Math.min(100, Number(p.pct) || 0));
    return `<div class="rd-bar${pct == null ? " indet" : ""}" role="progressbar" aria-label="${esc(p.phase || "progress")}"${pct != null ? ` aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"` : ""}><i style="width:${pct == null ? 40 : pct}%"></i></div>`;
  }

  function view() { return location.hash === "#readiness" ? "readiness" : "status"; }
  // #326: write markup only when it changed. A rewrite on every poll (10 s; 1 s in demo) replaced the elements under the
  // keyboard focus and reset "Copied" and "Selected"; returns whether it wrote, so listeners are bound only to new elements.
  function setHtml(el, html) {
    if (!el || el.dataset.html === html) return false;
    el.innerHTML = html;
    el.dataset.html = html;
    return true;
  }

  function applyView() {
    const v = view();
    $("#view-status").hidden = v !== "status";
    $("#view-readiness").hidden = v !== "readiness";
    $("#tab-status").setAttribute("aria-selected", String(v === "status"));
    $("#tab-readiness").setAttribute("aria-selected", String(v === "readiness"));
    // roving tabindex: the selected tab is the one in the tab order; arrows move between tabs
    $("#tab-status").tabIndex = v === "status" ? 0 : -1;
    $("#tab-readiness").tabIndex = v === "readiness" ? 0 : -1;
  }
  document.querySelector(".tabs")?.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const to = e.key === "ArrowLeft" || e.key === "Home" ? "#status" : "#readiness";
    location.hash = to;
    $(to === "#status" ? "#tab-status" : "#tab-readiness").focus();
  });

  function renderReadiness(d) {
    if ($("#view-readiness").hidden) return;  // #326: drawn when its tab is shown (hashchange renders again)
    const order = Object.fromEntries(hostsByFs(d).map((g, n) => [g.fs.id, n]));
    const multi = fileSystemsOf(d).length > 1;
    const fsOf = (h) => fsIdsOf(h, d)[0];
    const hosts = (d.hosts || []).filter((h) => h.readiness)
      .sort((a, b) => (multi ? (order[fsOf(a)] ?? 9) - (order[fsOf(b)] ?? 9) : 0)
        || (RD_ORDER[a.readiness.state] ?? 9) - (RD_ORDER[b.readiness.state] ?? 9) || a.hostname.localeCompare(b.hostname));
    const bad = hosts.filter((h) => ["drift", "failed"].includes(h.readiness.state)).length;
    setHtml($("#rd-count"), bad ? `<b class="crit">${bad}</b>` : "");
    if (!hosts.length) {
      setHtml($("#rd-attention"), "");
      setHtml($("#rd-matrix"), `<div class="dim">No hosts yet. Onboard a server with scripts/onboard.sh and it appears here while it runs.</div>`);
      setHtml($("#rd-detail"), "");
      return;
    }
    renderAttention(hosts);
    if (!hosts.find((h) => hk(h) === ui.rdSelected)) ui.rdSelected = ui.selected && hosts.find((h) => hk(h) === ui.selected) ? ui.selected : hk(hosts[0]);
    const labels = hosts[0].readiness.checks.map((c) => c.label);
    const matrixChanged = setHtml($("#rd-matrix"), `<table class="rd-matrix"><thead><tr><th>Host</th>${labels.map((l) => `<th>${esc(l)}</th>`).join("")}<th>State</th></tr></thead><tbody>${
      hosts.map((h, n) => `${multi && (n === 0 || fsOf(h) !== fsOf(hosts[n - 1])) ? fsGroupRow(d, fsOf(h), labels.length + 2) : ""}<tr class="${hk(h) === ui.rdSelected ? "sel" : ""}" data-rd-host="${esc(hk(h))}" tabindex="0">
        <td><b>${esc(h.hostname)}</b></td>
        ${h.readiness.checks.map((c) => `<td title="${esc(`${c.label}: ${c.text}`)}">${glyph(c.status)}${
          c.progress?.pct != null ? `<div class="rd-pct">${esc(c.progress.pct)}%</div>` : ""}</td>`).join("")}
        <td>${readinessBadge(h)}</td></tr>`).join("")}</tbody></table>`);
    if (matrixChanged) document.querySelectorAll("[data-rd-host]").forEach((el) => {
      const pick = () => { ui.rdSelected = el.dataset.rdHost; renderReadiness(ui.data || d); };
      el.addEventListener("click", pick);
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    renderReadinessDetail(hosts.find((h) => hk(h) === ui.rdSelected));
  }

  // Problems first: every warning or failed check across the hosts, worst first, each with the command that fixes it.
  // The full matrix sits below in a <details> that starts open only while something needs attention; the reader's choice then sticks.
  function renderAttention(hosts) {
    const items = Summary.attention(hosts), el = $("#rd-attention"), all = $("#rd-all");
    const changed = setHtml(el, items.length ? `<div class="rd-checks">${items.map((it) => `<div class="rd-check">${glyph(it.check.status)}
        <span class="lbl"><button type="button" class="linkbtn" data-rd-host="${esc(it.key)}">${esc(it.host)}</button> · ${esc(it.check.label)}</span>
        <span class="txt">${esc(it.check.text)}</span>
        ${it.check.fix ? `<div class="fix"><code>${esc(it.check.fix)}</code><button type="button" class="copy" data-fix="${esc(it.check.fix)}">Copy</button></div>` : ""}</div>`).join("")}</div>`
      : `<div class="rd-clear">${glyph("pass")}<span>No failed or warning checks across ${hosts.length} host${hosts.length === 1 ? "" : "s"}.</span></div>`);
    if (changed) el.querySelectorAll("button.linkbtn").forEach((b) => b.addEventListener("click", () => { ui.rdSelected = b.dataset.rdHost; renderReadiness(ui.data); $("#rd-detail").scrollIntoView({ block: "nearest", behavior: scrollMotion() }); }));
    const want = ui.rdAllOpen === undefined ? items.length > 0 : ui.rdAllOpen;
    if (all.open !== want) { ui.rdSyncing = true; all.open = want; }
  }
  $("#rd-all")?.addEventListener("toggle", (e) => {
    if (ui.rdSyncing) { ui.rdSyncing = false; return; }  // our own open/close, not the reader's
    ui.rdAllOpen = e.target.open;
  });

  function fsGroupRow(d, id, span) {
    const f = fileSystemsOf(d).find((x) => x.id === id) || {};
    return `<tr class="rd-fsrow"><td colspan="${span}"><i class="fsdot ${esc(f.health || "unknown")}"></i>${esc(fsName(f))} <span class="dim">${esc(f.id || "")}</span></td></tr>`;
  }

  function progressLine(p) {
    if (!p) return `<span class="dim">No onboard.sh progress record (onboarded before progress records, or another way).</span>`;
    if (p.status === "running" && p.stale) return `<span class="warn">onboard.sh stopped reporting at step ${esc(p.step)}/4 (${esc(p.stepName)}) · last update ${ago(p.updatedAt)} ago</span>`;
    if (p.status === "running") return `<span class="running">onboard.sh running · step ${esc(p.step)}/4 (${esc(p.stepName)}) · started ${hhmm(p.startedAt)} · updated ${ago(p.updatedAt)} ago</span>`;
    if (p.status === "failed") return `<span class="crit">onboard.sh failed at step ${esc(p.step)}/4 (${esc(p.stepName)}): ${esc(p.error || "see the operator's terminal")}</span>`;
    return `<span class="dim">onboarded · onboard.sh finished ${ago(p.updatedAt)} ago</span>`;
  }

  function renderReadinessDetail(h) {
    const el = $("#rd-detail");
    if (!h) { setHtml(el, ""); return; }
    const r = h.readiness;
    const byId = Object.fromEntries(r.checks.map((c) => [c.id, c]));
    const stages = STAGES.map(([name, ids], i) => {
      const st = worst(ids.map((id) => byId[id]?.status || "pending"));
      const pr = ids.map((id) => byId[id]?.progress).find(Boolean);
      const sub = st === "na" ? "n/a" : st === "untested" ? "not drilled" : st === "running" && pr ? (pr.pct != null ? `${pr.pct}%` : pr.phase) : st;
      return `<div class="rd-stage s-${GLYPH_CLS[st] || st}"><div class="dot">${st === "pass" ? "✓" : st === "crit" ? "✕" : st === "na" ? "–" : st === "untested" ? "○" : i + 1}</div>
        <div class="t">${esc(name)}</div><div class="m">${esc(sub)}</div></div>`;
    }).join("");
    setHtml(el, `<div class="rd-head"><span class="title">${esc(h.hostname)}</span>${readinessBadge(h)}
        <span class="meta">${esc(h.productionInstanceId || "")}</span></div>
      <div class="rd-progress">${progressLine(r.progress)}</div>
      <div class="rd-stepper">${stages}</div>
      <div class="rd-checks">${r.checks.map((c) => `<div class="rd-check" data-check="${esc(c.id)}">${glyph(c.status)}
          <span class="lbl">${esc(c.label)}</span><span class="txt">${esc(c.text)}${progressBar(c.progress)}</span>
          ${c.fix && !["pass", "na", "pending", "running"].includes(c.status) ? `<div class="fix"><code>${esc(c.fix)}</code>
            <button type="button" class="copy" data-fix="${esc(c.fix)}">Copy</button></div>` : ""}</div>`).join("")}</div>`);
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest?.("button.copy");
    if (!b) return;
    const done = () => { b.textContent = "Copied"; setTimeout(() => { b.textContent = "Copy"; }, 1500); };
    const select = () => { const r = document.createRange(); r.selectNodeContents(b.previousElementSibling); const s = getSelection(); s.removeAllRanges(); s.addRange(r); b.textContent = "Selected"; };
    try { navigator.clipboard.writeText(b.dataset.fix).then(done, select); } catch { select(); }
  });
  window.addEventListener("hashchange", () => { applyView(); if (ui.data) render(ui.data); });

  // ------------------------------------------------------------ loop
  // One poll at a time: a cold live collection can take longer than the poll interval (#103).
  let inFlight = false;
  async function tick() {
    if (inFlight) return;
    inFlight = true;
    try { await poll(); } finally { inFlight = false; }
  }

  // #325: a hung request must not hold inFlight for ever (polling would stop with no banner): it is aborted after this.
  const FETCH_TIMEOUT_MS = 60000;
  async function poll() {
    let data;
    if (isDemo) {
      data = Demo.status();
    } else {
      const abort = new AbortController();
      const timer = setTimeout(() => abort.abort(), FETCH_TIMEOUT_MS);
      try {
        const r = await fetch("api/status", { cache: "no-store", signal: abort.signal });
        const body = await r.json();
        if (!r.ok) throw new Error(body.error || r.status);
        data = body;
        ui.lastOk = Date.now();
        ui.fetchError = null;
      } catch (e) {
        // #325: kept outside render(), so a click that redraws the old payload does not hide that it is stale
        ui.fetchError = e.name === "AbortError" ? `no answer within ${FETCH_TIMEOUT_MS / 1000} s` : e.message;
        banner(fetchErrorBanner());
        return;
      } finally {
        clearTimeout(timer);
      }
    }
    render(data);
  }

  function fetchErrorBanner() {
    const since = ui.lastOk ? ` (showing data from ${new Date(ui.lastOk).toLocaleTimeString()})` : "";
    return `Live API unavailable: ${esc(ui.fetchError)}${since} &nbsp;·&nbsp; <a href="?demo=1">open demo mode</a>`;
  }

  // The state strip: no longer drawn (the bell lists the problems). Its sentence is the status region's text, visually
  // hidden, so screen readers announce it when it changes (#137); it is also the region's aria-label, and the class
  // carries the overall tone. The text is only rewritten when the sentence changes, or every poll would re-announce it.
  function renderStateBar(d) {
    const el = $("#statebar"), s = Summary.stateLine(d);
    el.className = s.tone;
    const sig = s.text;
    if (el.dataset.sig === sig) return;
    el.dataset.sig = sig;
    el.setAttribute("aria-label", s.text);
    el.innerHTML = `<span class="sr-only">${esc(s.text)}</span>`;
  }

  // ------------------------------------------------------------ notification bell (#132)
  // Every active alert in one header panel, worst first, the same problem on several hosts grouped. Seen ids live in
  // this browser only (localStorage, optional); "appeared / cleared while you were watching" lives in memory only.
  const SEEN_KEY = "drs-status-seen", SEEN_MAX = 500;
  const FOCUS_EL = { instance: "#arch", replication: "#flow", clones: "#drills" };
  const ICON = { crit: "%23f87171", warn: "%23fbbf24", ok: "%2322d3ee" };
  const bell = { notes: null, byId: new Map(), html: "", open: new Set(), prev: null, prevInfo: new Map(), icon: "" };
  ui.firstSeen = new Map();
  ui.cleared = [];
  ui.seenMem = [];
  // only the storage I/O lives here; parsing, the union with this visit's memory and pruning are Summary's (unit-tested)
  function loadSeen() {
    let raw = null;
    try { raw = localStorage.getItem(SEEN_KEY); } catch { /* storage blocked: this visit's memory only */ }
    return Summary.mergeSeen(Summary.parseSeen(raw), ui.seenMem);
  }
  function saveSeen(ids) {
    const keep = Summary.pruneSeen(ids, bell.notes ? allAlerts(bell.notes).map((a) => a.id) : [], SEEN_MAX);
    ui.seenMem = keep;
    try { localStorage.setItem(SEEN_KEY, JSON.stringify(keep)); } catch { /* memory only */ }
  }
  const allAlerts = (n) => n.items.flatMap((i) => (i.type === "group" ? i.members : [i]));
  function resetBellMemory() { bell.prev = null; bell.prevInfo = new Map(); ui.firstSeen = new Map(); ui.cleared = []; }

  // the per-visit notes; the first payload is the baseline, so nothing on it counts as appearing or clearing
  function trackLive(alerts, at) {
    const now = new Map(alerts.map((a) => [a.id, a]));
    if (bell.prev) {
      for (const id of now.keys()) if (!bell.prev.has(id) && !ui.firstSeen.has(id)) ui.firstSeen.set(id, at);
      for (const id of bell.prev) {
        if (now.has(id)) continue;
        const a = bell.prevInfo.get(id) || {};
        ui.firstSeen.delete(id);
        ui.cleared = [{ id, host: a.host, text: a.text, role: a.role, at }, ...ui.cleared.filter((c) => c.id !== id)].slice(0, 5);
      }
      ui.cleared = ui.cleared.filter((c) => !now.has(c.id));
    }
    bell.prev = new Set(now.keys());
    bell.prevInfo = now;
  }

  function noteTime(a) {
    if (a.since) return `<time class="bn-time" datetime="${esc(a.since)}">${a.kind === "lag" ? "~" : ""}${esc(hhmm(a.since))} · ${esc(Summary.bellAge(a.since, Date.now()))} ago</time>`;
    if (ui.firstSeen.has(a.id)) return `<span class="bn-time">appeared ${esc(hhmm(ui.firstSeen.get(a.id)))} (while you were watching)</span>`;
    return "";
  }
  // which instance an instance alert is about (two MPIO rows on one host are otherwise identical), whenever its role is known
  const roleTag = (a) => (a.role ? ` <span class="bn-role">(${esc(a.role)})</span>` : "");
  const noteItem = (a) => `<button type="button" class="bn-item ${esc(a.level)}${a.seen ? "" : " unseen"}" data-nid="${esc(a.id)}">
      <i class="bn-lvl" aria-hidden="true"></i><span class="bn-body"><span class="bn-line"><b>${esc(a.host)}</b> ${esc(a.text)}${roleTag(a)}</span>${noteTime(a)}</span>
      ${a.seen ? "" : `<i class="bn-new" title="new"><span class="sr">new</span></i>`}</button>`;
  function noteGroup(g) {
    const what = `${g.label} on ${g.hosts} hosts${g.count !== g.hosts ? ` · ${g.count} alerts` : ""}`;
    return `<details class="bn-group ${esc(g.level)}${g.seen ? "" : " unseen"}" data-gid="${esc(g.id)}"${bell.open.has(g.id) ? " open" : ""}>
      <summary><i class="bn-lvl" aria-hidden="true"></i><span class="bn-line">${esc(what)}</span>${g.seen ? "" : `<i class="bn-new" title="new"><span class="sr">new</span></i>`}</summary>
      <div class="bn-members">${g.members.map(noteItem).join("")}</div></details>`;
  }

  function renderBell(d) {
    const n = Summary.notifications(d, loadSeen()), alerts = allAlerts(n);
    trackLive(alerts, d.generatedAt || new Date().toISOString());
    bell.notes = n;
    bell.byId = new Map(alerts.map((a) => [a.id, a]));
    const tone = n.worst || "ok";
    const btn = $("#bell"), cnt = $("#bell-count");
    btn.className = `bell ${tone}${n.unseen ? " has-new" : ""}`;
    btn.setAttribute("aria-label", n.count ? `Notifications: ${n.count} active${n.unseen ? `, ${n.unseen} new` : ""}` : "Notifications: nothing needs attention");
    cnt.textContent = String(n.count);
    cnt.hidden = !n.count;
    // tab dots: a tab holds a problem when an active alert points at it (no target: an older collector, the status tab)
    for (const v of ["status", "readiness"]) {
      const here = alerts.filter((a) => (a.target?.view === "readiness" ? "readiness" : "status") === v);
      const dot = $(`#tab-dot-${v}`);
      dot.hidden = !here.length;
      dot.className = `tab-dot ${here.some((a) => a.level === "crit") ? "crit" : "warn"}`;
    }
    const title = "DRS × FSxN · DR Status";
    document.title = n.count ? `(${n.count}) ${title}` : title;
    if (bell.icon !== tone) {
      bell.icon = tone;
      $("#favicon").setAttribute("href", `data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><circle cx='8' cy='8' r='6' fill='${ICON[tone]}'/></svg>`);
    }
    const setup = n.setup.map((s) => `<button type="button" class="bn-item setup" data-setup="${esc(s.key)}"><i class="bn-lvl" aria-hidden="true"></i>
      <span class="bn-body"><span class="bn-line"><b>${esc(s.host)}</b> ${esc(s.state === "syncing" ? "initial sync in progress" : "onboarding in progress")}</span></span></button>`).join("");
    const html = `<div class="bn-head"><span class="bn-title">Notifications</span>${n.unseen ? `<span class="bn-count">${n.unseen} new</span>` : ""}
        <button type="button" class="bn-seen" data-act="seen-all"${n.unseen ? "" : ` aria-disabled="true"`}>Mark all seen</button></div>
      <div class="bn-scroll">
      ${n.count ? `<h4>Needs attention</h4><div class="bn-list">${n.items.map((i) => (i.type === "group" ? noteGroup(i) : noteItem(i))).join("")}</div>`
        : `<div class="bn-clear">Nothing needs attention.</div>`}
      ${setup ? `<h4>Setting up</h4><div class="bn-list">${setup}</div>` : ""}
      ${ui.cleared.length ? `<h4>Cleared while you were watching</h4><ul class="bn-cleared">${ui.cleared.map((c) =>
        `<li><b>${esc(c.host)}</b> ${esc(c.text)}${roleTag(c)} <span class="dim">${esc(hhmm(c.at))}</span></li>`).join("")}</ul>` : ""}
      </div>`;
    if (html === bell.html) return;
    const panel = $("#bell-panel");
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    const refocus = focused && (focused.dataset?.nid ? `[data-nid="${CSS.escape(focused.dataset.nid)}"]`
      : focused.dataset?.act ? `[data-act="${focused.dataset.act}"]` : focused.closest?.("[data-gid]") ? `[data-gid="${CSS.escape(focused.closest("[data-gid]").dataset.gid)}"] > summary` : null);
    bell.html = html;
    panel.innerHTML = html;
    if (refocus) (panel.querySelector(refocus) || $("#bell")).focus();
  }

  // fromKeys: opened with Enter or Space (a click event with detail 0), so focus moves to the panel's first control;
  // a mouse click leaves focus on the bell. Escape hands it back to the bell either way.
  function bellOpen(on, fromKeys) {
    const btn = $("#bell"), panel = $("#bell-panel");
    panel.hidden = !on;
    btn.setAttribute("aria-expanded", String(on));
    if (on && fromKeys) panel.querySelector("button, summary, a[href], [tabindex]:not([tabindex='-1'])")?.focus();
  }
  const bellIsOpen = () => !$("#bell-panel").hidden;
  // On a phone the header wraps taller than one row, so the panel's height comes from its measured height (CSS --hdr-h);
  // set on load, on resize and on every render (the header's content changes). Guarded for the node smoke harness.
  let hdrH = null;
  function syncHeaderHeight() {
    const h = Math.round($("header")?.getBoundingClientRect?.().height);
    if (!(h > 0) || h === hdrH || !document.documentElement?.style?.setProperty) return;
    hdrH = h;
    document.documentElement.style.setProperty("--hdr-h", `${h}px`);
  }
  window.addEventListener("resize", syncHeaderHeight);

  // The pulse remembers its selector: a poll can redraw the pulsed element mid-animation (the readiness detail is rebuilt
  // every poll), and the new element then carries on where the old one was, via a negative animation delay.
  const PULSE_MS = 1500, pulsing = { sel: null, at: 0 };
  function pulse(sel) {
    const el = $(sel);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: scrollMotion() });
    pulsing.sel = sel;
    pulsing.at = Date.now();
    markPulse(el, 0);
  }
  function markPulse(el, elapsed) {
    el.classList.remove("pulse");
    void el.getBoundingClientRect();  // restart the animation when the same element pulses twice
    el.style.animationDelay = elapsed ? `-${elapsed}ms` : "";
    el.classList.add("pulse");
    clearTimeout(el._pulse);
    el._pulse = setTimeout(() => el.classList.remove("pulse"), PULSE_MS - elapsed);
  }
  function keepPulse() {
    if (!pulsing.sel) return;
    const elapsed = Date.now() - pulsing.at, el = elapsed < PULSE_MS ? $(pulsing.sel) : null;
    if (elapsed >= PULSE_MS) pulsing.sel = null;
    else if (el && !el.classList.contains("pulse")) markPulse(el, elapsed);
  }
  // Where a deep link lands: the exact spot when it is drawn (the instance in the diagram, the check row in the readiness
  // detail), else the panel that shows the problem. Lag and clones have no finer spot than their panel.
  const INSTANCE_KINDS = ["mpio", "postlaunch", "fenced"];
  function alertSpot(entry, t) {
    const spot = t.view === "readiness"
      ? (entry.kind === "readiness" && entry.ref ? `#rd-detail [data-check="${CSS.escape(entry.ref)}"]` : null)
      : (INSTANCE_KINDS.includes(entry.kind) && entry.ref ? `#arch [data-k="inst-${CSS.escape(entry.ref)}"]` : null);
    const panel = t.view === "readiness" ? "#rd-detail" : FOCUS_EL[t.focus] || "#arch";
    return spot && $(spot) ? spot : panel;
  }

  // Deep link: like a host-card click (selectHost: ?host=, its file systems' panels open again), on the alert's tab, then
  // the spot that shows the problem scrolled into view and pulsed.
  function openAlert(entry) {
    const t = entry.target || { view: "status", focus: "instance" };
    bellOpen(false);
    if (entry.id) saveSeen([...loadSeen(), entry.id]);
    const want = t.view === "readiness" ? "readiness" : "status";
    if (view() !== want) location.hash = `#${want}`;
    if (t.view === "readiness") ui.rdSelected = entry.key;
    selectHost(entry.key, ui.data);
    applyView();
    bell.html = "";  // the seen state changed
    if (ui.data) render(ui.data);
    pulse(alertSpot(entry, t));
  }

  $("#bell")?.addEventListener("click", (e) => { e.stopPropagation(); bellOpen(!bellIsOpen(), e.detail === 0); });
  $("#bell-panel")?.addEventListener("click", (e) => {
    const b = e.target.closest?.("button");
    if (!b) return;
    if (b.dataset.act === "seen-all") {
      if (b.getAttribute("aria-disabled") === "true") return;
      saveSeen([...loadSeen(), ...bell.byId.keys()]);
      bell.html = "";
      if (ui.data) render(ui.data);
      $("#bell-panel").querySelector(".bn-seen")?.focus();  // the button was replaced (and Safari does not focus on click)
    } else if (b.dataset.nid && bell.byId.has(b.dataset.nid)) {
      openAlert(bell.byId.get(b.dataset.nid));
    } else if (b.dataset.setup) {
      openAlert({ key: b.dataset.setup, target: { view: "readiness", focus: "check" } });
    }
  });
  // remember which groups the reader opened, so a re-render keeps them open (toggle does not bubble: capture it)
  $("#bell-panel")?.addEventListener("toggle", (e) => {
    const g = e.target.dataset?.gid;
    if (g) { if (e.target.open) bell.open.add(g); else bell.open.delete(g); }
  }, true);
  document.addEventListener("click", (e) => {
    // the event path, not contains(): a click inside the panel can re-render it ("Mark all seen"), detaching the target
    const path = e.composedPath ? e.composedPath() : [];
    if (bellIsOpen() && e.target.isConnected !== false && !path.includes($("#bell-panel")) && !path.includes($("#bell"))) bellOpen(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && bellIsOpen()) { bellOpen(false); $("#bell").focus(); }
  });

  function banner(html) {
    const b = $("#banner");
    b.innerHTML = html || "";
    b.classList.toggle("show", !!html);
  }

  let cur = null;  // the payload being rendered (the diagram helpers below read volumes from it)
  function render(d) {
    cur = d;
    $("#mode").className = `pill ${d.source === "demo" ? "demo" : "live"}`;
    $("#mode").textContent = d.source === "demo" ? "DEMO" : "LIVE";
    const fss = fileSystemsOf(d);
    $("#region").textContent = `${d.region || ""} · ${fss.length > 1 ? `${fss.length} file systems` : d.fsxn?.id || ""}`;
    renderFsFilter(d);
    $("#updated").textContent = `updated ${new Date(d.generatedAt).toLocaleTimeString()}`;
    banner(ui.fetchError ? fetchErrorBanner()
      : (d.errors || []).length ? `Partial data: ${d.errors.map(esc).join(" · ")}` : "");
    const hosts = d.hosts || [];
    const host = findHost(hosts, ui.selected) || hosts[0];
    ui.selected = host ? hk(host) : undefined;
    renderHosts(d, hosts);
    D.renderStage(d, host);
    P.render(d, host);
    renderStorage(d, host);
    renderFlow(host);
    renderEvents(d.events || []);
    renderReadiness(d);
    renderStateBar(d);
    renderBell(d);
    ui.data = d;
    keepPulse();
    syncHeaderHeight();
    if (tip.key) showTip(tip.key);
  }

  // ------------------------------------------------------------ hosts
  // File-system filter, in the Protected hosts panel of the DR status tab. A heat strip (one cell per file system:
  // colour = health, fill = capacity used) gives the fleet at a glance however many there are; the checklist below
  // selects one or several (none selected = all), worst first, with a search box once there are many.
  const HEALTH_RANK = { crit: 0, unknown: 1, warn: 2, ok: 3 };
  const FS_FULL_PCT = 85, FS_SEARCH_MIN = 7, FS_INLINE_MAX = 4;  // up to 4 file systems the list sits inline; more open as a popover
  const fsHealth = (f) => (f.health in HEALTH_RANK ? f.health : "unknown");
  const needsAttention = (f) => fsHealth(f) !== "ok" || fsPct(f) >= FS_FULL_PCT;
  const worstFirst = (a, b) => HEALTH_RANK[fsHealth(a)] - HEALTH_RANK[fsHealth(b)] || fsPct(b) - fsPct(a) || fsName(a).localeCompare(fsName(b));
  const HEALTH_WORD = { crit: "critical", unknown: "no data", warn: "warning", ok: "ok" };
  const fsq = { q: "", open: false };
  document.addEventListener("mousedown", (e) => {
    if (fsq.open && !e.target.closest("#fs-filter") && ui.data) { fsq.open = false; renderFsFilter(ui.data); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && fsq.open && ui.data) { fsq.open = false; renderFsFilter(ui.data); $("#fs-toggle")?.focus(); }
  });
  function fsHostCounts(d) {
    const n = {};
    hostsByFs(d).forEach((g) => { n[g.fs.id] = g.rows.filter((r) => !r.ghost).length; });
    return n;
  }
  function renderFsFilter(d) {
    const fss = fileSystemsOf(d), el = $("#fs-filter");
    el.hidden = fss.length < 2;
    if (el.hidden) { el.dataset.sig = ""; return; }
    for (const id of [...ui.fsSel]) if (!fss.some((f) => f.id === id)) ui.fsSel.delete(id);
    const sorted = [...fss].sort(worstFirst), hosts = fsHostCounts(d), problems = sorted.filter(needsAttention);
    const q = fsq.q.trim().toLowerCase();
    const shown = q ? sorted.filter((f) => [fsName(f), f.id, f.backend, HEALTH_WORD[fsHealth(f)]].some((v) => String(v || "").toLowerCase().includes(q))) : sorted;
    const nSel = ui.fsSel.size;
    const tip = (f) => `${fsName(f)} · ${HEALTH_WORD[fsHealth(f)]} · ${Math.round(fsPct(f))}% SSD full${f.capacity?.poolUsedGiB != null ? ` · pool ${gib(f.capacity.poolUsedGiB)}` : ""} · ${hosts[f.id] || 0} host${hosts[f.id] === 1 ? "" : "s"}`;
    const sig = JSON.stringify([sorted.map((f) => [f.id, fsName(f), fsHealth(f), Math.round(fsPct(f)), hosts[f.id] || 0, f.capacity?.poolUsedGiB ?? null]), [...ui.fsSel], q, fsq.open]);
    if (el.dataset.sig === sig) return;  // rebuild only on change: a refresh never resets focus or scrolling
    el.dataset.sig = sig;
    const keep = el.querySelector(".fsf-list")?.scrollTop || 0, hadFocus = document.activeElement?.closest?.("#fs-filter") ? document.activeElement.dataset.fsId || document.activeElement.id : null;
    const quick = (id, label, on, dis) => `<button type="button" class="fsq ${on ? "on" : ""}" id="${id}" aria-pressed="${!!on}" ${dis ? "disabled" : ""}>${label}</button>`;
    const inline = fss.length <= FS_INLINE_MAX;
    // the checklist: inline for a few file systems, otherwise a popover that floats over the page instead of pushing it down
    const listHtml = `${fss.length >= FS_SEARCH_MIN ? `<input id="fs-q" class="fsf-q" type="search" placeholder="filter ${fss.length} file systems…" value="${esc(fsq.q)}" autocomplete="off" spellcheck="false" aria-label="Filter file systems">` : ""}
      <div class="fsf-list" role="group" aria-label="Select file systems">${shown.map((f) => {
        const h = fsHealth(f), pct = Math.round(fsPct(f)), on = ui.fsSel.has(f.id), n = hosts[f.id] || 0;
        return `<label class="fsr ${on ? "on" : ""}" title="${esc(tip(f))}"><input type="checkbox" data-fs-id="${esc(f.id)}" ${on ? "checked" : ""}>
          <i class="fsdot ${h}"></i><span class="fnm">${esc(fsName(f))}</span><span class="fbar ${h} ${pct >= FS_FULL_PCT ? "full" : ""}" style="--p:${pct}%"></span><span class="fcnt">${n}</span></label>`;
      }).join("") || `<div class="dim fsf-empty">no file system matches “${esc(fsq.q)}”</div>`}</div>`;
    el.innerHTML = `
      <div class="fsf-head"><span class="fsf-title">File systems</span><span class="dim mono">${nSel ? `${nSel} of ${fss.length}` : `all ${fss.length}`}</span>
        ${inline ? "" : `<button type="button" class="fsq fsf-toggle" id="fs-toggle" aria-expanded="${fsq.open}" aria-controls="fs-pop">${fsq.open ? "Close ▴" : "Choose ▾"}</button>`}</div>
      <div class="fsf-strip" role="group" aria-label="File systems overview">${sorted.map((f) => `<button type="button" class="fcell ${fsHealth(f)} ${ui.fsSel.has(f.id) ? "on" : ""} ${nSel && !ui.fsSel.has(f.id) ? "dim" : ""}"
        data-fs-id="${esc(f.id)}" style="--p:${Math.round(fsPct(f))}%" title="${esc(tip(f))}" aria-label="${esc(tip(f))}" aria-pressed="${ui.fsSel.has(f.id)}"></button>`).join("")}</div>
      <div class="fsf-quick">${quick("fs-all", "All", !nSel)}${quick("fs-problems", `Problems${problems.length ? ` <b>${problems.length}</b>` : ""}`, nSel && nSel === problems.length && problems.every((f) => ui.fsSel.has(f.id)), !problems.length)}${nSel ? quick("fs-clear", "Clear ✕", false) : ""}</div>
      ${inline ? listHtml : fsq.open ? `<div class="fsf-pop" id="fs-pop" role="dialog" aria-label="Choose file systems">${listHtml}</div>` : ""}`;
    const list = el.querySelector(".fsf-list");
    if (list) list.scrollTop = keep;  // no list while the popover is closed
    const toggle = (id) => { const next = new Set(ui.fsSel); next.has(id) ? next.delete(id) : next.add(id); setFsSel(next); };
    el.querySelectorAll(".fcell").forEach((b) => b.addEventListener("click", () => toggle(b.dataset.fsId)));
    el.querySelectorAll(".fsr input").forEach((b) => b.addEventListener("change", () => toggle(b.dataset.fsId)));
    $("#fs-toggle")?.addEventListener("click", () => { fsq.open = !fsq.open; fsq.q = ""; renderFsFilter(ui.data); (fsq.open ? ($("#fs-q") || el.querySelector(".fsr input")) : $("#fs-toggle"))?.focus(); });
    $("#fs-all").addEventListener("click", () => setFsSel([]));
    $("#fs-problems").addEventListener("click", () => setFsSel(problems.map((f) => f.id)));
    $("#fs-clear")?.addEventListener("click", () => setFsSel([]));
    const qi = $("#fs-q");
    if (qi) {
      qi.addEventListener("input", () => { fsq.q = qi.value; renderFsFilter(ui.data); const n = $("#fs-q"); n.focus(); n.setSelectionRange(n.value.length, n.value.length); });
      qi.addEventListener("keydown", (e) => { if (e.key === "Escape" && qi.value) { e.stopPropagation(); e.preventDefault(); fsq.q = ""; renderFsFilter(ui.data); $("#fs-q").focus(); } });
    }
    if (hadFocus) (el.querySelector(`[data-fs-id="${CSS.escape(hadFocus)}"]`) || document.getElementById(hadFocus))?.focus();
  }

  function hostCard(d, h, ghost) {
    const prod = h.instances.find((i) => i.production) || {};
    const m = mpio(prod);
    const drills = h.instances.filter((i) => i.role === "drill" && live(i)).length;
    const spans = fsIdsOf(h, d).length;
    if (ghost) {
      return `<div class="host ghost ${hk(h) === ui.selected ? "sel" : ""}" data-host="${esc(hk(h))}"><div class="name">${esc(h.hostname)}</div>
        <span class="dim">also uses this file system · spans ${spans} FS</span></div>`;
    }
    return `<div class="host ${hk(h) === ui.selected ? "sel" : ""} ${h.health === "warn" || h.health === "crit" ? `h-${h.health}` : ""}" data-host="${esc(hk(h))}">
        <span class="hdot ${h.health}"></span>
        <div class="name">${esc(h.hostname)}${spans > 1 ? ` <span class="spans">spans ${spans} FS</span>` : ""}</div>
        <span class="chip st-${h.state}">${STATE_LABEL[h.state] || h.state}</span>${h.readiness?.state === "failed-over" ? "" : readinessBadge(h)}
        <div class="row"><span>MPIO</span><b>${m.exp ? `${m.up}/${m.exp}` : "—"}</b></div>
        <div class="row"><span>Replication</span><b>${esc(h.replication?.state?.toLowerCase().replace(/_/g, " ") || "none")} · ${fmtLag(h.replication?.lagSeconds)}</b></div>
        <div class="row"><span>Volumes</span><b>${h.volumes.length}${drills ? ` · ${drills} drill` : ""}</b></div>
        <div class="row"><span>Data disks</span><b>${(prod.luns || []).length ? `${prod.luns.length} · ${esc(letterRuns(prod.luns.map((l) => l.letter))) || "letters ?"}` : "—"}</b></div>
        ${h.alerts.length ? `<div class="alerts">${h.alerts.map((a) => `<div class="${a.level}">▲ ${esc(a.text)}</div>`).join("")}</div>` : ""}
      </div>`;
  }

  function renderHosts(d, hosts) {
    const fss = fileSystemsOf(d);
    let html;
    if (fss.length < 2) {
      html = hosts.map((h) => hostCard(d, h, false)).join("");  // one file system: the flat list, as always
    } else {
      const selFs = new Set(ui.selected ? fsIdsOf(findHost(hosts, ui.selected) || { fsIds: [] }, d) : []);
      html = hostsByFs(d).filter((g) => fsOn(g.fs.id) || selFs.has(g.fs.id)).map((g) => {
        const own = g.rows.filter((r) => !r.ghost).map((r) => r.h);
        const ready = own.filter((h) => h.readiness?.state === "ready").length;
        const drift = own.filter((h) => ["drift", "failed"].includes(h.readiness?.state)).length;
        const collapsed = ui.fsCollapsed.has(g.fs.id) && !selFs.has(g.fs.id);
        return `<div class="fsgroup ${collapsed ? "collapsed" : ""}"><button type="button" class="fshead" data-fs-toggle="${esc(g.fs.id)}" aria-expanded="${!collapsed}">
          <i class="fsdot ${esc(g.fs.health || "unknown")}"></i><span class="fsn">${esc(fsName(g.fs))}</span>
          <span class="dim">${own.length} host${own.length === 1 ? "" : "s"}${ready ? ` · ${ready} ready` : ""}${drift ? ` · <b class="crit">${drift} drift</b>` : ""} · ${Math.round(fsPct(g.fs))}%</span></button>
          ${collapsed ? "" : g.rows.map((r) => hostCard(d, r.h, r.ghost)).join("") || `<div class="dim">No hosts on this file system.</div>`}</div>`;
      }).join("");
    }
    if (!setHtml($("#host-list"), html || `<div class="dim">No host records under the parameter prefix.</div>`)) return;
    document.querySelectorAll("[data-fs-toggle]").forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.fsToggle;
      ui.fsCollapsed.has(id) ? ui.fsCollapsed.delete(id) : ui.fsCollapsed.add(id);
      if (ui.data) render(ui.data);
    }));
    document.querySelectorAll(".host").forEach((el) => {
      const pick = () => {
        selectHost(el.dataset.host, d);
        if (ui.data) render(ui.data);  // show the selection now, even while a slow poll is in flight
        $(`.host[data-host="${CSS.escape(el.dataset.host)}"]`)?.focus();  // #326: keep the keyboard on the picked card
        tick();
      };
      // #326: a host card is a control: in the tab order, and Enter or Space picks it as a click does
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      el.setAttribute("aria-pressed", String(el.classList.contains("sel")));
      el.addEventListener("click", pick);
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
  }
  // Pick a host the way a host-card click does (a bell deep link too): its file systems' panels and groups open again, and
  // ?host= records it. The tab (#readiness) stays in the URL: a deep link may have just switched to it.
  function selectHost(key, d) {
    ui.selected = key;
    ui.sig = "";
    ui.panelFs = null;  // the drills panel follows the picked host's file system
    const picked = findHost(ui.data?.hosts || d?.hosts || [], key);
    if (picked) fsIdsOf(picked, ui.data || d).forEach((id) => { delete ui.fsOpen[id]; ui.fsCollapsed.delete(id); });  // its panels open again
    const p = new URLSearchParams(location.search);
    p.set("host", key);
    history.replaceState(null, "", `?${p}${location.hash}`);
  }

  // ------------------------------------------------------------ diagram: web/diagram.js (#328), as D (set up before boot)

  // ------------------------------------------------------------ storage
  // A metric sparkline: described in text for screen readers and as a tooltip, and hoverable. The hovered sample lives in
  // ui.hov (not in the DOM) so the 1 s / 10 s redraw does not drop the crosshair while the pointer rests on a chart.
  function spark(values, color, cap, meta) {
    const v = (values || []).filter((x) => x != null), m = meta || {};
    const label = Summary.describeSeries(m.label || "Series", values, m.unit);
    if (v.length < 2) return `<svg viewBox="0 0 100 34" role="img" aria-label="${esc(label)}"><title>${esc(label)}</title><text x="50" y="20" font-size="8" text-anchor="middle" class="t-dim">no data</text></svg>`;
    // a slowly changing series (a storage tier) is scaled to its own range, otherwise its trend is invisible against a zero baseline
    const lo = m.zoom ? Math.min(...v) : 0, max = m.zoom ? Math.max(...v) - lo || 1 : Math.max(cap || 0, ...v) * 1.1 || 1;
    const pts = v.map((y, i) => [(i / (v.length - 1)) * 100, m.zoom ? 30 - ((y - lo) / max) * 26 : 32 - (y / max) * 30]);
    const line = pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(" ");
    const capLine = cap ? `<line x1="0" x2="100" y1="${32 - (cap / max) * 30}" y2="${32 - (cap / max) * 30}" stroke="#f87171" stroke-dasharray="2 2" stroke-width=".6"/>` : "";
    const h = ui.hov && ui.hov.id === m.id ? Math.min(ui.hov.i, v.length - 1) : -1;
    const cross = h >= 0 ? `<line class="xh" x1="${pts[h][0].toFixed(1)}" x2="${pts[h][0].toFixed(1)}" y1="0" y2="34" stroke="#cfe0ff" stroke-width=".8" vector-effect="non-scaling-stroke"/><circle cx="${pts[h][0].toFixed(1)}" cy="${pts[h][1].toFixed(1)}" r="1.8" fill="${color}"/>` : "";
    return `<svg viewBox="0 0 100 34" preserveAspectRatio="none" role="img" aria-label="${esc(label)}" data-spark="${esc(m.id || "")}" data-n="${v.length}"><title>${esc(label)}</title>${capLine}
      <path d="${line} L100 34 L0 34Z" fill="${color}" opacity=".15"/><path d="${line}" fill="none" stroke="${color}" stroke-width="1.4" vector-effect="non-scaling-stroke"/>${cross}</svg>`;
  }
  // the hovered sample for a tile, or null: it replaces the big number while the pointer is on the chart
  const hovRead = (id, values, fmt) => {
    if (!ui.hov || ui.hov.id !== id) return null;
    const v = (values || []).filter((x) => x != null), i = Math.min(ui.hov.i, v.length - 1), back = v.length - 1 - i;
    return i >= 0 && v[i] != null ? { val: fmt(v[i]), ago: back ? `${back} ago` : "latest" } : null;
  };
  const redrawStorage = () => ui.data && renderStorage(ui.data, findHost(ui.data.hosts || [], ui.selected));
  // #326: a hover changes one tile's number: swap that tile only, not the panel of every file system
  function redrawSparkTile(id) {
    if (!ui.data || id == null) return;
    const tpl = document.createElement("template");
    tpl.innerHTML = storageHtml(ui.data, findHost(ui.data.hosts || [], ui.selected));
    const sel = `svg[data-spark="${CSS.escape(id)}"]`;
    const fresh = tpl.content.querySelector(sel)?.closest(".tile"), old = $("#storage").querySelector(sel)?.closest(".tile");
    if (fresh && old) old.replaceWith(fresh); else redrawStorage();
    delete $("#storage").dataset.html;  // the panel no longer matches its recorded markup: the next render writes it
  }
  document.addEventListener("mousemove", (e) => {
    const svg = e.target.closest?.("svg[data-spark]");
    // the chart under the pointer is replaced on every refresh, so no mouseout arrives when it leaves: any move outside a chart clears it
    if (!svg) { if (ui.hov) { const was = ui.hov.id; ui.hov = null; redrawSparkTile(was); } return; }
    const r = svg.getBoundingClientRect(), n = +svg.dataset.n;
    const i = Math.max(0, Math.min(n - 1, Math.round(((e.clientX - r.left) / r.width) * (n - 1))));
    if (ui.hov && ui.hov.id === svg.dataset.spark && ui.hov.i === i) return;
    ui.hov = { id: svg.dataset.spark, i };
    redrawSparkTile(ui.hov.id);
  });
  document.addEventListener("mouseleave", () => { if (ui.hov) { const was = ui.hov.id; ui.hov = null; redrawSparkTile(was); } });
  const last = (a) => (a && a.length ? a[a.length - 1] : null);

  function renderStorage(d, host) {
    let wrote = false;  // a volume line under the keyboard keeps it over a redraw
    DrillPanel.keepPlace($("#storage"), () => { wrote = setHtml($("#storage"), storageHtml(d, host)); }, document.activeElement);
    if (!wrote || fileSystemsOf(d).length < 2) return;
    document.querySelector("[data-fleet-over]")?.addEventListener("click", (e) => setFsSel(e.currentTarget.dataset.fleetOver.split(",")));
    document.querySelectorAll("[data-fs-open]").forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.fsOpen, cur = b.getAttribute("aria-expanded") === "true";
      ui.fsOpen[id] = !cur;
      renderStorage(ui.data, findHost(ui.data.hosts || [], ui.selected));
    }));
  }

  function storageHtml(d, host) {
    const fss = fileSystemsOf(d), multi = fss.length > 1;
    if (!multi) {  // one file system: the panel as it always was
      return `<h3>FSx for NetApp ONTAP</h3>${fsPanelBody(d, host, d.fsxn || {}, d.volumes || [])}`;
    }
    const mine = new Set(host ? fsIdsOf(host, d) : []);
    return `<h3>FSx for NetApp ONTAP · ${fss.length} file systems</h3>${fleetStrip(fss)}` + fss.map((f) => {
      const vols = (d.volumes || []).filter((v) => volFs(v, d) === f.id);
      const open = ui.fsOpen[f.id] ?? (ui.fsSel.has(f.id) || mine.has(f.id));
      const m = f.metrics || {}, pct = fsPct(f);
      return `<div class="fspanel ${open ? "open" : ""}"><button type="button" class="fshead" data-fs-open="${esc(f.id)}" aria-expanded="${open}">
        <i class="fsdot ${esc(f.health || "unknown")}"></i><span class="fsn">${esc(fsName(f))}</span>
        <span class="dim mono fssum">${[`SSD ${pct.toFixed(0)}%`, f.capacity?.poolUsedGiB != null ? `pool ${gib(f.capacity.poolUsedGiB)}` : null, `${last(m.iops) != null ? Math.round(last(m.iops)) : "—"} iops`, `${last(m.latency)?.toFixed?.(2) ?? "—"} ms`, `${vols.length} vol`,
          f.health === "warn" || f.health === "crit" ? `<b class="${f.health}">${f.health}</b>` : f.health === "unknown" ? `<b class="warn">unknown</b>` : null].filter(Boolean).map((x) => `<span class="tok">${x}</span>`).join(" · ")}</span></button>
        ${open ? fsPanelBody(d, host, f, vols) : ""}</div>`;
    }).join("");
  }

  // a thin SSD | capacity pool split under a volume row's usage bar; drawn only when part of the volume has tiered out
  const tierRow = (v) => { const t = Drives.tier(v);
    return t.has && t.poolGiB > 0 ? `<span class="tsplit mini" title="${esc(`${gib(t.ssdGiB)} on SSD · ${gib(t.poolGiB)} in the capacity pool (${Math.round(t.poolPct * 100)}%)`)}"><i class="ssd" style="width:${((1 - t.poolPct) * 100).toFixed(1)}%"></i><i class="pool" style="width:${(t.poolPct * 100).toFixed(1)}%"></i></span>` : ""; };
  // The two tiers, each with the encoding that is honest for it. The SSD tier is provisioned, so it is a bar against its size with the
  // 85% critical line marked. The capacity pool grows on demand and has no size: a number, its share of the data, and a two-hour trend.
  function tiersCard(f) {
    const cap = f.capacity || {}, m = f.metrics || {}, t = Drives.fsTier(cap), pool = t.poolUsedGiB != null, id = esc(f.id);
    const hv = pool ? hovRead(`${f.id}|pool`, m.poolUsed, (x) => gib(x)) : null;
    const ssdPct = Math.min(100, t.ssdPct * 100);
    return `<div class="tile wide tiers">
      <div class="trow"><div class="thead" data-tip="fs|${id}"><span class="k">SSD tier</span><span class="v">${gib(t.ssdUsedGiB)} <small>of ${gib(t.ssdTotalGiB)} · ${Math.round(ssdPct)}%</small></span></div>
        <div class="bullet ${t.ssdLevel}" role="img" aria-label="${esc(`SSD tier ${Math.round(ssdPct)}% full; critical at ${Math.round(Drives.SSD_CRIT * 100)}%`)}"><i style="width:${ssdPct.toFixed(1)}%"></i><b class="tick" style="left:${Drives.SSD_CRIT * 100}%" title="Critical at ${Math.round(Drives.SSD_CRIT * 100)}%"></b></div></div>
      ${pool ? `<div class="trow"><div class="thead" data-tip="fs|${id}"><span class="k">Capacity pool</span><span class="v">${hv ? hv.val : gib(t.poolUsedGiB)} <small title="The capacity pool has no size limit">${hv ? esc(hv.ago) : `${Math.round(t.poolShare * 100)}% of data`}</small></span></div>
        ${spark(m.poolUsed, "#b9c8de", 0, { id: `${f.id}|pool`, label: "Capacity pool", unit: "GiB", zoom: true })}</div>` : ""}
      <div class="dim mono tmeta">${esc(f.lifecycle || "")} · ${f.throughputCapMBps ?? "—"} MBps provisioned</div></div>`;
  }
  // exact figures for a file system's tiers, with the split of its data
  function fsTip(d, f) {
    const t = Drives.fsTier(f.capacity), pool = t.poolUsedGiB != null;
    return `<div class="dp narrow"><div class="tip-h"><b>${esc(fsName(f))}</b><span class="chip">file system</span></div>
      <div class="dp-sum"><span class="cnt">SSD ${gib(t.ssdUsedGiB)} of ${gib(t.ssdTotalGiB)}</span><span class="dim">${Math.round(t.ssdPct * 100)}% · ${gib(Math.max(0, t.ssdTotalGiB - t.ssdUsedGiB))} free</span></div>
      ${pool ? `<div class="dp-tier"><div class="tsplit"><i class="ssd" style="width:${((1 - t.poolShare) * 100).toFixed(1)}%"></i><i class="pool" style="width:${(t.poolShare * 100).toFixed(1)}%"></i></div>
        <div class="tleg"><span><b class="sw ssd"></b>SSD ${gib(t.ssdUsedGiB)}</span><span><b class="sw pool"></b>Capacity pool ${gib(t.poolUsedGiB)}</span><span class="dim">${Math.round(t.poolShare * 100)}% tiered</span></div>
        <div class="dp-meta"><span>The capacity pool has no provisioned size: it grows as data cools out of the SSD tier.</span></div></div>` : `<div class="dp-meta"><span>No capacity pool figure was reported for this file system.</span></div>`}</div>`;
  }
  // totals over the file systems being shown
  function fleetStrip(fss) {
    const t = Drives.fleetTier(fss.filter((f) => fsOn(f.id))), lvl = Drives.ssdLevel(t.ssdPct), pct = Math.min(100, t.ssdPct * 100);
    return `<div class="fleet" role="group" aria-label="Totals for the file systems shown">
      <div class="frow"><span class="k">SSD</span><span class="v">${gib(t.ssdUsedGiB)} <small>of ${gib(t.ssdTotalGiB)} · ${Math.round(pct)}%</small></span></div>
      <div class="bullet ${lvl}"><i style="width:${pct.toFixed(1)}%"></i><b class="tick" style="left:${Drives.SSD_CRIT * 100}%"></b></div>
      <div class="frow">${t.poolUsedGiB != null ? `<span class="k">Capacity pool</span><span class="v">${gib(t.poolUsedGiB)} <small>${t.poolCount} of ${t.count} file systems</small></span>` : ""}
        ${ui.fsSel.size ? `<span class="dim">${t.count} selected</span>` : ""}${t.over.length ? `<button type="button" class="fsq over" data-fleet-over="${esc(t.over.join(","))}">${t.over.length} over ${Math.round(Drives.SSD_CRIT * 100)}%</button>` : ""}</div></div>`;
  }
  // the iSCSI LIFs as SVM rows by node columns: each SVM has its own pair, and a LIF sits under the node it is on now
  function endpointTile(d, host, f) {
    const { nodes, rows } = Topology.endpoints(f);
    const mine = host && fsIdsOf(host, d).includes(f.id) ? host.svm : null;
    const lif = (l) => `<div><span class="dot ${l.state === "up" ? "up" : "down"}"></span>${esc(l.ip)}${l.state === "up" ? "" : " down"}${l.home ? "" : ' <span title="away from its home node">⇄</span>'}</div>`;
    const cell = (lifs) => (lifs.length ? `<td class="${lifs.every((l) => l.state === "up") ? "up" : "down"}">${lifs.map(lif).join("")}</td>` : "<td>—</td>");
    return `<div class="tile eps"><div class="k">iSCSI endpoints</div><table class="eptable"><thead><tr><th>SVM</th>${nodes.map((n) => `<th title="${esc(n.name)}">node ${esc(String(n.name).slice(-2))}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r) => `<tr${r.svm && r.svm === mine ? ' class="sel"' : ""}><th>${esc(r.svm || "—")}</th>${r.readFailed ? `<td colspan="${Math.max(1, nodes.length)}">could not be read</td>` : r.cells.map(cell).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  function fsPanelBody(d, host, f, volumes) {
    const m = f.metrics || {};
    const now = Date.now();
    const mine = host ? Topology.claimedKeys(d, host) : new Set();
    // one line per production volume (and per volume that only its clones remember), in SVM order
    const svmOf = (p) => p.key.split("|")[1], order = Topology.svmsOf(f).map((s) => s.name);
    const rank = (p) => (order.includes(svmOf(p)) ? order.indexOf(svmOf(p)) : order.length);
    const lines = Topology.parents(d, volumes).sort((a, b) => rank(a) - rank(b));
    const several = new Set(lines.map(svmOf)).size > 1;
    return `<div class="tiles">
        ${tiersCard(f)}
        ${[["tp", "Throughput", m.throughput, (x) => x.toFixed(1), "MBps", f.throughputCapMBps, "#7f9bc4"], ["io", "IOPS", m.iops, (x) => Math.round(x), "", 0, "#7f9bc4"], ["lat", "Latency", m.latency, (x) => x.toFixed(2), "ms", 0, "#7f9bc4"]]
          .map(([k, label, vals, fmt, unit, capv, color]) => { const hv = hovRead(`${f.id}|${k}`, vals, fmt);
            return `<div class="tile"><div class="k">${label}</div><div class="v">${hv ? hv.val : last(vals) != null ? fmt(last(vals)) : "—"} <small>${hv ? esc(hv.ago) : esc(unit)}</small></div>${spark(vals, color, capv, { id: `${f.id}|${k}`, label, unit })}</div>`; }).join("")}
        ${endpointTile(d, host, f)}
      </div>
      <div class="list">${lines.map((p, i) => `${several && (!i || svmOf(p) !== svmOf(lines[i - 1])) ? `<h4>SVM ${esc(svmOf(p))}</h4>` : ""}${
        volumeLine(d, p, volumes, mine.has(p.key), now)}`).join("")}</div>`;
  }
  // a volume's line in the side panel: how full it is and its clones at a glance; a click compares them in the drills panel
  function volumeLine(d, p, volumes, mine, now) {
    const v = p.volume;
    const clones = volumes.filter((c) => c.kind === "clone" && Topology.volKey({ ...c, name: c.parent || c.name }, d) === p.key);
    const past = clones.some((c) => c.expiresAt && Date.parse(c.expiresAt) < now);
    const what = v ? `${p.name}: ${gib(v.usedGiB)} of ${gib(v.sizeGiB)} used · ${v.iops ?? "—"} iops · ${v.latencyMs ?? "—"} ms` : `${p.name}: the volume is not listed`;
    return `<button type="button" class="vline" data-open-vol="${esc(p.key)}" style="${mine ? "" : "opacity:.55"}" data-focus="vol:${esc(p.key)}" title="${esc(`${what} · show in Volumes and drills`)}">
        <span class="nm">${esc(p.name)}</span>
        <span>${clones.length ? `<span class="more">+${clones.length} clone${clones.length === 1 ? "" : "s"}</span>` : ""}${past ? ' <span class="past">past TTL</span>' : ""}</span>
        <span class="bar"><span style="width:${v && v.sizeGiB ? Math.min(100, (v.usedGiB / v.sizeGiB) * 100) : 0}%"></span></span>${v ? tierRow(v) : ""}</button>`;
  }

  // a side-panel volume opens in the drills panel: in its host's table, or in the SVM's "Other volumes"
  function openVolume(key) {
    const d = ui.data;
    if (!d) return;
    const loc = Topology.locate(d, key, ui.selected), sel = findHost(d.hosts || [], ui.selected);
    ui.panelFs = null;
    if (sel && loc.hostKey === hk(sel)) ui.scope = "host";
    else if (sel && fsIdsOf(sel, d).includes(loc.fsId)) ui.scope = "all";
    else if (loc.hostKey) { selectHost(loc.hostKey, d); ui.scope = "host"; }
    else { ui.scope = "all"; ui.panelFs = loc.fsId; }
    ui.hostOpen.set(loc.table, true);
    render(d);
    pulse(`#drills [data-host="${CSS.escape(loc.table)}"] [data-vol="${CSS.escape(key)}"]`);
  }
  $("#storage").addEventListener("click", (e) => {
    const line = e.target.closest?.("[data-open-vol]");
    if (line) openVolume(line.dataset.openVol);
  });

  // ------------------------------------------------------------ pipeline
  function renderFlow(host) {
    const el = $("#flow");
    if (!host) { setHtml(el, ""); return; }
    const withWf = host.instances.filter((i) => i.workflow);
    const order = (s) => (/InProgress|Pending|Waiting/.test(s) ? 0 : /Failed|TimedOut/.test(s) ? 1 : 2);
    withWf.sort((a, b) => order(a.workflow.status) - order(b.workflow.status) || (b.workflow.started || "").localeCompare(a.workflow.started || ""));
    const inst = withWf[0];
    if (!inst) {
      setHtml(el, `<h3>Post-launch pipeline</h3><div class="dim">No post-launch run for ${esc(host.hostname)} in the last 24 h.</div>`);
      return;
    }
    const wf = inst.workflow;
    const prepare = inst.role === "drill" ? "FlexClone" : "Fence + rotate IQN";
    const steps = [{ name: "Trigger", status: wf.trigger || "Success" }, ...wf.steps];
    setHtml(el, `<h3>Post-launch pipeline</h3>
      <div class="flow-head"><b>${esc(inst.instanceId)}</b><span>${inst.role}</span><span>${esc(wf.status)}</span><span>started ${ago(wf.started)} ago</span></div>
      <div class="pipe">${steps.map((s, n) => `${n ? `<div class="link ${steps[n - 1].status === "Success" ? "done" : ""}"></div>` : ""}
        <div class="step ${esc(s.status)}"><div class="ball">${s.status === "Success" ? "✓" : /Failed|TimedOut|Cancelled/.test(s.status) ? "✕" : n + 1}</div>
        ${s.name === "Prepare" ? `Prepare<br><span class="dim">${prepare}</span>` : STEP_LABEL[s.name] || esc(s.name)}</div>`).join("")}</div>`);
  }

  // ------------------------------------------------------------ events
  function renderEvents(events) {
    setHtml($("#event-list"), events.map((e) => `<li class="${e.level}"><span class="tm">${Date.now() - Date.parse(e.time) > 12 * 3600e3 ? `${ago(e.time)} ago` : new Date(e.time).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span><span>${esc(e.text)}</span></li>`).join("")
      || `<li><span></span><span class="dim">No events in the last 24 h.</span></li>`);
  }

  // ------------------------------------------------------------ floating detail panel
  const tip = { key: null, pinned: false, x: 0, y: 0, anchor: null, src: null, html: "", timer: 0 };
  const tipEl = $("#tip");
  const bar = (f) => `<div class="tbar ${level(f.pct)} ${f.src === "ontap" ? "est" : ""}"><span style="width:${Math.min(100, f.pct * 100).toFixed(1)}%"></span></div>`;

  // ---- instance drive panel: a tile map for many drives, a compact table for a few, always with the same controls
  const dpReads = {};  // readout HTML per drive key, so hovering a tile updates the readout line without redrawing the panel
  const DP_MEASURE = { windows: "Windows", storage: "Storage" };
  const dpPct = (p) => `${Math.round(p * 100)}%`;
  const dpName = (t) => (t.letter ? `${t.letter}:` : "•");
  function dpReadout(t, mode) {
    if (t.missing) return `<b>${esc(dpName(t))}</b> ${esc(t.label || "")} <span class="dim mono">${esc(t.short || "")}</span> · not attached`;
    const win = t.fsSizeGiB ? `${dpPct(t.winPct)} <span class="dim">${gib(t.fsUsedGiB)} of ${gib(t.fsSizeGiB)}</span>` : `<span class="dim">no guest report</span>`;
    return `<b>${esc(dpName(t))}</b> ${esc(t.label || "—")} <span class="dim mono">${esc(t.short)}</span>${t.kind === "clone" ? ' <span class="kind clone">CLONE</span>' : ""}
      · ${gib(t.sizeGiB)} · Windows ${win} · Storage ${dpPct(t.ontapPct)} <span class="dim">${gib(t.usedGiB)} written</span>`;
  }
  function dpTile(t, instId, role) {
    const sel = ui.drv.sel === `${instId}|${t.key}`, k = esc(t.key);
    if (t.missing) return `<button type="button" class="dt miss ${esc(t.state)} ${sel ? "on" : ""}" data-drive="${k}" aria-label="${esc(`${dpName(t)} not attached`)}"><i></i><span>${esc(t.letter || "•")}</span></button>`;
    return `<button type="button" class="dt ${esc(role)} ${t.level} ${t.kind === "clone" ? "clone" : ""} ${t.src === "ontap" ? "est" : ""} ${sel ? "on" : ""}" data-drive="${k}"
      aria-label="${esc(`${dpName(t)} ${t.label || ""}, ${dpPct(t.pct)} full`)}"><i style="height:${Math.max(2, Math.round(t.pct * 100))}%"></i><span>${esc(t.letter || "•")}</span></button>`;
  }
  const dpSeg = (mode) => `<span class="seg" role="group" aria-label="What the fill measures">${Object.entries(DP_MEASURE).map(([k, v]) => `<button type="button" data-mode="${k}" aria-pressed="${mode === k}"
      title="${k === "windows" ? "Space the Windows file system has allocated (the guest's view)" : "Blocks ONTAP has actually written to the thin LUN (what the FSxN volume consumes)"}">${v}</button>`).join("")}</span>`;
  function instTip(d, inst) {
    const m = D.driveModel(d, inst), role = inst.role, instId = inst.instanceId;
    const state = m.missingState;
    for (const t of m.missing) t.state = state;
    for (const key of Object.keys(dpReads)) delete dpReads[key];
    [...m.tiles, ...m.missing].forEach((t) => { dpReads[t.key] = dpReadout(t, m.mode); });
    const sel = ui.drv.sel && ui.drv.sel.startsWith(`${instId}|`) ? ui.drv.sel.slice(instId.length + 1) : null;
    const gap = m.expected > m.attached;
    const fresh = !m.report.has ? `<span class="fresh warn" title="No guest disk report yet: drive letters are unknown and the fill shows ONTAP usage">No guest report</span>`
      : `<span class="fresh ${m.report.stale ? "warn" : ""}" title="${m.report.stale ? "The guest report refreshes every 30 minutes; letters and Windows usage may be out of date" : "When the guest last reported its disks"}">Reported ${dur(m.report.ageMin * 60)} ago</span>`;
    const seg = dpSeg(m.mode);
    const over = m.over.length ? `<div class="dp-over" title="Over 75% is amber, over 90% is red">${m.over.map((t) => `<button type="button" class="ov ${t.level}" data-pick="${esc(t.key)}">${esc(dpName(t))} ${dpPct(t.pct)}</button>`).join("")}</div>` : "";
    let body;
    if (m.layout === "map") {
      const host = (d.hosts || []).find((h) => h.instances.includes(inst)), mine = host ? hostVolumes(d, host) : d.volumes || [];
      const vol = (name) => mine.find((v) => v.name === name) || mine.find((v) => v.parent === name);
      body = `<div class="dp-map" role="group" aria-label="Drives by volume">${m.groups.map((g) => {
        const v = vol(g.name), vp = v && v.sizeGiB ? Math.min(100, ((v.usedGiB || 0) / v.sizeGiB) * 100) : null;
        return `<div class="dp-grp"><div class="dp-gh"><b class="mono">${esc(g.name)}</b><span class="dim">${g.count === g.tiles.length ? `${g.count} drive${g.count === 1 ? "" : "s"} · ${gib(g.sizeGiB)}` : `${g.count} of ${g.tiles.length} drives`}</span>${vp == null ? "" : `<span class="gbar" title="Volume ${Math.round(vp)}% full"><i style="width:${vp}%"></i></span>`}</div>
          <div class="dp-tiles">${g.tiles.map((t) => dpTile(t, instId, role)).join("")}</div></div>`;
      }).join("")}</div>`;
    } else {
      const rows = [...m.tiles, ...m.missing].map((t) => t.missing
        ? `<tr class="miss ${esc(state)}" data-drive="${esc(t.key)}"><td><span class="drv">${esc(dpName(t))}</span></td><td>${esc(t.label || "—")}</td><td class="mono dim">${esc(t.short || "")}</td><td class="dim">not attached</td></tr>`
        : `<tr data-drive="${esc(t.key)}" class="${sel === t.key ? "on" : ""}"><td><span class="drv ${t.level}">${esc(dpName(t))}</span></td><td>${esc(t.label || "—")}${t.kind === "clone" ? ' <span class="kind clone">CLONE</span>' : ""}</td>
          <td class="mono dim">${esc(t.short)}</td><td class="fullcol"><div class="tbar ${t.level} ${t.src === "ontap" ? "est" : ""}"><span style="width:${Math.round(t.pct * 100)}%"></span></div>
          <span class="dim">${t.src === "ontap" ? `${gib(t.usedGiB)} of ${gib(t.sizeGiB)}` : `${gib(t.fsUsedGiB)} of ${gib(t.fsSizeGiB)}`}</span></td></tr>`).join("");
      body = `<table class="tip-t dp-table"><thead><tr><th>Drive</th><th>Label</th><th>LUN</th><th>${m.mode === "storage" ? "Written" : "Used"}</th></tr></thead><tbody>${rows}</tbody></table>`;
    }
    const read = sel && dpReads[sel] ? dpReads[sel] : "";
    return `<div class="dp" data-inst="${esc(instId)}"><div class="tip-h"><b>${esc(inst.name || instId)}</b><span class="chip role-${esc(role)}">${esc(role)}</span><span class="dim mono">${esc(instId)}</span>
        ${tip.pinned ? `<button type="button" class="dp-x" aria-label="Close drive panel">✕</button>` : ""}</div>
      <div class="dp-sum"><span class="cnt ${gap ? (state === "pending" ? "pend" : "bad") : ""}">${gap ? `${m.attached} of ${m.expected} drives` : `${m.attached} drive${m.attached === 1 ? "" : "s"} · ${gib(m.totalGiB)}`}</span>${fresh}${seg}</div>
      ${over}${body}<div class="dp-read" aria-live="polite">${read}</div></div>`;
  }

  // The popup of a tank that stands for several clones of one volume: one row per clone, numbered as its host's drills.
  function stackTip(d, fsId, svm, parent) {
    const clones = (d.volumes || []).filter((v) => v.kind === "clone" && v.parent === parent && volFs(v, d) === fsId && (v.svm || "") === svm);
    const now = Date.now();
    const rows = [...new Set(clones.map((v) => v.host))].flatMap((name) => {
      const mine = clones.filter((v) => v.host === name);
      const host = (d.hosts || []).find((h) => h.hostname === name && sameSvm({ svm }, h) && fsIdsOf(h, d).includes(fsId));
      const drills = host ? Topology.drills(d, host, now) : Topology.drillsFrom(mine, [], now);
      const number = new Map(drills.map((x) => [x.id, x.n]));
      return mine.map((v) => ({ v, n: number.get(v.owner || "unknown") || 0 })).sort((a, b) => a.n - b.n);
    });
    if (!rows.length) return "";
    const ttl = (v) => {
      const left = (Date.parse(v.expiresAt) - now) / 1000;
      return Number.isNaN(left) ? "—" : left < 0 ? `<span class="past">past TTL by ${dur(-left)}</span>` : `${dur(left)} left`;
    };
    return `<div class="dp"><div class="tip-h"><b class="mono">${esc(parent)}</b><span class="kind clone">${rows.length} FLEXCLONES</span></div>
      <table class="tip-t dp-table"><thead><tr><th>Drill</th><th>Host</th><th>Instance</th><th>Age</th><th>TTL</th><th>ONTAP used</th><th>QoS</th></tr></thead><tbody>${rows.map(({ v, n }) => `<tr>
        <td>#${n}</td><td>${esc(v.host || "—")}</td><td class="mono" title="${esc(v.owner || "")}">${v.owner ? esc(Topology.short(v.owner)) : "—"}</td><td class="num">${ago(v.createdAt)}</td>
        <td>${ttl(v)}</td><td class="num">${gib(v.usedGiB)}</td><td class="mono">${esc(v.qos || "—")}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // Volume popup: the same header, controls and drive badges as the instance drive panel, plus where the data lives (SSD or capacity pool).
  function volTip(d, v) {
    const owners = {}, mode = ui.drv.mode, tr = Drives.tier(v);
    (d.hosts || []).filter((h) => (!v.fsId || fsIdsOf(h, d).includes(v.fsId)) && sameSvm(v, h)).forEach((h) => h.instances.filter(live).forEach((i) => (i.luns || []).forEach((l) => { owners[l.lun] = `${h.hostname} ${i.role}`; })));
    const pct = v.sizeGiB ? Math.round((v.usedGiB / v.sizeGiB) * 100) : 0;
    const meta = v.kind === "clone" ? `<div class="dp-meta"><span>clone of <b class="mono">${esc(v.parent)}</b></span>${v.owner ? `<span>owner <span class="mono">${esc(v.owner)}</span></span>` : ""}${v.qos ? `<span>QoS <span class="mono">${esc(v.qos)}</span></span>` : ""}</div>` : "";
    const tierHtml = tr.has ? `<div class="dp-tier"><div class="tsplit" role="img" aria-label="${esc(`${gib(tr.ssdGiB)} on SSD, ${gib(tr.poolGiB)} in the capacity pool`)}"><i class="ssd" style="width:${((1 - tr.poolPct) * 100).toFixed(1)}%"></i><i class="pool" style="width:${(tr.poolPct * 100).toFixed(1)}%"></i></div>
      <div class="tleg"><span><b class="sw ssd"></b>SSD ${gib(tr.ssdGiB)}</span><span><b class="sw pool"></b>Capacity pool ${gib(tr.poolGiB)}</span>${tr.policyLabel ? `<span class="pol" title="${esc(tr.policyTip || "")}">${esc(tr.policyLabel)}</span>` : ""}</div></div>` : "";
    const rows = [...(v.luns || [])].sort((x, y) => Drives.byLunName(x.name, y.name)).map((l) => {
      const f = Drives.measure(l, mode), lvl = Drives.level(f.pct);
      const text = mode === "storage" || !l.fsSizeGiB ? `${gib(l.usedGiB)} of ${gib(l.sizeGiB)}` : `${gib(l.fsUsedGiB)} of ${gib(l.fsSizeGiB)}`;
      return `<tr><td><span class="drv ${lvl}">${esc(l.letter ? l.letter.split(",")[0] + ":" : "—")}</span></td>
        <td class="mono" title="${esc(`serial ${l.serial || "?"}`)}">${esc(l.name)}</td><td>${esc(owners[l.lun] || (l.igroups || []).join(", ") || "unmapped")}</td><td class="num">${gib(l.sizeGiB)}</td>
        <td class="fullcol"><div class="tbar ${lvl} ${f.src === "ontap" && mode !== "storage" ? "est" : ""}"><span style="width:${Math.round(f.pct * 100)}%"></span></div><span class="dim">${text}</span></td></tr>`;
    }).join("");
    return `<div class="dp"><div class="tip-h"><b class="mono">${esc(v.name)}</b><span class="kind ${v.kind}">${v.kind === "clone" ? "FLEXCLONE" : "PROD"}</span>
        ${tip.pinned ? `<button type="button" class="dp-x" aria-label="Close volume panel">✕</button>` : ""}</div>${meta}
      <div class="dp-sum"><span class="cnt" title="Volume space used, including snapshots">${gib(v.usedGiB)} of ${gib(v.sizeGiB)}</span><span class="dim">${pct}% · ${v.iops ?? "—"} IOPS · ${v.latencyMs ?? "—"} ms</span>${dpSeg(mode)}</div>
      ${tierHtml}
      <table class="tip-t dp-table"><thead><tr><th>Drive</th><th>LUN</th><th>Mapped to</th><th>Size</th><th>${mode === "storage" ? "Written" : "Used"}</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="dim">no LUNs</td></tr>'}</tbody></table></div>`;
  }
  function showTip(key) {
    const d = ui.data;
    const [kind, id, second, third] = key.split("|");  // inst|id · fs|id · vol|name|fsId|svm · stack|fsId|svm|parent
    let html = "";
    tip.anchor = null;
    if (d && kind === "inst") {
      const inst = (d.hosts || []).flatMap((h) => h.instances).find((i) => i.instanceId === id);
      if (inst) html = instTip(d, inst);
      // the drive panel sits beside the instance card, never over it
      const card = document.querySelector(`svg g.inst[data-k="inst-${CSS.escape(id)}"] rect.card`);
      if (card) tip.anchor = card.getBoundingClientRect();
    } else if (d && kind === "fs") {
      const f = fileSystemsOf(d).find((x) => x.id === id);
      if (f) html = fsTip(d, f);
    } else if (d && (kind === "vol" || kind === "stack")) {
      if (kind === "stack") html = stackTip(d, id, second, third);
      else {
        const v = (d.volumes || []).find((x) => x.name === id && volFs(x, d) === second && (x.svm || "") === third);
        if (v) html = volTip(d, v);
      }
      const src = tip.src && document.contains(tip.src) ? tip.src : document.querySelector(`[data-tip="${CSS.escape(key)}"]`);
      if (src) tip.anchor = src.getBoundingClientRect();
    }
    if (!html) return hideTip();
    tip.key = key;
    const full = html + (tip.pinned && (kind === "inst" || kind === "vol") ? "" : `<div class="tip-foot">${tip.pinned ? "📌 pinned · Esc or click outside to close" : "click to pin"}</div>`);
    tipEl.classList.add("show");
    tipEl.classList.toggle("pinned", tip.pinned);
    tipEl.classList.toggle("live", kind === "inst" || kind === "vol");  // both panels have controls, so they take the pointer
    if (tip.html !== full) {  // redraw only on change: a refresh must not reset scroll position or keyboard focus
      const had = tipEl.contains(document.activeElement) ? document.activeElement.dataset.drive || document.activeElement.dataset.mode : null, keep = tipEl.scrollTop;
      tipEl.innerHTML = full;
      tip.html = full;
      tipEl.scrollTop = keep;
      if (had) (tipEl.querySelector(`[data-drive="${CSS.escape(had)}"]`) || tipEl.querySelector(`[data-mode="${CSS.escape(had)}"]`))?.focus();
    }
    placeTip();
  }
  function placeTip() {
    const r = tipEl.getBoundingClientRect(), pad = 14;
    let x, y;
    if (tip.anchor) {  // beside the card: right of it, else left; top-aligned with it and kept on screen
      const a = tip.anchor, gap = 26;  // clear of the card's security-group outline
      x = a.right + gap;
      if (x + r.width > innerWidth - 8) x = Math.max(8, a.left - r.width - gap);
      y = Math.min(Math.max(8, a.top - 12), Math.max(8, innerHeight - r.height - 8));
    } else {
      x = tip.x + pad; y = tip.y + pad;
      if (x + r.width > innerWidth - 8) x = Math.max(8, tip.x - r.width - pad);
      if (y + r.height > innerHeight - 8) y = Math.max(8, innerHeight - r.height - 8);
    }
    tipEl.style.left = `${x}px`;
    tipEl.style.top = `${y}px`;
  }
  function hideTip() { clearTimeout(tip.timer); tip.key = null; tip.pinned = false; tip.html = ""; tipEl.classList.remove("show", "pinned", "live"); }
  const redrawTip = () => { tip.html = ""; if (tip.key) showTip(tip.key); };
  const dpPick = (key, focus) => {
    const instId = tip.key.split("|")[1];
    ui.drv.sel = `${instId}|${key}`;
    redrawTip();
    if (focus) tipEl.querySelector(`[data-drive="${CSS.escape(key)}"]`)?.focus();
  };

  document.addEventListener("mousemove", (e) => {
    if (tip.pinned) return;
    if (e.target.closest?.("#tip")) { clearTimeout(tip.timer); return; }  // the drive panel can be entered
    const t = e.target.closest?.("[data-tip]");
    if (!t) {
      if (tip.key && !tip.timer) tip.timer = setTimeout(() => { tip.timer = 0; if (!tip.pinned) hideTip(); }, 250);  // a short grace to cross the gap to the panel
      return;
    }
    clearTimeout(tip.timer); tip.timer = 0;
    tip.x = e.clientX; tip.y = e.clientY;
    if (tip.key !== t.dataset.tip) { tip.src = t; showTip(t.dataset.tip); } else placeTip();
  });
  document.addEventListener("click", (e) => {
    const inTip = e.target.closest("#tip");
    if (inTip) {  // the drive panel's own controls
      const x = e.target.closest(".dp-x"), mode = e.target.closest("[data-mode]"), pick = e.target.closest("[data-pick]"), drive = e.target.closest("[data-drive]");
      if (x) return hideTip();
      if (mode) { ui.drv.mode = mode.dataset.mode; redrawTip(); tipEl.querySelector(`[data-mode="${mode.dataset.mode}"]`)?.focus(); return; }
      if (pick) return dpPick(pick.dataset.pick, true);
      if (drive) { tip.pinned = true; return dpPick(drive.dataset.drive, true); }
      if (tip.key?.startsWith("inst|") || tip.key?.startsWith("vol|")) { tip.pinned = true; redrawTip(); }  // any click in a panel pins it
      return;
    }
    const t = e.target.closest("[data-tip]");
    if (!t) return hideTip();
    tip.src = t;
    tip.pinned = !(tip.pinned && tip.key === t.dataset.tip);
    tip.x = e.clientX; tip.y = e.clientY;
    tip.pinned ? showTip(t.dataset.tip) : hideTip();
    if (tip.pinned) redrawTip();  // the pinned panel carries a close button
  });
  // hovering a drive reads its details into the line under the map, without redrawing the panel
  tipEl.addEventListener("mouseover", (e) => {
    const t = e.target.closest("[data-drive]"), line = tipEl.querySelector(".dp-read");
    if (t && line && dpReads[t.dataset.drive]) line.innerHTML = dpReads[t.dataset.drive];
  });
  tipEl.addEventListener("mouseout", (e) => {
    const line = tipEl.querySelector(".dp-read"), instId = tip.key?.split("|")[1], sel = ui.drv.sel?.startsWith(`${instId}|`) ? ui.drv.sel.slice(instId.length + 1) : null;
    if (line && e.target.closest("[data-drive]") && !e.relatedTarget?.closest?.("[data-drive]")) line.innerHTML = sel && dpReads[sel] ? dpReads[sel] : "";
  });
  // arrow keys move between drives (nearest tile in the next row for up/down)
  tipEl.addEventListener("keydown", (e) => {
    const k = e.key;
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(k)) return;
    const cur = e.target.closest?.(".dt"), all = [...tipEl.querySelectorAll(".dt")];
    if (!cur) return;
    e.preventDefault();
    const i = all.indexOf(cur), r = cur.getBoundingClientRect();
    let next = k === "ArrowLeft" ? all[i - 1] : k === "ArrowRight" ? all[i + 1] : k === "Home" ? all[0] : k === "End" ? all[all.length - 1] : null;
    if (!next) {
      const dir = k === "ArrowDown" ? 1 : -1, cx = r.left + r.width / 2;
      const rows = all.filter((t) => (t.getBoundingClientRect().top - r.top) * dir > 4);
      const nearestRow = rows.length ? rows.reduce((m, t) => (Math.abs(t.getBoundingClientRect().top - r.top) < Math.abs(m.getBoundingClientRect().top - r.top) ? t : m)) : null;
      if (nearestRow) {
        const top = nearestRow.getBoundingClientRect().top;
        next = rows.filter((t) => Math.abs(t.getBoundingClientRect().top - top) < 4).reduce((m, t) => (Math.abs(t.getBoundingClientRect().left + 14 - cx) < Math.abs(m.getBoundingClientRect().left + 14 - cx) ? t : m));
      }
    }
    if (next) { next.focus(); const line = tipEl.querySelector(".dp-read"); if (line && dpReads[next.dataset.drive]) line.innerHTML = dpReads[next.dataset.drive]; }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { hideTip(); P.clearDrill(); }
    if (e.key === "Enter" && e.target.dataset?.tip) {
      const r = e.target.getBoundingClientRect();
      tip.pinned = true; tip.x = r.right; tip.y = r.top; showTip(e.target.dataset.tip); redrawTip();
    }
  });

  // #328: the diagram (web/diagram.js), set up once every helper it uses exists
  const D = Diagram({ $, MONO_EC2, MONO_FSX, STATE_LABEL, esc, fileSystemsOf, fit, fmtLag, fsIdsOf, fullness, gib, glyph, hk, level, live, mpio, setHtml, shortIqn, tip, ui, volFs, cur: () => cur });

  // web/panel.js: the volumes and drills table
  const P = DrillPanel({ $, esc, setHtml, gib, dur, level, ui, hk });

  // another SVM's lane opens and closes from its head; the choice outlives redraws
  function toggleLane(e) {
    const head = e.target.closest?.("[data-lane]");
    if (!head || !ui.data) return;
    const key = head.dataset.lane, had = document.activeElement === head;
    if (!ui.laneOpen.delete(key)) ui.laneOpen.add(key);
    ui.sig = "";
    render(ui.data);
    if (had) document.querySelector(`#arch [data-lane="${CSS.escape(key)}"]`)?.focus();
  }
  $("#arch").addEventListener("click", toggleLane);
  $("#arch").addEventListener("keydown", (e) => {
    if ((e.key !== "Enter" && e.key !== " ") || !e.target.closest?.("[data-lane]")) return;
    e.preventDefault();  // Space must not scroll the page
    toggleLane(e);
  });

  // ------------------------------------------------------------ boot
  if (isDemo) {
    $("#demo-controls").hidden = false;
    const sel = $("#scenario");
    if (Demo.scenarios.some((s) => s.id === params.get("scenario"))) Demo.set(params.get("scenario"));
    sel.innerHTML = Demo.scenarios.map((s) => `<option value="${s.id}">${esc(s.title)}</option>`).join("");
    sel.value = Demo.current();
    sel.addEventListener("change", () => { Demo.set(sel.value); ui.sig = ""; tick(); });
    Demo.onChange(resetBellMemory);  // a new scenario is a new baseline, not a burst of "appeared" and "cleared"
    const tour = $("#tour");
    tour.checked = params.has("tour");
    Demo.tour(tour.checked);
    tour.addEventListener("change", () => Demo.tour(tour.checked));
    Demo.onChange((id) => { sel.value = id; });
  }
  applyView();
  tick();
  setInterval(tick, isDemo ? DEMO_MS : LIVE_MS);
})();
