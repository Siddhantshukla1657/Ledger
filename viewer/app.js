/* Ledger Demo Evidence Viewer — strictly renders all page text via textContent */
(function () {
  "use strict";

  const CONTRACT = "agent-search/1";
  const SVG_NS = "http://www.w3.org/2000/svg";

  const runForm = document.getElementById("run-form");
  const runBtn = document.getElementById("run-btn");
  const liveRegion = document.getElementById("live-region");
  const noticeArea = document.getElementById("notice-area");
  const traceView = document.getElementById("trace-view");
  const inspectorView = document.getElementById("inspector-view");
  const stepList = document.getElementById("step-list");
  const evidenceList = document.getElementById("evidence-list");
  const backBtn = document.getElementById("back-btn");
  const outlineList = document.getElementById("outline-list");
  const inspectorDetail = document.getElementById("inspector-detail");

  let activeOutline = [];

  function announce(msg) {
    liveRegion.textContent = msg;
  }

  function clearChildren(el) {
    while (el.firstChild) {
      el.removeChild(el.firstChild);
    }
  }

  function makeStatusIcon(status) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.75");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");

    const path = document.createElementNS(SVG_NS, "path");
    if (status === "current") {
      path.setAttribute("d", "M3.5 8.5L6.5 11.5L12.5 4.5");
    } else if (status === "flagged") {
      path.setAttribute("d", "M8 2.5L14 13H2L8 2.5Z");
      const line = document.createElementNS(SVG_NS, "path");
      line.setAttribute("d", "M8 6.5V9.5M8 11.2V11.3");
      svg.appendChild(line);
    } else {
      path.setAttribute("d", "M8 2A6 6 0 1 0 8 14A6 6 0 1 0 8 2Z");
      const line = document.createElementNS(SVG_NS, "path");
      line.setAttribute("d", "M8 5V8.5M8 11V11.1");
      svg.appendChild(line);
    }
    svg.appendChild(path);
    return svg;
  }

  function statusLabelText(status) {
    switch (status) {
      case "superseded": return "Superseded";
      case "conflict": return "Conflict";
      case "flagged": return "Flagged";
      default: return "Current";
    }
  }

  function addNotice(kind, label, text) {
    const box = document.createElement("div");
    box.className = "notice" + (kind === "warning" ? " notice--warning" : kind === "error" ? " notice--error" : "");
    const lbl = document.createElement("span");
    lbl.className = "notice-label";
    lbl.textContent = label;
    const msg = document.createElement("span");
    msg.className = "notice-text";
    msg.textContent = text;
    box.appendChild(lbl);
    box.appendChild(msg);
    noticeArea.appendChild(box);
  }

  function addStep(num, name, timeText, active) {
    const li = document.createElement("li");
    li.className = "step-item" + (active ? " is-active" : "");
    const n = document.createElement("span");
    n.className = "step-num";
    n.textContent = String(num);
    const label = document.createElement("span");
    label.className = "step-name";
    label.textContent = name;
    const time = document.createElement("span");
    time.className = "step-time";
    time.textContent = timeText;
    li.appendChild(n);
    li.appendChild(label);
    li.appendChild(time);
    stepList.appendChild(li);
    return li;
  }

  function renderEvidenceCard(block, clickable) {
    const status = block.status || "current";
    const el = document.createElement(clickable ? "button" : "article");
    if (clickable) {
      el.type = "button";
    }
    el.className = "card card--" + status + (clickable ? "" : " card-static");

    const head = document.createElement("div");
    head.className = "card-head";

    const badge = document.createElement("span");
    badge.className = "status-badge status-badge--" + status;
    badge.appendChild(makeStatusIcon(status));
    const badgeText = document.createElement("span");
    badgeText.textContent = statusLabelText(status);
    badge.appendChild(badgeText);
    head.appendChild(badge);

    if (block.slice_id) {
      const idSpan = document.createElement("span");
      idSpan.className = "mono";
      idSpan.textContent = block.slice_id;
      head.appendChild(idSpan);
    }

    const body = document.createElement("p");
    body.className = "card-text";
    body.textContent = block.snippet || block.content || "";

    const meta = document.createElement("div");
    meta.className = "card-meta";
    const urlSpan = document.createElement("span");
    urlSpan.textContent = block.url || "";
    meta.appendChild(urlSpan);
    if (block.date) {
      const dateSpan = document.createElement("span");
      dateSpan.textContent = "Date: " + block.date;
      meta.appendChild(dateSpan);
    }
    if (block.version) {
      const verSpan = document.createElement("span");
      verSpan.textContent = "Version: " + block.version;
      meta.appendChild(verSpan);
    }
    if (typeof block.position === "number") {
      const posSpan = document.createElement("span");
      posSpan.textContent = "Position: " + block.position;
      meta.appendChild(posSpan);
    }

    el.appendChild(head);
    el.appendChild(body);
    el.appendChild(meta);

    if (Array.isArray(block.warnings) && block.warnings.length > 0) {
      const ul = document.createElement("ul");
      ul.className = "warning-list";
      block.warnings.forEach(function (w) {
        const li = document.createElement("li");
        li.textContent = w.detail || w.kind || "";
        ul.appendChild(li);
      });
      el.appendChild(ul);
    }

    if (clickable) {
      el.addEventListener("click", function () {
        openInspector(block);
      });
    }
    return el;
  }

  async function postJson(path, body) {
    const t0 = performance.now();
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      throw new Error("HTTP " + res.status);
    }
    const data = await res.json();
    return { data: data, ms: Math.round(performance.now() - t0) };
  }

  async function runDemo() {
    runBtn.disabled = true;
    clearChildren(noticeArea);
    clearChildren(stepList);
    clearChildren(evidenceList);
    showTraceView();
    announce("Running two-step evidence trace.");

    const s1 = addStep(1, "/find (team)", "Waiting", true);

    try {
      const r1 = await postJson("/api/find", {
        contract: CONTRACT,
        query: "Team Orion Pro plan",
        role: null,
        freshness: null,
      });
      s1.querySelector(".step-time").textContent = r1.ms + " ms";
      s1.classList.remove("is-active");

      const s2 = addStep(2, "/find (limit)", "Waiting", true);
      const r2 = await postJson("/api/find", {
        contract: CONTRACT,
        query: "Pro plan limit",
        role: null,
        freshness: null,
      });
      s2.querySelector(".step-time").textContent = r2.ms + " ms";
      s2.classList.remove("is-active");

      const combined = [];
      const seenIds = new Set();
      [r1.data.results || [], r2.data.results || []].forEach(function (arr) {
        arr.forEach(function (item) {
          if (!seenIds.has(item.slice_id)) {
            seenIds.add(item.slice_id);
            combined.push(item);
          }
        });
      });

      if (combined.length === 0) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = "No evidence found.";
        evidenceList.appendChild(empty);
      } else {
        combined.forEach(function (blk) {
          evidenceList.appendChild(renderEvidenceCard(blk, true));
        });
      }

      const traceRes = await fetch("/api/trace").then(function (r) { return r.json(); }).catch(function () { return { events: [] }; });
      const dropped = (traceRes.events || []).reduce(function (acc, ev) {
        return acc + (ev.dropped_hidden_count || 0);
      }, 0);
      if (dropped > 0) {
        addNotice("warning", "Hidden text removed", dropped + " item(s) removed: no visible control opens them.");
      }

      announce("Trace complete. " + combined.length + " cited blocks shown.");
    } catch (_err) {
      addNotice("error", "Engine offline", "Start with `python server.py --port 8787`. Showing backup recording.");
      await playRecording();
    } finally {
      runBtn.disabled = false;
    }
  }

  async function playRecording() {
    clearChildren(stepList);
    clearChildren(evidenceList);
    const rec = await fetch("recording.json").then(function (r) { return r.json(); });
    (rec.steps || []).forEach(function (st, idx) {
      addStep(idx + 1, st.endpoint, st.ms + " ms", false);
    });
    (rec.results || []).forEach(function (blk) {
      evidenceList.appendChild(renderEvidenceCard(blk, false));
    });
    if (rec.dropped_hidden_count > 0) {
      addNotice("warning", "Hidden text removed", rec.dropped_hidden_count + " item(s) removed: no visible control opens them.");
    }
    activeOutline = rec.outline || [];
    announce("Backup recording loaded.");
  }

  function showTraceView() {
    inspectorView.classList.add("hidden");
    traceView.classList.remove("hidden");
  }

  async function openInspector(block) {
    traceView.classList.add("hidden");
    inspectorView.classList.remove("hidden");
    clearChildren(outlineList);
    clearChildren(inspectorDetail);

    const loading = document.createElement("div");
    loading.className = "empty-state";
    loading.textContent = "Loading outline and block...";
    inspectorDetail.appendChild(loading);

    try {
      const insp = await postJson("/api/inspect", {
        contract: CONTRACT,
        url: block.url,
        query: "plan limit",
      });
      activeOutline = insp.data.outline || [];
      renderOutline(block.url, block.slice_id);
      await loadSlice(block.url, block.slice_id);
    } catch (_err) {
      clearChildren(inspectorDetail);
      const err = document.createElement("div");
      err.className = "empty-state";
      err.textContent = "Block could not be opened.";
      inspectorDetail.appendChild(err);
    }
  }

  function renderOutline(url, openSliceId) {
    clearChildren(outlineList);
    activeOutline.forEach(function (item) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "outline-btn" + (item.slice_id === openSliceId ? " is-open" : "");
      const depth = Math.min(3, (item.heading_path || []).length);
      btn.style.paddingLeft = (12 + depth * 12) + "px";
      const prefix = item.type === "table_row" ? "Row: " : item.type === "heading" ? "H: " : "";
      btn.textContent = prefix + (item.preview || item.slice_id);
      btn.addEventListener("click", function () {
        renderOutline(url, item.slice_id);
        loadSlice(url, item.slice_id);
      });
      li.appendChild(btn);
      outlineList.appendChild(li);
    });
  }

  async function loadSlice(url, sliceId) {
    try {
      const opened = await postJson("/api/open", {
        contract: CONTRACT,
        url: url,
        slice_id: sliceId,
      });
      clearChildren(inspectorDetail);
      if (!opened.data.content) {
        addNotice("warning", "Unknown slice", "Slice could not be located after reload.");
        return;
      }
      inspectorDetail.appendChild(renderEvidenceCard(opened.data, false));
    } catch (_err) {
      clearChildren(inspectorDetail);
      const err = document.createElement("div");
      err.className = "empty-state";
      err.textContent = "Block could not be opened.";
      inspectorDetail.appendChild(err);
    }
  }

  runForm.addEventListener("submit", function (e) {
    e.preventDefault();
    runDemo();
  });

  backBtn.addEventListener("click", showTraceView);
})();
