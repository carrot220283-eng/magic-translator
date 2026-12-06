/* magic-translator UI logic (vanilla JS, no build step) */
"use strict";
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let S = { books: [], stages: {}, catalog: [], jobs: [], projects: [], deliver: [] };
let selBook = null, selInfo = null, activeJobId = null, jobDetails = {};
let pv = null;
// Persist log <details> open-state + scroll across the 2s/4s polling re-renders,
// otherwise opening the log gets wiped (auto-closed) by the next renderJobCard.
let logOpen = {}, logScroll = {};

const STAGE_DESC = {
  glossary: "一次性术语表裁决（冻结全书）",
  transcribe: "看图转写英文（逐页）",
  translate: "英→中（逐页，编号协议）",
  repair_vision: "转写返修（看图）",
  repair_text: "翻译返修（强模型）",
  audit: "抽检审计（文本+版式）",
  extract_code: "（预留）复杂书抽取代码生成",
};
const STEPS = {
  dual: [["transcribe", "转写"], ["glossary", "术语表"], ["translate", "翻译"], ["gate", "质量门"], ["audit", "抽检审计"], ["build", "构建+QA"], ["deliver", "交付"]],
  book: [["extract", "抽取"], ["glossary", "术语表"], ["translate", "翻译"], ["gate", "质量门"], ["audit", "抽检审计"], ["build", "构建+QA"], ["deliver", "交付"]],
};
const STATUS_CN = { running: "进行中", queued: "排队中", cancelled: "已取消", ok: "完成", blocked: "受阻", qa_fail: "QA未过", stopped: "已停止", interrupted: "已中断", error: "出错", done: "已完成", partial: "进行中", idle: "未开始" };

