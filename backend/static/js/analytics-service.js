/* =========================================================================
 * analytics-service.js — Modular Data, Filtering, Aggregation & CSV Export
 * Reuses existing /api/v1/companies, /api/v1/cameras, /api/v1/frames APIs.
 * Missing dedicated analytics endpoints fall back to realistic mock data.
 * ========================================================================= */
(function (global) {
  "use strict";

  const COLORS = {
    clean: "#059669",
    needs_attention: "#d97706",
    critical: "#e11d48",
    unscored: "#64748b",
    pugarch: "#2563eb",
    gemini: "#0d9488",
    online: "#059669",
    offline: "#e11d48",
    delayed: "#d97706",
  };

  function toScore10(raw) {
    if (raw === null || raw === undefined || raw === "") return null;
    const n = Number(raw);
    if (Number.isNaN(n)) return null;
    return n > 10 ? +(n / 10).toFixed(1) : +n.toFixed(1);
  }

  function statusForScore10(score10) {
    if (score10 === null || score10 === undefined) return "unscored";
    if (score10 >= 7.5) return "clean";
    if (score10 >= 6.0) return "needs_attention";
    return "critical";
  }

  function seededRand(seed) {
    let x = Math.sin(seed * 9301 + 49297) * 233280;
    return x - Math.floor(x);
  }

  function isoDate(d) {
    return d.toISOString().slice(0, 10);
  }

  // TODO: connect to backend endpoint /api/analytics/records
  function generateMockDataset(companies, platformsMap) {
    const records = [];
    const camerasHealth = [];
    const now = new Date();
    const hours = [7, 9, 11, 13, 15, 17, 19, 21];
    const imgs = [
      "/static/assets/platform-cam-1.jpg",
      "/static/assets/platform-cam-2.jpg",
      "/static/assets/platform-cam-3.jpg",
      "/static/assets/platform-cam-4.jpg",
    ];
    let recId = 10001;
    let seed = 17;

    companies.forEach((comp) => {
      const pfs = platformsMap[comp.id] || [
        { id: "pf-1", name: "Platform 1", number: "1", camera_count: 2, status: "active" },
      ];
      const prefixMap = {
        "railway-mumbai": "csmt",
        "railway-nagpur": "ngp",
        "railway-pune": "pnq",
        "railway-delhi": "ndls",
        "railway-bengaluru": "sbc",
        "railway-hyderabad": "sc",
      };
      const prefix = prefixMap[comp.id] || comp.id.slice(0, 4);

      pfs.forEach((pf) => {
        const pfNum = String(pf.number || pf.id.replace(/^pf-/i, "") || "1");
        const camCount = Math.max(1, Math.min(3, Number(pf.camera_count || 2)));
        const camNames = [
          `PF-${pfNum} North Entry Escalator`,
          `PF-${pfNum} Central Waiting Area`,
          `PF-${pfNum} FOB & Water Cooler`,
        ];

        for (let ci = 0; ci < camCount; ci++) {
          seed++;
          const camId = `${prefix}-pf${pfNum}-cam0${ci + 1}`;
          const camName = camNames[ci % camNames.length];
          const hr = seededRand(seed);
          const healthStatus = hr < 0.76 ? "online" : hr < 0.90 ? "delayed" : "offline";
          camerasHealth.push({
            company_id: comp.id,
            company_name: comp.name,
            platform_id: pf.id,
            platform_name: pf.name,
            camera_id: camId,
            camera_name: camName,
            health: healthStatus,
          });

          // Generate 14 days of realistic hourly captures (plus dense today)
          for (let dayOffset = 0; dayOffset < 14; dayOffset++) {
            const d = new Date(now);
            d.setDate(now.getDate() - dayOffset);
            const dateStr = isoDate(d);
            const slotCount = dayOffset === 0 ? hours.length : 4;

            for (let hi = 0; hi < slotCount; hi++) {
              seed++;
              const hour = dayOffset === 0 ? hours[hi] : hours[(hi * 2 + ci) % hours.length];
              const minute = (seededRand(seed) > 0.5 ? 30 : 0);
              const hh = String(hour).padStart(2, "0");
              const mm = String(minute).padStart(2, "0");
              const timestamp = `${dateStr}T${hh}:${mm}:00`;

              const modelRoll = seededRand(seed + 31);
              const isGemini = modelRoll > 0.62;
              const modelProvider = isGemini ? "gemini-2.5-flash" : "pugarch";
              const modelLabel = isGemini ? "Gemini 2.5 Flash" : "PugArch AI";

              const peakPenalty = (hour === 9 || hour === 17 || hour === 19) ? 1.4 : 0;
              const baseBias = comp.id === "railway-mumbai" ? 7.8 : comp.id === "railway-nagpur" ? 8.3 : 8.0;
              const noise = (seededRand(seed + 71) - 0.35) * 3.8;
              const unscoredRoll = seededRand(seed + 99);

              let score10 = null;
              let status = "unscored";
              let img = imgs[0];
              if (unscoredRoll > 0.04) {
                score10 = Math.max(3.2, Math.min(9.8, +(baseBias - peakPenalty + noise).toFixed(1)));
                status = statusForScore10(score10);
                img = status === "clean" ? (seededRand(seed + 11) > 0.5 ? imgs[0] : imgs[2])
                  : status === "needs_attention" ? imgs[1]
                  : imgs[3];
              }

              records.push({
                id: recId++,
                company_id: comp.id,
                company_name: comp.name,
                platform_id: pf.id,
                platform_name: pf.name,
                camera_id: camId,
                camera_name: camName,
                timestamp,
                date: dateStr,
                time: `${hh}:${mm}`,
                hour,
                score10,
                status,
                model_provider: modelProvider,
                model_label: modelLabel,
                image_url: img,
                is_mock: true,
              });
            }
          }
        }
      });
    });

    records.sort((a, b) => (a.timestamp < b.timestamp ? 1 : -1));
    return { records, camerasHealth };
  }

  async function loadAnalyticsData() {
    let companies = [];
    const platformsMap = {};

    // TODO: connect to backend endpoint /api/analytics/summary
    try {
      const cRes = await fetch("/api/v1/companies");
      if (cRes.ok) {
        const cData = await cRes.json();
        companies = cData.companies || [];
      }
    } catch (_) {}

    if (!companies.length) {
      companies = [
        { id: "railway-mumbai", name: "Railway Mumbai", code: "CR-MUM", platform_count: 4, camera_count: 10 },
        { id: "railway-nagpur", name: "Railway Nagpur", code: "CR-NGP", platform_count: 3, camera_count: 7 },
      ];
    }

    await Promise.all(
      companies.map(async (c) => {
        try {
          const pRes = await fetch(`/api/v1/companies/${encodeURIComponent(c.id)}/platforms`);
          if (pRes.ok) {
            const pData = await pRes.json();
            platformsMap[c.id] = pData.platforms || [];
          }
        } catch (_) {
          platformsMap[c.id] = [];
        }
      })
    );

    const mock = generateMockDataset(companies, platformsMap);

    // TODO: connect to backend endpoint /api/analytics/records — merge real frames when available
    try {
      const fRes = await fetch("/api/v1/frames?limit=200");
      if (fRes.ok) {
        const fData = await fRes.json();
        const realFrames = fData.frames || [];
        realFrames.forEach((f) => {
          const cap = String(f.captured_at || "");
          const m = cap.match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})/);
          const dateStr = m ? `${m[1]}-${m[2]}-${m[3]}` : String(f.received_at || "").slice(0, 10) || isoDate(new Date());
          const hh = m ? m[4] : "12";
          const mm = m ? m[5] : "00";
          const score10 = toScore10(f.cleanliness_score);
          const isGem = String(f.model_name || f.ai_mode || "").toLowerCase().includes("gemini");
          const comp = companies.find((c) => c.id === f.company_id);
          const pfList = platformsMap[f.company_id] || [];
          const pf = pfList[0] || { id: "pf-1", name: "Platform 1" };

          mock.records.unshift({
            id: f.id,
            company_id: f.company_id || "default",
            company_name: comp ? comp.name : String(f.company_id || "Default"),
            platform_id: pf.id,
            platform_name: pf.name,
            camera_id: f.camera_id,
            camera_name: f.camera_id,
            timestamp: `${dateStr}T${hh}:${mm}:00`,
            date: dateStr,
            time: `${hh}:${mm}`,
            hour: parseInt(hh, 10) || 0,
            score10,
            status: f.status || statusForScore10(score10),
            model_provider: isGem ? "gemini-2.5-flash" : "pugarch",
            model_label: isGem ? "Gemini 2.5 Flash" : "PugArch AI",
            image_url: f.image_url || "/static/assets/platform-cam-1.jpg",
            is_mock: false,
          });
        });
      }
    } catch (_) {}

    return {
      companies,
      platformsMap,
      records: mock.records,
      camerasHealth: mock.camerasHealth,
    };
  }

  function filterRecords(records, filters, crossFilter) {
    return records.filter((r) => {
      if (filters.companyId && r.company_id !== filters.companyId) return false;
      if (filters.platformId && r.platform_id !== filters.platformId) return false;
      if (filters.cameraId && r.camera_id !== filters.cameraId) return false;
      if (filters.dateFrom && r.date < filters.dateFrom) return false;
      if (filters.dateTo && r.date > filters.dateTo) return false;
      if (filters.hourFrom !== "" && filters.hourFrom !== null && r.hour < Number(filters.hourFrom)) return false;
      if (filters.hourTo !== "" && filters.hourTo !== null && r.hour > Number(filters.hourTo)) return false;
      if (filters.model && r.model_provider !== filters.model) return false;

      if (crossFilter) {
        if (crossFilter.type === "status" && r.status !== crossFilter.value) return false;
        if (crossFilter.type === "model" && r.model_provider !== crossFilter.value) return false;
        if (crossFilter.type === "hour" && r.hour !== Number(crossFilter.value)) return false;
        if (crossFilter.type === "company" && r.company_id !== crossFilter.value) return false;
        if (crossFilter.type === "platform" && r.platform_id !== crossFilter.value) return false;
      }
      return true;
    });
  }

  function filterCameraHealth(camerasHealth, filters) {
    return camerasHealth.filter((c) => {
      if (filters.companyId && c.company_id !== filters.companyId) return false;
      if (filters.platformId && c.platform_id !== filters.platformId) return false;
      if (filters.cameraId && c.camera_id !== filters.cameraId) return false;
      return true;
    });
  }

  function computeKpis(filteredRecords, allRecords, filteredCameras, filters) {
    const scored = filteredRecords.filter((r) => r.score10 !== null);
    const avgScore = scored.length
      ? scored.reduce((s, r) => s + r.score10, 0) / scored.length
      : null;

    // Previous period delta estimate
    let delta = null;
    if (avgScore !== null && filters.dateFrom && filters.dateTo) {
      const from = new Date(filters.dateFrom);
      const to = new Date(filters.dateTo);
      const days = Math.max(1, Math.round((to - from) / 86400000) + 1);
      const prevTo = new Date(from);
      prevTo.setDate(prevTo.getDate() - 1);
      const prevFrom = new Date(prevTo);
      prevFrom.setDate(prevFrom.getDate() - days + 1);
      const prevRecs = filterRecords(allRecords, {
        ...filters,
        dateFrom: isoDate(prevFrom),
        dateTo: isoDate(prevTo),
      }, null).filter((r) => r.score10 !== null);
      if (prevRecs.length) {
        const prevAvg = prevRecs.reduce((s, r) => s + r.score10, 0) / prevRecs.length;
        delta = +(avgScore - prevAvg).toFixed(1);
      }
    }

    const alerts = filteredRecords.filter((r) => r.status === "critical" || r.status === "needs_attention").length;
    const pugCount = filteredRecords.filter((r) => r.model_provider === "pugarch").length;
    const gemCount = filteredRecords.filter((r) => r.model_provider === "gemini-2.5-flash").length;

    const onlineCams = filteredCameras.filter((c) => c.health === "online").length;
    const totalCams = filteredCameras.length;
    const companiesSet = new Set(filteredCameras.map((c) => c.company_id));
    const platformsSet = new Set(filteredCameras.map((c) => `${c.company_id}/${c.platform_id}`));

    return {
      companiesCount: companiesSet.size,
      platformsCount: platformsSet.size,
      onlineCams,
      totalCams,
      onlinePct: totalCams ? Math.round((onlineCams / totalCams) * 100) : 0,
      totalFrames: filteredRecords.length,
      avgScore: avgScore !== null ? +avgScore.toFixed(1) : null,
      delta,
      alerts,
      pugCount,
      gemCount,
    };
  }

  function computeTrendSeries(records, granularity = "daily") {
    // TODO: connect to backend endpoint /api/analytics/trends
    const buckets = new Map();
    records.forEach((r) => {
      let key;
      if (granularity === "hourly") {
        key = `${String(r.hour).padStart(2, "0")}:00`;
      } else if (granularity === "weekly") {
        const d = new Date(r.date);
        const weekStart = new Date(d);
        weekStart.setDate(d.getDate() - d.getDay());
        key = isoDate(weekStart);
      } else {
        key = r.date;
      }
      if (!buckets.has(key)) {
        buckets.set(key, { key, all: [], pug: [], gem: [], count: 0 });
      }
      const b = buckets.get(key);
      b.count++;
      if (r.score10 !== null) {
        b.all.push(r.score10);
        if (r.model_provider === "pugarch") b.pug.push(r.score10);
        else b.gem.push(r.score10);
      }
    });

    const sortedKeys = [...buckets.keys()].sort();
    const avg = (arr) => (arr.length ? +(arr.reduce((a, b) => a + b, 0) / arr.length).toFixed(2) : null);

    return {
      labels: sortedKeys,
      avgScore: sortedKeys.map((k) => avg(buckets.get(k).all)),
      captures: sortedKeys.map((k) => buckets.get(k).count),
      pugScore: sortedKeys.map((k) => avg(buckets.get(k).pug)),
      gemScore: sortedKeys.map((k) => avg(buckets.get(k).gem)),
    };
  }

  function computeComparisonSeries(records, scopedCompanyId) {
    const map = new Map();
    records.forEach((r) => {
      const key = scopedCompanyId ? r.platform_id : r.company_id;
      const label = scopedCompanyId ? r.platform_name : r.company_name;
      if (!map.has(key)) {
        map.set(key, { key, label, scores: [], alerts: 0, total: 0 });
      }
      const entry = map.get(key);
      entry.total++;
      if (r.score10 !== null) entry.scores.push(r.score10);
      if (r.status === "critical" || r.status === "needs_attention") entry.alerts++;
    });

    const items = [...map.values()].map((x) => ({
      key: x.key,
      label: x.label,
      avgScore: x.scores.length ? +(x.scores.reduce((a, b) => a + b, 0) / x.scores.length).toFixed(2) : 0,
      alerts: x.alerts,
      total: x.total,
    }));
    items.sort((a, b) => b.avgScore - a.avgScore);
    return items;
  }

  function computeStatusDistribution(records) {
    const counts = { clean: 0, needs_attention: 0, critical: 0, unscored: 0 };
    records.forEach((r) => {
      if (r.status in counts) counts[r.status]++;
      else counts.unscored++;
    });
    return counts;
  }

  function computeModelSplit(records) {
    let pugarch = 0;
    let gemini = 0;
    let pugScores = [];
    let gemScores = [];
    records.forEach((r) => {
      if (r.model_provider === "gemini-2.5-flash") {
        gemini++;
        if (r.score10 !== null) gemScores.push(r.score10);
      } else {
        pugarch++;
        if (r.score10 !== null) pugScores.push(r.score10);
      }
    });
    const avg = (arr) => (arr.length ? +(arr.reduce((a, b) => a + b, 0) / arr.length).toFixed(2) : 0);
    return {
      pugarch,
      gemini,
      pugAvg: avg(pugScores),
      gemAvg: avg(gemScores),
      variance: +(Math.abs(avg(pugScores) - avg(gemScores))).toFixed(2),
    };
  }

  function computeCameraHealth(camerasHealth) {
    const counts = { online: 0, offline: 0, delayed: 0 };
    camerasHealth.forEach((c) => {
      if (c.health in counts) counts[c.health]++;
      else counts.online++;
    });
    return counts;
  }

  function computePeakHours(records) {
    const hours = [7, 9, 11, 13, 15, 17, 19, 21];
    const clean = [];
    const attn = [];
    const crit = [];
    hours.forEach((h) => {
      const bucket = records.filter((r) => r.hour === h);
      clean.push(bucket.filter((r) => r.status === "clean").length);
      attn.push(bucket.filter((r) => r.status === "needs_attention").length);
      crit.push(bucket.filter((r) => r.status === "critical").length);
    });
    return {
      hours,
      labels: hours.map((h) => `${String(h).padStart(2, "0")}:00`),
      clean,
      attn,
      crit,
    };
  }

  function csvEscape(val) {
    const s = String(val ?? "");
    if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
    return s;
  }

  function exportRecordsToCsv(records, filename = "saafai-analytics.csv") {
    const headers = ["Timestamp", "Company", "Platform", "Camera ID", "Camera Name", "Score (/10)", "Status", "Model Used"];
    const rows = records.map((r) => [
      r.timestamp,
      r.company_name,
      r.platform_name,
      r.camera_id,
      r.camera_name,
      r.score10 !== null ? r.score10.toFixed(1) : "Unscored",
      r.status,
      r.model_label,
    ]);
    const csv = [headers.map(csvEscape).join(","), ...rows.map((row) => row.map(csvEscape).join(","))].join("\r\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  global.AnalyticsService = {
    COLORS,
    loadAnalyticsData,
    filterRecords,
    filterCameraHealth,
    computeKpis,
    computeTrendSeries,
    computeComparisonSeries,
    computeStatusDistribution,
    computeModelSplit,
    computeCameraHealth,
    computePeakHours,
    exportRecordsToCsv,
  };
})(window);
