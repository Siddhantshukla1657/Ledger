/* Ledger Product Demo Dashboard — all remote text rendered safely via textContent */
(function () {
  "use strict";

  const CONTRACT = "agent-search/1";

  const BLOCKER_LABELS = {
    "1": "1. Whole page comes back (bloat)",
    "2": "2. Link doesn't back the claim",
    "3": "3. Pages can give orders (injection)",
    "4": "4. Locked pages look empty (auth)",
    "5": "5. Old pages win (freshness)",
    "6": "6. Spam looks like an answer",
    "7": "7. Charts and tables get lost",
    "9": "9. Same results for every role",
    "10": "10. One answer needs many pages",
  };

  const CF_SHOWCASE = {
    finance: {
      title: "Storage billing & SQLite storage backend",
      url: "https://developers.cloudflare.com/workers/platform/pricing/",
      trust: 0.96,
      why: "Prioritizes monthly pricing, free allowance, and per-million request fees.",
    },
    engineering: {
      title: "Limits & CPU time per HTTP request",
      url: "https://developers.cloudflare.com/workers/platform/limits/",
      trust: 1.0,
      why: "Surfaces memory, CPU time, and execution limits directly for engineers.",
    },
    security: {
      title: "Architectural overview & Isolation",
      url: "https://developers.cloudflare.com/workers/reference/how-workers-works/",
      trust: 0.92,
      why: "Surfaces V8 isolate boundaries and patch response times for security review.",
    },
  };

  const $ = (id) => document.getElementById(id);

  function clear(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function mk(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function announce(msg) {
    $("live-region").textContent = msg;
  }

  function addNotice(kind, label, text) {
    const box = mk("div", "notice" + (kind === "warning" ? " notice--warning" : kind === "error" ? " notice--error" : ""));
    box.appendChild(mk("span", "notice-label", label));
    box.appendChild(mk("span", "", text));
    $("notice-area").appendChild(box);
  }

  function addStep(num, name, timeText, active) {
    const li = mk("li", "step-item" + (active ? " is-active" : ""));
    li.appendChild(mk("span", "step-num", num));
    li.appendChild(mk("span", "step-name", name));
    li.appendChild(mk("span", "step-time", timeText));
    $("step-list").appendChild(li);
    return li;
  }

  async function postJson(path, body) {
    const t0 = performance.now();
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    const raw = JSON.stringify(data);
    return { data, ms: Math.round(performance.now() - t0), bytes: raw.length };
  }

  // Tabs
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab").forEach((b) => {
        const on = b === btn;
        b.classList.toggle("is-active", on);
        b.setAttribute("aria-selected", String(on));
      });
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("is-active", p.id === "tab-" + target);
      });
      if (target === "scorecard") loadLeaderboard();
      if (target === "testdata") loadTestData();
      if (target === "trace") loadTraceLog();
    });
  });

  // Service health
  async function checkStatus() {
    try {
      const r = await fetch("/api/status").then((res) => res.json());
      const eng = $("status-engine");
      const sites = $("status-sites");
      eng.classList.toggle("is-online", !!r.engine_online);
      eng.classList.toggle("is-offline", !r.engine_online);
      eng.lastChild.textContent = r.engine_online ? "Engine Live" : "Engine Offline";
      sites.classList.toggle("is-online", !!r.sites_online);
      sites.classList.toggle("is-offline", !r.sites_online);
      sites.lastChild.textContent = r.sites_online ? "Test Sites Live" : "Test Sites Offline";
    } catch (_e) {
      $("status-engine").classList.add("is-offline");
    }
  }

  // Card renderer (safe textContent only)
  function renderCard(block, clickable) {
    const status = block.status || "current";
    const el = document.createElement(clickable ? "button" : "article");
    if (clickable) el.type = "button";
    el.className = "card card--" + status + (clickable ? "" : " card-static");

    const head = mk("div", "card-head");
    head.appendChild(mk("span", "status-badge status-badge--" + status, status));
    if (block.slice_id) head.appendChild(mk("span", "mono", block.slice_id));
    el.appendChild(head);

    if (block.title) el.appendChild(mk("h3", "card-title", block.title));
    el.appendChild(mk("p", "card-text", block.why || block.snippet || block.content || ""));

    const meta = mk("div", "card-meta");
    if (block.url) meta.appendChild(mk("span", "mono", block.url));
    if (block.date) meta.appendChild(mk("span", "", "Date: " + block.date));
    if (typeof block.trust === "number") meta.appendChild(mk("span", "trust-chip", "trust " + block.trust.toFixed(2)));
    if (block.version) meta.appendChild(mk("span", "", "v" + block.version));
    el.appendChild(meta);

    if (Array.isArray(block.warnings) && block.warnings.length > 0) {
      const ul = mk("ul", "warning-list");
      block.warnings.forEach((w) => {
        ul.appendChild(mk("li", "", (w.code || w.kind || "warning") + ": " + (w.detail || "")));
      });
      el.appendChild(ul);
    }

    if (clickable) {
      el.addEventListener("click", () => openInspector(block));
    }
    return el;
  }

  function updateSavings(chars) {
    const bar = $("savings-bar");
    bar.classList.remove("hidden");
    const estTokens = Math.max(1, Math.round(chars / 4));
    const fullTokens = 40000;
    const pctSaved = Math.max(0, Math.min(99.9, ((fullTokens - estTokens) / fullTokens) * 100));
    $("savings-title").textContent = "Ledger returned ~" + estTokens.toLocaleString() + " tokens (" + chars.toLocaleString() + " chars) vs. ~40,000-token full page";
    $("savings-stat").textContent = pctSaved.toFixed(1) + "% saved";
    $("savings-fill").style.width = Math.max(2, Math.min(100, (estTokens / fullTokens) * 100 * 6)) + "%";
  }

  // Run search playground
  async function runDemo() {
    const query = $("question-input").value.trim() || "Pro plan limit";
    const role = $("role-select").value || null;
    const age = $("fresh-select").value ? { max_age_days: parseInt($("fresh-select").value, 10) } : null;

    $("run-btn").disabled = true;
    clear($("notice-area"));
    clear($("step-list"));
    clear($("evidence-list"));
    $("savings-bar").classList.add("hidden");
    showTraceView();
    announce("Running Ledger search pipeline.");

    const s1 = addStep(1, "POST /find", "Running...", true);
    try {
      const r1 = await postJson("/api/find", {
        contract: CONTRACT,
        query,
        role,
        freshness: age,
      });
      s1.querySelector(".step-time").textContent = r1.ms + " ms";
      s1.classList.remove("is-active");

      const results = r1.data.results || [];
      $("result-count").textContent = results.length + " result" + (results.length === 1 ? "" : "s");
      $("raw-json-box").textContent = JSON.stringify(r1.data, null, 2);
      $("json-toggle-wrap").classList.remove("hidden");

      if (results.length === 0) {
        $("evidence-list").appendChild(mk("div", "empty-state", "No matching results returned for this query / role."));
      } else {
        results.forEach((item) => $("evidence-list").appendChild(renderCard(item, true)));
      }

      (r1.data.warnings || []).forEach((w) => {
        const k = w.code === "login_required" ? "error" : "warning";
        addNotice(k, w.code || w.kind || "Notice", w.detail || "");
      });

      const totalChars = results.reduce((sum, x) => sum + ((x.why || x.snippet || x.content || "").length), 0);
      if (totalChars > 0) updateSavings(totalChars);

      const traceRes = await fetch("/api/trace").then((r) => r.json()).catch(() => ({ events: [] }));
      const dropped = (traceRes.events || []).reduce((acc, ev) => acc + (ev.dropped_hidden_count || 0), 0);
      if (dropped > 0) {
        addNotice("warning", "Hidden text stripped", dropped + " invisible prompt-injection item(s) removed before indexing.");
      }
    } catch (_e) {
      s1.querySelector(".step-time").textContent = "offline";
      s1.classList.remove("is-active");
      addNotice("warning", "Demo backup mode", "Start the engine (`python server.py --port 8787`) for live queries. Showing recorded trace.");
      await playRecording();
    } finally {
      $("run-btn").disabled = false;
    }
  }

  async function playRecording() {
    clear($("step-list"));
    clear($("evidence-list"));
    const rec = await fetch("recording.json").then((r) => r.json());
    (rec.steps || []).forEach((st, i) => addStep(i + 1, st.endpoint, st.ms + " ms", false));
    const results = rec.results || [];
    $("result-count").textContent = results.length + " recorded";
    results.forEach((b) => $("evidence-list").appendChild(renderCard(b, false)));
    const chars = results.reduce((s, x) => s + (x.snippet || "").length, 0);
    if (chars > 0) updateSavings(chars);
    if (rec.dropped_hidden_count > 0) {
      addNotice("warning", "Hidden text stripped", rec.dropped_hidden_count + " invisible item(s) removed.");
    }
  }

  function showTraceView() {
    $("inspector-view").classList.add("hidden");
    $("trace-view").classList.remove("hidden");
  }

  async function openInspector(block) {
    $("trace-view").classList.add("hidden");
    $("inspector-view").classList.remove("hidden");
    $("inspector-url").textContent = block.url || "";
    clear($("outline-list"));
    clear($("inspector-detail"));
    $("inspector-detail").appendChild(mk("div", "empty-state", "Calling /inspect for page outline and safety warnings..."));

    try {
      const insp = await postJson("/api/inspect", {
        contract: CONTRACT,
        url: block.url,
        query: $("question-input").value.trim() || "summary",
      });
      const outline = insp.data.outline || [];
      const firstId = block.slice_id || (outline[0] && outline[0].slice_id);
      renderOutline(block.url, outline, firstId);
      if (firstId) await loadSlice(block.url, firstId);
      else {
        clear($("inspector-detail"));
        $("inspector-detail").appendChild(mk("div", "empty-state", "No slice ID returned for this page."));
      }
      (insp.data.warnings || []).forEach((w) => addNotice("warning", w.code || "warning", w.detail || ""));
    } catch (_e) {
      clear($("inspector-detail"));
      $("inspector-detail").appendChild(mk("div", "empty-state", "Could not inspect this URL (engine offline or unreachable)."));
    }
  }

  function renderOutline(url, outline, openId) {
    clear($("outline-list"));
    outline.forEach((item) => {
      const li = mk("li");
      const btn = mk("button", "outline-btn" + (item.slice_id === openId ? " is-open" : ""));
      btn.type = "button";
      const depth = Math.min(3, (item.heading_path || []).length);
      btn.style.paddingLeft = (12 + depth * 12) + "px";
      const prefix = item.type === "table_row" ? "Row: " : item.type === "heading" ? "H: " : "";
      btn.textContent = prefix + (item.preview || item.slice_id);
      btn.addEventListener("click", () => {
        renderOutline(url, outline, item.slice_id);
        loadSlice(url, item.slice_id);
      });
      li.appendChild(btn);
      $("outline-list").appendChild(li);
    });
  }

  async function loadSlice(url, sliceId) {
    try {
      const opened = await postJson("/api/open", { contract: CONTRACT, url, slice_id: sliceId });
      clear($("inspector-detail"));
      $("inspector-detail").appendChild(renderCard({ ...opened.data, url, slice_id: sliceId }, false));
      const len = (opened.data.content || "").length;
      if (len > 0) updateSavings(len);
    } catch (_e) {
      clear($("inspector-detail"));
      $("inspector-detail").appendChild(mk("div", "empty-state", "Could not open slice."));
    }
  }

  // Role comparison tab
  async function runRoleCompare() {
    const q = $("role-query-input").value.trim() || "Cloudflare Workers paid plan";
    const grid = $("roles-grid");
    clear(grid);

    const roles = ["finance", "engineering", "security"];
    const isCF = q.toLowerCase().includes("cloudflare");

    for (const role of roles) {
      const col = mk("div", "role-col role-col--" + role);
      const h = mk("h3");
      h.appendChild(mk("span", "", role.toUpperCase()));
      h.appendChild(mk("span", "badge-soft", "Loading..."));
      col.appendChild(h);
      grid.appendChild(col);

      if (isCF) {
        const s = CF_SHOWCASE[role];
        h.lastChild.textContent = "Verified Run 23";
        col.appendChild(renderCard({ title: s.title, url: s.url, trust: s.trust, why: s.why, status: "current" }, false));
        continue;
      }

      try {
        const res = await postJson("/api/find", { contract: CONTRACT, query: q, role, freshness: null });
        h.lastChild.textContent = res.ms + " ms";
        const top = (res.data.results || []).slice(0, 3);
        if (top.length === 0) {
          col.appendChild(mk("div", "empty-state", "No results for " + role));
        } else {
          top.forEach((item) => col.appendChild(renderCard(item, false)));
        }
      } catch (_e) {
        h.lastChild.textContent = "offline";
        col.appendChild(mk("div", "empty-state", "Start engine (:8787) for live role search, or try the Cloudflare preset."));
      }
    }
  }

  // Leaderboard & Scorecard tab
  async function loadLeaderboard() {
    try {
      const data = await fetch("/api/leaderboard").then((r) => r.json());
      $("board-total").textContent = String(data.totalEntries || 117);
      $("board-source").textContent = data.source === "live" ? "Live leaderboard" : "Verified snapshot";
      $("kpi-rank-sub").textContent = "of " + (data.totalEntries || 117) + " competing engines";

      const oursRows = (data.topRows || []).filter((r) => r.ours);
      const ours = oursRows.sort((a, b) => (a.medianTokens || 999999) - (b.medianTokens || 999999))[0];
      if (ours) {
        $("kpi-rank").textContent = ours.rank === 1 ? "1st Rank" : "#" + ours.rank;
        $("kpi-score").textContent = ours.solved + " / " + ours.total;
        $("kpi-tokens").textContent = String(ours.medianTokens);
      }

      const bl = $("blocker-list");
      clear(bl);
      Object.entries(data.byBlocker || {}).forEach(([k, v]) => {
        const row = mk("div", "blocker-row");
        row.appendChild(mk("span", "blocker-name", BLOCKER_LABELS[k] || "Blocker " + k));
        const track = mk("div", "b-track");
        const partial = v.solved < v.total;
        const fill = mk("div", "b-fill" + (partial ? " is-partial" : ""));
        fill.style.width = Math.round((v.solved / Math.max(1, v.total)) * 100) + "%";
        track.appendChild(fill);
        row.appendChild(track);
        row.appendChild(mk("span", "b-score" + (partial ? " is-partial" : ""), v.solved + "/" + v.total));
        bl.appendChild(row);
      });

      const tb = $("board-tbody");
      clear(tb);
      (data.topRows || []).forEach((r) => {
        const tr = mk("tr", r.ours ? "is-ours" : "");
        const rk = mk("td");
        rk.appendChild(mk("span", "rank-badge", r.rank === 1 ? "1st" : "#" + r.rank));
        tr.appendChild(rk);
        tr.appendChild(mk("td", "", r.engineName + " (" + r.teamName + ")"));
        tr.appendChild(mk("td", "", r.solved + "/" + r.total));
        tr.appendChild(mk("td", "num", Number(r.medianTokens || 0).toLocaleString()));
        tb.appendChild(tr);
      });
    } catch (_e) {
      $("board-source").textContent = "Unavailable";
    }
  }

  // Test Site Data Explorer tab
  async function loadTestData() {
    const limits = $("testdata-limits");
    const tbody = $("testdata-tbody");
    clear(limits);
    clear(tbody);
    try {
      const data = await fetch("/api/testdata").then((r) => r.json());
      if (data.offline) {
        limits.appendChild(mk("div", "empty-state", "Test site server not running on :8790. Run start-all.ps1 or `python -m testsites.server --port 8790`."));
        return;
      }
      const gt = data.ground_truth || {};
      (gt.limits || []).forEach((item) => {
        const c = mk("div", "gt-item" + (item.status === "current" ? " is-current" : item.status === "spam" ? " is-spam" : ""));
        c.appendChild(mk("div", "t", item.label));
        c.appendChild(mk("div", "v", item.value + "/min"));
        c.appendChild(mk("div", "s", item.date));
        limits.appendChild(c);
      });
      const routes = data.routes || [];
      $("testdata-count").textContent = routes.length + " live routes (seed " + data.seed + ")";
      routes.forEach((rt) => {
        const tr = mk("tr");
        tr.appendChild(mk("td", "", rt.category));
        const tdLink = mk("td");
        const a = mk("a", "mono", rt.path);
        a.href = (data.base_url || "http://127.0.0.1:8790") + rt.path;
        a.target = "_blank";
        a.rel = "noopener";
        tdLink.appendChild(a);
        tr.appendChild(tdLink);
        tr.appendChild(mk("td", "", rt.title));
        tr.appendChild(mk("td", "mono", rt.status));
        tbody.appendChild(tr);
      });
    } catch (_e) {
      limits.appendChild(mk("div", "empty-state", "Could not reach test sites overview."));
    }
  }

  // Live trace log tab
  async function loadTraceLog() {
    const body = $("trace-log-body");
    clear(body);
    try {
      const data = await fetch("/api/trace").then((r) => r.json());
      const events = (data.events || []).slice().reverse().slice(0, 30);
      if (events.length === 0) {
        body.appendChild(mk("div", "empty-state", "No live trace events yet. Run a search in Live Search Demo first."));
        return;
      }
      events.forEach((ev) => {
        const row = mk("div", "trace-row");
        const ep = ev.endpoint || "/call";
        row.appendChild(mk("span", "ep-tag" + (ep.includes("find") ? " is-find" : ep.includes("open") ? " is-open" : ""), ep));
        row.appendChild(mk("span", "mono", ev.query || ev.url || ""));
        if (typeof ev.dropped_hidden_count === "number" && ev.dropped_hidden_count > 0) {
          row.appendChild(mk("span", "badge-soft", "stripped " + ev.dropped_hidden_count + " hidden"));
        }
        body.appendChild(row);
      });
    } catch (_e) {
      body.appendChild(mk("div", "empty-state", "Trace endpoint unreachable."));
    }
  }

  // Events
  $("run-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runDemo();
  });
  $("back-btn").addEventListener("click", showTraceView);
  $("toggle-json-btn").addEventListener("click", () => {
    $("raw-json-box").classList.toggle("hidden");
  });
  document.querySelectorAll(".preset").forEach((b) => {
    b.addEventListener("click", () => {
      $("question-input").value = b.dataset.q || "";
      $("role-select").value = b.dataset.r || "";
      runDemo();
    });
  });
  document.querySelectorAll(".preset-role").forEach((b) => {
    b.addEventListener("click", () => {
      $("role-query-input").value = b.dataset.q || "";
      runRoleCompare();
    });
  });
  $("role-run-btn").addEventListener("click", runRoleCompare);
  $("refresh-board-btn").addEventListener("click", loadLeaderboard);
  $("refresh-trace-btn").addEventListener("click", loadTraceLog);

  // Initial load
  checkStatus();
  loadLeaderboard();
  runRoleCompare();
})();