async function api(path, opts) {
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch (e) { /* non-json */ }
  if (!r.ok) throw new Error((data && data.error) || ("HTTP " + r.status));
  return data;
}
function toast(msg, kind) {
  const t = document.createElement("div");
  t.className = "toast " + (kind || "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), 4200);
}

/* ---------------- state ---------------- */
async function loadState() {
  try {
    S = await api("/api/state");
    $("#health").classList.remove("down");
    renderBooks(); renderRoutes(); renderNight(); renderPricing(); renderHistory(); renderJobArea();
    if (!activeJobId) {
      const run = S.jobs.find((j) => j.status === "running");
      if (run) activeJobId = run.id;
    }
  } catch (e) { $("#health").classList.add("down"); }
}
async function refreshActiveJob() {
  // Poll full detail (log / model calls / cost) for EVERY running job, plus the
  // user-focused card, plus any card whose cached detail disagrees with state.
  const ids = new Set(S.jobs.filter((j) => j.status === "running" || j.status === "stopping").map((j) => j.id));
  if (activeJobId) ids.add(activeJobId);
  S.jobs.forEach((j) => { const d = jobDetails[j.id]; if (d && d.status !== j.status) ids.add(j.id); });
  for (const id of ids) {
    try {
      const d = await api("/api/job?id=" + encodeURIComponent(id));
      jobDetails[id] = d;
      renderJobCard(d);
    } catch (e) { delete jobDetails[id]; }
  }
}

/* ---------------- books ---------------- */
function renderBooks() {
  const ul = $("#bookList");
  ul.innerHTML = S.books.map((b) =>
    `<li data-name="${esc(b.name)}" class="${b.name === selBook ? "sel" : ""}">
      <div class="bn">${esc(b.name)}</div>
      <div class="bm"><span>${b.size_mb} MB</span>${b.cls ? `<span>类型 ${esc(b.cls)}${b.pages ? " · " + b.pages + "页" : ""}</span>` : ""}</div>
    </li>`).join("") || `<li class="muted">书架为空，先拖入 PDF</li>`;
  $$("#bookList li[data-name]").forEach((li) =>
    li.addEventListener("click", () => selectBook(li.dataset.name)));
}
async function selectBook(name) {
  selBook = name; selInfo = null;
  renderBooks();
  $("#emptyDesk").classList.add("hidden");
  $("#bookPanel").classList.remove("hidden");
  $("#bpName").textContent = name;
  $("#bpBadge").textContent = "判型中…";
  $("#bpBadge").className = "badge";
  $("#bpDesc").textContent = "";
  $("#bpHint").textContent = "";
  $("#optTitleCn").value = "";
  try {
    selInfo = await api("/api/classify", { method: "POST", body: JSON.stringify({ name }) });
    const cls = selInfo.cls;
    $("#bpBadge").textContent = "类型 " + cls + " · " + selInfo.pages + " 页";
    $("#bpBadge").className = "badge " + cls;
    $("#bpDesc").textContent = cls === "A"
      ? "矢量文字书 → 推荐路线：抽取文字后 A4 重排中文版（可编辑文本层）。"
      : cls === "B"
      ? "扫描书（带旧 OCR 文字层，不可信）→ 推荐路线：看图重新转写，左译文/右原页对照版。"
      : "纯图像书 → 推荐路线：看图转写，左译文/右原页对照版 + 原文转写 txt。";
    $("#optRoute").value = "auto";
    const running = S.jobs.find((j) => j.status === "running" && j.book === name);
    if (running) { activeJobId = running.id; refreshActiveJob(); }
  } catch (e) {
    $("#bpBadge").textContent = "判型失败";
    $("#bpDesc").textContent = String(e.message || e);
  }
}

/* ---------------- start / jobs ---------------- */
async function startRun(override) {
  if (!selBook) return toast("先选一本书", "err");
  const sample = $("#optSample").checked;
  const body = Object.assign({
    name: selBook,
    route: $("#optRoute").value,
    titleCn: $("#optTitleCn").value.trim(),
    titleEn: $("#optTitleEn").value.trim(),
    author: $("#optAuthor").value.trim(),
    workers: parseInt($("#optWorkers").value || "4", 10),
    force: $("#optForce").checked,
    limit: sample ? parseInt($("#optLimit").value || "8", 10) : null,
  }, override || {});
  if (!body.titleCn) {
    body.titleCn = selBook.replace(/\.pdf$/i, "").replace(/[_-]+/g, " ");
  }
  try {
    $("#btnStart").disabled = true;
    const j = await api("/api/start", { method: "POST", body: JSON.stringify(body) });
    activeJobId = j.id; delete jobDetails[j.id];
    toast(body.limit ? `样张任务已启动（前 ${body.limit} 页）` : "全量任务已启动", "ok");
    await loadState(); await refreshActiveJob();
  } catch (e) { toast("启动失败：" + e.message, "err"); }
  finally { $("#btnStart").disabled = false; }
}

function stageIndex(steps, stage) {
  if (!stage || stage === "classify") return -1;
  let s = stage;
  if (/repair|fix/.test(s)) s = "audit";
  const i = steps.findIndex((x) => x[0] === s);
  return i;
}
function renderJobArea() {
  const area = $("#jobArea");
  // Live jobs (running / queued) must NEVER be cut off by a card cap: show them
  // all first (running, then queue order), followed by a few recent finished.
  const rank = (j) => (j.status === "running" || j.status === "stopping") ? 0 : j.status === "queued" ? 1 : 2;
  const ordered = S.jobs.slice().sort((a, b) => {
    const r = rank(a) - rank(b);
    if (r) return r;
    if (rank(a) === 1) return (a.queued_at || 0) - (b.queued_at || 0);
    return String(b.started || "").localeCompare(String(a.started || ""));
  });
  const jobs = ordered.filter((j) => rank(j) < 2)
    .concat(ordered.filter((j) => rank(j) === 2).slice(0, 4));
  if (!jobs.length) { area.innerHTML = ""; return; }
  area.innerHTML = jobs.map((j) => `<div id="job-${j.id}" class="card jobcard ${j.status}"></div>`).join("");
  jobs.forEach((j) => {
    const el = $("#job-" + j.id);
    if (jobDetails[j.id]) renderJobCard(jobDetails[j.id], el);
    else renderJobCard(j, el, true);
  });
}
function renderJobCard(d, el, lite) {
  el = el || $("#job-" + d.id);
  if (!el) return;
  if (d.status === "queued") {
    el.className = "card jobcard queued";
    el.innerHTML = `
      <div class="card-head">
        <h2>${esc(d.titleCn || d.book)} ${d.limit ? `<span class="muted">· 样张 ${d.limit} 页</span>` : ""}</h2>
        <span class="badge queued">排队中</span>
      </div>
      <div class="muted">${esc(d.book)} · 路线 ${d.route === "book" ? "A4 重排" : "左右对照"} · 等待上一本结束后自动开始（逐本串行，避免撞限流）</div>
      <div class="jobactions"><button data-act="stop">取消排队</button></div>`;
    el.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => jobAction(b.dataset.act, d, b)));
    return;
  }
  const route = d.route === "book" ? "book" : "dual";
  const steps = STEPS[route];
  const finished = ["ok", "blocked", "qa_fail", "stopped", "interrupted", "error"].includes(d.status);
  let idx = stageIndex(steps, d.stage);
  if (d.status === "ok") idx = steps.length;
  const stepper = steps.map((s, i) => {
    const cls = finished && d.status === "ok" ? "done" : i < idx ? "done" : i === idx && !finished ? "now" : "";
    return `<span class="step ${cls}">${s[1]}</span>`;
  }).join("");
  const pct = d.status === "ok" ? 100 : d.total ? Math.round((d.done / d.total) * 100) : (idx >= 0 ? Math.round(((idx + 0.5) / steps.length) * 100) : 3);
  const proj = d.project || {};
  const total = proj.total || proj.pages || d.total || 0;
  let dots = "";
  if (total && total <= 240) {
    const tr = proj.trans || 0, sr = proj.src || 0;
    for (let i = 0; i < total; i++) dots += `<i class="${i < tr ? "trans" : i < sr ? "src" : ""}" title="第${i + 1}页"></i>`;
  }
  const usage = d.usage ? d.usage.tot : (d.result && d.result.tokens) || null;
  const cur = (d.usage && d.usage.currency) || S.currency || "¥";
  const costHtml = (d.usage && d.usage.cost != null)
    ? `<span class="u cost">成本 ${cur}${d.usage.cost.toFixed(2)}</span>` +
      (d.usage.per100 != null ? `<span class="u cost">${cur}${d.usage.per100.toFixed(2)}/100页</span>` : "") +
      (d.usage.est_full != null ? `<span class="u est" title="按已完成页的每页均价推算整本">预估整本 ${cur}${d.usage.est_full.toFixed(2)}</span>` : "") +
      (d.usage.est_remaining != null && d.usage.est_remaining > 0.005 ? `<span class="u est" title="按当前每页均价推算剩余页">剩余约 ${cur}${d.usage.est_remaining.toFixed(2)}</span>` : "")
    : "";
  const usageHtml = usage ? `<div class="usage">
      <span class="u">调用 ${usage.calls}</span>
      <span class="u">输入 ${(usage.prompt / 1000).toFixed(1)}k tok</span>
      <span class="u">输出 ${(usage.completion / 1000).toFixed(1)}k tok</span>
      ${costHtml}
      ${d.usage ? Object.keys(d.usage.per).slice(0, 6).map((k) => `<span class="u">${esc(k)} ×${d.usage.per[k].calls}</span>`).join("") : ""}
    </div>` : "";
  let banner = "";
  const dl = d.delivered ? `<button data-act="dl" data-file="${esc(d.delivered.split(/[\\/]/).pop())}">下载成品</button>` : "";
  if (d.status === "ok" && d.limit) {
    banner = `<div class="banner ok"><strong>样张完成（前 ${d.limit} 页）。</strong>请先预览验收口径，满意后一键继续全量（自动续跑，不重复计费）。
      <div class="jobactions"><button data-act="preview">预览样张</button>
      <button class="primary" data-act="full">继续全量翻译</button>${dl}</div></div>`;
  } else if (d.status === "ok") {
    banner = `<div class="banner ok"><strong>翻译完成，QA 通过。</strong><div class="jobactions"><button data-act="preview">对照预览</button><button data-act="final">成品预览</button>${dl}</div></div>`;
  } else if (d.status === "blocked" || d.status === "qa_fail") {
    banner = `<div class="banner bad"><strong>${d.status === "blocked" ? "质量门受阻，已停止构建（绝不带病交付）。" : "QA 未通过，已停止交付。"}</strong>查看报告定位问题页，修复后重试。
      <div class="jobactions"><button data-act="report">查看报告</button><button data-act="retry">重试续跑</button></div></div>`;
  } else if (d.status === "stopped" || d.status === "interrupted") {
    banner = `<div class="banner warn">任务已中断，进度已保存。<div class="jobactions"><button data-act="retry">继续续跑</button></div></div>`;
  } else if (d.status === "error") {
    banner = `<div class="banner bad">任务出错，详见日志。<div class="jobactions"><button data-act="retry">重试</button></div></div>`;
  } else if (d.status === "cancelled") {
    banner = `<div class="banner warn">已取消排队，未开始翻译。<div class="jobactions"><button data-act="retry">重新加入</button></div></div>`;
  }
  const actions = `<div class="jobactions">
      ${d.status === "running" ? `<button data-act="stop">停止</button>` : ""}
      <button data-act="preview">对照预览</button>
      <button data-act="report">报告</button>
      ${d.delivered ? `<button data-act="final">成品预览</button>` : ""}
      ${d.status !== "running" ? `<button class="danger" data-act="del">删除</button>` : ""}
    </div>`;
  const log = !lite && d.log ? `<details class="logbox"><summary>运行日志（${d.log_total || d.log.length} 行）</summary><pre class="log">${esc(d.log.join("\n"))}</pre></details>` : "";
  el.className = "card jobcard " + d.status;
  el.innerHTML = `
    <div class="card-head">
      <h2>${esc(d.titleCn || d.book)} ${d.limit ? `<span class="muted">· 样张 ${d.limit} 页</span>` : ""}</h2>
      <span class="badge ${d.status}">${STATUS_CN[d.status] || d.status}</span>
    </div>
    <div class="muted">${esc(d.book)} · 路线 ${route === "book" ? "A4 重排" : "左右对照"} · ${esc(d.started || "")}${d.ended ? " → " + esc(d.ended) : ""}</div>
    <div class="stepper">${stepper}</div>
    <div class="progress ${d.status === "ok" ? "ok" : ""}"><div style="width:${pct}%"></div></div>
    ${dots ? `<div class="pagedots">${dots}</div>` : ""}
    ${usageHtml}${banner}${actions}${log}`;
  el.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => jobAction(b.dataset.act, d, b)));
  const det = el.querySelector(".logbox");
  if (det) {
    det.open = !!logOpen[d.id];
    det.addEventListener("toggle", () => { logOpen[d.id] = det.open; });
    const lg = det.querySelector(".log");
    if (lg) {
      lg.addEventListener("scroll", () => { logScroll[d.id] = lg.scrollTop; });
      if (det.open) lg.scrollTop = (d.status === "running") ? lg.scrollHeight : (logScroll[d.id] || 0);
    }
  }
}
async function deleteProject(proj, msg) {
  if (!confirm(msg || `删除工程「${proj}」及其全部工作文件？此操作不可撤销。`)) return;
  try {
    const r = await api("/api/delete", { method: "POST", body: JSON.stringify({ proj }) });
    toast("已删除：" + (r.removed || []).join(", "), "ok");
    await loadState();
  } catch (e) { toast(e.message, "err"); }
}
async function jobAction(act, d, btn) {
  try {
    if (act === "stop") { await api("/api/stop", { method: "POST", body: JSON.stringify({ id: d.id }) }); toast("已请求停止"); }
    else if (act === "preview") openPreview(d.proj, d.book);
    else if (act === "report") openReport(d.proj);
    else if (act === "final") openFinal(d.delivered ? d.delivered.split(/[\\/]/).pop() : null);
    else if (act === "dl") { location.href = "/api/file?name=" + encodeURIComponent(btn.dataset.file); }
    else if (act === "full") {
      selBook = d.book;
      await startRun({ name: d.book, route: d.route, titleCn: d.titleCn || "", limit: null, force: false });
    } else if (act === "retry") {
      selBook = d.book;
      await startRun({ name: d.book, route: d.route, titleCn: d.titleCn || "", limit: d.limit, force: false });
    } else if (act === "del") {
      await deleteProject(d.proj, `删除工程「${d.titleCn || d.book}」？将移除其转写/译文/日志等全部工作文件（不影响书架 PDF 与已交付成品）。`);
    }
  } catch (e) { toast(e.message, "err"); }
}

