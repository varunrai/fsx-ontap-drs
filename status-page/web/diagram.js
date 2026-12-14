/* DRS x FSxN status page: the host diagram (#328: split out of app.js). Both AZs, the FSxN file system with its
 * volumes as tanks, and each instance with its disk strip. app.js calls Diagram(helpers) once the helpers exist and
 * uses what it returns; `cur` is a getter for the payload being rendered (app.js reassigns it on every poll). */
window.Diagram = (h) => {
  "use strict";
  const { $, MONO_EC2, MONO_FSX, STATE_LABEL, esc, fileSystemsOf, fit, fmtLag, fsIdsOf, fullness, gib, glyph, hk, level, live, mpio, setHtml, shortIqn, tip, ui, volFs } = h;
  const curOf = h.cur;

  // ------------------------------------------------------------ diagram
  const W = 1000, AZY = 44, AZH = 300, FSX = { x: 60, y: 372, w: 880 }, BASE_H = 70;  // BASE_H: the tier base under each file system box
  // a file system box is a header (node names), one lane per SVM and a footer: an open lane shows volumes, a shut one is a line
  const HEAD = 52, OPEN = 192, SHUT = 40, GAP = 6, FOOT = 8, BOX_GAP = 46, PER_ROW = 7, ROW = 160;  // ROW: a row's clones hang below it and clear the next row's badges
  const ONE = HEAD + OPEN + FOOT;  // the box of one SVM with no more than a row of volumes
  const COLS = [150, 520], COL_W = 330;  // the two node columns; SVM names go in the gutter to their left
  // the file systems a host uses, in payload order (one box each in the diagram)
  const boxesOf = (d, host) => {
    const ids = fsIdsOf(host, d), all = fileSystemsOf(d);
    const mine = all.filter((f) => ids.includes(f.id));
    return mine.length ? mine : all.slice(0, 1);
  };
  const PANELS = [{ x: 20, w: 470 }, { x: 510, w: 470 }];
  const { hostVolumes, sameSvm } = Topology;  // a host's volumes: its file systems and its SVM only, never a namesake's

  // The lanes of one file system box and its height. The host's lane is always open and shows the host's volumes;
  // another SVM's lane is open only when asked for, and shows all of that SVM's.
  function boxOf(d, host, fsxn, vols) {
    const lanes = Topology.lanes(d, fsxn, host).map((lane) => {
      const key = `${fsxn.id}|${lane.name}`, open = lane.selected || ui.laneOpen.has(key);
      const all = (d.volumes || []).filter((v) => volFs(v, d) === fsxn.id && sameSvm(v, { svm: lane.name }));
      const shown = !open ? [] : lane.selected ? vols.filter((v) => volFs(v, d) === fsxn.id) : all;
      const rows = Math.max(1, Math.ceil(shown.filter((v) => v.kind !== "clone").length / PER_ROW));
      return { ...lane, key, open, vols: shown, others: lane.selected ? all.filter((v) => !shown.includes(v)).length : 0, h: open ? OPEN + ROW * (rows - 1) : SHUT };
    });
    return { fsxn, lanes, h: HEAD + lanes.reduce((a, l) => a + l.h, 0) + GAP * (lanes.length - 1) + FOOT };
  }

  function renderStage(d, host) {
    if (!host) { setHtml($("#stage-head"), ""); $("#arch").innerHTML = ""; ui.sig = ""; return; }
    const prod = host.instances.find((i) => i.production);
    setHtml($("#stage-head"), `<span class="title">${esc(host.hostname)}</span>
      <span class="chip st-${host.state}">${STATE_LABEL[host.state] || host.state}</span>
      <span class="meta">IQN ${esc(host.iqn)}</span>
      <span class="meta">prod ${esc(prod?.instanceId || "—")}</span>
      ${host.consistencyGroup ? `<span class="meta">CG ${esc(host.consistencyGroup)}</span>` : ""}
      ${host.drillJob ? `<span class="meta drilljob" title="DRS drill job ${esc(host.drillJob.jobId)}">drill job running · ${esc(host.drillJob.phase)} · ${esc(host.drillJob.elapsedMinutes)} min</span>` : ""}`);

    const vols = hostVolumes(d, host);
    const boxes = boxesOf(d, host).map((f) => boxOf(d, host, f, vols));
    const extra = boxes.reduce((a, b) => a + b.h, 0) + (boxes.length - 1) * (BASE_H + BOX_GAP) - ONE;  // height beyond one plain box
    $("#arch").setAttribute("viewBox", `0 0 1000 ${640 + BASE_H + extra}`);
    const sig = JSON.stringify([hk(host), host.state, boxes.map(({ fsxn: f, lanes }) => [[f.id, f.lifs, f.nodes, f.capacity],
      lanes.map((l) => [l.key, l.open, l.problems, l.attention, l.volumeCount, l.hostCount, l.others,
        l.vols.map((v) => [v.name, v.kind, v.tier, (v.luns || []).map((x) => Math.round(fullness(x).pct * 100))])])]),
      fileSystemsOf(d).length, host.instances.map((i) => [i.instanceId, i.state, i.network, i.fenced, i.production,
      i.role, i.az, i.iqn, i.paths, i.luns.map((l) => [l.volume, l.letter, Math.round(fullness(l).pct * 100)]), i.workflow?.status]),
      host.replication && [host.replication.state, host.replication.direction, host.replication.replicatingInstanceId]]);
    if (sig !== ui.sig) {
      ui.sig = sig;
      $("#arch").innerHTML = diagram(d, host, boxes, extra);
      const keys = new Set();
      document.querySelectorAll("#arch [data-k]").forEach((el) => {
        keys.add(el.dataset.k);
        if (ui.keys.size && !ui.keys.has(el.dataset.k)) el.classList.add("enter");
      });
      ui.keys = keys;
    }
    const lag = document.getElementById("rep-lag");
    if (lag && host.replication) lag.textContent = `lag ${fmtLag(host.replication.lagSeconds)}`;
  }

  function diagram(d, host, boxes, extra) {
    const azs = boxes[0]?.fsxn.azs || [], multiFs = fileSystemsOf(d).length > 1;
    const lifsAll = boxes.flatMap((b) => b.fsxn.lifs || []);
    const out = [];
    out.push(`<rect class="region" x="8" y="8" width="984" height="${616 + BASE_H + extra}" rx="16"/>
      <text x="22" y="28" class="t-dim" font-size="11">AWS · ${esc(d.region || "")} · VPC</text>
      <line class="divider" x1="500" y1="36" x2="500" y2="${630 + extra}"/>`);
    // instances placed by their real AZ (failback launches land back in AZ-A)
    const shown = host.instances.filter((i) => i.state !== "terminated");
    const slots = [[], []];
    shown.forEach((i) => {
      const k = i.az && azs.length ? (i.az === azs[1] ? 1 : 0) : (i.role === "source" ? 0 : 1);
      slots[k].push(i);
    });
    PANELS.forEach((p, k) => {
      const crowded = slots[k].length > 1;  // side-by-side cards put an SG label where the AZ name sits
      out.push(`<rect class="az" x="${p.x}" y="${AZY}" width="${p.w}" height="${AZH}" rx="12"/>
      <text class="az-label" x="${p.x + 14}" y="${AZY + 22}">${k ? "AZ-B · DR" : "AZ-A · PRODUCTION"}</text>
      <text class="t-dim" font-size="10.5" x="${crowded ? p.x + p.w - 14 : p.x + 14}" y="${AZY + (crowded ? 22 : 38)}"${crowded ? ' text-anchor="end"' : ""}>${esc(azs[k] || "")}</text>`);
    });
    const pos = {};
    slots.forEach((list, k) => list.forEach((inst, n) => {
      const p = PANELS[k];
      pos[inst.instanceId] = { cx: p.x + p.w / 2 + (n - (list.length - 1) / 2) * 228, y: 100, k };
    }));

    // one FSxN box per file system the host uses: two node columns, one lane per SVM with its ports and volumes
    const lifPos = {}, mappedBy = {};
    shown.filter(live).forEach((i) => (i.luns || []).forEach((l) => { mappedBy[l.volume] = i.role; }));
    let volIdx = 0, FY = FSX.y;
    const isDown = (n) => !!n.state && n.state !== "up";
    const sev = (p) => (/could not be read|endpoints? down/.test(p) ? "lp-crit" : "lp-warn");
    const count = (n, what) => `${n} ${what}${n === 1 ? "" : "s"}`;
    // the gutter is narrow: a problem is wrapped, never cut off
    const wrap = (text) => text.split(" ").reduce((lines, word) => (lines.length && `${lines[lines.length - 1]} ${word}`.length <= 17
      ? [...lines.slice(0, -1), `${lines[lines.length - 1]} ${word}`] : [...lines, word]), []).map((line) => fit(line, 17));

    // volumes of an open lane: production in rows, each clone below-right of its parent, linked through a snapshot glyph
    const drawVolumes = (lane, top) => {
      const prodVols = lane.vols.filter((v) => v.kind !== "clone"), clones = lane.vols.filter((v) => v.kind === "clone");
      const cols = Math.min(prodVols.length, PER_ROW), shift = clones.length && cols <= 4 ? 40 : 0;
      const rowX = (n, of) => FSX.x + 70 + ((FSX.w - 140) * (n + 0.5)) / Math.max(of, 1);
      const vp = {};
      prodVols.forEach((v, n) => { vp[v.name] = { x: rowX(n % PER_ROW, cols) - shift, y: top + 74 + Math.floor(n / PER_ROW) * ROW }; });
      // several clones of one volume are one tank, the newest, with a count: they would land on the same spot
      const stacks = new Map();
      clones.forEach((v) => { const p = v.parent || v.name; stacks.set(p, [...(stacks.get(p) || []), v]); });
      const made = (v) => Date.parse(v.createdAt) || 0;
      const newest = [...stacks.values()].map((list) => [...list].sort((a, b) => made(b) - made(a))[0]);
      newest.forEach((v, n) => {
        const parent = vp[v.parent];
        // clones sit diagonally below-right of their parent so labels never overlap
        vp[v.name] = parent ? { x: parent.x + 95, y: parent.y + 70 } : { x: rowX(n, newest.length), y: top + 144 };
      });
      newest.forEach((v) => {
        const a = vp[v.parent], b = vp[v.name];
        if (a) out.push(`<g data-k="snap-${esc(v.name)}"><path class="snapline" d="M${a.x + 30} ${a.y} C${a.x + 70} ${a.y}, ${b.x} ${b.y - 50}, ${b.x} ${b.y - 24}"/>
          <text x="${a.x + 62}" y="${a.y + 4}" font-size="11" fill="#d65db1">◷<title>FlexClone from CG snapshot</title></text></g>`);
      });
      [...prodVols, ...newest].forEach((v) => {
        const { x, y } = vp[v.name], stack = v.kind === "clone" ? stacks.get(v.parent || v.name) : [];
        const many = stack.length > 1, past = stack.some((c) => Date.parse(c.expiresAt) < Date.now());
        const label = v.kind === "clone" ? `clone ${v.name.split("_").slice(2).join("_") || v.name}` : v.name;
        const qos = v.kind === "clone" && v.qos ? ` · QoS ${v.qos}` : "";
        const luns = v.luns || [], role = lane.selected && mappedBy[v.name];  // only the host's lane is mapped to it
        const pct = v.sizeGiB ? Math.min(1, (v.usedGiB || 0) / v.sizeGiB) : 0;
        out.push(`<g data-k="vol-${esc(v.name)}" class="volg" data-tip="${many ? esc(`stack|${lane.key}|${v.parent}`) : volTipKey(v)}">${tank(x, y, 30, 34, pct, v.kind,
          `vol ${v.kind} ${role ? `mapped-${role}` : ""}`, `vt-${volIdx++}`, Drives.poolLayer(v))}
          ${many ? `<g class="xn${past ? " past" : ""}"><rect x="${x + 28}" y="${y - 13}" width="28" height="13" rx="6.5"/>
          <text x="${x + 42}" y="${y - 3.6}" font-size="8.5" text-anchor="middle">×${stack.length}<title>${stack.length} drill clones of ${esc(v.parent)}${past ? ", at least one past TTL" : ""}</title></text></g>` : ""}
          ${luns.length ? `<rect class="lunbadge ${v.kind}" x="${x + 22}" y="${y - 30}" width="${luns.length > 9 ? 40 : 34}" height="13" rx="6.5"/>
          <text x="${x + 22 + (luns.length > 9 ? 20 : 17)}" y="${y - 20.6}" font-size="8.5" text-anchor="middle">${luns.length} LUN</text>` : ""}
          <text x="${x}" y="${y + 34}" font-size="10" text-anchor="middle">${esc(label)}</text>
          <text x="${x}" y="${y + 46}" font-size="9" text-anchor="middle" class="t-dim">${Math.round(pct * 100)}% · ${v.usedGiB}/${v.sizeGiB} GiB${esc(qos)}</text></g>`);
      });
      if (!lane.vols.length) out.push(`<text x="500" y="${top + 100}" text-anchor="middle" class="t-dim" font-size="12">${lane.selected ? "no LUN volumes mapped to this host" : "no volumes in this SVM"}</text>`);
    };

    // one SVM across the two node columns: its ports where it crosses them, then its volumes (open) or one line (shut)
    const drawLane = (nodes, lane, top) => {
      const ports = nodes.flatMap((n, k) => lane.ports.filter((l) => l.node === n.name || (!l.node && l.homeNode === n.name)).map((l, j) => {
        const px = COLS[k] + COL_W - 70 - j * 110, py = lane.open ? top : top + 14;
        if (lane.selected) lifPos[l.ip] = { x: px, y: py, state: l.state };  // paths run to the host's lane only
        return `<g data-k="lif-${esc(l.ip)}"><circle class="lif ${l.state === "up" && !isDown(n) ? "up" : "down"}" cx="${px}" cy="${py}" r="7"/>
          <text x="${lane.open ? px : px - 11}" y="${lane.open ? py + 22 : py + 4}" font-size="10" text-anchor="${lane.open ? "middle" : "end"}">iSCSI ${esc(l.ip)}</text></g>`;
      })).join("");
      // the head of another SVM's lane opens and closes it; the host's own lane stays open
      const head = lane.selected ? "" : ` data-lane="${esc(lane.key)}" tabindex="0" role="button" aria-expanded="${lane.open}" aria-label="${esc(`SVM ${lane.name}: ${lane.problems.join(", ") || "no problems"}`)}"`;
      const about = lane.open
        ? lane.problems.flatMap((p) => wrap(p).map((line) => [line, sev(p)])).map(([line, cls], i) => `<text x="${FSX.x + 10}" y="${top + 34 + i * 11}" font-size="8.5" class="${cls}">${esc(line)}</text>`).join("")
        : `<text x="${COLS[0] + 12}" y="${top + 33}" font-size="9.5" class="t-dim">${count(lane.volumeCount, "volume")} · ${count(lane.hostCount, "host")}${lane.problems.map((p) => ` · <tspan class="${sev(p)}">${esc(p)}</tspan>`).join("")}</text>`;
      out.push(`<g data-k="lane-${esc(lane.key)}"><rect class="lane ${lane.selected ? "mine" : ""} ${lane.problems.length ? "bad" : ""}" x="${FSX.x + 4}" y="${top}" width="${FSX.w - 8}" height="${lane.h}" rx="8"/></g>`);
      // the lane counts the hosts that need attention; hovering it names them
      const who = lane.attention.length ? `<title>${esc(`Need attention: ${lane.attention.join(", ")}`)}</title>` : "";
      out.push(`<g${head}>${who}<rect class="lane-hit" x="${FSX.x + 4}" y="${top}" width="${lane.open ? COLS[0] - FSX.x - 6 : FSX.w - 8}" height="${lane.h}" rx="8"/>
        <text x="${FSX.x + 10}" y="${top + 18}" font-size="11" font-weight="700">${lane.selected ? "" : lane.open ? "▾ " : "▸ "}${esc(fit(lane.name, 12))}<title>${esc(lane.name)}</title></text>
        ${about}${lane.open ? "" : ports}</g>`);
      if (lane.open) { out.push(ports); drawVolumes(lane, top); }
      if (multiFs && lane.others) out.push(`<text class="other-vols t-dim" x="${FSX.x + FSX.w - 16}" y="${top + lane.h - 8}" font-size="10" text-anchor="end">+ ${lane.others} other host${lane.others === 1 ? "" : "s"}' volumes on this SVM</text>`);
    };

    boxes.forEach(({ fsxn, lanes, h: boxH }, bk) => {
      out.push(`<g data-k="${bk ? `fsx-${bk}` : "fsx"}"><rect class="fsx" x="${FSX.x}" y="${FY}" width="${FSX.w}" height="${boxH}" rx="14"/><svg x="${FSX.x + 14}" y="${FY + 6}" width="60" height="40" viewBox="8 22 64 44" aria-hidden="true">${MONO_FSX}</svg>
        <text x="${FSX.x + 16}" y="${FY - 8}" font-size="11" class="t-dim">FSx for NetApp ONTAP · ${esc(fsxn.deployment || "MULTI_AZ")} · ${esc(fsxn.id || "")} · SVM ${esc((fsxn.svms || []).map((s) => s.name).join(", ") || fsxn.svm || "")}</text></g>`);
      const nodes = (fsxn.nodes?.length ? fsxn.nodes : [{ name: "node-01", az: azs[0] }, { name: "node-02", az: azs[1] }]).slice(0, 2);
      const lifs = fsxn.lifs || [];
      nodes.forEach((n, k) => {
        const takeover = n.takeover === "in_takeover" || lifs.some((l) => l.homeNode === n.name && !l.home);
        out.push(`<g data-k="node-${esc(n.name)}"><rect class="node${isDown(n) ? " down" : ""}${takeover ? " takeover" : ""}" x="${COLS[k]}" y="${FY + 3}" width="${COL_W}" height="${boxH - 6}" rx="10"/>
          <text x="${COLS[k] + 12}" y="${FY + 20}" font-size="12" font-weight="700">${esc(n.name)}</text>
          <text x="${COLS[k] + 12}" y="${FY + 37}" font-size="10" class="t-dim">${esc(n.az || "")} · ${isDown(n) ? "DOWN · LIF unreachable (AZ-bound)" : takeover ? "TAKEOVER · serving partner LIFs" : "serving"}</text></g>`);
      });
      out.push(`<path class="hasync" d="M480 ${FY + 28} L520 ${FY + 28}"/>
        <text x="500" y="${FY + 42}" font-size="9" text-anchor="middle" class="t-dim">HA sync</text>`);
      let top = FY + HEAD;
      lanes.forEach((lane) => { drawLane(nodes, lane, top); top += lane.h + GAP; });
      out.push(tierBase(fsxn, FY, boxH));
      FY += boxH + BASE_H + BOX_GAP;
    });

    // DRS replication: replicating instance -> staging area in the other AZ
    const rep = host.replication;
    const repInst = rep && shown.find((i) => i.instanceId === rep.replicatingInstanceId && live(i));
    if (repInst) {
      const from = pos[repInst.instanceId], k = from.k ? 0 : 1, p = PANELS[k];
      const sx = k ? p.x + p.w - 150 : p.x + 20, sy = AZY + AZH - 58;
      const bad = !/CONTINUOUS|INITIAL_SYNC|RESCAN|CREATING_SNAPSHOT/.test(rep.state || "");
      // routed low (below the instance cards) into the side of the staging box
      const fx = from.cx + (k ? 100 : -100), fy = from.y + cardH(repInst) - 30, ex = k ? sx : sx + 130, ey = sy + 22, dir = k ? 1 : -1;
      out.push(`<g data-k="repl-${esc(rep.direction)}"><path class="repl ${bad ? "bad" : ""}" d="M${fx} ${fy} C${fx + dir * 90} ${fy + 40}, ${ex - dir * 90} ${ey}, ${ex} ${ey}"/>
        <rect class="staging" x="${sx}" y="${sy}" width="130" height="44" rx="8"/>
        <text x="${sx + 65}" y="${sy + 17}" font-size="10" text-anchor="middle">DRS staging ${rep.direction === "failback" ? "(failback)" : ""}</text>
        <text id="rep-lag" x="${sx + 65}" y="${sy + 33}" font-size="10" text-anchor="middle" fill="#8fa3c4">lag ${fmtLag(rep.lagSeconds)}</text></g>`);
    }

    // iSCSI paths (drawn before cards so cards sit on top): one line per session to each FSxN
    // endpoint. Active = animated; missing (expected − active) = dashed red; badge = active/expected.
    const MAX_LINES = 6;
    const bez = (a, b, c, d, t) => (1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t ** 2 * c + t ** 3 * d;
    shown.filter(live).forEach((inst) => {
      const p = pos[inst.instanceId];
      const wfBusy = /InProgress|Pending|Waiting/.test(inst.workflow?.status || "");
      const expectPaths = (inst.luns || []).length > 0 || (inst.production && !wfBusy);
      const plan = inst.paths.filter((pt) => lifPos[pt.lif]).map((pt) => {
        const active = pt.state === "up" ? pt.sessions : 0;
        const missing = expectPaths ? Math.max(0, pt.expected - active) : 0;
        const a = Math.min(active, MAX_LINES), m = Math.min(missing, MAX_LINES - a);
        return { pt, active, missing, a, m, n: a + m };
      });
      const total = plan.reduce((t, x) => t + x.n, 0);
      let lane = 0;
      plan.forEach(({ pt, active, missing, a, n }) => {
        const lp = lifPos[pt.lif];
        if (!n) return;
        const node = (lifsAll.find((l) => l.ip === pt.lif) || {}).node || "";
        let mid = null;
        for (let s = 0; s < n; s++, lane++) {
          const sx = p.cx - 60 + (120 * (lane + 0.5)) / Math.max(total, 1), sy = p.y + cardH(inst);
          const ex = lp.x + (s - (n - 1) / 2) * 6, ey = lp.y - 7;
          const c1y = sy + 70, c2y = ey - 90;
          const dpath = `M${sx} ${sy} C${sx} ${c1y}, ${ex} ${c2y}, ${ex} ${ey}`;
          const key = `path-${inst.instanceId}-${pt.lif}-${s}`;
          const at = lp.y - FSX.y < 100 ? 0.6 : 0.78;  // a badge for a port of the first box stays above that box's title
          if (s === Math.floor((n - 1) / 2)) mid = { x: bez(sx, sx, ex, ex, at), y: bez(sy, c1y, c2y, ey, at) };
          if (s < a && inst.fenced) {
            // logged in, but the IQN maps no LUN (IQN rotation): connected, no data path
            out.push(`<g data-k="${key}-fenced"><path class="path-fenced" d="${dpath}"/></g>`);
          } else if (s < a) {
            out.push(`<g data-k="${key}"><path class="path-base p-${inst.role}" d="${dpath}"/><path class="path-flow p-${inst.role}" d="${dpath}" style="animation-delay:${-(lane * 0.23).toFixed(2)}s"/></g>`);
          } else {
            const mx = bez(sx, sx, ex, ex, 0.5), my = bez(sy, c1y, c2y, ey, 0.5);
            out.push(`<g data-k="${key}-missing"><path class="path-down" d="${dpath}"/>
              ${s === a ? `<path class="xmark" d="M${mx - 5} ${my - 5} L${mx + 5} ${my + 5} M${mx + 5} ${my - 5} L${mx - 5} ${my + 5}"/>` : ""}</g>`);
          }
        }
        if (mid && (expectPaths || active)) {
          const cls = inst.fenced ? "fenced" : active === 0 ? "crit" : active < pt.expected ? "warn" : active > pt.expected ? "extra" : "ok";
          const txt = inst.fenced ? "no LUNs" : `${active}/${pt.expected}${active + missing > MAX_LINES ? "+" : ""}`;
          const w = 8 + txt.length * 5.6;
          out.push(`<g class="pcount ${cls}" data-k="pc-${inst.instanceId}-${pt.lif}"><title>${esc(inst.instanceId)} → iSCSI ${esc(pt.lif)} (${esc(node)}): ${active} active of ${pt.expected} expected session(s)${active > pt.expected ? " — more than configured" : ""}</title>
            <rect x="${mid.x - w / 2}" y="${mid.y - 7}" width="${w}" height="13" rx="6.5"/>
            <text x="${mid.x}" y="${mid.y + 3}" font-size="8.5" text-anchor="middle">${txt}</text></g>`);
        }
      });
    });

    shown.forEach((inst) => out.push(card(inst, pos[inst.instanceId], host)));
    return out.join("");
  }

  // tooltip key of a volume: the same name can exist on two file systems and on two SVMs
  const volTipKey = (v) => esc(`vol|${v.name}|${volFs(v, curOf())}|${v.svm || ""}`);

  // Volume as a tank: liquid level = used / size, with a slow wave on the surface.
  // Under each file system box: the SSD tier as a bar against its provisioned size (the 85% critical line ticked) and the capacity pool
  // as an open-ended pool with no edge, because it has no size. Shape only: the numbers are in the panel and on hover.
  function tierBase(f, FY, boxH) {
    const cap = f.capacity || {};
    if (!cap.totalGiB) return "";
    const t = Drives.fsTier(cap), y0 = FY + boxH, bx = FSX.x + 92, bw = FSX.w - 92, id = esc(f.id), pool = t.poolUsedGiB != null;
    const crest = (y) => { let p = `M${bx} ${y}`; for (let i = 0; i < Math.ceil(bw / 20); i++) p += i ? " t20 0" : " q10 -3.5 20 0"; return p; };
    return `<g class="tierbase" data-k="tiers-${id}" data-tip="fs|${id}" tabindex="0" role="img" aria-label="${esc(`SSD tier ${Math.round(t.ssdPct * 100)}% full${pool ? "; capacity pool in use" : ""}`)}">
      <rect class="tb-hit" x="${FSX.x}" y="${y0 + 6}" width="${FSX.w}" height="${BASE_H - 10}" rx="8"/>
      <text class="t-dim" x="${FSX.x + 6}" y="${y0 + 27}" font-size="10">SSD tier</text>
      <rect class="tb-track" x="${bx}" y="${y0 + 18}" width="${bw}" height="11" rx="5.5"/>
      <rect class="tb-fill ${t.ssdLevel}" x="${bx}" y="${y0 + 18}" width="${(Math.min(1, t.ssdPct) * bw).toFixed(1)}" height="11" rx="5.5"/>
      <line class="tb-tick" x1="${bx + bw * Drives.SSD_CRIT}" x2="${bx + bw * Drives.SSD_CRIT}" y1="${y0 + 14}" y2="${y0 + 33}"/>
      ${pool ? `<defs><linearGradient id="pf-${id}" gradientUnits="userSpaceOnUse" x1="${bx}" x2="${bx + bw}" y1="0" y2="0"><stop offset="0" stop-color="#b9c8de" stop-opacity=".5"/><stop offset="1" stop-color="#b9c8de" stop-opacity="0"/></linearGradient>
        <linearGradient id="ps-${id}" gradientUnits="userSpaceOnUse" x1="${bx}" x2="${bx + bw}" y1="0" y2="0"><stop offset="0" stop-color="#b9c8de" stop-opacity=".95"/><stop offset="1" stop-color="#b9c8de" stop-opacity="0"/></linearGradient></defs>
        <text class="t-dim" x="${FSX.x + 6}" y="${y0 + 56}" font-size="10">Capacity pool</text>
        <path d="${crest(y0 + 48)} L${bx + bw} ${y0 + 64} L${bx} ${y0 + 64}Z" fill="url(#pf-${id})"/>
        <path d="${crest(y0 + 48)}" fill="none" stroke="url(#ps-${id})" stroke-width="1.6"/>` : ""}</g>`;
  }
  function tank(x, y, rx, h, pct, kind, cls, id, poolFrac = 0) {
    const ry = rx * 0.32, top = y - h / 2, bot = y + h / 2 - ry;
    const body = `M${x - rx} ${top} L${x - rx} ${bot} A${rx} ${ry} 0 0 0 ${x + rx} ${bot} L${x + rx} ${top} A${rx} ${ry} 0 0 0 ${x - rx} ${top}Z`;
    const lvl = bot - (bot - top) * pct, lv = level(pct);
    const wave = (dy) => {
      let d = `M${x - rx * 3} ${lvl + dy}`;
      for (let i = 0; i < 8; i++) d += ` q${rx / 2} ${-3} ${rx} 0 t${rx} 0`;
      return `${d} L${x + rx * 5} ${bot + ry + 2} L${x - rx * 3} ${bot + ry + 2}Z`;
    };
    return `<defs><clipPath id="${id}"><path d="${body}"/></clipPath></defs>
      <path class="tank-back" d="${body}"/>
      ${pct > 0.002 ? `<g clip-path="url(#${id})">
        <path class="liquid ${kind} lv-${lv} back" d="${wave(1.5)}"/>
        <path class="liquid ${kind} lv-${lv}" d="${wave(0)}"/>
        <ellipse class="liquid-top ${kind} lv-${lv}" cx="${x}" cy="${lvl}" rx="${rx}" ry="${ry}"/>
        ${poolFrac > 0.002 ? `<rect class="tier-pool" x="${x - rx}" y="${bot - (bot - top) * poolFrac}" width="${rx * 2}" height="${(bot - top) * poolFrac + ry + 2}"/>
          <line class="tier-edge" x1="${x - rx}" x2="${x + rx}" y1="${bot - (bot - top) * poolFrac}" y2="${bot - (bot - top) * poolFrac}"/>` : ""}</g>` : ""}
      ${cylinder(x, y, rx, h, cls)}`;
  }

  function cylinder(x, y, rx, h, cls) {
    const ry = rx * 0.32, top = y - h / 2, bot = y + h / 2 - ry;
    return `<path class="${cls}" d="M${x - rx} ${top} L${x - rx} ${bot} A${rx} ${ry} 0 0 0 ${x + rx} ${bot} L${x + rx} ${top}"/>
      <ellipse class="${cls}" cx="${x}" cy="${top}" rx="${rx}" ry="${ry}"/>`;
  }

  const CARD_W = 200, TILE = 16, TILE_COLS = 11, ROW_H = 21;
  const diskRows = (inst) => Math.max(1, Math.ceil((inst.luns || []).length / TILE_COLS));
  const cardH = (inst) => 114 + diskRows(inst) * ROW_H + 20;

  // The drives an instance should carry are its host's production drives: a drill or recovery instance that is missing one
  // shows it as a gap, which a plain list of what did attach cannot.
  function expectedDrives(d, inst) {
    const host = (d.hosts || []).find((h) => h.instances.includes(inst));
    if (!host) return [];
    const names = new Set(host.volumes || []);  // the host record lists its volumes (a prod volume has no owner field)
    return hostVolumes(d, host).filter((v) => v.kind === "prod" && names.has(v.name))
      .flatMap((v) => (v.luns || []).map((l) => ({ letter: l.letter, label: l.label, lun: l.lun, volume: v.name })));
  }
  const driveModel = (d, inst) => Drives.model(inst, expectedDrives(d, inst), d.volumes, Date.now(), ui.drv.mode);

  function diskStrip(inst, x, y) {
    const luns = inst.luns || [];
    const total = luns.reduce((a, l) => a + (l.sizeGiB || 0), 0);
    const dm = curOf() ? driveModel(curOf(), inst) : { expected: 0, attached: luns.length, missingState: null };
    const gap = dm.expected > dm.attached;
    const headText = gap ? `${dm.attached} OF ${dm.expected} DATA DISKS${dm.missingState === "pending" ? " · ATTACHING" : ""}` : `${luns.length} DATA DISK${luns.length === 1 ? "" : "S"} · ${gib(total)}`;
    const head = `<text x="${x}" y="${y}" font-size="9" class="${gap ? (dm.missingState === "pending" ? "attaching" : "gap-crit") : "t-dim"}" letter-spacing=".5">${headText}</text>
      <text x="${x + CARD_W - 20}" y="${y}" font-size="10" text-anchor="end" class="disk-more">⧉</text>`;
    const tiles = luns.map((l, i) => {
      const tx = x + (i % TILE_COLS) * TILE, ty = y + 5 + Math.floor(i / TILE_COLS) * ROW_H;
      const f = fullness(l), fh = Math.max(1, Math.round(16 * f.pct));
      return `<g class="dtile ${l.kind} ${f.src === "ontap" ? "est" : ""}">
        <rect class="dt-bg" x="${tx}" y="${ty}" width="14" height="17" rx="3"/>
        <rect class="dt-fill ${level(f.pct)}" x="${tx + 1}" y="${ty + 17 - fh - 0.5}" width="12" height="${fh}" rx="2"/>
        <text x="${tx + 7}" y="${ty + 12.4}" font-size="10" font-weight="700" text-anchor="middle">${esc(l.letter ? l.letter.split(",")[0] : "•")}</text></g>`;
    }).join("");
    return `<g class="disks" data-tip="inst|${esc(inst.instanceId)}" tabindex="0">
      <rect x="${x - 4}" y="${y - 10}" width="${CARD_W - 12}" height="${diskRows(inst) * ROW_H + 15}" rx="5" class="disk-hit"/>${head}${tiles}</g>`;
  }

  function card(inst, p, host) {
    const w = CARD_W, h = cardH(inst), x = p.cx - w / 2, y = p.y;
    const role = inst.role, m = mpio(inst);
    const roleText = (inst.production ? "★ " : "") + (role === "source" ? "SOURCE" : role === "drill" ? "DRILL" : "RECOVERY");
    const ebs = inst.ebs?.[0];
    const name = inst.name || host.hostname;
    const wf = inst.workflow, attaching = wf && /InProgress|Pending|Waiting/.test(wf.status);
    const sgLabel = { isolated: "🔒 SG isolated", drill: "SG drill-iscsi", prod: "SG prod", unknown: "SG ?" }[inst.network] || inst.network;
    const badgeCls = !m.exp ? "" : m.up === m.exp ? "badge-ok" : m.up ? "badge-warn" : "badge-crit";
    return `<g class="inst ${inst.fenced ? "fenced" : ""} ${inst.state === "pending" ? "pending" : ""}" data-k="inst-${inst.instanceId}">
      ${live(inst) ? `<rect class="sg ${inst.network}" x="${x - 10}" y="${y - 12}" width="${w + 20}" height="${h + 22}" rx="14"/>
        <text class="sg-label ${inst.network}" x="${x - 4}" y="${y - 16}">${sgLabel}</text>` : ""}
      <rect class="card ${role}" x="${x}" y="${y}" width="${w}" height="${h}" rx="10"/>
      <rect class="band ${role}" x="${x + 1}" y="${y + 1}" width="${w - 2}" height="20" rx="9"/>
      <text class="role ${role}" x="${x + 10}" y="${y + 15}" font-size="10" font-weight="700" letter-spacing="1">${roleText}</text>
      <text x="${x + w - 10}" y="${y + 15}" font-size="9.5" text-anchor="end" fill="${live(inst) ? "#34d399" : "#f87171"}">● ${esc(inst.state)}</text>
      <svg x="${x + 10}" y="${y + 26}" width="42" height="42" viewBox="0 0 48 48" aria-hidden="true">${MONO_EC2}</svg><text x="${x + 58}" y="${y + 37}" font-size="11.5" font-weight="700">${esc(fit(name, 15))}<title>${esc(name)}</title></text>
      <text x="${x + 58}" y="${y + 51}" font-size="9.5" class="t-dim">${esc(inst.instanceId)}</text>
      <text x="${x + 58}" y="${y + 64}" font-size="9" class="t-dim">${esc(fit(shortIqn(inst.iqn), 22))}<title>${esc(inst.iqn || "")}</title></text>
      ${ebs ? `${cylinder(x + 17, y + 82, 7, 13, "ebs")}<text x="${x + 30}" y="${y + 85}" font-size="9.5">EBS C: ${ebs.sizeGiB ?? ""} GiB ${esc(ebs.type || "")}${inst.ebs.length > 1 ? ` +${inst.ebs.length - 1}` : ""}</text>` : ""}
      ${(inst.luns || []).length || (curOf() && live(inst) && !inst.fenced && driveModel(curOf(), inst).expected) ? diskStrip(inst, x + 10, y + 106)
        : live(inst) ? `<text x="${x + 10}" y="${y + 112}" font-size="9" class="${attaching ? "attaching" : "t-dim"}">${attaching ? "⏳ post-launch running…" : "no FSxN data disks"}</text>` : ""}
      ${m.exp && live(inst) && !inst.fenced ? `<rect class="badge" x="${x + w - 62}" y="${y + h - 16}" width="58" height="14" rx="7"/>
        <circle class="${badgeCls}" cx="${x + w - 54}" cy="${y + h - 9}" r="3"/>
        <text x="${x + w - 46}" y="${y + h - 5.5}" font-size="9">MPIO ${m.up}/${m.exp}</text>` : ""}
      ${inst.fenced ? `<text x="${p.cx}" y="${y + h + 18}" font-size="11" text-anchor="middle" fill="#fbbf24">🔒 FENCED · IQN rotated</text>` : ""}
    </g>`;
  }

  return { card, diagram, driveModel, renderStage, tank, volTipKey };
};
