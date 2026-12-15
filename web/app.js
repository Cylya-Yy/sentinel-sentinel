"use strict";

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const signCls = (v) => (v >= 0.25 ? "pos" : v <= -0.25 ? "neg" : "neu");
const labelOf = (v) => (v >= 0.25 ? "正面" : v <= -0.25 ? "负面" : "中性");
const pct = (v) => (v * 100).toFixed(0) + "%";
const safeName = (s) => String(s || "report").replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 60);

let META = { sources: [], cases: [] };
let CURRENT = { entity: "", source: "all", recent_days: 30 };
let OVERALL = null;           // 整体报告数据，用于「进一步讨论」时做情绪对比
let FOLLOWUP_HISTORY = [];    // 已追问过的话题列表（便于切换回看）

/* ---------------- 初始化 ---------------- */
async function loadMeta() {
  const res = await fetch("/api/meta");
  META = await res.json();

  const sel = $("#source");
  sel.innerHTML = META.sources
    .map((s) => `<option value="${esc(s.key)}">${esc(s.key)} · ${esc(shortDesc(s.desc))}</option>`)
    .join("");
  sel.value = META.default_source || "all";
  updateHint();

  $("#cases").innerHTML = META.cases.map((c) => `<option value="${esc(c)}"></option>`).join("");

  const examples = ["新能源汽车", "半导体", "白酒", "人工智能", "光伏"];
  $("#chips").innerHTML = examples
    .map((e) => `<button class="chip" data-entity="${esc(e)}">${esc(e)}</button>`)
    .join("");
  $("#chips").querySelectorAll(".chip").forEach((b) =>
    b.addEventListener("click", () => {
      $("#entity").value = b.dataset.entity;
      run();
    })
  );

  renderLlm(META.llm || {});
}

/* ---------------- LLM 设置 ---------------- */
function renderLlm(llm) {
  $("#llm-base").value = llm.base_url || "";
  $("#llm-model").value = llm.model || "";
  $("#llm-enabled").checked = !!llm.enabled;
  $("#llm-key").value = "";
  const on = llm.enabled && llm.has_key;
  const badge = $("#llm-status");
  badge.textContent = on ? "已启用（全量 LLM 分析）" : "未启用（离线规则库）";
  badge.className = "llm-badge " + (on ? "on" : "off");
}

async function saveLlm() {
  const payload = {
    llm: {
      base_url: $("#llm-base").value.trim(),
      model: $("#llm-model").value.trim(),
      enabled: $("#llm-enabled").checked,
    },
  };
  const key = $("#llm-key").value.trim();
  if (key) payload.llm.api_key = key;
  $("#llm-msg").textContent = "保存中…";
  try {
    const res = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    META.llm = data.llm;
    renderLlm(data.llm);
    $("#llm-msg").textContent = "已保存";
  } catch (e) {
    $("#llm-msg").textContent = "保存失败：" + (e.message || e);
  }
}

function shortDesc(d) {
  return (d || "").split("（")[0];
}

function updateHint() {
  const key = $("#source").value;
  const s = META.sources.find((x) => x.key === key);
  $("#source-hint").textContent = s ? "数据源说明：" + s.desc : "";
}

/* ---------------- 运行分析 ---------------- */
const STEPS = [
  "采集公开讨论（多平台）",
  "清洗去噪与去重",
  "情绪 + 信号分析",
  "聚合打分与结论",
  "生成尽调报告",
];

function showStatus() {
  $("#status").classList.remove("hidden");
  $("#status").innerHTML = STEPS.map(
    (t, i) =>
      `<div class="step" data-i="${i}"><span class="tick">${
        i === 0 ? '<span class="spinner"></span>' : "•"
      }</span>${esc(t)}</div>`
  ).join("");
}

function clearStatus() {
  $("#status").classList.add("hidden");
  $("#status").innerHTML = "";
}