/* ---------------- preview ---------------- */
function openPreview(proj, book) {
  const p = S.projects.find((x) => x.name === proj) || {};
  pv = { proj, book, n: 1, total: p.total || p.pages || p.src || 1, route: p.route || "dual", tab: "pair", k: 0, file: null, fpages: 0 };
  $("#previewModal").classList.remove("hidden");
  $("#pvTitle").textContent = "预览 · " + proj;
  setPvTab("pair");
  loadPvPage();
}
function setPvTab(t) {
  pv.tab = t;
  $$(".pv-tab").forEach((b) => b.classList.toggle("active", b.dataset.pv === t));
  $("#pvPair").classList.toggle("hidden", t !== "pair");
  $("#pvFinal").classList.toggle("hidden", t !== "final");
  if (t === "final") initFinal();
}
async function loadPvPage() {
  $("#pvPageLabel").textContent = `第 ${pv.n} / ${pv.total} 页`;
  $("#pvImg").src = `/api/img?which=src&proj=${encodeURIComponent(pv.proj)}&n=${pv.n}&book=${encodeURIComponent(pv.book || "")}`;
  $("#pvTrans").innerHTML = "<p class='muted'>加载中…</p>";
  try {
    const d = await api(`/api/page?proj=${encodeURIComponent(pv.proj)}&n=${pv.n}`);
    $("#pvTrans").innerHTML = d.trans.length ? d.trans.map(renderLine).join("") : "<p class='muted'>本页尚未翻译</p>";
  } catch (e) { $("#pvTrans").innerHTML = `<p class='muted'>${esc(e.message)}</p>`; }
}
function renderLine(ln) {
  const s = String(ln);
  if (s.startsWith("## ")) return `<div class="ln h-chapter">${esc(s.slice(3))}</div>`;
  if (s.startsWith("# ")) return `<div class="ln h-section">${esc(s.slice(2))}</div>`;
  if (s.startsWith("[NOTE]")) return `<div class="ln note">${esc(s)}</div>`;
  if (s.startsWith("[FACSIMILE]")) return `<div class="ln note">〔影印件，不翻译〕</div>`;
  if (s.startsWith("[?]")) return `<div class="ln unk">${esc(s)}</div>`;
  const m = s.match(/^\[([A-Za-z0-9_]+)\]\s*(.*)$/);
  if (m) return `<div class="ln"><span class="idtag">${esc(m[1])}</span>${esc(m[2])}</div>`;
  return `<div class="ln">${esc(s)}</div>`;
}
async function initFinal() {
  const pdfs = S.deliver.filter((f) => f.name.toLowerCase().endsWith(".pdf"));
  const sel = $("#pfFile");
  sel.innerHTML = pdfs.map((f) => `<option value="${esc(f.name)}">${esc(f.name)}</option>`).join("");
  if (pv.file && pdfs.some((f) => f.name === pv.file)) sel.value = pv.file;
  else if (pdfs.length) pv.file = pdfs[0].name;
  if (!pv.file) { $("#pfLabel").textContent = "暂无成品"; $("#pfImg").removeAttribute("src"); return; }
  sel.onchange = () => { pv.file = sel.value; pv.k = 0; loadFinalPages(); };
  await loadFinalPages();
}
async function loadFinalPages() {
  try {
    const info = await api("/api/pdfinfo?file=" + encodeURIComponent(pv.file));
    pv.fpages = info.pages; pv.k = Math.min(pv.k, pv.fpages - 1);
    $("#pfLabel").textContent = `成品 ${pv.k + 1} / ${pv.fpages}`;
    $("#pfImg").src = `/api/img?which=final&file=${encodeURIComponent(pv.file)}&k=${pv.k}`;
  } catch (e) { toast(e.message, "err"); }
}
function openFinal(file) {
  if (!pv) { const p = S.projects[0]; pv = { proj: p ? p.name : "", book: "", n: 1, total: 1, route: "dual", tab: "final", k: 0, file: null, fpages: 0 }; }
  pv.file = file || pv.file;
  $("#previewModal").classList.remove("hidden");
  $("#pvTitle").textContent = "成品预览";
  setPvTab("final");
}
async function openReport(proj) {
  try {
    const d = await api("/api/report?proj=" + encodeURIComponent(proj));
    $("#rpTitle").textContent = (d.name || "报告") + " · " + proj;
    $("#rpText").textContent = d.text || "（暂无报告）";
    $("#reportModal").classList.remove("hidden");
  } catch (e) { toast(e.message, "err"); }
}

