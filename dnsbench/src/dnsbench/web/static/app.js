/* DNSBench UI – plain JavaScript, no dependencies, no innerHTML with data. */
"use strict";
(() => {
  const CSRF = document.querySelector('meta[name="csrf"]').content;
  const $ = (id) => document.getElementById(id);
  const SERIES = [
    ["first", "First lookup"],
    ["repeat", "Repeat"],
    ["negative", "Negative"],
  ];
  const STATUS_SHORT = {
    noerror: "OK", nodata: "NODATA", nxdomain: "NXDOMAIN", servfail: "SERVFAIL",
    refused: "REFUSED", rcode_other: "RCODE", timeout: "timeout", network_error: "net error",
    invalid: "invalid",
  };
  const RUN_STATUS = {
    queued: "queued", running: "running", cancelling: "stopping", cancelled: "stopped",
    interrupted: "interrupted", failed: "failed", completed: "completed",
  };

  const state = {
    info: null, settings: null, status: null, detail: null, viewRun: null,
    qtype: "A", metric: "median", scale: "auto", wasActive: false, timer: null,
    sort: { key: "server", dir: 1 }, selected: new Set(), detailFetchedAt: 0,
    editing: null, tab: "bench", importOpen: false,
  };

  // ---------------------------------------------------------------- helpers
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "dataset") Object.assign(el.dataset, v);
      else if (v === true) el.setAttribute(k, "");
      else el.setAttribute(k, String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  function icon(id) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#" + id);
    svg.append(use);
    return svg;
  }
  function clear(el) { while (el.firstChild) el.firstChild.remove(); return el; }
  function add(el, ...kids) {
    for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false) el.append(k);
    return el;
  }
  function fmtMs(v) {
    if (v === null || v === undefined || Number.isNaN(v)) return "–";
    if (v < 10) return v.toFixed(2) + " ms";
    if (v < 1000) return v.toFixed(1) + " ms";
    return Math.round(v) + " ms";
  }
  function fmtPct(v) { return v === null || v === undefined ? "–" : v.toFixed(1) + " %"; }
  function fmtDur(s) {
    if (s === null || s === undefined) return "–";
    s = Math.max(0, Math.round(s));
    if (s < 60) return s + " s";
    const m = Math.floor(s / 60), r = s % 60;
    if (m < 60) return `${m} min ${String(r).padStart(2, "0")} s`;
    return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
  }
  function fmtTime(iso) {
    if (!iso) return "–";
    const d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  }
  function plural(n, one, many) { return `${n} ${n === 1 ? one : many || one + "s"}`; }

  class ApiError extends Error {
    constructor(status, detail) {
      super((detail && detail.message) || `Request failed (${status})`);
      this.status = status; this.code = detail && detail.code; this.detail = detail || {};
    }
  }
  async function api(method, path, body) {
    const opts = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (method !== "GET") {
      opts.headers["X-DNSBench-CSRF"] = CSRF;
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body === undefined ? {} : body);
    }
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    if (!res.ok) throw new ApiError(res.status, data && data.detail);
    return data;
  }

  let toastTimer = null;
  function toast(msg, bad) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "toast" + (bad ? " bad" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 3500);
  }

  // ---------------------------------------------------------------- dialog
  function dialog({ title, content, actions }) {
    const dlg = $("dialog");
    $("dialog-title").textContent = title;
    add(clear($("dialog-content")), content);
    const acts = clear($("dialog-actions"));
    return new Promise((resolve) => {
      for (const a of actions) {
        const b = h("button", {
          type: "button", class: "btn " + (a.kind || ""), text: a.label,
          onclick: () => {
            if (a.validate && !a.validate()) return;
            dlg.close(); resolve(a.value);
          },
        });
        acts.append(b);
      }
      dlg.addEventListener("cancel", () => resolve(null), { once: true });
      dlg.showModal();
      const first = acts.querySelector(".primary") || acts.querySelector("button");
      if (first) first.focus();
    });
  }
  async function confirmDialog(title, text, okLabel, kind) {
    return (await dialog({
      title, content: h("p", { text }),
      actions: [{ label: "Cancel", value: false }, { label: okLabel, value: true, kind: kind || "primary" }],
    })) === true;
  }

  // ---------------------------------------------------------------- theme
  const THEMES = ["auto", "light", "dark"];
  function applyTheme(t) {
    if (t === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = t;
    const btn = $("theme-btn");
    btn.setAttribute("aria-label", `Theme: ${t === "auto" ? "automatic" : t}. Change theme`);
    btn.title = `Theme: ${t}`;
    clear(btn).append(icon(t === "dark" ? "i-moon" : t === "light" ? "i-sun" : "i-auto"));
  }
  function initTheme() {
    let t = "auto";
    try { t = localStorage.getItem("dnsbench-theme") || "auto"; } catch (_) { /* private mode */ }
    if (!THEMES.includes(t)) t = "auto";
    applyTheme(t);
    $("theme-btn").addEventListener("click", () => {
      let cur = "auto";
      try { cur = localStorage.getItem("dnsbench-theme") || "auto"; } catch (_) { /* ignore */ }
      const next = THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length];
      try { localStorage.setItem("dnsbench-theme", next); } catch (_) { /* ignore */ }
      applyTheme(next);
    });
  }

  // ---------------------------------------------------------------- tabs
  const TABS = ["bench", "details", "concl", "history", "setup"];
  function showTab(name, focus) {
    state.tab = name;
    for (const t of TABS) {
      const tab = $("tab-" + t), panel = $("panel-" + t);
      const on = t === name;
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
      panel.hidden = !on;
    }
    if (focus) $("tab-" + name).focus();
    renderTab();
  }
  function initTabs() {
    for (const t of TABS) $("tab-" + t).addEventListener("click", () => showTab(t));
    document.querySelector(".tabs").addEventListener("keydown", (e) => {
      const i = TABS.indexOf(state.tab);
      let j = null;
      if (e.key === "ArrowRight") j = (i + 1) % TABS.length;
      else if (e.key === "ArrowLeft") j = (i - 1 + TABS.length) % TABS.length;
      else if (e.key === "Home") j = 0;
      else if (e.key === "End") j = TABS.length - 1;
      if (j !== null) { e.preventDefault(); showTab(TABS[j], true); }
    });
  }
  function renderTab() {
    if (state.tab === "bench") renderBench();
    else if (state.tab === "details") renderDetails();
    else if (state.tab === "concl") renderConclusions();
    else if (state.tab === "history") renderHistory();
    else if (state.tab === "setup") renderSetup();
  }

  // ---------------------------------------------------------------- data
  function active() { return state.status && state.status.active; }
  function currentView() {
    // Live data during a run, otherwise the selected/last finished run.
    if (active() && (!state.viewRun || state.viewRun === state.status.run.id)) {
      const s = state.status;
      return {
        live: true, runId: s.run.id, status: s.run.status, endpoints: s.endpoints, stats: s.stats,
        qtypes: s.run.qtypes, negative: !!s.run.negative_zone, rec: null, profile: s.run.profile,
      };
    }
    const d = state.detail;
    if (!d) return null;
    return {
      live: false, runId: d.run.id, status: d.run.status, endpoints: d.config.endpoints, stats: d.stats,
      qtypes: d.config.qtypes, negative: !!d.config.negative_zone,
      rec: (d.recommendations && d.recommendations[state.qtype]) || d.recommendation,
      profile: d.config.profile, run: d.run, detail: d,
    };
  }
  async function loadDetail(runId) {
    try {
      state.detail = await api("GET", `api/runs/${encodeURIComponent(runId)}`);
      state.viewRun = runId;
      state.detailFetchedAt = Date.now();
      if (!state.detail.config.qtypes.includes(state.qtype)) state.qtype = state.detail.config.qtypes[0];
    } catch (e) {
      if (e.status === 404) { state.detail = null; state.viewRun = null; }
      else toast(e.message, true);
    }
  }

  // ---------------------------------------------------------------- polling
  let pollSeq = 0;
  async function poll() {
    clearTimeout(state.timer);
    const seq = ++pollSeq;
    let fresh;
    const before = runKey(state.status);
    try {
      fresh = await api("GET", "api/status");
      if (seq !== pollSeq) return; // a newer poll started meanwhile
      state.status = fresh;
    } catch (e) {
      if (seq !== pollSeq) return;
      $("progress-text").textContent = "Connection problem – retrying…";
      state.timer = setTimeout(poll, 3000);
      return;
    }
    const s = state.status;
    if (s.active) {
      state.wasActive = true;
      if (!state.viewRun || state.viewRun !== s.run.id) state.viewRun = s.run.id;
      if ((state.tab === "details" || state.tab === "concl") && Date.now() - state.detailFetchedAt > 3000) {
        await loadDetail(s.run.id);
      }
    } else if (state.wasActive || (!state.detail && s.run)) {
      state.wasActive = false;
      if (s.run) await loadDetail(s.run.id);
    }
    updateControls();
    // Only views that show live data are redrawn on every poll. Setup holds
    // forms the user is typing in, so polling must never rebuild it; History
    // is redrawn only when a run starts, finishes or changes status.
    if (LIVE_TABS.includes(state.tab) || (state.tab === "history" && runKey(s) !== before)) renderTab();
    state.timer = setTimeout(poll, s.active ? 1000 : 5000);
  }
  const LIVE_TABS = ["bench", "details", "concl"];
  function runKey(st) {
    if (!st || !st.run) return "";
    return `${st.active}|${st.run.id}|${st.run.status}`;
  }

  function updateControls() {
    const s = state.status || {};
    const run = s.run;
    const isActive = !!s.active;
    $("run-btn").disabled = isActive;
    $("stop-btn").disabled = !isActive || (run && run.status === "cancelling");
    $("profile").disabled = isActive;
    const bar = $("progress"), fill = $("progress-fill"), text = $("progress-text");
    if (isActive) {
      const p = s.progress;
      const pct = Math.min(100, p.pct);
      fill.style.width = pct.toFixed(1) + "%";
      bar.setAttribute("aria-valuenow", pct.toFixed(0));
      const what = run.status === "cancelling" ? "Stopping" : "Measuring";
      text.textContent = `${what}: ${p.done} of ${p.planned} lookups (${pct.toFixed(0)} %) · ` +
        `about ${fmtDur(p.remaining_s)} left · the test runs on the server, you can close this page.`;
    } else if (state.detail) {
      const d = state.detail;
      const pct = d.progress_pct;
      fill.style.width = pct.toFixed(1) + "%";
      bar.setAttribute("aria-valuenow", pct.toFixed(0));
      text.textContent = `Last run ${RUN_STATUS[d.run.status] || d.run.status} · ${d.run.done} of ` +
        `${d.run.planned} lookups (${pct.toFixed(0)} %) · ${fmtTime(d.run.finished_utc || d.run.created_utc)}`;
    } else {
      fill.style.width = "0";
      bar.setAttribute("aria-valuenow", "0");
      text.textContent = "Ready. Press Run to start a benchmark.";
    }
  }

  // ---------------------------------------------------------------- benchmark view
  function statFor(stats, server, series, qtype) {
    return stats.find((s) => s.server === server && s.series === series && s.qtype === qtype);
  }
  function niceMax(v) {
    if (!v || v <= 0) return 10;
    const steps = [1, 2, 2.5, 5, 10];
    const mag = Math.pow(10, Math.floor(Math.log10(v)));
    for (const s of steps) if (s * mag >= v) return s * mag;
    return 10 * mag;
  }
  function errorText(st) {
    if (!st || !st.attempted) return "";
    const parts = [];
    if (st.timeouts) parts.push(plural(st.timeouts, "timeout"));
    if (st.errors) parts.push(plural(st.errors, "error"));
    if (st.nodata) parts.push(`${st.nodata} NODATA`);
    if (st.network_errors) parts.push(plural(st.network_errors, "network error"));
    if (st.invalid) parts.push(`${st.invalid} invalid`);
    if (st.unexpected) parts.push(`${st.unexpected} unexpected`);
    return parts.join(" · ");
  }
  function orderEndpoints(view) {
    const idx = view.endpoints.map((_, i) => i);
    if (view.live || !view.rec) return idx; // stable order while measuring
    const ranked = view.rec.ranking || [];
    const rest = idx.filter((i) => !ranked.includes(i));
    const med = (i) => {
      const st = statFor(view.stats, i, "first", view.rec.qtype);
      return st && st.median_ms !== null ? st.median_ms : Infinity;
    };
    rest.sort((a, b) => med(a) - med(b));
    return [...ranked, ...rest];
  }
  function rowBadge(view, i) {
    if (view.live) return h("span", { class: "badge live", text: "measuring" });
    const st = statFor(view.stats, i, "first", (view.rec && view.rec.qtype) || state.qtype);
    if (st && st.attempted && st.usable === 0) return h("span", { class: "badge bad", text: "no answers" });
    if (!view.rec) return null;
    const e = view.rec.entries.find((x) => x.server === i);
    if (view.rec.winner === i) return h("span", { class: "badge ok", text: view.rec.close_race ? "fastest · close race" : "fastest" });
    if (e && e.qualified && e.close_to_best) return h("span", { class: "badge ok", text: "close race" });
    if (e && e.qualified) return h("span", { class: "badge", text: `#${e.rank}` });
    if (e && !e.qualified) return h("span", { class: "badge warn", text: "not ranked", title: e.reasons.join("; ") });
    return null;
  }

  function renderBench() {
    const root = clear($("bench"));
    const view = currentView();
    const s = state.settings;
    $("run-title").textContent = "";
    if (!view) {
      const n = s ? s.endpoints.filter((e) => e.enabled).length : 0;
      root.append(h("div", { class: "card empty" },
        h("strong", { text: n ? "No results yet" : "No DNS servers yet" }),
        n ? h("p", { text: `${plural(n, "server")} selected. Press Run to measure them from the Home Assistant host.` })
          : h("p", { text: "Add your router, Pi-hole or Unbound, and pick public resolvers to compare." }),
        h("button", { type: "button", class: "btn " + (n ? "" : "primary"), text: n ? "Review servers" : "Add servers", onclick: () => showTab("setup") })));
      $("qtype-wrap").hidden = true;
      return;
    }
    // Type selector
    const qsel = $("qtype");
    if (qsel.dataset.types !== view.qtypes.join(",")) {
      clear(qsel).append(...view.qtypes.map((t) => h("option", { value: t, text: t })));
      qsel.dataset.types = view.qtypes.join(",");
    }
    if (!view.qtypes.includes(state.qtype)) state.qtype = view.qtypes[0];
    qsel.value = state.qtype;
    $("qtype-wrap").hidden = view.qtypes.length < 2;

    const title = [`Run ${view.runId}`, view.profile, RUN_STATUS[view.status] || view.status];
    if (view.run && view.run.replay_of) title.push(`replay of ${view.run.replay_of}`);
    $("run-title").textContent = title.join(" · ");

    const metricKey = state.metric + "_ms";
    let max = 0;
    for (const st of view.stats) if (st.qtype === state.qtype && st[metricKey] !== null) max = Math.max(max, st[metricKey]);
    const scale = state.scale === "auto" ? niceMax(max * 1.05) : Number(state.scale);

    if (!view.negative) {
      root.append(h("p", { class: "notice info", text: "Negative lookups (blue) are off. They need a test zone you control (Setup → Query options), so DNSBench never invents names under other people's domains." }));
    }
    if (view.rec && view.rec.indicative) {
      root.append(h("p", { class: "notice", text: "Quick runs are indicative only: too few names for a recommendation." }));
    }
    const tick = (v) => (v === 0 ? "0" : Number.isInteger(v) ? String(v) : v.toFixed(v < 10 ? 2 : 1).replace(/0+$/, "").replace(/\.$/, ""));
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => h("span", { text: tick(scale * f) + (f === 1 ? " ms" : "") }));
    ticks.forEach((t, k) => { t.style.left = (k * 25) + "%"; });
    root.append(h("div", { class: "axis", "aria-hidden": "true" }, h("div", { class: "axis-label" }), h("div", { class: "axis-scale" }, ticks)));

    const list = h("ol", { class: "rows", "aria-label": `Resolvers, ${state.metric} latency, ${state.qtype}` });
    for (const i of orderEndpoints(view)) {
      const ep = view.endpoints[i];
      const first = statFor(view.stats, i, "first", state.qtype);
      const winner = view.rec && view.rec.winner === i;
      const bars = h("div", { class: "bars" });
      for (const [series, label] of SERIES) {
        const st = statFor(view.stats, i, series, state.qtype);
        const off = series === "negative" && !view.negative;
        const v = st ? st[metricKey] : null;
        const clipped = v !== null && v > scale;
        const err = off ? "" : errorText(st);
        let valText = off ? "off" : fmtMs(v);
        if (!off && state.metric === "p95" && st && st.p95_low_n) valText += " (n<20)";
        const fill = h("div", { class: `fill ${series}` + (v === null ? " none" : "") });
        fill.style.width = v === null ? "0" : Math.min(100, (v / scale) * 100).toFixed(2) + "%";
        const track = h("div", { class: "track" }, fill, clipped ? h("span", { class: "clip" }) : null);
        const aria = `${label} ${state.metric}: ${off ? "off" : fmtMs(v)}${clipped ? ", beyond scale" : ""}${err ? ", " + err : ""}`;
        bars.append(h("div", { class: "bar-line", role: "img", "aria-label": aria },
          h("div", { class: "bar-label" },
            h("span", {}, label + " ", h("span", { class: "val", text: valText }),
              clipped ? h("span", { class: "clip-note", text: " › beyond scale" }) : null),
            err ? h("span", { class: "err", text: err }) : null),
          track));
      }
      const succ = first && first.attempted ? fmtPct(first.success_pct) : "–";
      list.append(h("li", { class: "row" + (winner ? " winner" : "") },
        h("div", { class: "row-head" },
          h("div", { class: "row-name", text: ep.name }),
          h("div", { class: "row-addr mono", text: ep.display || ep.ip }),
          h("div", { class: "row-meta" }, rowBadge(view, i),
            h("span", { text: `success ${succ}` }),
            first && first.attempted ? h("span", { text: `${first.usable}/${first.attempted}` }) : null)),
        bars));
    }
    root.append(list);
  }

  // ---------------------------------------------------------------- details view
  function noRun(root, text) {
    root.append(h("div", { class: "card empty" }, h("strong", { text: "No run selected" }), h("p", { text })));
  }
  const COLS = [
    ["server", "Endpoint", "l"], ["series", "Series", "l"], ["qtype", "Type", "l"],
    ["planned", "Planned"], ["attempted", "Attempted"], ["usable", "Usable"], ["errors", "Errors"],
    ["nodata", "NODATA"], ["timeouts", "Timeouts"], ["response_pct", "Response %"],
    ["success_pct", "Success %"], ["min_ms", "Min"], ["median_ms", "Median"], ["mean_ms", "Mean"],
    ["p95_ms", "p95"], ["max_ms", "Max"], ["fallbacks", "TCP fallback"],
  ];
  function renderDetails() {
    const root = clear($("details"));
    const d = state.detail;
    if (!d) return noRun(root, "Run a benchmark or open one from History.");
    const eps = d.config.endpoints;
    const run = d.run;
    const meta = h("dl", { class: "kv" });
    const add = (k, v) => meta.append(h("dt", { text: k }), h("dd", { text: v }));
    add("Run", run.id);
    add("Status", RUN_STATUS[run.status] || run.status);
    if (run.error) add("Note", run.error);
    add("Started", fmtTime(run.started_utc));
    add("Finished", fmtTime(run.finished_utc));
    add("Profile", `${d.config.profile} · ${d.names.length} names`);
    add("Types", d.config.qtypes.join(" + "));
    add("Transport", `${d.config.transport.toUpperCase()}, timeout ${d.config.limits.timeout_s} s, no retries`);
    add("Negative zone", d.config.negative_zone || "off");
    add("Seed / algorithm", `${d.config.seed} / v${d.config.algorithm_version}`);
    add("Workload", run.workload_hash);
    add("Limits", `≤${d.config.limits.global_concurrency} concurrent, ${d.config.limits.per_server_rate}/s per server, ${d.config.limits.global_rate}/s total`);
    if (d.config.replay_of) add("Replay of", d.config.replay_of);
    const ts = d.transport_summary;
    add("Lookups", `${ts.logical_lookups} logical, ${ts.packets_sent} packets, ${ts.fallbacks} TCP fallbacks`);

    const base = `api/runs/${encodeURIComponent(run.id)}/export`;
    const exp = h("div", { class: "form-row" },
      ...[["json", false, "JSON"], ["csv", false, "CSV"], ["json", true, "Anonymized JSON"], ["csv", true, "Anonymized CSV"]]
        .map(([f, a, label]) => h("a", { class: "btn small", href: `${base}?format=${f}${a ? "&anonymized=true" : ""}`, download: "" }, icon("i-download"), label)));
    root.append(h("div", { class: "card" }, h("h2", { text: "Run" }), meta, h("h3", { text: "Export" }), exp,
      h("p", { class: "hint", text: "Exports contain metadata, units, counters and every raw lookup. Anonymized exports hide your own endpoints, own domain names and the test zone." })));

    // Sortable statistics table
    const rows = d.stats.map((s) => ({ ...s, _name: eps[s.server].name }));
    const k = state.sort.key, dir = state.sort.dir;
    rows.sort((a, b) => {
      let va = k === "server" ? a._name : a[k], vb = k === "server" ? b._name : b[k];
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      if (typeof va === "string") return va.localeCompare(vb) * dir;
      return (va - vb) * dir;
    });
    const thead = h("tr", {}, COLS.map(([key, label, cls]) => {
      const sorted = state.sort.key === key;
      return h("th", { class: cls || null, scope: "col", "aria-sort": sorted ? (dir > 0 ? "ascending" : "descending") : "none" },
        h("button", { type: "button", "data-sort": key, onclick: () => { state.sort = { key, dir: sorted ? -dir : 1 }; renderDetails(); } },
          label, sorted ? (dir > 0 ? " ▲" : " ▼") : ""));
    }));
    const tbody = h("tbody", {}, rows.map((s) => h("tr", {},
      COLS.map(([key, , cls]) => {
        let v = key === "server" ? s._name : s[key];
        if (key === "series") v = h("span", { class: "s-" + s.series, text: s.series });
        else if (key.endsWith("_ms")) v = fmtMs(v);
        else if (key.endsWith("_pct")) v = fmtPct(v);
        const warn = key === "p95_ms" && s.p95_low_n;
        return h("td", { class: [cls, key === "server" ? "name" : "", warn ? "warn-cell" : ""].filter(Boolean).join(" ") || null, title: warn ? "Fewer than 20 observations" : null }, v, warn ? " *" : "");
      }))));
    root.append(h("h2", { text: "Statistics" }),
      h("p", { class: "hint", text: "Latency uses successful lookups only. Median: mean of the two middle values for even n. p95: nearest rank ceil(0.95·n); * marks fewer than 20 observations." }),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, thead), tbody)));

    // Cache pairs
    if (d.pairs.length) {
      root.append(h("h2", { text: "First vs Repeat (cache effect)" }),
        h("p", { class: "hint", text: "Median of paired differences on complete pairs. Faster repeats suggest caching but do not prove a cache hit; TTL 0, shared caches and failed first lookups limit the interpretation." }),
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, ["Endpoint", "Type", "Pairs", "Complete", "After failed First", "TTL 0", "Median gain", "Median gap"].map((c, n) => h("th", { class: n < 2 ? "l" : null, scope: "col", text: c })))),
          h("tbody", {}, d.pairs.map((p) => h("tr", {},
            h("td", { class: "l name", text: eps[p.server].name }), h("td", { class: "l", text: p.qtype }),
            h("td", { text: p.pairs }), h("td", { text: p.complete_pairs }), h("td", { text: p.after_failed_first }),
            h("td", { text: p.ttl_zero }), h("td", { text: fmtMs(p.median_gain_ms) }), h("td", { text: fmtMs(p.median_gap_ms) })))))));
    }

    // Distribution
    if (d.histograms && d.histograms.length) {
      const cards = d.histograms.filter((x) => x.qtype === state.qtype || d.config.qtypes.length === 1).map((hst) => {
        const peak = Math.max(1, ...hst.counts);
        const bars = hst.counts.map((c, n) => {
          const div = h("div", { title: `${c} lookups` });
          div.style.height = ((c / peak) * 100).toFixed(1) + "%";
          if (n === hst.counts.length - 1 && hst.overflow) div.title += " (includes slower values)";
          return div;
        });
        return h("div", { class: "card" },
          h("div", { class: "row-name", text: eps[hst.server].name }),
          h("div", { class: "hint", text: `First ${hst.qtype}, ${hst.total} successful lookups` }),
          h("div", { class: "hist", role: "img", "aria-label": `Distribution: ${hst.counts.join(", ")} lookups per bin from 0 to ${fmtMs(hst.upper_ms)}` }, bars),
          h("div", { class: "hist-axis" }, h("span", { text: "0" }), h("span", { text: fmtMs(hst.upper_ms) + (hst.overflow ? "+" : "") })));
      });
      root.append(h("h2", { text: "Distribution (First lookup)" }), h("div", { class: "grid2" }, cards));
    }

    // Errors per domain
    root.append(h("h2", { text: "Failures per domain" }));
    if (d.domain_errors_all_failed && d.domain_errors_all_failed.length) {
      root.append(h("p", { class: "notice bad", text: "Failed every lookup (left out of the table below): " + d.domain_errors_all_failed.map((x) => `${eps[x.server].name} (${x.series} ${x.qtype})`).join(", ") + "." }));
    }
    if (!d.domain_errors.length) {
      root.append(h("p", { class: "hint", text: "No failed lookups." }));
    } else {
      const shown = d.domain_errors.slice(0, 100);
      root.append(h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", { class: "l", scope: "col", text: "Name" }), h("th", { class: "l", scope: "col", text: "Series" }),
          h("th", { class: "l", scope: "col", text: "Type" }), eps.map((e) => h("th", { scope: "col", text: e.name })))),
        h("tbody", {}, shown.map((r) => h("tr", {},
          h("td", { class: "l name mono", text: r.qname }), h("td", { class: "l" }, h("span", { class: "s-" + r.series, text: r.series })),
          h("td", { class: "l", text: r.qtype }),
          eps.map((_, n) => { const v = r.statuses[String(n)]; return h("td", { class: v && !["noerror"].includes(v) ? "warn-cell" : null, text: v ? STATUS_SHORT[v] || v : "–" }); })))))));
      if (d.domain_errors.length > shown.length) root.append(h("p", { class: "hint", text: `Showing ${shown.length} of ${d.domain_errors.length}. Export for all rows.` }));
    }
  }

  // ---------------------------------------------------------------- conclusions view
  function renderConclusions() {
    const root = clear($("concl"));
    const d = state.detail;
    if (!d) return noRun(root, "Conclusions appear after a run.");
    const eps = d.config.endpoints;
    if (d.config.qtypes.length > 1) {
      root.append(h("div", { class: "form-row" }, h("label", { class: "inline" }, "Ranking type ",
        h("select", { onchange: (e) => { state.qtype = e.target.value; renderConclusions(); } },
          d.config.qtypes.map((t) => h("option", { value: t, text: t, selected: t === state.qtype }))))));
    }
    const rec = (d.recommendations && d.recommendations[state.qtype]) || d.recommendation;
    const card = h("div", { class: "card " + (rec.winner !== null ? "winner-card" : "") });
    if (rec.winner !== null) {
      const w = rec.entries.find((e) => e.server === rec.winner);
      add(card, h("div", { class: "hint", text: `Fastest qualified resolver · First lookup ${rec.qtype}` }),
        h("div", { class: "big", text: eps[rec.winner].name }),
        h("div", { class: "mono", text: eps[rec.winner].display || eps[rec.winner].ip }),
        h("p", { text: `Median ${fmtMs(w.median_common_ms)}, p95 ${fmtMs(w.p95_common_ms)} on ${rec.common_names} names that every qualified resolver answered.` }),
        rec.close_race ? h("p", { class: "notice", text: `Close race: the runner-up is within ${fmtMs(rec.close_threshold_ms)} (max of 1 ms and 5 % of the best median). That is a practical threshold, not a statistical significance test.` }) : null);
    } else {
      add(card, h("div", { class: "big", text: "No overall winner" }), h("p", { text: rec.no_winner_reason || "" }));
    }
    root.append(card);

    const ranked = rec.ranking.map((i) => rec.entries.find((e) => e.server === i));
    if (ranked.length) {
      root.append(h("h2", { text: "Ranking (comparison basis)" }),
        h("p", { class: "hint", text: `Qualified resolvers compared on the ${rec.common_names} names all of them answered, by median then p95.` }),
        h("div", { class: "table-wrap" }, h("table", {},
          h("thead", {}, h("tr", {}, ["#", "Resolver", "Median", "p95", "Behind best", ""].map((c, n) => h("th", { class: n === 1 ? "l" : null, scope: "col", text: c })))),
          h("tbody", {}, ranked.map((e) => h("tr", {}, h("td", { text: e.rank }), h("td", { class: "l name", text: e.name }),
            h("td", { text: fmtMs(e.median_common_ms) }), h("td", { text: fmtMs(e.p95_common_ms) }),
            h("td", { text: e.rank === 1 ? "–" : "+" + fmtMs(e.behind_ms) }), h("td", { text: e.close_to_best ? "close race" : "" })))))));
    }
    root.append(h("h2", { text: "All measurements" }),
      h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, ["Resolver", "Attempts", "Successful", "Success %", "Median (all)", "p95 (all)", "Qualified"].map((c, n) => h("th", { class: n === 0 ? "l" : null, scope: "col", text: c })))),
        h("tbody", {}, rec.entries.map((e) => h("tr", {}, h("td", { class: "l name", text: e.name }), h("td", { text: e.attempts }),
          h("td", { text: e.successes }), h("td", { text: fmtPct(e.success_pct) }), h("td", { text: fmtMs(e.median_all_ms) }),
          h("td", { text: fmtMs(e.p95_all_ms) }), h("td", { class: e.qualified ? null : "warn-cell", text: e.qualified ? "yes" : e.reasons.join("; ") })))))),
      h("p", { class: "hint", text: `Rules: completed run, at least ${rec.rules.min_attempts} attempts and ${rec.rules.min_success_pct} % success, at least ${rec.rules.min_common} common names.` }));

    root.append(h("h2", { text: "What the numbers say" }), h("ul", { class: "plain" }, d.conclusions.map((t) => h("li", { text: t }))));
    root.append(h("h2", { text: "Keep in mind" }), h("ul", { class: "plain" },
      h("li", { text: "Results describe the network path of this Home Assistant host, not of every device in your home." }),
      h("li", { text: "Your router or ISP may intercept port 53 and answer for any address; then all resolvers look alike." }),
      h("li", { text: "A local resolver that forwards to a public one shares that upstream cache; Repeat timings show the local cache." }),
      h("li", { text: "Speed is one factor. Filtering, privacy policy and DNSSEC validation may matter more for your choice." }),
      h("li", { text: "DNSBench never changes your DNS settings." })));
  }

  // ---------------------------------------------------------------- history view
  async function renderHistory() {
    const root = $("history");
    let runs;
    try { runs = (await api("GET", "api/runs")).runs; } catch (e) { toast(e.message, true); return; }
    if (state.tab !== "history") return;
    clear(root);
    if (!runs.length) {
      root.append(h("div", { class: "card empty" }, h("strong", { text: "No history yet" }), h("p", { text: "Finished runs are kept here (30 by default, see Setup)." })));
      return;
    }
    for (const id of [...state.selected]) if (!runs.some((r) => r.id === id)) state.selected.delete(id);
    const cmpBtn = h("button", { type: "button", class: "btn", text: "Compare selected", disabled: state.selected.size !== 2, onclick: () => compareRuns() });
    root.append(h("div", { class: "form-row" }, cmpBtn, h("span", { class: "hint", text: "Select two runs to compare." })));
    const tbody = h("tbody", {}, runs.map((r) => {
      const isActive = ["queued", "running", "cancelling"].includes(r.status);
      return h("tr", {},
        h("td", { class: "l" }, h("input", { type: "checkbox", "aria-label": `Select run ${r.id}`, checked: state.selected.has(r.id),
          onchange: (e) => { if (e.target.checked) state.selected.add(r.id); else state.selected.delete(r.id); cmpBtn.disabled = state.selected.size !== 2; } })),
        h("td", { class: "l", text: fmtTime(r.created_utc) }),
        h("td", { class: "l", text: r.profile }),
        h("td", { class: "l", text: RUN_STATUS[r.status] || r.status }),
        h("td", { text: `${r.done}/${r.planned}` }),
        h("td", { class: "l name", text: r.winner_name || (r.status === "completed" ? "no winner" : "–") }),
        h("td", { class: "l" }, h("div", { class: "ep-actions" },
          h("button", { type: "button", class: "btn small", text: "View", onclick: async () => { await loadDetail(r.id); updateControls(); showTab("bench"); } }),
          h("button", { type: "button", class: "btn small", text: "Replay", disabled: active(), onclick: () => replayRun(r.id) }),
          h("button", { type: "button", class: "btn small danger", text: "Delete", disabled: isActive, onclick: () => deleteRun(r.id) }))));
    }));
    root.append(h("div", { class: "table-wrap" }, h("table", {},
      h("thead", {}, h("tr", {}, ["", "Started", "Profile", "Status", "Lookups", "Winner", "Actions"].map((c, n) => h("th", { class: n === 4 ? null : "l", scope: "col", text: c })))), tbody)));
    root.append(h("div", { id: "compare" }));
  }
  async function replayRun(id, consent) {
    if (!consent && !(await confirmDialog("Replay run", "Run the same names in the same order with the same seed? Caches and network conditions may have changed since then.", "Replay"))) return;
    try {
      const r = await api("POST", `api/runs/${encodeURIComponent(id)}/replay`, { consent_custom_public: !!consent });
      markStarted(r.id);
      toast("Replay started.");
      showTab("bench"); poll();
    } catch (e) {
      if (e.code === "consent_required" && !consent) {
        if (await consentDialog(e)) return replayRun(id, true);
        return;
      }
      toast(e.message, true);
    }
  }
  async function deleteRun(id) {
    if (!(await confirmDialog("Delete run", `Delete run ${id} and all its raw results? This cannot be undone.`, "Delete", "danger"))) return;
    try {
      await api("DELETE", `api/runs/${encodeURIComponent(id)}`);
      if (state.viewRun === id) { state.detail = null; state.viewRun = null; }
      toast("Run deleted.");
      renderHistory(); updateControls();
    } catch (e) { toast(e.message, true); }
  }
  async function compareRuns() {
    const [a, b] = [...state.selected];
    let c;
    try { c = await api("GET", `api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`); } catch (e) { toast(e.message, true); return; }
    const root = clear($("compare"));
    const types = [...new Set(c.rows.flatMap((r) => Object.keys({ ...(r.a || {}), ...(r.b || {}) }).filter((k) => k !== "name")))].sort();
    const key = types.includes("first_A") ? "first_A" : types[0];
    add(root, h("h2", { text: "Comparison" }),
      h("p", { class: "hint", text: `A = ${c.a.id} (${fmtTime(c.a.created_utc)}), B = ${c.b.id} (${fmtTime(c.b.created_utc)}). Median latency, ${key ? key.replace("_", " ") : ""}.` }),
      c.warnings.map((w) => h("p", { class: "notice", text: w })),
      h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, ["Resolver", "Address", "A median", "B median", "Change", "A success", "B success"].map((t, n) => h("th", { class: n < 2 ? "l" : null, scope: "col", text: t })))),
        h("tbody", {}, c.rows.map((r) => {
          const va = r.a && r.a[key], vb = r.b && r.b[key];
          const ma = va ? va.median_ms : null, mb = vb ? vb.median_ms : null;
          const delta = ma !== null && mb !== null ? (mb - ma >= 0 ? "+" : "−") + fmtMs(Math.abs(mb - ma)) : "–";
          return h("tr", {}, h("td", { class: "l name", text: r.name }), h("td", { class: "l mono", text: r.address }),
            h("td", { text: fmtMs(ma) }), h("td", { text: fmtMs(mb) }), h("td", { text: delta }),
            h("td", { text: fmtPct(va ? va.success_pct : null) }), h("td", { text: fmtPct(vb ? vb.success_pct : null) }));
        })))));
    root.scrollIntoView({ block: "nearest" });
  }

  // ---------------------------------------------------------------- setup view
  function popularButton(s, present) {
    const all = state.info.presets.filter((p) => p.popular).map((p) => ({ ...p.addresses[0], preset: p.key }));
    const missing = all.filter((a) => !present.has(`${a.ip}|53`));
    return h("div", { class: "form-row" }, h("button", {
      type: "button", class: "btn primary", id: "add-popular", disabled: !missing.length,
      text: missing.length ? `Add ${missing.length} popular resolver${missing.length === 1 ? "" : "s"}` : "Popular resolvers added",
      onclick: async () => {
        // Only tick as many as fit in one run; the rest are added unticked.
        const room = Math.max(0, state.info.max_servers - s.endpoints.filter((e) => e.enabled).length);
        const eps = missing.map((a, i) => ({ name: a.name, ip: a.ip, port: 53, enabled: i < room, preset: a.preset }));
        const off = Math.max(0, missing.length - room);
        const msg = `${missing.length} resolver${missing.length === 1 ? "" : "s"} added.` + (off ? ` ${off} left unticked: at most ${state.info.max_servers} servers per run.` : "");
        if (await saveSettings({ endpoints: s.endpoints.concat(eps) }, msg)) renderSetup();
      } }));
  }
  async function saveSettings(patch, msg) {
    const s = { ...state.settings, ...patch };
    const body = {
      endpoints: s.endpoints.map((e) => ({ id: e.id, name: e.name, ip: e.ip, port: e.port, enabled: e.enabled, preset: e.preset })),
      profile: s.profile, qtypes: s.qtypes, transport: s.transport, regions: s.regions, use_builtin: s.use_builtin,
      use_custom: s.use_custom, custom_domains: s.custom_domains, negative_enabled: s.negative_enabled,
      negative_zone: s.negative_zone || null, retention: Number(s.retention),
    };
    try {
      state.settings = await api("PUT", "api/settings", body);
      if (msg) toast(msg);
      return true;
    } catch (e) { toast(e.message, true); return false; }
  }

  function renderSetup() {
    const root = clear($("setup"));
    const s = state.settings;
    if (!s || !state.info) return;
    const present = new Set(s.endpoints.map((e) => `${e.ip}|${e.port}`));

    // Servers
    const list = h("ul", { class: "ep-list" });
    if (!s.endpoints.length) list.append(h("li", { class: "hint", text: "No servers yet. Add your own below or pick public resolvers." }));
    s.endpoints.forEach((e, idx) => {
      if (state.editing === e.id) { list.append(editForm(e)); return; }
      const scope = { loopback: "loopback (container)", private: "local", link_local: "link-local", public: "public" }[e.scope] || e.scope;
      list.append(h("li", { class: "ep" },
        h("input", { type: "checkbox", checked: e.enabled, "aria-label": `Include ${e.name} in runs`,
          onchange: async (ev) => { const eps = s.endpoints.slice(); eps[idx] = { ...e, enabled: ev.target.checked }; await saveSettings({ endpoints: eps }); renderSetup(); } }),
        h("div", { class: "ep-main" },
          h("div", { class: "row-name", text: e.name }),
          h("div", { class: "row-meta" }, h("span", { class: "mono", text: e.display }), h("span", { class: "badge", text: scope }),
            e.family === 6 ? h("span", { class: "badge", text: "IPv6" }) : null,
            e.preset ? h("span", { class: "badge", text: e.preset }) : null)),
        h("div", { class: "ep-actions" },
          h("button", { type: "button", class: "btn small", text: "Edit", "aria-label": `Edit ${e.name}`, onclick: () => { state.editing = e.id; renderSetup(); } }),
          h("button", { type: "button", class: "btn small danger", text: "Delete", "aria-label": `Delete ${e.name}`,
            onclick: async () => { if (await confirmDialog("Delete server", `Remove ${e.name} (${e.display}) from the list?`, "Delete", "danger")) { await saveSettings({ endpoints: s.endpoints.filter((x) => x.id !== e.id) }, "Server removed."); renderSetup(); } } }))));
    });
    const name = h("input", { type: "text", id: "add-name", placeholder: "Router", maxlength: 64, autocomplete: "off" });
    const addr = h("input", { type: "text", id: "add-addr", placeholder: "192.168.1.1 or [fd00::1]:5353", autocomplete: "off", spellcheck: "false" });
    const addForm = h("div", { class: "form-row" },
      h("label", { for: "add-name" }, "Name", name),
      h("label", { for: "add-addr" }, "Address (IPv4, IPv6, optional port)", addr),
      h("button", { type: "button", class: "btn primary", text: "Add server", onclick: async () => {
        if (!addr.value.trim()) { toast("Enter an IP address.", true); addr.focus(); return; }
        const r = await importText(`${name.value.replace(/,/g, " ")}, ${addr.value}`);
        if (r && r.added) { name.value = ""; addr.value = ""; }
      } }));
    const imp = h("textarea", { id: "import-text", placeholder: "One per line: address or name, address\nRouter, 192.168.1.1\n[2001:db8::53]:5353", spellcheck: "false" });
    root.append(h("section", { class: "card", "aria-labelledby": "h-servers" },
      h("h2", { id: "h-servers", text: "DNS servers" }),
      h("p", { class: "hint", text: `Up to ${state.info.max_servers} enabled servers per run. IPv6 with a port needs brackets: [2001:db8::1]:5353. 127.0.0.1 and ::1 point to this app's container, not to the Home Assistant host. DNSBench never scans networks.` }),
      list, h("h3", { text: "Add a server" }), addForm,
      h("details", { open: state.importOpen, ontoggle: (ev) => { state.importOpen = ev.target.open; } }, h("summary", { text: "Import several (one per line)" }),
        h("label", { for: "import-text", class: "hint", text: "Import list" }), imp,
        h("div", { class: "form-row" }, h("button", { type: "button", class: "btn", text: "Import", onclick: async () => { const r = await importText(imp.value); if (r && r.added) imp.value = ""; } })),
        h("div", { id: "import-report" }))));

    // Presets
    root.append(h("section", { class: "card", "aria-labelledby": "h-presets" },
      h("h2", { id: "h-presets", text: "Public resolvers" }),
      h("p", { class: "hint", text: "Optional. Pick the addresses you want to compare; nothing is added automatically." }),
      popularButton(s, present),
      state.info.presets.map((p) => h("div", { class: "preset" },
        h("div", { class: "row-name", text: p.provider }),
        h("div", { class: "hint", text: p.profile }),
        h("div", { class: "preset-addrs" }, p.addresses.map((a) => {
          const has = present.has(`${a.ip}|53`);
          return h("button", { type: "button", class: "btn small", disabled: has, "aria-label": has ? `${a.name} already added` : `Add ${a.name}`,
            text: (has ? "✓ " : "+ ") + a.ip,
            onclick: async () => {
              const eps = s.endpoints.concat([{ name: a.name, ip: a.ip, port: 53, enabled: true, preset: p.key }]);
              if (await saveSettings({ endpoints: eps }, `${a.name} added.`)) renderSetup();
            } });
        }))))));

    // Domains
    const regionBoxes = Object.entries(state.info.regions).map(([r, n]) => h("label", { class: "check" },
      h("input", { type: "checkbox", name: "region", value: r, checked: s.regions.includes(r) }),
      ` ${{ dk: "Denmark", nordic: "Nordic", global: "Global" }[r] || r} (${n})`));
    const custom = h("textarea", { id: "custom-domains", spellcheck: "false", placeholder: "One host name per line, e.g.\nexample.com\nmy-service.example.org" });
    custom.value = s.custom_domains || "";
    const rep = s.custom_report;
    const repEl = h("div", { id: "domain-report", class: "hint" }, rep.count || rep.invalid.length ? reportText(rep) : null);
    root.append(h("section", { class: "card", "aria-labelledby": "h-domains" },
      h("h2", { id: "h-domains", text: "Domain names" }),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "use-builtin", checked: s.use_builtin }), " Use the built-in list (hand-picked public services)"),
      h("div", { class: "form-row" }, regionBoxes),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "use-custom", checked: s.use_custom }), " Add my own names"),
      h("p", { class: "notice", text: "Your own names are sent to every selected server. If public resolvers are selected you will be asked to confirm before each run. DNSBench never reads browser history or Home Assistant logs." }),
      h("label", { for: "custom-domains", class: "hint", text: "Own names" }), custom,
      h("div", { class: "form-row" }, h("button", { type: "button", class: "btn small", text: "Check list", onclick: async () => {
        try { const r = await api("POST", "api/domains/check", { text: custom.value }); add(clear(repEl), reportText(r)); } catch (e) { toast(e.message, true); }
      } })), repEl, h("div", { class: "form-row" }, h("button", { type: "button", class: "btn primary", text: "Save domain options", onclick: () => saveOptions() }))));

    // Query options
    const zone = h("input", { type: "text", id: "neg-zone", placeholder: "nx-test.example.org", value: s.negative_zone || "", spellcheck: "false" });
    root.append(h("section", { class: "card", "aria-labelledby": "h-query" },
      h("h2", { id: "h-query", text: "Query options" }),
      h("fieldset", { class: "form-row" }, h("legend", { class: "hint", text: "Record types" }),
        h("label", { class: "check" }, h("input", { type: "checkbox", id: "qt-a", checked: s.qtypes.includes("A") }), " A (IPv4)"),
        h("label", { class: "check" }, h("input", { type: "checkbox", id: "qt-aaaa", checked: s.qtypes.includes("AAAA") }), " AAAA (IPv6, can be asked over IPv4)")),
      h("fieldset", { class: "form-row" }, h("legend", { class: "hint", text: "Transport" }),
        h("label", { class: "check" }, h("input", { type: "radio", name: "transport", value: "udp", checked: s.transport === "udp" }), " UDP (TCP only when truncated)"),
        h("label", { class: "check" }, h("input", { type: "radio", name: "transport", value: "tcp", checked: s.transport === "tcp" }), " TCP (new connection per lookup)")),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "neg-on", checked: s.negative_enabled }), " Measure negative answers (blue)"),
      h("div", { class: "form-row" }, h("label", { for: "neg-zone" }, "Test zone you control (no wildcard records)", zone)),
      h("p", { class: "hint", text: "DNSBench asks for unique, non-existent labels below this zone and expects NXDOMAIN. It never generates names under other people's domains." }),
      h("div", { class: "form-row" }, h("label", { for: "retention" }, "Keep finished runs", h("input", { type: "number", id: "retention", min: 1, max: 500, value: s.retention }))),
      h("div", { class: "form-row" }, h("button", { type: "button", class: "btn primary", text: "Save query options", onclick: () => saveOptions() }))));

    async function saveOptions() {
      const qtypes = [$("qt-a").checked && "A", $("qt-aaaa").checked && "AAAA"].filter(Boolean);
      if (!qtypes.length) { toast("Choose A, AAAA or both.", true); return; }
      const regions = [...root.querySelectorAll('input[name="region"]:checked')].map((x) => x.value);
      const transport = root.querySelector('input[name="transport"]:checked').value;
      if ($("neg-on").checked && !zone.value.trim()) { toast("Enter a test zone or turn negative lookups off.", true); zone.focus(); return; }
      if (await saveSettings({ qtypes, regions, transport, use_builtin: $("use-builtin").checked, use_custom: $("use-custom").checked,
        custom_domains: custom.value, negative_enabled: $("neg-on").checked, negative_zone: zone.value.trim() || null, retention: $("retention").value }, "Options saved.")) renderSetup();
    }
  }
  function reportText(r) {
    const parts = [h("span", { text: `${r.count} valid names, ${r.duplicates} duplicates removed.` })];
    if (r.invalid.length) {
      parts.push(h("ul", { class: "err-list" }, r.invalid.slice(0, 20).map((x) => h("li", { text: `Line ${x.line}: ${x.text} – ${x.error}` }))));
      if (r.invalid.length > 20) parts.push(h("span", { text: ` …and ${r.invalid.length - 20} more invalid lines.` }));
    }
    return parts;
  }
  async function importText(text) {
    try {
      const r = await api("POST", "api/endpoints/import", { text });
      state.settings = r.settings;
      renderSetup();
      const el = $("import-report");
      const msg = `${plural(r.added, "server")} added` + (r.duplicates.length ? `, ${r.duplicates.length} duplicate(s) skipped` : "") + (r.invalid.length ? `, ${r.invalid.length} invalid line(s)` : "") + ".";
      toast(msg, r.invalid.length > 0 && !r.added);
      if (el && r.invalid.length) add(el, h("ul", { class: "err-list" }, r.invalid.map((x) => h("li", { text: `Line ${x.line}: ${x.text} – ${x.error}` }))));
      return r;
    } catch (e) { toast(e.message, true); return null; }
  }
  function editForm(e) {
    const name = h("input", { type: "text", value: e.name, maxlength: 64, "aria-label": "Name" });
    const addr = h("input", { type: "text", value: e.display, "aria-label": "Address", spellcheck: "false" });
    setTimeout(() => name.focus(), 0);
    return h("li", { class: "ep" }, h("span", {}),
      h("div", { class: "form-row" }, name, addr),
      h("div", { class: "ep-actions" },
        h("button", { type: "button", class: "btn small primary", text: "Save", onclick: async () => {
          const s = state.settings;
          const raw = addr.value.trim();
          let ip = raw, port = 53;
          const m = raw.match(/^\[(.+)\](?::(\d+))?$/) || (raw.split(":").length === 2 ? raw.match(/^([^:]+):(\d+)$/) : null);
          if (m) { ip = m[1]; port = m[2] ? Number(m[2]) : 53; }
          const eps = s.endpoints.map((x) => x.id === e.id ? { ...x, name: name.value, ip, port } : x);
          if (await saveSettings({ endpoints: eps }, "Server updated.")) { state.editing = null; renderSetup(); }
        } }),
        h("button", { type: "button", class: "btn small", text: "Cancel", onclick: () => { state.editing = null; renderSetup(); } })));
  }

  // ---------------------------------------------------------------- run flow
  async function consentDialog(e) {
    const box = h("input", { type: "checkbox", id: "consent" });
    return (await dialog({
      title: "Send your own names to public resolvers?",
      content: [h("p", { text: e.message }), h("ul", { class: "dest" }, (e.detail.endpoints || []).map((x) => h("li", { class: "mono", text: x }))),
        h("label", { class: "check" }, box, " I understand and want to send my own names to these resolvers.")],
      actions: [{ label: "Cancel", value: false }, { label: "Continue", value: true, kind: "primary", validate: () => { if (!box.checked) { toast("Tick the box to confirm.", true); return false; } return true; } }],
    })) === true;
  }
  function markStarted(id) {
    pollSeq++; // ignore any status request that was already in flight
    // Show the running state at once instead of waiting for the next poll.
    state.viewRun = id; state.detail = null; state.wasActive = true;
    $("run-btn").disabled = true;
    $("stop-btn").disabled = false;
    $("progress-text").textContent = "Starting…";
  }
  async function startFlow(opts) {
    let p;
    try {
      p = await api("POST", "api/preview", opts);
      if (!p.ok) throw new ApiError(400, p.problem);
    } catch (e) {
      if (e.code === "consent_required") {
        if (await consentDialog(e)) return startFlow({ ...opts, consent_custom_public: true });
        return;
      }
      if (e.code === "pool_too_small") {
        const ok = await confirmDialog("Not enough names", `${e.message} Run an explicitly smaller test with ${e.detail.available} names instead?`, `Use ${e.detail.available} names`);
        if (ok) return startFlow({ ...opts, accept_smaller: true });
        return;
      }
      if (e.code === "no_servers") { toast(e.message, true); showTab("setup"); return; }
      toast(e.message, true);
      return;
    }
    const content = [
      h("dl", { class: "kv" },
        h("dt", { text: "Profile" }), h("dd", { text: `${p.profile} · ${p.name_count} names · ${p.qtypes.join(" + ")} · ${p.transport.toUpperCase()}` }),
        h("dt", { text: "Lookups" }), h("dd", { text: `${p.lookups} (First + Repeat${p.negative_zone ? " + Negative" : ""})` }),
        h("dt", { text: "Estimated time" }), h("dd", { text: `about ${fmtDur(p.estimate_s)}` })),
      h("h3", { text: "Destinations" }),
      h("ul", { class: "dest" }, p.destinations.map((d) => h("li", {},
        h("strong", { text: d.name }), " ", h("span", { class: "mono", text: d.address }), " ",
        h("span", { class: "badge", text: d.scope }), d.source ? h("span", { class: "hint", text: ` from ${d.source}` }) : null))),
      p.warnings.map((w) => h("p", { class: "notice", text: w })),
      h("p", { class: "hint", text: "Queries go directly to these addresses, bypassing the system resolver. Your DNS settings are not changed." }),
    ];
    const go = await dialog({ title: "Start benchmark", content, actions: [{ label: "Cancel", value: false }, { label: "Start", value: true, kind: "primary" }] });
    if (!go) return;
    try {
      const r = await api("POST", "api/runs", opts);
      markStarted(r.id);
      showTab("bench");
      poll();
    } catch (e) {
      if (e.status === 409) toast("A run is already active.", true); else toast(e.message, true);
      poll();
    }
  }

  // ---------------------------------------------------------------- init
  async function init() {
    initTheme();
    initTabs();
    $("run-btn").addEventListener("click", () => startFlow({ profile: $("profile").value }));
    $("stop-btn").addEventListener("click", async () => {
      $("stop-btn").disabled = true;
      try { await api("POST", "api/stop"); toast("Stopping – results so far are kept."); } catch (e) { toast(e.message, true); }
      poll();
    });
    $("setup-btn").addEventListener("click", () => showTab("setup"));
    $("profile").addEventListener("change", async (e) => { await saveSettings({ profile: e.target.value }); });
    $("metric").addEventListener("change", (e) => { state.metric = e.target.value; renderBench(); });
    $("scale").addEventListener("change", (e) => { state.scale = e.target.value; renderBench(); });
    $("qtype").addEventListener("change", (e) => { state.qtype = e.target.value; renderBench(); });
    try {
      [state.info, state.settings] = await Promise.all([api("GET", "api/info"), api("GET", "api/settings")]);
    } catch (e) {
      $("progress-text").textContent = "Could not reach the DNSBench service. Reload the page.";
      return;
    }
    $("measured-from").textContent = `Measuring from ${state.info.hostname} – results reflect this Home Assistant host's network path`;
    $("profile").value = state.settings.profile;
    await poll();
  }
  document.addEventListener("DOMContentLoaded", init);
})();