async function run() {
  const entity = $("#entity").value.trim();
  const source = $("#source").value;
  const recent_days = parseInt($("#recent").value, 10) || 0;
  $("#error").classList.add("hidden");
  $("#result").classList.add("hidden");
  $("#result").innerHTML = "";
  $("#followup").classList.add("hidden");
  $("#followup-result").classList.add("hidden");
  $("#followup-result").innerHTML = "";

  if (!entity) {
    showError("请先输入行业名称。");
    return;
  }

  const btn = $("#run");
  btn.disabled = true;
  showStatus();

  try {
    const res = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ entity, source, recent_days }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "分析失败");

    clearStatus();
    CURRENT = { entity, source, recent_days };
    OVERALL = data.report;
    FOLLOWUP_HISTORY = [];
    render(data.report, data.markdown);
    showFollowup(data.report);
  } catch (err) {
    clearStatus();
    showError(err.message || String(err));
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 进一步讨论 ---------------- */
function showFollowup(r) {
  $("#followup").classList.remove("hidden");
  $("#followup-result").classList.add("hidden");
  $("#followup-result").innerHTML = "";

  // 话题建议：从证据中提取触发分析的关键词（≥2字），这些是实际出现在讨论里的词
  const set = new Set();
  (r.evidence || []).forEach((a) => (a.matched_keywords || []).forEach((k) => {
    if (k && k.length >= 2) set.add(k);
  }));
  // 补充主导信号对应的常见事件关键词（信号名本身不一定出现在正文，用代表性词）
  const sigHints = {
    risk_hedge: "风险 警示",
    authority_contact: "监管 政策",
    capital_action: "投资 并购",
    sentiment_turn: "拐点 反转",
    policy_reading: "政策 利好",
  };
  (r.signals || []).forEach((s) => {
    if (sigHints[s.key]) set.add(sigHints[s.key]);
  });
  const fallback = ["补贴退坡", "技术突破 出海", "价格战 亏损", "产能过剩"];
  const list = [...set].slice(0, 6);
  const topics = list.length ? list : fallback;

  $("#topic-chips").innerHTML = topics
    .map((t) => `<button class="chip" data-topic="${esc(t)}">${esc(t)}</button>`)
    .join("");
  $("#topic-chips").querySelectorAll(".chip").forEach((b) =>
    b.addEventListener("click", () => {
      $("#topic-input").value = b.dataset.topic;
      followup();
    })
  );
  renderHistory();
}

/* 话题历史：把已追问过的话题存起来，点击可快速重跑 */
function addHistory(topic) {
  FOLLOWUP_HISTORY = FOLLOWUP_HISTORY.filter((t) => t !== topic);
  FOLLOWUP_HISTORY.unshift(topic);
  FOLLOWUP_HISTORY = FOLLOWUP_HISTORY.slice(0, 8);
  renderHistory();
}

function renderHistory() {
  const wrap = $("#topic-history-wrap");
  const el = $("#topic-history");
  if (!wrap || !el) return;
  if (!FOLLOWUP_HISTORY.length) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  el.innerHTML = FOLLOWUP_HISTORY
    .map((t) => `<button class="chip" data-topic="${esc(t)}">${esc(t)}</button>`)
    .join("");
  el.querySelectorAll(".chip").forEach((b) =>
    b.addEventListener("click", () => {
      $("#topic-input").value = b.dataset.topic;
      followup();
    })
  );
}

/* 整体 vs 该话题 的情绪对比条 */
function renderComparison(overall, topic, matched, total) {
  if (!overall) return "";
  const diff = topic.sentiment_index - overall.sentiment_index;
  const diffCls = diff >= 0 ? "pos-text" : "neg-text";
  const diffSign = diff >= 0 ? "+" : "";
  const ratio = total ? (matched / total * 100).toFixed(0) : 0;
  const verdict = diff >= 0.15 ? "该话题明显比整体更正面"
    : diff <= -0.15 ? "该话题明显比整体更负面"
    : "该话题情绪与整体接近";
  const bar = (r) => `
    <div class="cmp-bar">
      <span class="s-pos" style="width:${r.positive_ratio * 100}%"></span>
      <span class="s-neu" style="width:${r.neutral_ratio * 100}%"></span>
      <span class="s-neg" style="width:${r.negative_ratio * 100}%"></span>
    </div>`;
  const valCls = (v) => v >= 0.12 ? "pos-text" : v <= -0.12 ? "neg-text" : "neu-text";
  return `
    <section class="panel cmp">
      <h4 class="cmp-title">与整体情绪对比</h4>
      <div class="cmp-grid">
        <div class="cmp-col">
          <div class="cmp-label">整体情绪</div>
          <div class="cmp-val ${valCls(overall.sentiment_index)}">${fmtSign(overall.sentiment_index)}</div>
          ${bar(overall)}
          <div class="cmp-sub">${overall.post_count} 条讨论</div>
        </div>
        <div class="cmp-arrow">→</div>
        <div class="cmp-col">
          <div class="cmp-label">该话题情绪</div>
          <div class="cmp-val ${valCls(topic.sentiment_index)}">${fmtSign(topic.sentiment_index)}</div>
          ${bar(topic)}
          <div class="cmp-sub">${matched} / ${total} 条相关（${ratio}%）</div>
        </div>
        <div class="cmp-col diff">
          <div class="cmp-label">情绪偏移</div>
          <div class="cmp-val ${diffCls}">${diffSign}${diff.toFixed(2)}</div>
          <div class="cmp-sub">${esc(verdict)}</div>
        </div>
      </div>
    </section>`;
}

async function followup() {
  const topic = $("#topic-input").value.trim();
  if (!topic) {
    showError("请输入要深入分析的话题。");
    return;
  }
  if (!CURRENT.entity) {
    showError("请先完成一次整体分析，再进行深入讨论。");
    return;
  }

  $("#error").classList.add("hidden");
  const host = $("#followup-result");
  host.classList.add("hidden");
  host.innerHTML = "";

  const btn = $("#topic-run");
  btn.disabled = true;
  showStatus();

  try {
    const res = await fetch("/api/followup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        entity: CURRENT.entity,
        source: CURRENT.source,
        recent_days: CURRENT.recent_days,
        topic,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "分析失败");

    clearStatus();
    const matched = data.matched_count ?? data.report.post_count;
    const total = data.total_count ?? (OVERALL ? OVERALL.post_count : matched);

    host.innerHTML =
      `<h3 class="section-title followup-title"><i class="bar"></i>进一步讨论 · 聚焦「${esc(topic)}」</h3>` +
      renderComparison(OVERALL, data.report, matched, total);
    const box = document.createElement("div");
    host.appendChild(box);
    render(data.report, data.markdown, box);
    host.classList.remove("hidden");
    host.scrollIntoView({ behavior: "smooth", block: "start" });
    addHistory(topic);
  } catch (err) {
    clearStatus();
    showError(err.message || String(err));
  } finally {
    btn.disabled = false;
  }
}

function showError(msg) {
  const el = $("#error");
  el.textContent = "分析未完成：" + msg;
  el.classList.remove("hidden");
}

/* ---------------- 渲染报告 ---------------- */
function render(r, markdown, host) {
  host = host || $("#result");
  const lvl = r.verdict_level || "watch";
  const badge = { safe: "🟢 情绪向好", watch: "🟡 观望 / 分歧", warning: "🔴 预警 / 承压", neutral: "⚪ 中性 / 平静" }[lvl] || lvl;
  const scoreCls = r.sentiment_index >= 0.12 ? "pos-text" : r.sentiment_index <= -0.12 ? "neg-text" : "neu-text";
  const dsrc = r.source_detail ? `${esc(r.source)}（${esc(r.source_detail)}）` : esc(r.source);
  const engine = r.engine === "llm" ? "LLM 语义增强" : "离线规则库（本地计算，未调用外部 LLM API）";
  const conc = r.concentration || {};

  host.innerHTML = `
    <section class="verdict ${esc(lvl)}">
      <div class="v-main">
        <div class="v-level">${esc(badge)}</div>
        <div class="v-title">${esc(r.entity)} · ${esc(r.verdict)}</div>
        <div class="v-meta">数据来源：${dsrc}　|　样本量：${r.post_count} 条讨论　|　生成于 ${esc(r.generated_at)}</div>
        <div class="v-meta">分析口径：从公开渠道采集数据，${esc(engine)}</div>
        ${conc.concentrated ? `<div class="v-warn">⚠️ 样本集中在 ${esc((conc.window || [])[0])} ~ ${esc((conc.window || []).slice(-1)[0])}（${conc.window_count}/${conc.total}，${pct(conc.window_share)}）</div>` : ""}
      </div>
      <div class="v-score">
        <div class="num ${scoreCls}">${fmtSign(r.sentiment_index)}</div>
        <div class="lbl">情绪指数（-1 ~ +1）</div>
      </div>
    </section>

    <section class="panel">
      <div class="grid">
        ${metric("情绪指数", fmtSign(r.sentiment_index), "加权后的总体情绪", scoreCls)}
        ${metric("信号共识度", pct(r.consensus), "越高表示网友判断越一致")}
        ${metric("结论置信度", pct(r.confidence), "受样本量与噪点影响")}
        ${metric("有效样本", r.post_count + " 条", "清洗去重后的讨论量")}
      </div>
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>二、情绪结构</h3>
      <div class="stack">
        <span class="s-pos" style="width:${Math.max(r.positive_ratio * 100, 6)}%">${pct(r.positive_ratio)}</span>
        <span class="s-neu" style="width:${Math.max(r.neutral_ratio * 100, 6)}%">${pct(r.neutral_ratio)}</span>
        <span class="s-neg" style="width:${Math.max(r.negative_ratio * 100, 6)}%">${pct(r.negative_ratio)}</span>
      </div>
      <div class="stack-legend">
        <span class="pos-text">■ 正面 ${pct(r.positive_ratio)}</span>
        <span class="neu-text">■ 中性 ${pct(r.neutral_ratio)}</span>
        <span class="neg-text">■ 负面 ${pct(r.negative_ratio)}</span>
        ${r.direction_unclear_ratio > 0 ? `<span class="neu-text">■ 方向不明 ${pct(r.direction_unclear_ratio)}</span>` : ""}
      </div>
      ${r.direction_unclear_ratio > 0 ? `<p class="hint">「方向不明」为疑问句或表达持仓进出意愿的内容（如"能让我涨停出来吗"），不计入正/负倾向。</p>` : ""}
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>三、信号维度（核心洞察）</h3>
      ${renderSignals(r.signals)}
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>四、舆情时间趋势</h3>
      ${renderTimeline(r.timeline)}
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>五、讨论集中度核查</h3>
      ${renderConcentration(conc)}
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>六、关键证据链</h3>
      ${renderEvidence(r.evidence)}
    </section>

    <section class="panel">
      <h3 class="section-title"><i class="bar"></i>七、风险提示</h3>
      <ul class="risks">${r.risks.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    </section>

    <section class="panel">
      <div class="toolbar">
        <button class="ghost dl">下载 Markdown 报告</button>
      </div>
      <p class="hint">${esc(r.notes)}</p>
    </section>
  `;

  host.classList.remove("hidden");
  host.querySelector(".dl").addEventListener("click", () => download(markdown, `${safeName(r.entity)}_行业情绪尽调报告.md`));
  bindChartTips(host);
}

function metric(k, v, sub, cls = "") {
  return `<div class="metric"><div class="k">${esc(k)}</div>
    <div class="v ${cls}">${v}</div><div class="sub">${esc(sub)}</div></div>`;
}

function fmtSign(v) {
  return (v >= 0 ? "+" : "") + Number(v).toFixed(2);
}

function renderSignals(signals) {
  if (!signals || !signals.length) return `<p class="hint">未识别到显著信号维度。</p>`;
  return signals
    .map((s) => {
      const cls = signCls(s.avg_sentiment);
      return `<div class="sig">
        <div class="sig-head">
          <span class="sig-name">${esc(s.name)}</span>
          <span class="sig-meta">强度 ${Number(s.strength).toFixed(2)} · 覆盖 ${s.post_count} 条 · 平均情绪
            <b class="${cls}-text">${fmtSign(s.avg_sentiment)}</b></span>
        </div>
        <div class="sig-desc">${esc(s.description)}</div>
        <div class="sig-row"><div class="track"><i style="width:${Math.min(s.strength * 100, 100)}%"></i></div></div>
      </div>`;
    })
    .join("");
}

function renderTimeline(tl) {
  if (!tl || !tl.length) return `<p class="hint">无时间信息。</p>`;

  const W = 960, H = 260, padL = 48, padR = 20, padT = 18, padB = 38;
  const iw = W - padL - padR, ih = H - padT - padB;
  const n = tl.length;
  const X = (i) => padL + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const Y = (v) => padT + ((1 - v) / 2) * ih;   // 情绪 +1 → 顶部，-1 → 底部

  // 折线：情绪为 null（当日无讨论）处断开
  const segs = [];
  let cur = [];
  tl.forEach((x, i) => {
    if (x.sentiment == null) {
      if (cur.length) { segs.push(cur); cur = []; }
      return;
    }
    cur.push([X(i), Y(x.sentiment)]);
  });
  if (cur.length) segs.push(cur);
  const linePaths = segs
    .filter((s) => s.length >= 2)
    .map((pts) => `<path class="line" stroke="url(#sentGrad)" d="M${pts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" L")}"/>`)
    .join("");

  const dots = tl
    .map((x, i) => {
      if (x.sentiment == null) return "";
      const c = signCls(x.sentiment);
      return `<circle class="pt ${c}" cx="${X(i).toFixed(1)}" cy="${Y(x.sentiment).toFixed(1)}" r="3.4"/>`;
    })
    .join("");

  // 透明的放大命中区：便于悬停，并承载"当日情绪指数为何如此"的归纳说明
  const hits = tl
    .map((x, i) => {
      if (x.sentiment == null) return "";
      return `<circle class="hit" cx="${X(i).toFixed(1)}" cy="${Y(x.sentiment).toFixed(1)}" r="12"
        data-date="${esc(x.date)}" data-count="${x.count}"
        data-sent="${fmtSign(x.sentiment)}" data-reason="${esc(x.reason || "")}"/>`;
    })
    .join("");

  const grid = [1, 0.5, 0, -0.5, -1]
    .map((t) => {
      const y = Y(t).toFixed(1);
      const zero = t === 0 ? " zero" : "";
      return `<line class="grid${zero}" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/>
        <text class="axis-y" x="${padL - 10}" y="${(+y + 4).toFixed(1)}" text-anchor="end">${t > 0 ? "+" : ""}${t}</text>`;
    })
    .join("");

  const step = Math.max(1, Math.ceil(n / 7));
  const xLabels = tl
    .map((x, i) => {
      if (i % step !== 0 && i !== n - 1) return "";
      return `<text class="axis-x" x="${X(i).toFixed(1)}" y="${H - padB + 22}" text-anchor="middle">${esc((x.date || "").slice(5))}</text>`;
    })
    .join("");

  return `<div class="chart-wrap">
    <svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="舆情情绪趋势折线图">
      <defs>
        <linearGradient id="sentGrad" x1="0" y1="${padT}" x2="0" y2="${padT + ih}" gradientUnits="userSpaceOnUse">
          <stop offset="0%" style="stop-color:var(--pos)"/>
          <stop offset="50%" style="stop-color:var(--neu)"/>
          <stop offset="100%" style="stop-color:var(--neg)"/>
        </linearGradient>
      </defs>
      ${grid}
      ${linePaths}
      ${dots}
      ${hits}
      ${xLabels}
    </svg>
    <div class="chart-tip hidden"></div>
    <p class="chart-cap">按天聚合 · 折线颜色随情绪变化（上绿＝正面 / 中间灰＝中性 / 下红＝负面）；当日无讨论则断线。鼠标移到折线上的点，可查看当日情绪指数如此的原因（归纳）。</p>
  </div>`;
}

/* 悬停折线上的点 → 展示"当日情绪指数为何如此"的归纳说明 */
function bindChartTips(host) {
  const wrap = host.querySelector(".chart-wrap");
  if (!wrap) return;
  const tip = wrap.querySelector(".chart-tip");
  if (!tip) return;

  const show = (c) => {
    const reason = c.dataset.reason;
    tip.innerHTML =
      `<div class="tip-head">${esc(c.dataset.date)} · 讨论 ${esc(c.dataset.count)} 条 · 情绪 <b>${esc(c.dataset.sent)}</b></div>` +
      `<div class="tip-reason">原因：${reason ? esc(reason) : "当日讨论不足以形成明确原因。"}</div>`;
    tip.classList.remove("hidden");
    const wr = wrap.getBoundingClientRect();
    const cr = c.getBoundingClientRect();
    tip.style.left = cr.left - wr.left + cr.width / 2 + "px";
    tip.style.top = cr.top - wr.top + "px";
  };
  const hide = () => tip.classList.add("hidden");

  wrap.querySelectorAll(".hit").forEach((c) => {
    c.addEventListener("mouseenter", () => show(c));
    c.addEventListener("mouseleave", hide);
  });
}

function renderConcentration(conc) {
  conc = conc || {};
  if (!conc.concentrated) {
    return `<p class="hint">讨论在时间上分布相对均匀，未发现明显集中，无需触发同源核查。</p>`;
  }
  const win = conc.window || [];
  const topics = (conc.topics || []).map((t) => `<span class="tag">${esc(t)}</span>`).join("");
  const plats = (conc.platforms || []).map((t) => `<span class="tag">${esc(t)}</span>`).join("");
  const single = (conc.single_source_topics || []);
  return `
    <p class="warn-line">⚠️ 讨论在时间上高度集中，其代表性需结合下列核查判断，避免把「采集偏向近期」误读为「热度上升」。</p>
    <ul class="conc-list">
      <li><b>集中窗口</b>：${esc(win[0] || "")} ~ ${esc(win.slice(-1)[0] || "")}，共 ${conc.window_count}/${conc.total} 条（${pct(conc.window_share)}）</li>
      ${topics ? `<li><b>集中议题</b>：${topics}</li>` : ""}
      ${plats ? `<li><b>来源平台（独立证据）</b>：${plats}</li>` : ""}
      <li><b>同源/转述核查</b>：${conc.relay_suspect ? "⚠️ " + esc(conc.relay_note || "") : "未发现大规模高度雷同的转述。"}</li>
      ${single.length ? `<li><b>暂无法独立核实</b>（仅见于单一平台）：${single.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</li>` : ""}
    </ul>
    <p class="conc-summary"><b>核查小结：</b>${esc(conc.summary || "")}</p>`;
}

function renderEvidence(items) {
  if (!items || !items.length) return `<p class="hint">未提取到关键证据。</p>`;
  return `<div class="evidence">${items
    .map((a) => {
      const p = a.post || {};
      const cls = signCls(a.sentiment);
      const sigs = (a.signals || []).map((k) => `<span class="tag sig">${esc(sigName(k))}</span>`).join("");
      const kw = (a.matched_keywords || []).slice(0, 4).map((k) => `<span class="tag">${esc(k)}</span>`).join("");
      const dirTag = a.direction_unclear ? `<span class="tag sig">方向不明</span>` : "";
      const sent = a.direction_unclear ? "方向不明" : `情绪 ${fmtSign(a.sentiment)}`;
      const link = p.url ? ` · <a href="${esc(p.url)}" target="_blank" rel="noopener">原文 ↗</a>` : "";
      const signals = sigs + dirTag;
      return `<div class="card ${cls}">
        <div class="c-body">${esc(p.content)}</div>
        <div class="c-meta">
          <span class="tag">${esc(p.platform || "")}</span>
          <span>${esc(p.author || "")}</span>
          <span>${esc((p.timestamp || "").slice(0, 16).replace("T", " "))}</span>
          <span>👍 ${p.likes || 0} · 💬 ${p.comments || 0}</span>
          <span class="${cls}-text">${sent}</span>${link}
        </div>
        ${signals || kw ? `<div class="c-tags">${signals}${kw}</div>` : ""}
      </div>`;
    })
    .join("")}</div>`;
}

const SIG_NAMES = {
  authority_contact: "权威接触",
  policy_reading: "政策解读",
  capital_action: "资本动作",
  sentiment_turn: "舆情拐点",
  risk_hedge: "风险对冲",
  consensus_strength: "共识强度",
  noise_manipulation: "异常噪点",
};
const sigName = (k) => SIG_NAMES[k] || k;

/* ---------------- 下载 ---------------- */
function download(text, filename) {
  const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

/* ---------------- 绑定 ---------------- */
$("#run").addEventListener("click", run);
$("#entity").addEventListener("keydown", (e) => {
  if (e.key === "Enter") run();
});
$("#source").addEventListener("change", updateHint);
$("#topic-run").addEventListener("click", followup);
$("#topic-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") followup();
});
$("#llm-save").addEventListener("click", saveLlm);

loadMeta().catch((e) => showError("初始化失败：" + e.message));