/* ---------------- models tab ---------------- */
function renderRoutes() {
  const tb = $("#routeRows");
  if (!tb) return;
  const cat = S.catalog;
  $("#catInfo").textContent = cat.length ? `目录 ${cat.length} 个模型` : "目录未加载";
  tb.innerHTML = Object.keys(S.stages).map((s) => {
    const st = S.stages[s];
    const opts = (cat.length ? cat : [st.model]).map((m) =>
      `<option value="${esc(m)}" ${m === st.model ? "selected" : ""}>${esc(m)}</option>`).join("");
    const chain = st.chain.map((c) => `<span class="chip ${c.ok ? "ok" : "miss"}">${esc(c.model)}</span>`).join("→ ");
    return `<tr><td>${esc(s)}</td><td class="desc">${esc(STAGE_DESC[s] || "")}</td>
      <td><select data-stage="${esc(s)}">${opts}</select></td><td>${chain}</td></tr>`;
  }).join("");
  $$("#routeRows select").forEach((sel) => sel.addEventListener("change", async () => {
    try {
      await api("/api/stage", { method: "POST", body: JSON.stringify({ stage: sel.dataset.stage, model: sel.value }) });
      toast(`${sel.dataset.stage} → ${sel.value}（已写入 config.json）`, "ok");
      loadState();
    } catch (e) { toast(e.message, "err"); loadState(); }
  }));
}

