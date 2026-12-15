"""报告生成：把 Report 渲染成可读的 Markdown 报告。"""
from __future__ import annotations

from .models import AnalyzedPost, Report

_LEVEL_BADGE = {
    "safe": "🟢 情绪向好",
    "watch": "🟡 观望 / 分歧",
    "warning": "🔴 预警 / 承压",
    "neutral": "⚪ 中性 / 平静",
}


def _bar(value: float, lo: float = -1.0, hi: float = 1.0, width: int = 20) -> str:
    """把 -1~1 的数值渲染成文本条，便于终端 / Markdown 阅读。"""
    ratio = (value - lo) / (hi - lo) if hi > lo else 0.5
    ratio = max(0.0, min(1.0, ratio))
    filled = round(ratio * width)
    return "▕" + "█" * filled + "░" * (width - filled) + "▏"


def _post_line(a: AnalyzedPost) -> str:
    p = a.post
    if a.direction_unclear:
        tag = "❔"
    else:
        tag = "🟢" if a.sentiment >= 0.25 else ("🔴" if a.sentiment <= -0.25 else "⚪")
    src = f"[{p.platform}]" if p.platform else ""
    snippet = p.content.strip().replace("\n", " ")
    if len(snippet) > 80:
        snippet = snippet[:80] + "…"
    meta = f"{p.author} · {p.timestamp[:10]} · 👍{p.likes}/💬{p.comments}"
    line = f"{tag} {src} {snippet}\n  └ {meta} · 情绪 {a.sentiment:+.2f} · 信号 {a.rationale or '—'}"
    if p.url:
        line += f"\n  └ 原文：{p.url}"
    return line


def render_markdown(report: Report) -> str:
    r = report
    lines: list[str] = []
    lines.append(f"# 行业情绪尽调报告 · {r.entity}")
    lines.append("")
    src = r.source if not r.source_detail else f"{r.source}（{r.source_detail}）"
    lines.append(f"> 生成时间：{r.generated_at}　|　数据来源：{src}　|　样本量：{r.post_count} 条讨论")
    if r.engine:
        mode = ("离线规则库（本地计算，未调用外部 LLM API）" if r.engine == "rule"
                else "LLM 语义增强")
        lines.append(f"> 分析口径：从公开渠道采集数据，{mode}")
    lines.append("")
    lines.append("## 一、尽调结论")
    lines.append("")
    lines.append(f"**{_LEVEL_BADGE.get(r.verdict_level, r.verdict_level)}　{r.verdict}**")
    lines.append("")
    lines.append(f"- 情绪指数：**{r.sentiment_index:+.2f}**（区间 -1 ~ +1）　{_bar(r.sentiment_index)}")
    lines.append(f"- 信号共识度：**{r.consensus:.0%}**（越高表示网友判断越一致）")
    lines.append(f"- 结论置信度：**{r.confidence:.0%}**")
    conc = r.concentration or {}
    if conc.get("concentrated"):
        lines.append(
            f"- ⚠️ 样本集中度：样本集中于 {conc['window'][0]} ~ {conc['window'][-1]}"
            f"（{conc['window_count']}/{conc['total']}，{conc['window_share']:.0%}），"
            f"详见「五、讨论集中度核查」")
    lines.append("")

    lines.append("## 二、情绪结构")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 正面言论占比 | {r.positive_ratio:.1%} |")
    lines.append(f"| 中性言论占比 | {r.neutral_ratio:.1%} |")
    lines.append(f"| 负面言论占比 | {r.negative_ratio:.1%} |")
    if r.direction_unclear_ratio > 0:
        lines.append(f"| 方向不明占比 | {r.direction_unclear_ratio:.1%}（疑问/持仓进出意愿，不计入倾向） |")
    lines.append("")

    lines.append("## 三、信号维度（本智能体的核心洞察）")
    lines.append("")
    if r.signals:
        lines.append("| 信号 | 强度 | 覆盖条数 | 平均情绪 | 说明 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for s in r.signals:
            lines.append(
                f"| {s.name} | {s.strength:.2f} {_bar(s.strength, 0, 1, 10)} "
                f"| {s.post_count} | {s.avg_sentiment:+.2f} | {s.description[:24]}… |"
            )
    else:
        lines.append("_未识别到显著信号维度。_")
    lines.append("")

    lines.append("## 四、舆情时间趋势")
    lines.append("")
    days_with_data = [row for row in r.timeline if row.get("count")]
    if days_with_data:
        lines.append("| 日期 | 讨论量 | 情绪 |")
        lines.append("| --- | --- | --- |")
        for row in days_with_data:
            lines.append(f"| {row['date']} | {row['count']} | {row['sentiment']:+.2f} {_bar(row['sentiment'])} |")
    else:
        lines.append("_无时间信息。_")
    lines.append("")

    lines.append("## 五、讨论集中度核查")
    lines.append("")
    conc = r.concentration or {}
    if conc.get("concentrated"):
        lines.append("> ⚠️ 讨论在时间上高度集中，其代表性需结合下列核查判断，"
                     "避免把「采集偏向近期」误读为「热度上升」。")
        lines.append("")
        lines.append(
            f"- 集中窗口：**{conc['window'][0]} ~ {conc['window'][-1]}**，"
            f"共 **{conc['window_count']}/{conc['total']}** 条（{conc['window_share']:.0%}）")
        topics = conc.get("topics") or []
        if topics:
            lines.append("- 集中议题：" + "、".join(topics))
        plats = conc.get("platforms") or []
        if plats:
            lines.append(f"- 来源平台：{'、'.join(plats)}（独立证据来自 {len(plats)} 个平台）")
        if conc.get("relay_suspect"):
            lines.append(f"- ⚠️ 同源/转述核查：{conc.get('relay_note', '')}")
        else:
            lines.append("- 同源/转述核查：未发现大规模高度雷同的转述。")
        single = conc.get("single_source_topics") or []
        if single:
            lines.append("- 暂无法独立核实（仅见于单一平台）：" + "、".join(single))
        lines.append("")
        lines.append(f"**核查小结：**{conc.get('summary', '')}")
    else:
        lines.append("_讨论在时间上分布相对均匀，未发现明显集中，无需触发同源核查。_")
    lines.append("")

    lines.append("## 六、关键证据链")
    lines.append("")
    for a in r.evidence:
        lines.append("- " + _post_line(a))
    lines.append("")

    lines.append("## 七、风险提示")
    lines.append("")
    for risk in r.risks:
        lines.append(f"- {risk}")
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"_免责声明：{r.notes}_")
    lines.append("")
    return "\n".join(lines)
