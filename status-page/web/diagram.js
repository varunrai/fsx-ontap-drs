/* DRS x FSxN status page: the host diagram (#328: split out of app.js). Both AZs, the FSxN file system with its
 * volumes as tanks, and each instance with its disk strip. app.js calls Diagram(helpers) once the helpers exist and
 * uses what it returns; `cur` is a getter for the payload being rendered (app.js reassigns it on every poll). */
window.Diagram = (h) => {
  "use strict";
  const { $, MONO_EC2, MONO_FSX, STATE_LABEL, esc, fileSystemsOf, fit, fmtLag, fsIdsOf, fullness, gib, glyph, hk, level, live, mpio, setHtml, shortIqn, tip, ui, volFs } = h;
  const curOf = h.cur;

  // ------------------------------------------------------------ diagram
  const W = 1000, AZY = 44, AZH = 300, FSX = { x: 60, y: 372, w: 880, h: 252 }, BASE_H = 70, FS_GAP = 298 + BASE_H;  // BASE_H: the tier base under each file system box
  // the file systems a host uses, in payload order (one box each in the diagram)
  const boxesOf = (d, host) => {
    const ids = fsIdsOf(host, d), all = fileSystemsOf(d);
    const mine = all.filter((f) => ids.includes(f.id));
    return mine.length ? mine : all.slice(0, 1);
  };
  const PANELS = [{ x: 20, w: 470 }, { x: 510, w: 470 }];
  const sameSvm = (v, host) => !v.svm || !host.svm || v.svm === host.svm;  // an older payload names no SVM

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
    const boxes = boxesOf(d, host);
    $("#arch").setAttribute("viewBox", `0 0 1000 ${640 + BASE_H + (boxes.length - 1) * FS_GAP}`);
    const sig = JSON.stringify([hk(host), host.state, boxes.map((f) => [f.id, f.lifs, f.nodes, f.capacity]), fileSystemsOf(d).length, host.instances.map((i) => [i.instanceId, i.state, i.network, i.fenced, i.production,
      i.role, i.az, i.iqn, i.paths, i.luns.map((l) => [l.volume, l.letter, Math.round(fullness(l).pct * 100)]), i.workflow?.status]),
      vols.map((v) => [v.name, v.kind, v.tier, (v.luns || []).map((l) => Math.round(fullness(l).pct * 100))]),
      host.replication && [host.replication.state, host.replication.direction, host.replication.replicatingInstanceId]]);
    if (sig !== ui.sig) {
      ui.sig = sig;
      $("#arch").innerHTML = diagram(d, host, vols);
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

  function hostVolumes(d, host) {
    const names = new Set(host.volumes);
    host.instances.forEach((i) => (i.luns || []).forEach((l) => l.volume && names.add(l.volume)));
    const ids = fsIdsOf(host, d);  // same volume name on another file system or SVM is another volume
    return (d.volumes || []).filter((v) => ids.includes(volFs(v, d)) && sameSvm(v, host) && (names.has(v.name) || (v.kind === "clone" && v.host === host.hostname)));
  }

  function diagram(d, host, vols) {
    const boxes = boxesOf(d, host), azs = boxes[0]?.azs || [];
    const extra = (boxes.length - 1) * FS_GAP, multiFs = fileSystemsOf(d).length > 1;
    const lifsAll = boxes.flatMap((f) => f.lifs || []);
    const out = [];
    out.push(`<rect class="region" x="8" y="8" width="984" height="${616 + BASE_H + extra}" rx="16"/>
      <text x="22" y="28" class="t-dim" font-size="11">AWS · ${esc(d.region || "")} · VPC</text>
      <line class="divider" x1="500" y1="36" x2="500" y2="${630 + extra}"/>`);
    PANELS.forEach((p, k) => out.push(`<rect class="az" x="${p.x}" y="${AZY}" width="${p.w}" height="${AZH}" rx="12"/>
      <text class="az-label" x="${p.x + 14}" y="${AZY + 22}">${k ? "AZ-B · DR" : "AZ-A · PRODUCTION"}</text>
      <text class="t-dim" font-size="10.5" x="${p.x + 14}" y="${AZY + 38}">${esc(azs[k] || "")}</text>`));

    // instances placed by their real AZ (failback launches land back in AZ-A)
    const shown = host.instances.filter((i) => i.state !== "terminated");
    const slots = [[], []];
    shown.forEach((i) => {
      const k = i.az && azs.length ? (i.az === azs[1] ? 1 : 0) : (i.role === "source" ? 0 : 1);
      slots[k].push(i);
    });
    const pos = {};
    slots.forEach((list, k) => list.forEach((inst, n) => {
      const p = PANELS[k];
      pos[inst.instanceId] = { cx: p.x + p.w / 2 + (n - (list.length - 1) / 2) * 228, y: 100, k };
    }));

    // one FSxN box per file system the host uses: nodes, LIF ports, the host's volumes
    const lifPos = {}, volPos = {}, mappedBy = {};
    shown.filter(live).forEach((i) => (i.luns || []).forEach((l) => { mappedBy[l.volume] = i.role; }));
    let volIdx = 0;
    boxes.forEach((fsxn, bk) => {
      const FY = FSX.y + bk * FS_GAP;
      const boxVols = vols.filter((v) => volFs(v, d) === fsxn.id);
      const otherVols = (d.volumes || []).filter((v) => volFs(v, d) === fsxn.id && !boxVols.includes(v)).length;
      out.push(`<g data-k="${bk ? `fsx-${bk}` : "fsx"}"><rect class="fsx" x="${FSX.x}" y="${FY}" width="${FSX.w}" height="${FSX.h}" rx="14"/><svg x="${FSX.x + 14}" y="${FY + 16}" width="66" height="45" viewBox="8 22 64 44" aria-hidden="true">${MONO_FSX}</svg>
        <text x="${FSX.x + 16}" y="${FY - 8}" font-size="11" class="t-dim">FSx for NetApp ONTAP · ${esc(fsxn.deployment || "MULTI_AZ")} · ${esc(fsxn.id || "")} · SVM ${esc((fsxn.svms || []).map((s) => s.name).join(", ") || fsxn.svm || "")}</text></g>`);
      const nodes = fsxn.nodes?.length ? fsxn.nodes : [{ name: "node-01", az: azs[0] }, { name: "node-02", az: azs[1] }];
      const lifs = fsxn.lifs || [];
      nodes.slice(0, 2).forEach((n, k) => {
        const nx = k ? 520 : 150, nw = 330, ny = FY + 22;
        const nodeLifs = lifs.filter((l) => l.node === n.name || (!l.node && l.homeNode === n.name));
        const takeover = n.takeover === "in_takeover" || lifs.some((l) => l.homeNode === n.name && !l.home);
        out.push(`<g data-k="node-${esc(n.name)}"><rect class="node ${takeover ? "takeover" : ""}" x="${nx}" y="${ny}" width="${nw}" height="64" rx="10"/>
          <text x="${nx + 12}" y="${ny + 22}" font-size="12" font-weight="700">${esc(n.name)}</text>
          <text x="${nx + 12}" y="${ny + 52}" font-size="10" class="t-dim">${esc(n.az || "")} · ${n.state && n.state !== "up" ? "DOWN · LIF unreachable (AZ-bound)" : takeover ? "TAKEOVER · serving partner LIFs" : "serving"}</text></g>`);
        nodeLifs.forEach((l, j) => {
          const px = nx + nw - 70 - j * 110, py = ny;
          lifPos[l.ip] = { x: px, y: py, state: l.state };
          out.push(`<g data-k="lif-${esc(l.ip)}"><circle class="lif ${l.state === "up" ? "up" : "down"}" cx="${px}" cy="${py}" r="7"/>
            <text x="${px}" y="${py + 22}" font-size="10" text-anchor="middle">iSCSI ${esc(l.ip)}</text></g>`);
        });
      });
      out.push(`<path class="hasync" d="M480 ${FY + 54} L520 ${FY + 54}"/>
        <text x="500" y="${FY + 72}" font-size="9" text-anchor="middle" class="t-dim">HA sync</text>`);

      // volumes: prod row, clones row linked to parent through a snapshot glyph
      const prodVols = boxVols.filter((v) => v.kind !== "clone"), clones = boxVols.filter((v) => v.kind === "clone");
      const rowX = (list, n) => FSX.x + 70 + ((FSX.w - 140) * (n + 0.5)) / Math.max(list.length, 1);
      const vp = {};
      prodVols.forEach((v, n) => { vp[v.name] = { x: rowX(prodVols, n) - (clones.length ? 40 : 0), y: FY + 126 }; });
      clones.forEach((v, n) => {
        const parent = vp[v.parent];
        // clones sit diagonally below-right of their parent so labels never overlap
        vp[v.name] = parent ? { x: parent.x + 95, y: FY + 196 } : { x: rowX(clones, n), y: FY + 196 };
      });
      clones.forEach((v) => {
        const a = vp[v.parent], b = vp[v.name];
        if (a) out.push(`<g data-k="snap-${esc(v.name)}"><path class="snapline" d="M${a.x + 30} ${a.y} C${a.x + 70} ${a.y}, ${b.x} ${b.y - 50}, ${b.x} ${b.y - 24}"/>
          <text x="${a.x + 62}" y="${a.y + 4}" font-size="11" fill="#d65db1">◷<title>FlexClone from CG snapshot</title></text></g>`);
      });
      boxVols.forEach((v) => {
        const { x, y } = vp[v.name];
        const label = v.kind === "clone" ? `clone ${v.name.split("_").slice(2).join("_") || v.name}` : v.name;
        const qos = v.kind === "clone" && v.qos ? ` · QoS ${v.qos}` : "";
        const luns = v.luns || [];
        const pct = v.sizeGiB ? Math.min(1, (v.usedGiB || 0) / v.sizeGiB) : 0;
        out.push(`<g data-k="vol-${esc(v.name)}" class="volg" data-tip="${volTipKey(v)}">${tank(x, y, 30, 34, pct, v.kind,
          `vol ${v.kind} ${mappedBy[v.name] ? `mapped-${mappedBy[v.name]}` : ""}`, `vt-${volIdx++}`, Drives.poolLayer(v))}
          ${luns.length ? `<rect class="lunbadge ${v.kind}" x="${x + 22}" y="${y - 30}" width="${luns.length > 9 ? 40 : 34}" height="13" rx="6.5"/>
          <text x="${x + 22 + (luns.length > 9 ? 20 : 17)}" y="${y - 20.6}" font-size="8.5" text-anchor="middle">${luns.length} LUN</text>` : ""}
          <text x="${x}" y="${y + 34}" font-size="10" text-anchor="middle">${esc(label)}</text>
          <text x="${x}" y="${y + 46}" font-size="9" text-anchor="middle" class="t-dim">${Math.round(pct * 100)}% · ${v.usedGiB}/${v.sizeGiB} GiB${esc(qos)}</text></g>`);
      });
      Object.assign(volPos, vp);
      if (!boxVols.length) out.push(`<text x="500" y="${FY + 150}" text-anchor="middle" class="t-dim" font-size="12">no LUN volumes mapped to this host</text>`);
      out.push(tierBase(fsxn, FY));
      if (multiFs && otherVols) out.push(`<text class="other-vols t-dim" x="${FSX.x + FSX.w - 16}" y="${FY + FSX.h - 10}" font-size="10" text-anchor="end">+ ${otherVols} other host${otherVols === 1 ? "" : "s"}' volumes on this file system</text>`);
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
      const plan = inst.paths.map((pt) => {
        const active = pt.state === "up" ? pt.sessions : 0;
        const missing = expectPaths ? Math.max(0, pt.expected - active) : 0;
        const a = Math.min(active, MAX_LINES), m = Math.min(missing, MAX_LINES - a);
        return { pt, active, missing, a, m, n: a + m };
      });
      const total = plan.reduce((t, x) => t + x.n, 0);
      let lane = 0;
      plan.forEach(({ pt, active, missing, a, n }) => {
        const lp = lifPos[pt.lif];
        if (!lp || !n) return;
        const node = (lifsAll.find((l) => l.ip === pt.lif) || {}).node || "";
        let mid = null;
        for (let s = 0; s < n; s++, lane++) {
          const sx = p.cx - 60 + (120 * (lane + 0.5)) / Math.max(total, 1), sy = p.y + cardH(inst);
          const ex = lp.x + (s - (n - 1) / 2) * 6, ey = lp.y - 7;
          const c1y = sy + 70, c2y = ey - 90;
          const dpath = `M${sx} ${sy} C${sx} ${c1y}, ${ex} ${c2y}, ${ex} ${ey}`;
          const key = `path-${inst.instanceId}-${pt.lif}-${s}`;
          if (s === Math.floor((n - 1) / 2)) mid = { x: bez(sx, sx, ex, ex, 0.78), y: bez(sy, c1y, c2y, ey, 0.78) };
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

  // tooltip key of a volume: the same name can exist on two file systems
  const volTipKey = (v) => esc(v.fsId ? `vol|${v.name}|${v.fsId}` : `vol|${v.name}`);

  // Volume as a tank: liquid level = used / size, with a slow wave on the surface.
  // Under each file system box: the SSD tier as a bar against its provisioned size (the 85% critical line ticked) and the capacity pool
  // as an open-ended pool with no edge, because it has no size. Shape only: the numbers are in the panel and on hover.
  function tierBase(f, FY) {
    const cap = f.capacity || {};
    if (!cap.totalGiB) return "";
    const t = Drives.fsTier(cap), y0 = FY + FSX.h, bx = FSX.x + 92, bw = FSX.w - 92, id = esc(f.id), pool = t.poolUsedGiB != null;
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
    const names = new Set(host.volumes || []), fsIds = fsIdsOf(host, d);  // the host record lists its volumes (a prod volume has no owner field)
    return (d.volumes || []).filter((v) => v.kind === "prod" && names.has(v.name) && (!v.fsId || fsIds.includes(v.fsId)) && sameSvm(v, host))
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