/* ---------------- pricing editor ---------------- */
function priceRow(m, v) {
  return `<tr data-model="${esc(m)}">
    <td><input class="pm" value="${esc(m)}" placeholder="模型名"></td>
    <td><input class="pi" type="number" step="0.01" min="0" value="${v ? v[0] : 0}"></td>
    <td><input class="po" type="number" step="0.01" min="0" value="${v ? v[1] : 0}"></td>
    <td><button class="danger pr-del">移除</button></td>
  </tr>`;
}
/* ---------------- night / off-peak model switch ---------------- */
function renderNight() {
  const n = S.night;
  if (!n) return;
  const box = $("#nightOn");
  if (box && document.activeElement !== box) box.checked = !!n.enabled;
  const info = $("#nightInfo");
  if (info) {
    const rows = (n.providers || []).map((p) => {
      const r = p.rule || {};
      const desc = r.type === "weekday_peak"
        ? "高峰 周一至周五 " + (r.peak_hours || []).map((h) => h[0] + "–" + h[1]).join("、") + "，其余（含周末/节假日）半价"
        : "高峰 " + (r.start === "00:00" && r.end === "00:00" ? "无" : "每天 " + r.end + "–" + r.start) + "，闲时 " + r.start + "–" + r.end + " 半价";
      return '<div class="nrow"><span class="nprov">' + esc(p.provider) + "</span>"
        + '<span class="chip ' + (p.offpeak_now ? "ok" : "miss") + '">'
        + (p.offpeak_now ? "此刻半价" : "此刻高峰") + "</span>"
        + '<span class="muted">' + esc(desc) + "</span></div>";
    }).join("");
    const act = Object.keys(n.active || {}).map((s) =>
      '<div class="nrow"><span class="nprov">' + esc(s) + '</span><span class="chip ok">已切换</span>'
      + '<span class="muted">' + esc(n.active[s].provider + " / " + n.active[s].model) + "</span></div>").join("");
    info.innerHTML = '<div class="muted nnow">现在 ' + esc((n.now || "").replace("T", " ").slice(0, 16))
      + "（" + esc(n.weekday || "") + "）" + (n.enabled ? "" : " · 开关未启用") + "</div>"
      + rows + (act ? '<div class="nsep"></div>' + act : "");
  }
  const provSel = $("#nightProvider");
  if (provSel && !provSel.options.length) {
    provSel.innerHTML = (n.providers || []).map((p) =>
      '<option value="' + esc(p.provider) + '">' + esc(p.provider) + "</option>").join("");
  }
  const st = ((n.config || {}).stages || {}).translate || {};
  const mIn = $("#nightModel"), pSel = $("#nightProvider");
  if (mIn && document.activeElement !== mIn && st.model) mIn.value = st.model;
  if (pSel && document.activeElement !== pSel && st.provider) pSel.value = st.provider;
  const dl = $("#nightModelList");
  if (dl) {
    const names = new Set(S.catalog || []);
    names.add("deepseek-flash");
    dl.innerHTML = Array.from(names).map((m) => '<option value="' + esc(m) + '">').join("");
  }
}

