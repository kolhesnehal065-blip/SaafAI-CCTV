/* =========================================================================
 * analytics-module.js — Dedicated Analytics Module (Chart.js v4)
 * Tabs: Overview | Companies & Platforms | AI Model Comparison | All-Data Log
 * ========================================================================= */
(function (global) {
  "use strict";

  const charts = {};
  const state = {
    raw: null,
    tab: "overview",
    granularity: "daily",
    overlayModels: false,
    compareMetric: "avgScore", // "avgScore" | "alerts"
    crossFilter: null, // { type, value, label }
    tableSearch: "",
    tableSortKey: "timestamp",
    tableSortDir: "desc",
    tablePage: 1,
    tablePageSize: 10,
    filters: {
      companyId: "",
      platformId: "",
      cameraId: "",
      dateFrom: "",
      dateTo: "",
      hourFrom: "",
      hourTo: "",
      model: "",
    },
  };

  function esc(str) {
    return String(str ?? "").replace(/[&<>"']/g, (s) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[s]));
  }

  function destroyCharts() {
    Object.keys(charts).forEach((k) => {
      if (charts[k]) {
        try { charts[k].destroy(); } catch (_) {}
        delete charts[k];
      }
    });
  }

  function isoOffset(daysAgo) {
    const d = new Date();
    d.setDate(d.getDate() - daysAgo);
    return d.toISOString().slice(0, 10);
  }

  function readFiltersFromUrl() {
    const p = new URLSearchParams(window.location.search);
    state.filters.companyId = p.get("companyId") || "";
    state.filters.platformId = p.get("platformId") || "";
    state.filters.cameraId = p.get("cameraId") || "";
    state.filters.dateFrom = p.get("dateFrom") || isoOffset(13);
    state.filters.dateTo = p.get("dateTo") || isoOffset(0);
    state.filters.hourFrom = p.get("hourFrom") ?? "";
    state.filters.hourTo = p.get("hourTo") ?? "";
    state.filters.model = p.get("model") || "";
    state.tab = p.get("tab") || "overview";
  }

  function syncUrlWithFilters(replace = true) {
    const p = new URLSearchParams();
    const f = state.filters;
    if (f.companyId) p.set("companyId", f.companyId);
    if (f.platformId) p.set("platformId", f.platformId);
    if (f.cameraId) p.set("cameraId", f.cameraId);
    if (f.dateFrom) p.set("dateFrom", f.dateFrom);
    if (f.dateTo) p.set("dateTo", f.dateTo);
    if (f.hourFrom !== "") p.set("hourFrom", f.hourFrom);
    if (f.hourTo !== "") p.set("hourTo", f.hourTo);
    if (f.model) p.set("model", f.model);
    if (state.tab && state.tab !== "overview") p.set("tab", state.tab);
    const qs = p.toString();
    const url = `/analytics${qs ? `?${qs}` : ""}`;
    if (replace) window.history.replaceState({}, "", url);
    else window.history.pushState({}, "", url);
  }

  function setCrossFilter(type, value, label) {
    if (state.crossFilter && state.crossFilter.type === type && String(state.crossFilter.value) === String(value)) {
      state.crossFilter = null;
    } else {
      state.crossFilter = { type, value, label };
    }
    state.tablePage = 1;
    paintAnalyticsBody();
  }

  function renderBreadcrumb() {
    const f = state.filters;
    const raw = state.raw;
    const comp = raw.companies.find((c) => c.id === f.companyId);
    const pfList = f.companyId ? (raw.platformsMap[f.companyId] || []) : [];
    const pf = pfList.find((p) => p.id === f.platformId);

    const crumbs = [`<a href="/analytics" data-nav="/analytics">Analytics</a>`];
    let backHref = "/companies";
    let backLabel = "← Back to Companies";

    if (comp) {
      crumbs.push(`<span>/</span><a href="/analytics?companyId=${encodeURIComponent(comp.id)}" data-nav="/analytics?companyId=${encodeURIComponent(comp.id)}">${esc(comp.name)}</a>`);
      backHref = `/companies/${encodeURIComponent(comp.id)}/platforms`;
      backLabel = `← Back to ${comp.name}`;
    }
    if (comp && pf) {
      crumbs.push(`<span>/</span><span>${esc(pf.name)}</span>`);
      backHref = `/companies/${encodeURIComponent(comp.id)}/platforms/${encodeURIComponent(pf.id)}/cameras`;
      backLabel = `← Back to ${pf.name} Cameras`;
    }

    return {
      html: `<nav class="hier-breadcrumb" aria-label="Breadcrumb">${crumbs.join(" ")}</nav>`,
      backHref,
      backLabel,
    };
  }

  function renderFilterBarHtml() {
    const f = state.filters;
    const raw = state.raw;
    const pfOptions = f.companyId ? (raw.platformsMap[f.companyId] || []) : [];
    const camOptions = raw.camerasHealth.filter((c) => {
      if (f.companyId && c.company_id !== f.companyId) return false;
      if (f.platformId && c.platform_id !== f.platformId) return false;
      return true;
    });

    const isToday = f.dateFrom === isoOffset(0) && f.dateTo === isoOffset(0);
    const is7d = f.dateFrom === isoOffset(6) && f.dateTo === isoOffset(0);
    const is30d = f.dateFrom === isoOffset(29) && f.dateTo === isoOffset(0);

    return `
      <div class="an-filter-card">
        <div class="an-preset-row">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span style="font-size:0.68rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;color:var(--text-muted);">Quick Range</span>
            <div class="an-preset-group" role="group" aria-label="Date range presets">
              <button type="button" class="an-preset-btn ${isToday ? "active" : ""}" data-preset="today">Today</button>
              <button type="button" class="an-preset-btn ${is7d ? "active" : ""}" data-preset="7d">7 Days</button>
              <button type="button" class="an-preset-btn ${is30d ? "active" : ""}" data-preset="30d">30 Days</button>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button type="button" class="btn btn-sm" id="anResetBtn" style="height:30px;padding:0 10px;font-size:0.75rem;">Reset</button>
            <button type="button" class="btn btn-sm btn-soft" id="anExportCsvBtn" style="height:30px;padding:0 11px;font-size:0.75rem;display:inline-flex;align-items:center;gap:5px;">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
              Export CSV
            </button>
          </div>
        </div>
        <div class="an-filter-grid">
          <div class="hier-filter-group">
            <label for="anCompany">Company</label>
            <select id="anCompany" class="hier-input">
              <option value="">All Companies</option>
              ${raw.companies.map((c) => `<option value="${esc(c.id)}" ${c.id === f.companyId ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
            </select>
          </div>
          <div class="hier-filter-group">
            <label for="anPlatform">Platform</label>
            <select id="anPlatform" class="hier-input" ${!f.companyId ? "disabled" : ""}>
              <option value="">All Platforms</option>
              ${pfOptions.map((p) => `<option value="${esc(p.id)}" ${p.id === f.platformId ? "selected" : ""}>${esc(p.name)}</option>`).join("")}
            </select>
          </div>
          <div class="hier-filter-group">
            <label for="anCamera">Camera</label>
            <select id="anCamera" class="hier-input">
              <option value="">All Cameras</option>
              ${camOptions.map((c) => `<option value="${esc(c.camera_id)}" ${c.camera_id === f.cameraId ? "selected" : ""}>${esc(c.camera_id)}</option>`).join("")}
            </select>
          </div>
          <div class="hier-filter-group date-col">
            <label for="anDateFrom">From</label>
            <input id="anDateFrom" class="hier-input" type="date" value="${esc(f.dateFrom)}" />
          </div>
          <div class="hier-filter-group date-col">
            <label for="anDateTo">To</label>
            <input id="anDateTo" class="hier-input" type="date" value="${esc(f.dateTo)}" />
          </div>
          <div class="hier-filter-group">
            <label for="anModel">AI Model</label>
            <select id="anModel" class="hier-input">
              <option value="">All Models</option>
              <option value="pugarch" ${f.model === "pugarch" ? "selected" : ""}>PugArch AI</option>
              <option value="gemini-2.5-flash" ${f.model === "gemini-2.5-flash" ? "selected" : ""}>Gemini 2.5 Flash</option>
            </select>
          </div>
          <div class="hier-filter-group apply-col">
            <button type="button" class="btn btn-primary an-apply-btn" id="anApplyBtn">Apply</button>
          </div>
        </div>
      </div>
    `;
  }

  function renderKpisHtml(kpis) {
    const deltaHtml = kpis.delta !== null
      ? `<span style="color:${kpis.delta >= 0 ? "#059669" : "#e11d48"};font-weight:600;">${kpis.delta >= 0 ? "+" : ""}${kpis.delta.toFixed(1)}</span> vs previous period`
      : "No prior period data";

    const scoreTone = kpis.avgScore === null ? "" : kpis.avgScore >= 7.5 ? "green" : kpis.avgScore >= 6 ? "amber" : "red";

    return `
      <div class="an-kpi-grid">
        <div class="an-kpi-card">
          <div class="an-kpi-head">
            <span class="an-kpi-label">Companies / Platforms</span>
            <span class="an-kpi-icon slate">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 21h18"/><path d="M5 21V7l8-4v18"/><path d="M19 21V11l-6-4"/></svg>
            </span>
          </div>
          <div class="an-kpi-value">${kpis.companiesCount} <span style="font-size:1.1rem;color:var(--text-muted);font-weight:500;">/ ${kpis.platformsCount}</span></div>
          <div class="an-kpi-sub">Active scope selected</div>
        </div>

        <div class="an-kpi-card">
          <div class="an-kpi-head">
            <span class="an-kpi-label">Cameras Online</span>
            <span class="an-kpi-icon green">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M23 7l-7 5 7 5V7z"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
            </span>
          </div>
          <div class="an-kpi-value green">${kpis.onlineCams}/${kpis.totalCams}</div>
          <div class="an-kpi-sub">${kpis.onlinePct}% camera uptime</div>
        </div>

        <div class="an-kpi-card">
          <div class="an-kpi-head">
            <span class="an-kpi-label">Avg Cleanliness</span>
            <span class="an-kpi-icon ${scoreTone || "green"}">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 6 13.5 15.5 8.5 10.5 1 18"/><polyline points="17 6 23 6 23 12"/></svg>
            </span>
          </div>
          <div class="an-kpi-value ${scoreTone}">${kpis.avgScore !== null ? `${kpis.avgScore.toFixed(1)}/10` : "—"}</div>
          <div class="an-kpi-sub">${deltaHtml}</div>
        </div>

        <div class="an-kpi-card">
          <div class="an-kpi-head">
            <span class="an-kpi-label">Alerts / Critical</span>
            <span class="an-kpi-icon ${kpis.alerts > 0 ? "amber" : "green"}">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
            </span>
          </div>
          <div class="an-kpi-value ${kpis.alerts > 0 ? "amber" : "green"}">${kpis.alerts}</div>
          <div class="an-kpi-sub">Needs attention or critical</div>
        </div>
      </div>
    `;
  }

  function renderTabsHtml() {
    const tabs = [
      { id: "overview", label: "Overview" },
      { id: "comparison", label: "Companies & Platforms" },
      { id: "models", label: "AI Model Comparison" },
      { id: "log", label: "All-Data Log" },
    ];
    return `
      <div class="an-tabs" role="tablist">
        ${tabs.map((t) => `<button type="button" class="an-tab ${state.tab === t.id ? "active" : ""}" data-tab="${t.id}" role="tab" aria-selected="${state.tab === t.id}">${t.label}</button>`).join("")}
      </div>
    `;
  }

  function renderCrossFilterChip() {
    if (!state.crossFilter) return "";
    return `
      <div class="an-cross-chip-row">
        <span class="an-cross-chip">
          Filtered by: <strong>${esc(state.crossFilter.label)}</strong>
          <button type="button" id="anClearCrossBtn" aria-label="Clear cross filter">×</button>
        </span>
      </div>
    `;
  }

  function renderChartsGridHtml(mode) {
    const showAll = mode === "overview";
    const showComp = mode === "comparison";
    const showModels = mode === "models";

    return `
      <div class="an-charts-grid">
        ${(showAll || showModels) ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>Score &amp; Capture Trend</h3>
                <p>Average score (/10) &amp; volume over time</p>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                <select id="anGranularity" class="hier-input" style="padding:4px 8px;font-size:0.74rem;">
                  <option value="hourly" ${state.granularity === "hourly" ? "selected" : ""}>Hourly</option>
                  <option value="daily" ${state.granularity === "daily" ? "selected" : ""}>Daily</option>
                  <option value="weekly" ${state.granularity === "weekly" ? "selected" : ""}>Weekly</option>
                </select>
                <label class="cam-toggle-label" style="font-size:0.74rem;">
                  <input type="checkbox" id="anOverlayToggle" ${state.overlayModels ? "checked" : ""} style="width:auto;" /> Overlay Models
                </label>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartTrend"></canvas></div>
          </div>` : ""}

        ${(showAll || showComp) ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>${state.filters.companyId ? "Platform Comparison" : "Company Comparison"}</h3>
                <p>Click any bar to cross-filter table</p>
              </div>
              <div class="cam-seg-tabs">
                <button type="button" class="cam-seg-btn ${state.compareMetric === "avgScore" ? "active" : ""}" data-metric="avgScore">Avg Score</button>
                <button type="button" class="cam-seg-btn ${state.compareMetric === "alerts" ? "active" : ""}" data-metric="alerts">Alerts</button>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartComparison"></canvas></div>
          </div>` : ""}

        ${showAll ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>Status / Score Distribution</h3>
                <p>Click a slice to cross-filter status</p>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartStatus"></canvas></div>
          </div>` : ""}

        ${(showAll || showModels) ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>AI Model Usage Split</h3>
                <p>PugArch AI vs Gemini 2.5 Flash share</p>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartModelSplit"></canvas></div>
          </div>` : ""}

        ${(showAll || showComp) ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>Camera Health Status</h3>
                <p>Online, Delayed &amp; Offline feeds</p>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartHealth"></canvas></div>
          </div>` : ""}

        ${showAll ? `
          <div class="an-chart-card">
            <div class="an-chart-head">
              <div>
                <h3>Peak Hours Performance</h3>
                <p>Click a bar to cross-filter hour slot</p>
              </div>
            </div>
            <div class="an-chart-box"><canvas id="chartPeakHours"></canvas></div>
          </div>` : ""}
      </div>
    `;
  }

  function buildCharts(filtered, filteredCameras) {
    if (!global.Chart) return;
    const S = global.AnalyticsService;
    const C = S.COLORS;
    destroyCharts();

    const trendEl = document.getElementById("chartTrend");
    if (trendEl) {
      const t = S.computeTrendSeries(filtered, state.granularity);
      const datasets = state.overlayModels
        ? [
            { label: "PugArch AI (/10)", data: t.pugScore, borderColor: C.pugarch, backgroundColor: "rgba(37,99,235,0.12)", tension: 0.35, yAxisID: "y", spanGaps: true },
            { label: "Gemini 2.5 Flash (/10)", data: t.gemScore, borderColor: C.gemini, backgroundColor: "rgba(13,148,136,0.12)", tension: 0.35, yAxisID: "y", spanGaps: true },
            { label: "Captures", type: "bar", data: t.captures, backgroundColor: "rgba(148,163,184,0.28)", yAxisID: "y1" },
          ]
        : [
            { label: "Avg Score (/10)", data: t.avgScore, borderColor: C.pugarch, backgroundColor: "rgba(37,99,235,0.14)", fill: true, tension: 0.35, yAxisID: "y", spanGaps: true },
            { label: "Captures", type: "bar", data: t.captures, backgroundColor: "rgba(148,163,184,0.28)", yAxisID: "y1" },
          ];
      charts.trend = new Chart(trendEl, {
        type: "line",
        data: { labels: t.labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
          scales: {
            y: { min: 0, max: 10, position: "left", title: { display: true, text: "Score (/10)" } },
            y1: { beginAtZero: true, position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "Captures" } },
          },
        },
      });
    }

    const compEl = document.getElementById("chartComparison");
    if (compEl) {
      const items = S.computeComparisonSeries(filtered, state.filters.companyId);
      const isScore = state.compareMetric === "avgScore";
      charts.comparison = new Chart(compEl, {
        type: "bar",
        data: {
          labels: items.map((i) => i.label),
          datasets: [{
            label: isScore ? "Avg Score (/10)" : "Alert Count",
            data: items.map((i) => (isScore ? i.avgScore : i.alerts)),
            backgroundColor: isScore ? C.pugarch : C.needs_attention,
            borderRadius: 6,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          onClick: (_evt, els) => {
            if (!els.length) return;
            const item = items[els[0].index];
            setCrossFilter(
              state.filters.companyId ? "platform" : "company",
              item.key,
              `${state.filters.companyId ? "Platform" : "Company"}: ${item.label}`
            );
          },
          scales: { y: isScore ? { min: 0, max: 10 } : { beginAtZero: true } },
        },
      });
    }

    const statusEl = document.getElementById("chartStatus");
    if (statusEl) {
      const dist = S.computeStatusDistribution(filtered);
      const keys = ["clean", "needs_attention", "critical", "unscored"];
      const labels = ["Clean / High", "Needs Attention", "Critical / Low", "Unscored"];
      charts.status = new Chart(statusEl, {
        type: "doughnut",
        data: {
          labels,
          datasets: [{
            data: keys.map((k) => dist[k]),
            backgroundColor: [C.clean, C.needs_attention, C.critical, C.unscored],
            borderWidth: 2,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "62%",
          onClick: (_evt, els) => {
            if (!els.length) return;
            const idx = els[0].index;
            setCrossFilter("status", keys[idx], `Status: ${labels[idx]}`);
          },
        },
      });
    }

    const modelEl = document.getElementById("chartModelSplit");
    if (modelEl) {
      const split = S.computeModelSplit(filtered);
      charts.model = new Chart(modelEl, {
        type: "doughnut",
        data: {
          labels: ["PugArch AI", "Gemini 2.5 Flash"],
          datasets: [{
            data: [split.pugarch, split.gemini],
            backgroundColor: [C.pugarch, C.gemini],
            borderWidth: 2,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "62%",
          onClick: (_evt, els) => {
            if (!els.length) return;
            const idx = els[0].index;
            setCrossFilter("model", idx === 0 ? "pugarch" : "gemini-2.5-flash", `Model: ${idx === 0 ? "PugArch AI" : "Gemini 2.5 Flash"}`);
          },
        },
      });
    }

    const healthEl = document.getElementById("chartHealth");
    if (healthEl) {
      const h = S.computeCameraHealth(filteredCameras);
      charts.health = new Chart(healthEl, {
        type: "doughnut",
        data: {
          labels: ["Online", "Delayed", "Offline / No Feed"],
          datasets: [{
            data: [h.online, h.delayed, h.offline],
            backgroundColor: [C.online, C.delayed, C.offline],
            borderWidth: 2,
          }],
        },
        options: { responsive: true, maintainAspectRatio: false, cutout: "62%" },
      });
    }

    const peakEl = document.getElementById("chartPeakHours");
    if (peakEl) {
      const ph = S.computePeakHours(filtered);
      charts.peak = new Chart(peakEl, {
        type: "bar",
        data: {
          labels: ph.labels,
          datasets: [
            { label: "Clean", data: ph.clean, backgroundColor: C.clean },
            { label: "Needs Attention", data: ph.attn, backgroundColor: C.needs_attention },
            { label: "Critical", data: ph.crit, backgroundColor: C.critical },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          onClick: (_evt, els) => {
            if (!els.length) return;
            const idx = els[0].index;
            setCrossFilter("hour", ph.hours[idx], `Hour: ${ph.labels[idx]}`);
          },
          scales: {
            x: { stacked: true },
            y: { stacked: true, beginAtZero: true },
          },
        },
      });
    }
  }

  function formatReadableTs(dateStr, timeStr) {
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const dm = String(dateStr || "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
    const tm = String(timeStr || "").match(/^(\d{2}):(\d{2})/);
    if (!dm || !tm) return `${dateStr || ""} ${timeStr || ""}`.trim();
    const monthName = months[Math.max(0, Math.min(11, parseInt(dm[2], 10) - 1))];
    const day = String(parseInt(dm[3], 10));
    let hour = parseInt(tm[1], 10);
    const ampm = hour >= 12 ? "PM" : "AM";
    hour = hour % 12 || 12;
    return `${day} ${monthName} ${dm[1]}, ${hour}:${tm[2]} ${ampm}`;
  }

  function renderTableHtml(records) {
    const q = state.tableSearch.trim().toLowerCase();
    let list = records.filter((r) =>
      !q ||
      r.camera_id.toLowerCase().includes(q) ||
      r.company_name.toLowerCase().includes(q) ||
      r.platform_name.toLowerCase().includes(q) ||
      r.status.toLowerCase().includes(q) ||
      r.model_label.toLowerCase().includes(q)
    );

    const dir = state.tableSortDir === "asc" ? 1 : -1;
    list.sort((a, b) => {
      const k = state.tableSortKey;
      const av = k === "score10" ? (a.score10 ?? -1) : String(a[k] || "");
      const bv = k === "score10" ? (b.score10 ?? -1) : String(b[k] || "");
      if (av < bv) return -1 * dir;
      if (av > bv) return 1 * dir;
      return 0;
    });

    const total = list.length;
    const totalPages = Math.max(1, Math.ceil(total / state.tablePageSize));
    if (state.tablePage > totalPages) state.tablePage = totalPages;
    const start = (state.tablePage - 1) * state.tablePageSize;
    const pageRows = list.slice(start, start + state.tablePageSize);

    const sortIcon = (key) => state.tableSortKey === key ? (state.tableSortDir === "asc" ? " ▲" : " ▼") : "";

    return `
      <div class="an-table-card">
        <div class="an-table-head">
          <div>
            <h3 style="margin:0;font-size:0.98rem;">All-Data Analytics Log</h3>
            <span style="font-size:0.76rem;color:var(--text-muted);">${total} record${total === 1 ? "" : "s"} found</span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <input id="anTableSearch" class="hier-input" type="search" placeholder="Search camera, company, status..." value="${esc(state.tableSearch)}" style="min-width:210px;padding:7px 10px;font-size:0.8rem;" />
            <select id="anPageSize" class="hier-input" style="padding:7px 8px;font-size:0.8rem;">
              <option value="10" ${state.tablePageSize === 10 ? "selected" : ""}>10 / page</option>
              <option value="25" ${state.tablePageSize === 25 ? "selected" : ""}>25 / page</option>
              <option value="50" ${state.tablePageSize === 50 ? "selected" : ""}>50 / page</option>
            </select>
          </div>
        </div>
        <div class="an-table-scroll">
          <table class="an-table">
            <thead>
              <tr>
                <th data-sort="timestamp">Timestamp${sortIcon("timestamp")}</th>
                <th data-sort="company_name">Company${sortIcon("company_name")}</th>
                <th data-sort="platform_name">Platform${sortIcon("platform_name")}</th>
                <th>Camera ID</th>
                <th data-sort="score10">Score${sortIcon("score10")}</th>
                <th>Status</th>
                <th data-sort="model_label">Model Used${sortIcon("model_label")}</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              ${pageRows.length ? pageRows.map((r) => {
                const isGem = r.model_provider === "gemini-2.5-flash";
                const deepLink = `/companies/${encodeURIComponent(r.company_id)}/platforms/${encodeURIComponent(r.platform_id)}/cameras?date=${encodeURIComponent(r.date)}&time=${encodeURIComponent(r.time)}&camera=${encodeURIComponent(r.camera_id)}`;
                return `
                  <tr>
                    <td style="white-space:nowrap;font-variant-numeric:tabular-nums;">${esc(formatReadableTs(r.date, r.time))}</td>
                    <td>${esc(r.company_name)}</td>
                    <td>${esc(r.platform_name)}</td>
                    <td><code style="font-size:0.75rem;">${esc(r.camera_id)}</code></td>
                    <td style="font-weight:600;font-variant-numeric:tabular-nums;">${r.score10 !== null ? `${r.score10.toFixed(1)}/10` : "—"}</td>
                    <td><span class="hier-status-pill ${r.status === "clean" ? "clean" : r.status === "needs_attention" ? "needs_attention" : r.status === "critical" ? "critical" : ""}">${esc(r.status.replace("_", " "))}</span></td>
                    <td><span class="hier-model-badge ${isGem ? "gemini" : "pugarch"}">${esc(r.model_label)}</span></td>
                    <td><button type="button" class="btn btn-sm" data-view-frame="${esc(deepLink)}">View Frame</button></td>
                  </tr>
                `;
              }).join("") : `
                <tr><td colspan="8" style="text-align:center;padding:34px;color:var(--text-muted);">
                  No records match the current filters.
                  <button type="button" class="btn btn-sm" id="anTableEmptyReset" style="margin-left:8px;">Reset Filters</button>
                </td></tr>
              `}
            </tbody>
          </table>
        </div>
        <div class="an-table-foot">
          <span style="font-size:0.78rem;color:var(--text-muted);">Page ${state.tablePage} of ${totalPages}</span>
          <div style="display:flex;gap:6px;">
            <button type="button" class="btn btn-sm" id="anPrevPage" ${state.tablePage <= 1 ? "disabled" : ""}>← Prev</button>
            <button type="button" class="btn btn-sm" id="anNextPage" ${state.tablePage >= totalPages ? "disabled" : ""}>Next →</button>
          </div>
        </div>
      </div>
    `;
  }

  function paintAnalyticsBody() {
    const S = global.AnalyticsService;
    const raw = state.raw;
    const baseFiltered = S.filterRecords(raw.records, state.filters, null);
    const fullFiltered = S.filterRecords(raw.records, state.filters, state.crossFilter);
    const filteredCams = S.filterCameraHealth(raw.camerasHealth, state.filters);
    const kpis = S.computeKpis(fullFiltered, raw.records, filteredCams, state.filters);
    const modelStats = S.computeModelSplit(fullFiltered);

    const bodyEl = document.getElementById("anDynamicBody");
    if (!bodyEl) return;

    const modelSummaryBanner = state.tab === "models" ? `
      <div class="an-model-variance">
        <div><strong>PugArch AI Avg:</strong> ${modelStats.pugAvg.toFixed(1)}/10 (${modelStats.pugarch} frames)</div>
        <div><strong>Gemini 2.5 Flash Avg:</strong> ${modelStats.gemAvg.toFixed(1)}/10 (${modelStats.gemini} frames)</div>
        <div><strong>Score Variance:</strong> ±${modelStats.variance.toFixed(2)} pts</div>
      </div>
    ` : "";

    bodyEl.innerHTML = `
      ${renderKpisHtml(kpis)}
      ${renderTabsHtml()}
      ${renderCrossFilterChip()}
      ${modelSummaryBanner}
      ${state.tab !== "log" ? renderChartsGridHtml(state.tab) : ""}
      ${(state.tab === "overview" || state.tab === "log" || state.tab === "comparison" || state.tab === "models") ? renderTableHtml(fullFiltered) : ""}
    `;

    // Wire tab buttons
    bodyEl.querySelectorAll(".an-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tab = btn.dataset.tab;
        syncUrlWithFilters(true);
        paintAnalyticsBody();
      });
    });

    const clearCross = document.getElementById("anClearCrossBtn");
    if (clearCross) {
      clearCross.addEventListener("click", () => {
        state.crossFilter = null;
        paintAnalyticsBody();
      });
    }

    const granSel = document.getElementById("anGranularity");
    if (granSel) {
      granSel.addEventListener("change", (e) => {
        state.granularity = e.target.value;
        buildCharts(baseFiltered, filteredCams);
      });
    }
    const overlayChk = document.getElementById("anOverlayToggle");
    if (overlayChk) {
      overlayChk.addEventListener("change", (e) => {
        state.overlayModels = Boolean(e.target.checked);
        buildCharts(baseFiltered, filteredCams);
      });
    }
    bodyEl.querySelectorAll("[data-metric]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.compareMetric = btn.dataset.metric;
        paintAnalyticsBody();
      });
    });

    // Wire table search, sort, pagination, View Frame
    const searchEl = document.getElementById("anTableSearch");
    if (searchEl) {
      searchEl.addEventListener("input", (e) => {
        state.tableSearch = e.target.value;
        state.tablePage = 1;
        paintAnalyticsBody();
      });
    }
    const pageSizeEl = document.getElementById("anPageSize");
    if (pageSizeEl) {
      pageSizeEl.addEventListener("change", (e) => {
        state.tablePageSize = Number(e.target.value) || 10;
        state.tablePage = 1;
        paintAnalyticsBody();
      });
    }
    bodyEl.querySelectorAll("th[data-sort]").forEach((th) => {
      th.addEventListener("click", () => {
        const k = th.dataset.sort;
        if (state.tableSortKey === k) {
          state.tableSortDir = state.tableSortDir === "asc" ? "desc" : "asc";
        } else {
          state.tableSortKey = k;
          state.tableSortDir = "desc";
        }
        paintAnalyticsBody();
      });
    });
    const prevBtn = document.getElementById("anPrevPage");
    if (prevBtn) prevBtn.addEventListener("click", () => { state.tablePage = Math.max(1, state.tablePage - 1); paintAnalyticsBody(); });
    const nextBtn = document.getElementById("anNextPage");
    if (nextBtn) nextBtn.addEventListener("click", () => { state.tablePage++; paintAnalyticsBody(); });

    bodyEl.querySelectorAll("[data-view-frame]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (typeof global.hierNavigate === "function") global.hierNavigate(btn.dataset.viewFrame);
        else window.location.href = btn.dataset.viewFrame;
      });
    });

    const emptyReset = document.getElementById("anTableEmptyReset");
    if (emptyReset) emptyReset.addEventListener("click", resetAllFilters);

    if (state.tab !== "log") {
      buildCharts(baseFiltered, filteredCams);
    }
  }

  function resetAllFilters() {
    state.filters = {
      companyId: "",
      platformId: "",
      cameraId: "",
      dateFrom: isoOffset(13),
      dateTo: isoOffset(0),
      hourFrom: "",
      hourTo: "",
      model: "",
    };
    state.crossFilter = null;
    state.tableSearch = "";
    state.tablePage = 1;
    syncUrlWithFilters(true);
    renderShellAndData();
  }

  function wireFilterEvents() {
    const compSel = document.getElementById("anCompany");
    const pfSel = document.getElementById("anPlatform");
    const camSel = document.getElementById("anCamera");

    if (compSel) {
      compSel.addEventListener("change", () => {
        state.filters.companyId = compSel.value;
        state.filters.platformId = "";
        state.filters.cameraId = "";
        state.crossFilter = null;
        syncUrlWithFilters(true);
        renderShellAndData();
      });
    }
    if (pfSel) {
      pfSel.addEventListener("change", () => {
        state.filters.platformId = pfSel.value;
        state.filters.cameraId = "";
        syncUrlWithFilters(true);
        renderShellAndData();
      });
    }
    if (camSel) {
      camSel.addEventListener("change", () => {
        state.filters.cameraId = camSel.value;
      });
    }

    const applyBtn = document.getElementById("anApplyBtn");
    if (applyBtn) {
      applyBtn.addEventListener("click", () => {
        state.filters.companyId = document.getElementById("anCompany").value;
        state.filters.platformId = document.getElementById("anPlatform").value;
        state.filters.cameraId = document.getElementById("anCamera").value;
        state.filters.dateFrom = document.getElementById("anDateFrom").value;
        state.filters.dateTo = document.getElementById("anDateTo").value;
        state.filters.model = document.getElementById("anModel").value;
        state.tablePage = 1;
        syncUrlWithFilters(true);
        paintAnalyticsBody();
      });
    }

    const resetBtn = document.getElementById("anResetBtn");
    if (resetBtn) resetBtn.addEventListener("click", resetAllFilters);

    const csvBtn = document.getElementById("anExportCsvBtn");
    if (csvBtn) {
      csvBtn.addEventListener("click", () => {
        const S = global.AnalyticsService;
        const rows = S.filterRecords(state.raw.records, state.filters, state.crossFilter);
        S.exportRecordsToCsv(rows, `saafai-analytics-${state.filters.dateFrom || "all"}.csv`);
        if (typeof global.showToast === "function") global.showToast(`Exported ${rows.length} rows to CSV`, "success");
      });
    }

    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.preset;
        state.filters.dateTo = isoOffset(0);
        state.filters.dateFrom = p === "today" ? isoOffset(0) : p === "7d" ? isoOffset(6) : isoOffset(29);
        document.getElementById("anDateFrom").value = state.filters.dateFrom;
        document.getElementById("anDateTo").value = state.filters.dateTo;
        document.querySelectorAll("[data-preset]").forEach((b) => b.classList.toggle("active", b === btn));
        state.tablePage = 1;
        syncUrlWithFilters(true);
        paintAnalyticsBody();
      });
    });

    document.querySelectorAll("[data-nav]").forEach((a) => {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        if (typeof global.hierNavigate === "function") global.hierNavigate(a.dataset.nav);
      });
    });
  }

  function renderShellAndData() {
    const app = document.getElementById("hierApp");
    const bc = renderBreadcrumb();
    app.innerHTML = `
      <div class="hier-shell">
        ${bc.html}
        <div class="hier-head">
          <div>
            <h1 class="hier-title">Cleanliness Analytics</h1>
            <p class="hier-sub">Trends, platform comparisons, camera health, and AI model performance.</p>
          </div>
          <div class="hier-search-row">
            <button type="button" class="btn" id="anBackLink">${esc(bc.backLabel)}</button>
          </div>
        </div>
        ${renderFilterBarHtml()}
        <div id="anDynamicBody"></div>
      </div>
    `;
    const backBtn = document.getElementById("anBackLink");
    if (backBtn) {
      backBtn.addEventListener("click", () => {
        if (typeof global.hierNavigate === "function") global.hierNavigate(bc.backHref);
      });
    }
    wireFilterEvents();
    paintAnalyticsBody();
  }

  async function renderAnalyticsView() {
    const app = document.getElementById("hierApp");
    app.innerHTML = `<div class="hier-shell"><div class="hier-skeleton" style="height:180px;"></div></div>`;
    readFiltersFromUrl();
    state.raw = await global.AnalyticsService.loadAnalyticsData();
    renderShellAndData();
  }

  global.AnalyticsModule = { renderAnalyticsView };
})(window);
