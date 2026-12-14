/* The "Volumes and drills" panel: a table per host, production beside each drill's clones, drawn from Topology.panel.
 * UMD so node can require it for keepPlace (tests/test_views_js.py). Browser global: DrillPanel. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.DrillPanel = api;
})(typeof self !== "undefined" ? self : this, () => {
  "use strict";

  // A repaint replaces the elements: each table keeps its sideways scroll and the focused control keeps the focus.
  function keepPlace(root, paint, activeElement) {
    const scrolled = new Map([...root.querySelectorAll("[data-scroll]")].map((x) => [x.dataset.scroll, x.scrollLeft]));
    const focus = activeElement && root.contains(activeElement) ? activeElement.dataset?.focus : null;
    paint();
    root.querySelectorAll("[data-scroll]").forEach((x) => { x.scrollLeft = scrolled.get(x.dataset.scroll) || 0; });
    if (focus) root.querySelector(`[data-focus="${focus.replace(/["\\]/g, "\\$&")}"]`)?.focus();
  }

  function DrillPanel(h) {
    const { $, esc, setHtml, gib, dur, level, ui, hk } = h;
    const el = $("#drills");
    let last = null;  // what was drawn, so a click can redraw it without waiting for a poll
    const NONE = '<span class="dim">not cloned</span>';
    const sub = (text, cls = "dim") => `<span class="sub ${cls}">${text}</span>`;
    const share = (l) => (l.sizeGiB ? Math.min(1, (l.usedGiB || 0) / l.sizeGiB) : 0);  // what ONTAP has written of a LUN
    const pc = (l) => Math.round(share(l) * 100);
    const letter = (l) => String(l.letter || "").split(",")[0];
    const written = (l) => `<span class="tbar ${level(share(l))}"><span style="width:${pc(l)}%"></span></span>${pc(l)}% written`;
    // many LUNs at a glance: one drive tile each
    const strip = (list) => `<span class="ds">${list.filter(Boolean).map((l) => `<span class="lchip mini ${level(share(l))}" style="--p:${pc(l)}%" title="${esc(`${l.name} · ${gib(l.sizeGiB)} · ${pc(l)}% written`)}"><b>${esc(letter(l) || "·")}</b></span>`).join("")}</span>`;

    function drillHead(c, now) {
      const left = c.expiresAt ? (Date.parse(c.expiresAt) - now) / 1000 : null;
      const ttl = left == null ? sub("no TTL recorded") : c.pastTtl ? sub(`past TTL ${dur(-left)}`, "past") : sub(`TTL ${dur(left)} left`);
      return `<th class="dr" scope="col"><button type="button" data-drill="${esc(c.id)}" data-focus="drill:${esc(c.id)}" aria-pressed="${ui.drillSel === c.id}" title="${esc(c.id)}">#${c.n} · ${c.id === "unknown" ? "owner unknown" : esc(Topology.short(c.id))}</button>
        ${c.createdAt ? sub(`cloned ${dur((now - Date.parse(c.createdAt)) / 1000)} ago`) : ""}${ttl}${c.mpio ? sub(`MPIO ${c.mpio.up}/${c.mpio.exp}`) : ""}${c.qos ? sub(`QoS ${esc(c.qos)}`) : ""}${c.instanceState === "gone" ? sub("instance gone") : ""}</th>`;
    }

    // a volume's row, then its LUNs; a long LUN list is a strip of tiles until the reader expands it
    function volumeRows(t, row) {
      const v = row.volume, key = `${t.key}|${row.key}`, older = t.older ? "<td></td>" : "";
      const luns = [...row.luns].sort((a, b) => Drives.byLunName(a.name, b.name));
      const long = luns.length > Drives.TABLE_MAX, open = !long || ui.volOpen.has(key);
      let out = `<tr class="vr" data-vol="${esc(row.key)}"><th scope="row"><b>${esc(row.name)}</b>${sub(v ? `used ${gib(v.usedGiB)} of ${gib(v.sizeGiB)} · ${v.iops ?? "—"} iops · ${v.latencyMs ?? "—"} ms` : "not listed")}</th>${
        row.cells.map((c) => `<td>${c ? `ONTAP used ${gib(c.usedGiB)}` : NONE}</td>`).join("")}${older}</tr>`;
      if (long) {
        out += `<tr class="strip"><th scope="row"><button type="button" data-expand="${esc(key)}" aria-expanded="${open}" data-focus="expand:${esc(key)}">${luns.length} LUNs ${open ? "▾" : "▸"}</button>${strip(luns.map((l) => l.prod))}</th>${
          row.cells.map((c, i) => `<td>${c ? strip(luns.map((l) => l.cells[i])) : NONE}</td>`).join("")}${older}</tr>`;
      }
      if (open) {
        out += luns.map((l) => {
          const size = (l.prod || l.cells.find(Boolean))?.sizeGiB;
          return `<tr class="lr"><th scope="row"><span class="drv">${l.letter ? `${esc(l.letter)}:` : "—"}</span> ${esc(l.name)} <span class="dim">${gib(size)}</span>${sub(l.prod ? written(l.prod) : "not in production")}</th>${
            l.cells.map((c) => `<td>${c ? written(c) : NONE}</td>`).join("")}${older}</tr>`;
        }).join("");
      }
      return out;
    }

    function table(t, cls, title, now) {
      const open = ui.hostOpen.get(t.key) ?? t.open;
      const prod = t.production ? `Production · ${esc(t.production.role)} <span class="dim" title="${esc(t.production.instanceId)}">${esc(Topology.short(t.production.instanceId))}</span>` : "Production";
      const head = `<tr><th scope="col">${prod}</th>${t.columns.map((c) => drillHead(c, now)).join("")}${t.older ? `<th class="dr older" scope="col">+${t.older} older</th>` : ""}</tr>`;
      return `<details class="${cls}" data-host="${esc(t.key)}"${open ? " open" : ""}><summary data-host-toggle="${esc(t.key)}" data-open="${open}" data-focus="host:${esc(t.key)}">${title}${t.pastTtl ? ' <span class="past">past TTL</span>' : ""}</summary>
        <div class="dscroll" data-scroll="${esc(t.key)}"><table class="dtab"><thead>${head}</thead><tbody>${t.rows.map((r) => volumeRows(t, r)).join("") || '<tr><td class="dim">No volumes listed.</td></tr>'}</tbody></table></div></details>`;
    }

    const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

    function markup(d, host) {
      const now = Date.now();
      const { groups } = Topology.panel(d, { selected: host ? hk(host) : null, scope: ui.scope, fsId: ui.panelFs, now });
      const fss = Topology.fileSystemsOf(d), severalFs = new Set(groups.map((g) => g.fsId)).size > 1;
      const fsName = (id) => { const f = fss.find((x) => x.id === id) || {}; return f.name || f.backend || id; };
      const scope = (id, label) => `<button type="button" data-scope="${id}" data-focus="scope:${id}" aria-pressed="${ui.scope === id}">${label}</button>`;
      return `<h3>Volumes and drills</h3><div class="dscope" role="group" aria-label="Which hosts are listed">${scope("host", host ? `${esc(host.hostname)} only` : "Selected host")}${scope("all", "All on this file system")}</div>${
        groups.map((g) => `${groups.length > 1 ? `<h4>SVM ${esc(g.svm)}${severalFs ? ` · ${esc(fsName(g.fsId))}` : ""}</h4>` : ""}${
          g.readFailed ? `<p class="unread">SVM ${esc(g.svm)} could not be read</p>` : ""}${
          g.hosts.filter((t) => t.rows.length || !g.readFailed).map((t) => table(t, "htable", `<b>${esc(t.hostname)}</b> <span class="dim">${count(t.volumeCount, "volume")} · ${count(t.drillCount, "drill")}</span>`, now)).join("")}${
          g.other ? table(g.other, "htable other", "Other volumes", now) : ""}`).join("") || '<div class="dim">No volumes listed.</div>'}`;
    }

    function render(d, host) {
      last = [d, host];
      const html = markup(d, host);
      keepPlace(el, () => setHtml(el, html), document.activeElement);
    }

    el.addEventListener("click", (e) => {
      const scope = e.target.closest?.("[data-scope]"), toggle = e.target.closest?.("[data-host-toggle]"), expand = e.target.closest?.("[data-expand]");
      if (scope) { ui.scope = scope.dataset.scope; ui.panelFs = null; }
      else if (toggle) {
        e.preventDefault();  // the stored choice draws it, so the page and the choice never differ
        ui.hostOpen.set(toggle.dataset.hostToggle, toggle.dataset.open !== "true");
      } else if (expand) { if (!ui.volOpen.delete(expand.dataset.expand)) ui.volOpen.add(expand.dataset.expand); }
      else return;
      if (last) render(...last);
    });

    return { render };
  }

  DrillPanel.keepPlace = keepPlace;
  return DrillPanel;
});