function renderPricing() {
  const tb = $("#pricingRows");
  if (!tb) return;
  const pricing = S.pricing || {};
  tb.innerHTML = Object.keys(pricing).map((m) => priceRow(m, pricing[m])).join("");
  tb.querySelectorAll(".pr-del").forEach((b) => b.addEventListener("click", () => b.closest("tr").remove()));
}
function collectPricing() {
  const out = {};
  $$("#pricingRows tr").forEach((tr) => {
    const m = tr.querySelector(".pm").value.trim();
    if (!m) return;
    out[m] = [parseFloat(tr.querySelector(".pi").value) || 0, parseFloat(tr.querySelector(".po").value) || 0];
  });
  return out;
}

/* ---------------- history tab ---------------- */
function renderHistory() {
  const grid = $("#projList");
  grid.innerHTML = S.projects.map((p) => `<div class="projcard">
      <h4>${esc(p.name)} <span class="badge ${p.status}">${STATUS_CN[p.status] || p.status}</span></h4>
      <div class="meta">${p.route === "book" ? "A4 重排" : "左右对照"} · 转写 ${p.src} / 翻译 ${p.trans}${p.total ? " / " + p.total + " 页" : ""}</div>
      <div class="meta">tokens：${((p.tokens.prompt || 0) / 1000).toFixed(1)}k in / ${((p.tokens.completion || 0) / 1000).toFixed(1)}k out${p.cost != null ? ` · <span class="cost">成本 ${p.currency || "¥"}${p.cost.toFixed(2)}${p.per100 != null ? `（${p.currency || "¥"}${p.per100.toFixed(2)}/100页）` : ""}</span>` : ""}${p.est_full != null && p.status !== "done" ? ` · <span class="est">预估整本 ${p.currency || "¥"}${p.est_full.toFixed(2)}</span>` : ""}</div>
      <div class="meta">${p.models.map((m) => `<span class="chip">${esc(m)}</span>`).join("")}</div>
      <div class="jobactions">
        <button data-pv="${esc(p.name)}">预览</button>
        <button data-rp="${esc(p.name)}">报告</button>
        <button data-go="${esc(p.name)}">续跑</button>
        <button class="danger" data-del="${esc(p.name)}">删除</button>
      </div>
    </div>`).join("") || "<p class='muted'>暂无工程</p>";
  grid.querySelectorAll("[data-pv]").forEach((b) => b.addEventListener("click", () => {
    const p = S.projects.find((x) => x.name === b.dataset.pv);
    openPreview(b.dataset.pv, p ? p.name + ".pdf" : "");
  }));
  grid.querySelectorAll("[data-rp]").forEach((b) => b.addEventListener("click", () => openReport(b.dataset.rp)));
  grid.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", () => deleteProject(b.dataset.del)));
  grid.querySelectorAll("[data-go]").forEach((b) => b.addEventListener("click", () => {
    switchTab("work");
    const book = S.books.find((x) => x.name.replace(/\.pdf$/i, "") === b.dataset.go);
    if (book) selectBook(book.name);
    else toast("书架上没有对应 PDF：" + b.dataset.go + ".pdf", "err");
  }));
  $("#deliverList").innerHTML = S.deliver.map((f) => `<li>
      <span class="fn">${esc(f.name)}</span>
      <span class="muted">${f.size_mb} MB · ${esc(f.mtime)}</span>
      ${f.name.toLowerCase().endsWith(".pdf") ? `<a href="#" data-fin="${esc(f.name)}">预览</a>` : ""}
      <a href="/api/file?name=${encodeURIComponent(f.name)}" download>下载</a>
      <a href="#" class="danger" data-delf="${esc(f.name)}">删除</a>
    </li>`).join("") || "<li class='muted'>暂无成品</li>";
  $$("#deliverList [data-fin]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); openFinal(a.dataset.fin); }));
  $$("#deliverList [data-delf]").forEach((a) => a.addEventListener("click", async (e) => {
    e.preventDefault();
    if (!confirm(`删除成品文件「${a.dataset.delf}」？此操作不可撤销。`)) return;
    try {
      await api("/api/delfile", { method: "POST", body: JSON.stringify({ name: a.dataset.delf }) });
      toast("已删除：" + a.dataset.delf, "ok");
      await loadState();
    } catch (err) { toast(err.message, "err"); }
  }));
}

/* ---------------- upload ---------------- */
async function upload(file) {
  if (!file) return;
  if (!/\.pdf$/i.test(file.name)) return toast("只接受 PDF 文件", "err");
  const mb = file.size / 1048576;
  toast(`上传中：${file.name}（${mb.toFixed(1)} MB）…`);
  try {
    const r = await fetch("/api/upload?name=" + encodeURIComponent(file.name), { method: "PUT", body: file });
    let d = {};
    try { d = await r.json(); } catch (_) { /* non-JSON error body */ }
    if (!r.ok) throw new Error(d.error || `服务器返回 ${r.status}`);
    toast("已上传：" + d.name, "ok");
    await loadState();
    selectBook(d.name);
  } catch (e) {
    const msg = (e && e.message) || String(e);
    const hint = /Failed to fetch|NetworkError|load failed/i.test(msg)
      ? "（连接中断：文件可能过大或网络不稳，请重试）" : "";
    toast("上传失败：" + msg + hint, "err");
  }
}

/* ---------------- tabs & wiring ---------------- */
function switchTab(name) {
  $$(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tabpane").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
}
$$(".tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
$$(".pv-tab").forEach((b) => b.addEventListener("click", () => setPvTab(b.dataset.pv)));
$$(".close").forEach((b) => b.addEventListener("click", () => $("#" + b.dataset.close).classList.add("hidden")));
$$(".modal").forEach((m) => m.addEventListener("click", (e) => { if (e.target === m) m.classList.add("hidden"); }));
$("#pvPrev").addEventListener("click", () => { if (pv.n > 1) { pv.n--; loadPvPage(); } });
$("#pvNext").addEventListener("click", () => { if (pv.n < pv.total) { pv.n++; loadPvPage(); } });
$("#pfPrev").addEventListener("click", () => { if (pv.k > 0) { pv.k--; loadFinalPages(); } });
$("#pfNext").addEventListener("click", () => { if (pv.k < pv.fpages - 1) { pv.k++; loadFinalPages(); } });
$("#btnStart").addEventListener("click", () => startRun());
$("#btnRefreshModels").addEventListener("click", async () => {
  const out = $("#refreshOut");
  out.classList.remove("hidden"); out.textContent = "刷新中…";
  try {
    const d = await api("/api/refresh_models", { method: "POST" });
    out.textContent = d.output || (d.ok ? "完成" : "失败");
    toast(d.ok ? "模型目录已刷新" : "刷新失败", d.ok ? "ok" : "err");
    loadState();
  } catch (e) { out.textContent = String(e); }
});
$("#nightOn").addEventListener("change", async (e) => {
  try {
    const r = await api("/api/night", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) });
    S.night = r.night; renderNight(); renderRoutes();
  } catch (err) { alert("保存失败：" + err.message); e.target.checked = !e.target.checked; }
});
$("#btnNightSave").addEventListener("click", async () => {
  const model = $("#nightModel").value.trim();
  if (!model) { alert("请填写半价时段要用的模型名"); return; }
  try {
    const r = await api("/api/night", { method: "POST", body: JSON.stringify({
      stage: $("#nightStage").value, provider: $("#nightProvider").value, model }) });
    S.night = r.night; renderNight(); renderRoutes();
    $("#btnNightSave").textContent = "已保存";
    setTimeout(() => { $("#btnNightSave").textContent = "保存"; }, 1500);
  } catch (err) { alert("保存失败：" + err.message); }
});
$("#btnAddPrice").addEventListener("click", () => {
  $("#pricingRows").insertAdjacentHTML("beforeend", priceRow("", [0, 0]));
  const tr = $("#pricingRows").lastElementChild;
  tr.querySelector(".pr-del").addEventListener("click", () => tr.remove());
  tr.querySelector(".pm").focus();
});
$("#btnSavePricing").addEventListener("click", async () => {
  try {
    await api("/api/pricing", { method: "POST", body: JSON.stringify({ pricing: collectPricing() }) });
    toast("单价已保存，成本按新单价重算", "ok");
    loadState();
  } catch (e) { toast(e.message, "err"); }
});
const dz = $("#dropzone"), fi = $("#fileInput");
dz.addEventListener("click", () => fi.click());
fi.addEventListener("change", () => { upload(fi.files[0]); fi.value = ""; });
["dragover", "dragenter"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
dz.addEventListener("drop", (e) => upload(e.dataTransfer.files[0]));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") $$(".modal").forEach((m) => m.classList.add("hidden"));
  if (!$("#previewModal").classList.contains("hidden") && pv && pv.tab === "pair") {
    if (e.key === "ArrowLeft") $("#pvPrev").click();
    if (e.key === "ArrowRight") $("#pvNext").click();
  }
});

/* Work tab = two independently scrolling panes. Their height is
   100vh - header - main padding, so measure the real header height. */
function syncPaneHeight() {
  const h = document.querySelector("header");
  if (h) document.documentElement.style.setProperty("--hh", h.offsetHeight + "px");
}
syncPaneHeight();
window.addEventListener("resize", syncPaneHeight);
if (window.ResizeObserver) {
  const h = document.querySelector("header");
  if (h) new ResizeObserver(syncPaneHeight).observe(h);
}

loadState();
setInterval(loadState, 4000);
setInterval(refreshActiveJob, 2000);