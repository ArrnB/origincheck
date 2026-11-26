/* OriginCheck frontend — no build step, plain JS. */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const PALETTE = 12;
  const srcColor = (n) => `var(--s${((n - 1) % PALETTE) + 1})`;

  let health = {};
  let pollTimer = null;
  let current = null; // current report scan
  let mode = "file";
  let pickedFile = null;

  // ------------------------------------------------------------ theme
  const themeBtn = $("#theme-btn");
  try { const t = localStorage.getItem("oc-theme"); if (t) document.documentElement.dataset.theme = t; } catch {}
  themeBtn.addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    const next = dark ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("oc-theme", next); } catch {}
  });

  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.remove("show"), 1800);
  }

  async function api(path, opts) {
    const r = await fetch(path, opts);
    if (!r.ok) {
      let msg = `${r.status} ${r.statusText}`;
      try { msg = (await r.json()).detail || msg; } catch {}
      throw new Error(msg);
    }
    return r.json();
  }

  // ------------------------------------------------------------ bands (Turnitin-like colour bands)
  function simBand(p) {
    if (p == null) return "var(--faint)";
    if (p < 1) return "#1c7ed6";
    if (p < 25) return "#2f9e44";
    if (p < 50) return "#e5a100";
    if (p < 75) return "#e8590c";
    return "#e03131";
  }
  function simVerdict(p) {
    if (p < 1) return "No matches";
    if (p < 25) return "Low similarity";
    if (p < 50) return "Moderate similarity";
    if (p < 75) return "High similarity";
    return "Very high similarity";
  }

  // ------------------------------------------------------------ router
  function show(view) {
    for (const v of ["home", "history", "progress", "report"]) $(`#view-${v}`).classList.toggle("hidden", v !== view);
    $$(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === view));
    window.scrollTo(0, 0);
  }

  function route() {
    clearTimeout(pollTimer);
    const h = location.hash.replace(/^#/, "") || "/";
    const m = h.match(/^\/scan\/([\w-]+)(?:\/(ai|sim))?/);
    if (m) return openScan(m[1], m[2] || "sim");
    if (h.startsWith("/history")) { show("history"); return loadHistory($("#history"), 200); }
    show("home");
    loadHistory($("#recent"), 5);
  }
  window.addEventListener("hashchange", route);

  // ------------------------------------------------------------ health
  async function loadHealth() {
    try {
      health = await api("/api/health");
      const names = { brave: "Brave Search", google: "Google", serpapi: "SerpAPI (Google)", duckduckgo: "DuckDuckGo", none: "disabled" };
      $("#provider-name").textContent = names[health.search_provider] || health.search_provider;
      $("#max-mb").textContent = health.max_upload_mb;
      $("#status-chip").innerHTML =
        `<span>Search: ${esc(names[health.search_provider] || health.search_provider)}</span>` +
        `<span>AI: ${esc(health.ai_detector === "desklib" ? "DeBERTa classifier" : "GPT-2 heuristic")}</span>` +
        `<span>Repository: ${health.repository_docs} docs</span>`;
    } catch (e) {
      $("#status-chip").innerHTML = `<span>Server unreachable</span>`;
    }
  }

  // ------------------------------------------------------------ upload form
  $$(".seg button").forEach((b) => b.addEventListener("click", () => {
    mode = b.dataset.mode;
    $$(".seg button").forEach((x) => x.classList.toggle("active", x === b));
    $("#mode-file").classList.toggle("hidden", mode !== "file");
    $("#mode-text").classList.toggle("hidden", mode !== "text");
    updateScanBtn();
  }));

  const dz = $("#dropzone");
  const fileInput = $("#file-input");
  function pickFile(f) {
    if (!f) return;
    pickedFile = f;
    $("#dz-label").innerHTML = `<span class="file-picked">${esc(f.name)}</span>`;
    $("#dz-sub").textContent = `${(f.size / 1024).toFixed(0)} KB · click to choose a different file`;
    updateScanBtn();
  }
  fileInput.addEventListener("change", () => pickFile(fileInput.files[0]));
  ["dragenter", "dragover"].forEach((e) => dz.addEventListener(e, (ev) => { ev.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((e) => dz.addEventListener(e, (ev) => { ev.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (ev) => pickFile(ev.dataTransfer.files[0]));

  const textInput = $("#text-input");
  textInput.addEventListener("input", () => {
    const n = (textInput.value.match(/\S+/g) || []).length;
    $("#word-count").textContent = `${n.toLocaleString()} words`;
    updateScanBtn();
  });

  function updateScanBtn() {
    const ok = mode === "file" ? !!pickedFile : (textInput.value.match(/\S+/g) || []).length >= 20;
    $("#scan-btn").disabled = !ok;
  }

  $("#scan-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData();
    if (mode === "file") fd.append("file", pickedFile);
    else { fd.append("text", textInput.value); fd.append("title", $("#text-title").value); }
    $$(".options input[type=checkbox]").forEach((c) => fd.append(c.name, c.checked ? "true" : "false"));
    $("#scan-btn").disabled = true;
    $("#form-error").classList.add("hidden");
    try {
      const { id } = await api("/api/scans", { method: "POST", body: fd });
      location.hash = `#/scan/${id}`;
    } catch (e) {
      $("#form-error").textContent = e.message;
      $("#form-error").classList.remove("hidden");
    } finally {
      updateScanBtn();
    }
  });

  // ------------------------------------------------------------ history
  async function loadHistory(el, limit) {
    let rows = [];
    try { rows = (await api("/api/scans")).slice(0, limit); } catch (e) { el.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    if (!rows.length) { el.innerHTML = `<div class="empty">No scans yet. Your reports will appear here.</div>`; return; }
    el.innerHTML = rows.map((r) => {
      const date = new Date(r.created_at).toLocaleString();
      const sim = r.status === "done" ? `<span class="pill sim" style="--band:${simBand(r.similarity)}">${r.similarity}% sim</span>`
        : `<span class="pill na">${esc(r.status)}</span>`;
      const ai = r.ai_score != null ? `<span class="pill ai">${r.ai_score}% AI</span>` : `<span class="pill na">AI –</span>`;
      return `<div class="history-row" data-id="${esc(r.id)}">
        <div><div class="name">${esc(r.filename)}</div><div class="date">${esc(date)}${r.word_count ? ` · ${r.word_count.toLocaleString()} words` : ""}</div></div>
        ${sim}${ai}<button class="del" title="Delete" data-del="${esc(r.id)}">×</button></div>`;
    }).join("");
    $$(".history-row", el).forEach((row) => row.addEventListener("click", (ev) => {
      const del = ev.target.closest("[data-del]");
      if (del) {
        ev.stopPropagation();
        if (!confirm("Delete this scan (and remove it from the repository)?")) return;
        api(`/api/scans/${del.dataset.del}`, { method: "DELETE" }).then(() => { row.remove(); loadHealth(); toast("Scan deleted"); });
        return;
      }
      location.hash = `#/scan/${row.dataset.id}`;
    }));
  }

  // ------------------------------------------------------------ progress
  async function openScan(id, tab = "sim") {
    let scan;
    try { scan = await api(`/api/scans/${id}`); } catch (e) {
      show("progress");
      $("#p-error").textContent = e.message; $("#p-error").classList.remove("hidden");
      return;
    }
    if (scan.status === "done") { renderReport(scan, tab); return; }
    show("progress");
    $("#p-name").textContent = scan.filename;
    $("#p-words").textContent = scan.word_count ? `${scan.word_count.toLocaleString()} words` : "";
    $("#p-bar").style.width = `${scan.progress || 0}%`;
    $("#p-stage").textContent = scan.stage || scan.status;
    const err = $("#p-error");
    if (scan.status === "error") {
      err.textContent = `Scan failed: ${scan.error}`;
      err.classList.remove("hidden");
      $(".spinner").style.display = "none";
      return;
    }
    err.classList.add("hidden");
    $(".spinner").style.display = "";
    pollTimer = setTimeout(() => { if (location.hash.startsWith(`#/scan/${id}`)) openScan(id, tab); }, 1000);
  }

  // ------------------------------------------------------------ report
  function ring(pct, color) {
    const r = 40, c = 2 * Math.PI * r, v = Math.max(0, Math.min(100, pct || 0));
    return `<svg viewBox="0 0 92 92"><circle cx="46" cy="46" r="${r}" fill="none" stroke="var(--surface-2)" stroke-width="9"/>
      <circle cx="46" cy="46" r="${r}" fill="none" stroke="${color}" stroke-width="9" stroke-linecap="round"
        stroke-dasharray="${(c * v) / 100} ${c}"/></svg>`;
  }

  function renderReport(scan, tab = "sim") {
    current = scan;
    const R = scan.result;
    show("report");
    $("#r-name").textContent = R.filename;
    const when = new Date(scan.created_at).toLocaleString();
    $("#r-meta").textContent = `${R.word_count.toLocaleString()} words · ${R.sentence_count} sentences · scanned ${when} · ${R.elapsed_seconds}s`;

    // score cards
    const S = R.similarity, A = R.ai;
    const band = simBand(S.score);
    $("#sc-sim").innerHTML = `<div class="ring">${ring(S.score, band)}<div class="val" style="color:${band}">${S.score}%</div></div>
      <div><h3>Similarity</h3>
      <div class="sub">${S.sources.length} matching source${S.sources.length === 1 ? "" : "s"} · ${S.exact_words} identical + ${S.paraphrase_words} paraphrased words</div>
      <span class="verdict" style="background:color-mix(in srgb, ${band} 15%, transparent);color:${band}">${simVerdict(S.score)}</span></div>`;
    if (A.available) {
      const shown = A.low_confidence ? `*${A.score}%` : `${A.score}%`;
      $("#sc-ai").innerHTML = `<div class="ring">${ring(A.score, "var(--ai)")}<div class="val" style="color:var(--ai)">${shown}</div></div>
        <div><h3>AI-generated (estimated)</h3>
        <div class="sub">${A.counts.high} likely + ${A.counts.medium} possible AI sentences of ${A.sentences.length}</div>
        <span class="verdict" style="background:color-mix(in srgb, var(--ai) 14%, transparent);color:var(--ai)">${A.score >= 50 ? "Mostly AI-like" : A.score >= 20 ? "Partly AI-like" : "Mostly human-like"}</span></div>`;
    } else {
      $("#sc-ai").innerHTML = `<div class="ring">${ring(0, "var(--faint)")}<div class="val muted">–</div></div>
        <div><h3>AI-generated</h3><div class="sub">${esc(A.reason)}</div></div>`;
    }

    renderSimilarity(R);
    renderAI(R);
    setTab(tab);
  }

  function setTab(tab) {
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $$(".score-card").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $("#panel-sim").classList.toggle("hidden", tab !== "sim");
    $("#panel-ai").classList.toggle("hidden", tab !== "ai");
    if (current) history.replaceState(null, "", `#/scan/${current.id}${tab === "ai" ? "/ai" : ""}`);
  }
  $$(".tabs button, .score-card").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));

  /** Render text with non-overlapping annotated ranges [{start,end,open,close}] */
  function annotate(text, ranges) {
    ranges = ranges.filter((r) => r.end > r.start).sort((a, b) => a.start - b.start || b.end - a.end);
    let out = "", pos = 0;
    for (const r of ranges) {
      if (r.start < pos) continue; // overlap: keep the first
      out += esc(text.slice(pos, r.start)) + r.open + esc(text.slice(r.start, r.end)) + r.close;
      pos = r.end;
    }
    return out + esc(text.slice(pos));
  }

  function exclusionRanges(R) {
    const ranges = [];
    if (R.options.exclude_quotes) for (const [s, e] of R.quote_spans || [])
      ranges.push({ start: s, end: e, open: `<span class="excluded-quote" title="Quotation excluded from matching">`, close: "</span>" });
    if (R.bibliography_start != null)
      ranges.push({ start: R.bibliography_start, end: R.text.length,
        open: `<span class="bib-label">Bibliography — excluded from similarity</span><span class="excluded">`, close: "</span>" });
    return ranges;
  }

  // ---------- similarity
  function renderSimilarity(R) {
    const S = R.similarity;
    const byN = Object.fromEntries(S.sources.map((s) => [s.n, s]));
    const marks = S.matches.map((m, i) => ({
      start: m.start, end: m.end,
      open: `<mark class="m ${m.type === "paraphrase" ? "para" : ""}" style="--c:${srcColor(m.source)}" data-n="${m.source}" data-i="${i}"><sup>${m.source}</sup>`,
      close: "</mark>",
    }));
    const doc = $("#doc-sim");
    doc.classList.remove("focus");
    doc.innerHTML = annotate(R.text, [...marks, ...exclusionRanges(R)]);

    const side = $("#side-sim");
    const st = S.stats || {};
    let html = `<h4>Match overview</h4>
      <div class="legend"><span><i style="background:color-mix(in srgb, var(--s2) 30%, transparent)"></i>Identical</span>
      <span><i style="background:color-mix(in srgb, var(--s2) 12%, transparent);border-bottom:2px dashed var(--s2)"></i>Paraphrased</span>
      ${R.options.exclude_quotes ? `<span><i class="excluded-quote" style="border:1px solid var(--border)"></i>Excluded quote</span>` : ""}</div>`;
    if (!S.sources.length) {
      html += `<div class="empty" style="padding:18px 6px">No matching sources found.</div>`;
    }
    html += `<div class="sources">` + S.sources.map((s) => sourceCard(s)).join("") + `</div>`;
    html += `<div class="note">Searched ${st.queries ?? 0} passages via ${esc(st.provider || "–")}; compared ${st.fetched ?? 0} full pages${st.snippet_only ? `, ${st.snippet_only} by search snippet only` : ""}${st.repository_docs ? ` and ${st.repository_docs} repository documents` : ""}.
      Similarity is not proof of plagiarism: check that matched passages are properly quoted and cited.</div>`;
    side.innerHTML = html;

    // interactions
    $$(".src", side).forEach((card) => {
      card.addEventListener("click", (ev) => {
        if (ev.target.closest("details, a, button")) return;
        const n = card.dataset.n;
        const on = !card.classList.contains("on");
        $$(".src", side).forEach((c) => c.classList.remove("on"));
        doc.classList.toggle("focus", on);
        $$("mark.m", doc).forEach((mk) => mk.classList.toggle("on", on && mk.dataset.n === n));
        if (on) {
          card.classList.add("on");
          const first = $(`mark.m[data-n="${n}"]`, doc);
          if (first) { first.scrollIntoView({ behavior: "smooth", block: "center" }); flash(first); }
        }
      });
      $$(".cite-tabs button[data-style]", card).forEach((b) => b.addEventListener("click", () => {
        $$(".cite-tabs button[data-style]", card).forEach((x) => x.classList.toggle("active", x === b));
        const s = byN[card.dataset.n];
        $(".cite-text", card).innerHTML = s.citations[b.dataset.style].html;
        $(".cite-text", card).dataset.style = b.dataset.style;
      }));
      const copy = $(".copy", card);
      if (copy) copy.addEventListener("click", () => {
        const s = byN[card.dataset.n];
        const style = $(".cite-text", card).dataset.style || "apa";
        navigator.clipboard.writeText(s.citations[style].text).then(() => toast(`${style.toUpperCase()} citation copied`));
      });
    });

    $$("mark.m", doc).forEach((mk) => {
      mk.addEventListener("mouseenter", () => {
        const m = S.matches[+mk.dataset.i], s = byN[m.source];
        showTip(mk, `<div class="t-head"><span class="badge" style="--c:${srcColor(s.n)}">${s.n}</span>${esc(s.title)}</div>
          <div class="muted" style="font-size:12px;margin-bottom:6px">${m.type === "paraphrase" ? `Paraphrase · ${Math.round(m.score * 100)}% semantic similarity` : `Identical text · ${m.words} words`} · ${esc(s.site)}</div>
          ${m.source_text ? `<div class="t-src">“${esc(m.source_text)}”</div>` : ""}`);
      });
      mk.addEventListener("mouseleave", hideTip);
      mk.addEventListener("click", () => {
        const card = $(`.src[data-n="${mk.dataset.n}"]`, side);
        if (card) { card.scrollIntoView({ behavior: "smooth", block: "nearest" }); flash(card); }
      });
    });
  }

  function sourceCard(s) {
    const kindLabel = { web: "Internet", scholarly: "Publication", repository: "Repository" }[s.kind] || s.kind;
    const link = s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a>` : esc(s.title);
    const words = [s.exact_words ? `${s.exact_words} identical` : "", s.paraphrase_words ? `${s.paraphrase_words} paraphrased` : ""].filter(Boolean).join(" · ");
    const cite = s.citations ? `<div class="cite"><div class="cite-tabs">
        <button type="button" class="active" data-style="apa">APA 7</button><button type="button" data-style="mla">MLA 9</button>
        <button type="button" class="copy">Copy</button></div>
        <div class="cite-text" data-style="apa">${s.citations.apa.html}</div></div>` : "";
    const ex = s.excerpts.map((e) => `<div class="excerpt"><div class="lbl">Your text</div><p>${esc(current.result.text.slice(e.start, e.end))}</p>
        ${e.source_text ? `<div class="lbl">Source (${e.type === "paraphrase" ? "paraphrase" : "identical"})</div><p>${esc(e.source_text)}</p>` : ""}</div>`).join("");
    return `<div class="src" data-n="${s.n}" style="--c:${srcColor(s.n)}">
      <div class="src-top"><span class="badge" style="--c:${srcColor(s.n)}">${s.n}</span>
        <div class="src-main"><div class="src-title">${link}</div>
          <div class="src-site"><span class="kind">${kindLabel}</span>${esc(s.site)}${s.snippet_only ? ` <span title="Page could not be downloaded; matched against the search snippet">· snippet</span>` : ""}</div></div>
        <div class="src-pct">${s.percent < 1 ? "<1" : s.percent}%</div></div>
      <div class="src-bar"><div style="width:${Math.min(100, s.percent * 2)}%"></div></div>
      <div class="src-words">${words} words</div>
      <details><summary>Citation &amp; matched text</summary>${cite}${ex}</details>
    </div>`;
  }

  // ---------- AI
  function renderAI(R) {
    const A = R.ai;
    const doc = $("#doc-ai"), side = $("#side-ai");
    if (!A.available) {
      doc.innerHTML = annotate(R.text, exclusionRanges(R).filter((r) => r.open.includes("bib")));
      side.innerHTML = `<h4>AI writing</h4><div class="disclaimer">${esc(A.reason)}</div>`;
      return;
    }
    const marks = A.sentences.filter((s) => s.label !== "human").map((s) => ({
      start: s.start, end: s.end, open: `<mark class="ai ${s.label}" data-p="${s.prob}">`, close: "</mark>",
    }));
    const bib = R.bibliography_start != null ? [{ start: R.bibliography_start, end: R.text.length,
      open: `<span class="bib-label">Bibliography — not analysed</span><span class="excluded">`, close: "</span>" }] : [];
    doc.innerHTML = annotate(R.text, [...marks, ...bib]);
    $$("mark.ai", doc).forEach((mk) => {
      mk.addEventListener("mouseenter", () => showTip(mk, `<div class="t-head">${mk.classList.contains("high") ? "Likely AI-generated" : "Possibly AI-generated"}</div>
        <div class="muted">Model probability: <b>${Math.round(mk.dataset.p * 100)}%</b></div>`));
      mk.addEventListener("mouseleave", hideTip);
    });

    const n = A.sentences.length || 1, c = A.counts;
    const M = A.metrics;
    let html = `<h4>AI writing overview</h4>`;
    for (const w of A.warnings || []) html += `<div class="warn">${esc(w)}</div>`;
    if (A.low_confidence) html += `<div class="warn">Scores under 20% have a higher false-positive rate and are shown with an asterisk (as Turnitin does).</div>`;
    html += `<div class="metric-grid">
        <div class="metric"><div class="k">AI-like text</div><div class="v" style="color:var(--ai)">${A.score}%</div><div class="d">share of words in flagged sentences</div></div>
        <div class="metric"><div class="k">Avg. probability</div><div class="v">${A.mean_probability}%</div><div class="d">word-weighted model output</div></div>
        ${M ? `<div class="metric"><div class="k">Perplexity</div><div class="v">${M.perplexity}</div><div class="d">GPT-2; lower = more predictable</div></div>
        <div class="metric"><div class="k">Burstiness</div><div class="v">${M.burstiness}</div><div class="d">sentence variation; humans vary more</div></div>` : ""}
      </div>
      <div class="legend"><span><i style="background:var(--ai-high)"></i>Likely AI (≥85%)</span><span><i style="background:var(--ai-mid)"></i>Possibly AI (65–85%)</span></div>
      <div class="dist" title="Sentence breakdown">
        <div style="width:${(100 * c.high) / n}%;background:var(--ai)"></div>
        <div style="width:${(100 * c.medium) / n}%;background:color-mix(in srgb, var(--ai) 45%, transparent)"></div></div>
      <div class="src-words" style="margin-bottom:14px">${c.high} likely · ${c.medium} possible · ${c.human} human-like sentences</div>`;
    const sp = A.stock_phrases;
    if (sp && sp.top.length) {
      html += `<h4 style="margin-top:6px">Chatbot-style phrasing</h4>
        <div class="src-words">${sp.per_1000_words} per 1,000 words (a weak signal on its own)</div>
        <div class="chips">${sp.top.map((p) => `<span class="chip">${esc(p.phrase)} <b>×${p.count}</b></span>`).join("")}</div>`;
    }
    html += `<div class="disclaimer"><b>How to read this.</b> Detector: <code>${esc(A.model)}</code>, scored over ${A.passages} overlapping passages.
      AI detection is probabilistic and can be wrong, especially for non-native English, formulaic writing, heavily edited text and short documents.
      Don't treat it as proof on its own: use it to start a conversation.</div>`;
    side.innerHTML = html;
  }

  // ---------- tooltip & helpers
  const tip = $("#tip");
  function showTip(el, html) {
    tip.innerHTML = html;
    tip.classList.add("show");
    const r = el.getClientRects()[0] || el.getBoundingClientRect();
    const tw = Math.min(360, window.innerWidth - 24);
    let left = Math.max(12, Math.min(r.left, window.innerWidth - tw - 12));
    let top = r.bottom + 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
    const th = tip.offsetHeight;
    if (top + th > window.innerHeight - 8) tip.style.top = `${Math.max(8, r.top - th - 8)}px`;
  }
  function hideTip() { tip.classList.remove("show"); }
  window.addEventListener("scroll", hideTip, { passive: true });
  function flash(el) { el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1200); }

  // ---------- export
  $("#btn-print").addEventListener("click", () => window.print());
  window.addEventListener("beforeprint", () => { $$("#view-report details").forEach((d) => (d.open = true)); });
  $("#btn-json").addEventListener("click", () => {
    if (!current) return;
    const data = { ...current.result, scan_id: current.id, created_at: current.created_at };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${current.result.filename.replace(/\.[^.]+$/, "")}-origincheck.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });

  loadHealth();
  route();
})();
