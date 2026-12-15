"""聚合与结论：把逐帖分析结果汇总为情绪指数、信号强度、时间趋势与尽调结论。"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

from .models import AnalyzedPost, Report, SignalStat
from .taxonomy import SIGNALS

_TZ = timezone(timedelta(hours=8))

# 高频功能词（2~4 字），用于从集中讨论中提炼议题时排除，避免把"我们/可以"当议题。
_STOP_GRAMS = {
    "我们", "你们", "他们", "她们", "这个", "那个", "什么", "怎么", "可以", "已经",
    "就是", "没有", "一个", "现在", "这样", "那些", "这些", "因为", "所以", "如果",
    "但是", "还是", "自己", "可能", "不会", "不要", "不是", "这么", "那么", "很多",
    "一直", "感觉", "觉得", "今日", "今天", "明天", "昨天", "目前", "并且", "而且",
    "不过", "其实", "真的", "然后", "时候", "问题", "情况", "一样", "这样", "那么",
    "知道", "看看", "一下", "有点", "有点", "大家", "一起", "出来", "进去", "起来",
}


def _now_iso() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _weight(ap: AnalyzedPost) -> float:
    """互动热度权重，加 1 作为基线，避免零热度帖子被完全忽略。"""
    return ap.post.engagement + 1.0


def _sentiment_index(items: list[AnalyzedPost]) -> float:
    """加权情绪指数。

    客观报道（情绪恰为 0，即未表达任何褒贬）不计入：它们只会进入分母、把指数
    稀释向 0，却不能反映真实倾向。仅用"有情绪倾向"的帖子计算。
    若全部为客观报道，则指数为 0。
    """
    emotional = [a for a in items if a.sentiment != 0.0]
    weight = sum(_weight(a) for a in emotional)
    if not weight:
        return 0.0
    return sum(a.sentiment * _weight(a) for a in emotional) / weight


def _signal_stats(analyzed: list[AnalyzedPost]) -> list[SignalStat]:
    total_weight = sum(_weight(a) for a in analyzed) or 1.0
    stats: list[SignalStat] = []
    for key, meta in SIGNALS.items():
        hit = [a for a in analyzed if key in a.signals]
        if not hit:
            continue
        weighted = sum(_weight(a) for a in hit)
        avg_sent = sum(a.sentiment * _weight(a) for a in hit) / weighted
        top = sorted(hit, key=lambda a: a.post.engagement, reverse=True)[:3]
        stats.append(SignalStat(
            key=key,
            name=meta["name"],
            description=meta["description"],
            post_count=len(hit),
            weighted_count=round(weighted, 1),
            strength=round(min(1.0, weighted / total_weight * 2.5), 3),
            avg_sentiment=round(avg_sent, 4),
            top_posts=top,
        ))
    return sorted(stats, key=lambda s: s.strength, reverse=True)


def _day_reason(items: list[AnalyzedPost], sentiment: float) -> str:
    """用一句话**归纳**"当日情绪指数为何如此"（不引用原文）。

    组合三部分：整体基调 + 当日主要驱动信号 + 高频话题词，均按互动热度加权，
    让用户悬停折线上的点时看到的是"原因总结"而非某条评论的原文。
    """
    labels = [a.label for a in items]
    n = len(labels)
    pos = labels.count("正面")
    neg = labels.count("负面")
    neu = labels.count("中性")
    if sentiment >= 0.2:
        tone = "以正面讨论为主"
    elif sentiment <= -0.2:
        tone = "以负面讨论为主"
    else:
        tone = "多空不明显、整体中性"

    sig_w: dict[str, float] = {}
    kw_w: dict[str, float] = {}
    for a in items:
        w = _weight(a)
        for k in a.signals:
            sig_w[k] = sig_w.get(k, 0.0) + w
        for k in a.matched_keywords:
            if len(k) >= 2:
                kw_w[k] = kw_w.get(k, 0.0) + w

    reason = f"{tone}（正面 {pos} / 中性 {neu} / 负面 {neg}）"
    sigs = [SIGNALS[k]["name"] for k in sorted(sig_w, key=sig_w.get, reverse=True)[:2]
            if k in SIGNALS]
    kws = sorted(kw_w, key=kw_w.get, reverse=True)[:3]
    if sigs:
        reason += "；主要信号：" + "、".join(sigs)
    if kws:
        reason += "；高频话题：" + "、".join(kws)
    return reason


def _timeline(analyzed: list[AnalyzedPost], days: int = 0) -> list[dict]:
    """按天聚合成时间序列。

    days>0 时返回"最近 days 天（含今天）"的**连续日期轴**，没有讨论的日期
    count=0、sentiment=None（前端折线在此处断开）；days=0 时退化为有数据的日期。
    每一天附带一条归纳后的 reason，供前端悬停时展示"情绪指数为何如此"。
    """
    buckets: dict[str, list[AnalyzedPost]] = {}
    for a in analyzed:
        day = (a.post.timestamp or "")[:10]
        if day:
            buckets.setdefault(day, []).append(a)

    if days > 0:
        today = datetime.now(_TZ).date()
        axis = [(today - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]
    else:
        axis = sorted(buckets)

    rows: list[dict] = []
    for day in axis:
        items = buckets.get(day, [])
        if items:
            sentiment = round(_sentiment_index(items), 4)
            rows.append({"date": day, "count": len(items), "sentiment": sentiment,
                         "reason": _day_reason(items, sentiment)})
        else:
            rows.append({"date": day, "count": 0, "sentiment": None, "reason": ""})
    return rows


def _consensus(analyzed: list[AnalyzedPost]) -> float:
    """以最近一段讨论衡量"当前共识度"。

    尽调关心的是"网友当下的判断是否一致"，而非跨越数年的历史分歧。
    因此取时间上最新的约 40%（至少 5 条）讨论，计算主导方向的占比：
    全部一致 -> 1.0，势均力敌 -> 0.5。
    """
    if len(analyzed) < 2:
        return 0.3
    ordered = sorted(analyzed, key=lambda a: a.post.timestamp or "")
    k = max(5, round(len(ordered) * 0.4))
    recent = ordered[-k:]
    pos = sum(1 for a in recent if a.sentiment >= 0.25)
    neg = sum(1 for a in recent if a.sentiment <= -0.25)
    dominant = max(pos, neg)
    return round(min(1.0, dominant / len(recent)), 3)


def _decide(sentiment: float, consensus: float, sig: dict[str, SignalStat],
            pos_ratio: float, neg_ratio: float, neutral_ratio: float) -> tuple[str, float]:
    """给出结论**等级**与置信度（等级仅用于配色/分级，不承载文案）。"""
    risk = sig.get("risk_hedge").strength if sig.get("risk_hedge") else 0.0
    authority = sig.get("authority_contact").strength if sig.get("authority_contact") else 0.0
    turn = sig.get("sentiment_turn").strength if sig.get("sentiment_turn") else 0.0
    noise = sig.get("noise_manipulation").strength if sig.get("noise_manipulation") else 0.0

    # 综合分：情绪为主，权威接触/拐点信号加分，风险信号减分
    score = sentiment + 0.15 * authority + 0.10 * turn - 0.20 * risk

    # "平静/中性"：讨论以中性为主，且没有明显净倾向
    quiet = neutral_ratio >= 0.55 and abs(sentiment) < 0.12
    # 真正的"多空分歧"：正负双方都有相当声量，只是互相抵消
    divergent = min(pos_ratio, neg_ratio) >= 0.15

    if score >= 0.12:
        level = "safe"
    elif score <= -0.35:
        level = "warning"
    elif score <= -0.12:
        level = "watch"
    elif divergent and not quiet:
        level = "watch"
    else:
        level = "neutral"

    confidence = round(min(0.95, 0.35 + 0.5 * consensus - 0.15 * noise), 3)
    return level, max(0.05, confidence)


def _compose_verdict(sentiment: float, consensus: float, signals: list[SignalStat],
                     pos_ratio: float, neg_ratio: float) -> str:
    """基于本次聚合结果**现场归纳**一句尽调结论。

    刻意不使用任何预设的事件/口号式说法（如"平安落地"），只描述当前窗口的情绪与信号，
    因此对不同搜索目标都会生成贴合当下数据的描述，而非内置文案。
    """
    if sentiment >= 0.35:
        tone = "情绪明显偏正面"
    elif sentiment >= 0.12:
        tone = "情绪偏正面"
    elif sentiment <= -0.35:
        tone = "情绪明显偏负面"
    elif sentiment <= -0.12:
        tone = "情绪偏负面"
    elif neg_ratio - pos_ratio >= 0.20 and sentiment < 0:
        # 负面声量显著多于正面（被大量中性帖稀释后情绪指数仍偏负），判为偏负面
        tone = "情绪偏负面"
    elif pos_ratio - neg_ratio >= 0.20 and sentiment > 0:
        tone = "情绪偏正面"
    else:
        tone = "情绪中性"

    if min(pos_ratio, neg_ratio) >= 0.15 and abs(sentiment) < 0.25 and tone == "情绪中性":
        tone = "多空分歧明显"

    parts = [tone]
    # 主导信号按"覆盖条数"选取（而非按平均情绪正负），与信号维度表的口径一致，
    # 避免出现"表里资本动作覆盖最多、摘要却说受政策解读带动"的矛盾。
    ranked = sorted((s for s in signals if s.key != "noise_manipulation" and s.post_count > 0),
                    key=lambda s: (s.post_count, s.weighted_count), reverse=True)
    if ranked:
        top = ranked[0]
        seg = f"{top.name}覆盖最多（{top.post_count} 条）"
        if len(ranked) > 1 and ranked[1].post_count >= max(2, round(top.post_count * 0.3)):
            seg += f"，{ranked[1].name}是另一类讨论线索"
        parts.append(seg)
    risk = next((s for s in signals if s.key == "risk_hedge"), None)
    if risk and risk.strength >= 0.25:
        parts.append("同时存在风险对冲提示")
    if consensus >= 0.6:
        parts.append("网络判断较一致")
    elif consensus <= 0.35:
        parts.append("各方看法不一")
    return "，".join(parts)


def _evidence(analyzed: list[AnalyzedPost], sig: list[SignalStat]) -> list[AnalyzedPost]:
    """关键证据链：每个信号各取最强一条，再补足整体高热度代表帖。"""
    picked: dict[str, AnalyzedPost] = {a.post.id: a for a in analyzed
                                       if a.post.engagement > 0 and abs(a.sentiment) > 0.3}
    seen: set[str] = set()
    chain: list[AnalyzedPost] = []
    for stat in sig:
        if stat.top_posts:
            top = stat.top_posts[0]
            if top.post.id not in seen:
                chain.append(top)
                seen.add(top.post.id)
    for a in sorted(picked.values(), key=lambda x: x.post.engagement, reverse=True):
        if len(chain) >= 8:
            break
        if a.post.id not in seen:
            chain.append(a)
            seen.add(a.post.id)
    return chain[:8]


def _risks(sig: list[SignalStat]) -> list[str]:
    risks: list[str] = []
    risk_sig = next((s for s in sig if s.key == "risk_hedge"), None)
    if risk_sig:
        for a in risk_sig.top_posts:
            snippet = a.post.content.strip().replace("\n", " ")[:60]
            risks.append(f"[{a.post.platform}] {snippet}")
    noise = next((s for s in sig if s.key == "noise_manipulation"), None)
    if noise:
        risks.append(f"检测到疑似水军/控评迹象（覆盖 {noise.post_count} 条讨论），"
                     "情绪数据存在被操纵可能，结论需谨慎采信。")
    if not risks:
        risks.append("未从讨论中识别到显著的对冲性风险提示，但仍建议结合官方信息交叉验证。")
    return risks


def _domain(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except ValueError:
        return ""


def _dominant_terms(items: list[AnalyzedPost], k: int = 6, min_df: int = 3) -> list[dict]:
    """从一组讨论中提炼高频议题词（文档频率）。

    取 2~4 字中文片段按出现帖数排序；较长的词会抑制其内部子串，避免同时给出
    "半导体"和"半导/导体"。出现帖数低于 min_df 的片段忽略，以免噪音词上榜。
    """
    df: Counter[str] = Counter()
    for a in items:
        seen: set[str] = set()
        for seg in re.findall(r"[\u4e00-\u9fa5]+", a.post.content):
            for length in (4, 3, 2):
                for i in range(len(seg) - length + 1):
                    gram = seg[i:i + length]
                    if gram in _STOP_GRAMS:
                        continue
                    seen.add(gram)
        for gram in seen:
            df[gram] += 1

    ranked = sorted(df.items(), key=lambda kv: (-kv[1], -len(kv[0])))
    out: list[dict] = []
    for gram, count in ranked:
        if count < min_df:
            continue
        if any(gram in chosen["term"] and len(gram) < len(chosen["term"]) for chosen in out):
            continue  # 被更长的已选词包含，跳过
        out.append({"term": gram, "count": count})
        if len(out) >= k:
            break
    return out


def _near_dup_stats(items: list[AnalyzedPost], threshold: float = 0.5) -> tuple[int, int]:
    """近似重复统计：判断集中讨论里是否有大量"同一事件的多平台转述"。

    以字符三元组集合的 Jaccard 相似度 ≥ threshold 视为近重复，用并查集归组。
    返回 (参与近重复的帖子数, 最大一组的规模)。
    """
    def signature(text: str) -> set[str]:
        clean = re.sub(r"\s+", "", text)
        return {clean[i:i + 3] for i in range(len(clean) - 2)} if len(clean) >= 3 else set()

    sigs = [signature(a.post.content) for a in items]
    parent = list(range(len(items)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(items)):
        si = sigs[i]
        if not si:
            continue
        for j in range(i + 1, len(items)):
            sj = sigs[j]
            if not sj:
                continue
            inter = len(si & sj)
            union = len(si) + len(sj) - inter
            if union and inter / union >= threshold:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj

    groups = Counter(find(i) for i in range(len(items)))
    relaying = [c for c in groups.values() if c >= 2]
    dup_posts = sum(relaying)
    largest = max(relaying) if relaying else 0
    return dup_posts, largest


def _concentration(analyzed: list[AnalyzedPost]) -> dict:
    """讨论集中度核查（用户最看重的"追查集中在什么议题、有哪些独立证据"）。

    1) 检测样本是否在少数几天内高度集中（如 219 条里 178 条落在三天，占 81%）；
    2) 若集中，则自动追问：集中在什么议题、来自哪些平台/站点（独立证据）、
       是否存在同一事件的多平台转述、哪些说法仅见于单一来源、暂时无法核实。
    返回结构化结果，供报告"讨论集中度核查"小节与前端展示，全部现场计算、无内置文案。
    """
    day_items: dict[str, list[AnalyzedPost]] = {}
    for a in analyzed:
        day = (a.post.timestamp or "")[:10]
        if day:
            day_items.setdefault(day, []).append(a)

    total = len(analyzed)
    result: dict = {
        "concentrated": False,
        "total": total,
        "window": [],
        "window_count": 0,
        "window_share": 0.0,
        "days": len(day_items),
    }
    # 样本太少或时间跨度不足两天，无从谈"集中"
    if total < 12 or len(day_items) < 2:
        return result

    ordered = sorted(day_items.items(), key=lambda kv: len(kv[1]), reverse=True)
    window: list[str] = []
    cumulative = 0
    for day, items in ordered:
        window.append(day)
        cumulative += len(items)
        if cumulative / total >= 0.6:
            break
    share = round(cumulative / total, 3)
    result["window"] = sorted(window)
    result["window_count"] = cumulative
    result["window_share"] = share

    # 只有"确实集中在少数几天、且整体跨度不止这几天"才算需要核查
    concentrated = share >= 0.6 and len(day_items) > len(window)
    if not concentrated:
        return result
    result["concentrated"] = True

    clustered: list[AnalyzedPost] = []
    for day in window:
        clustered.extend(day_items[day])

    terms = _dominant_terms(clustered)
    for term in terms:
        plats = {a.post.platform for a in clustered if term["term"] in a.post.content}
        term["share"] = round(term["count"] / len(clustered), 3)
        term["platforms"] = sorted(p for p in plats if p)
    result["topics"] = [t["term"] for t in terms]

    platforms = sorted({a.post.platform for a in clustered if a.post.platform})
    domains = sorted({_domain(a.post.url) for a in clustered if a.post.url})
    result["platforms"] = platforms
    result["domains"] = domains

    # 同源/转述核查（对超大样本做截断，控制相似度两两比较的开销）
    if len(clustered) <= 400:
        sample = clustered
    else:
        sample = sorted(clustered, key=lambda a: a.post.engagement, reverse=True)[:400]
    dup_posts, largest = _near_dup_stats(sample)
    result["relay_suspect"] = dup_posts >= max(3, int(0.12 * len(sample))) and largest >= 3
    result["relay_posts"] = dup_posts
    result["relay_largest"] = largest
    if result["relay_suspect"]:
        result["relay_note"] = (f"检测到 {dup_posts} 条高度相似讨论（最大一组 {largest} 条），"
                                f"疑为同一事件的多平台转述，独立证据不足，需谨慎采信。")

    # 仅见于单一平台的议题：暂无法交叉核实
    single = [t["term"] for t in terms if len(t["platforms"]) <= 1]
    result["single_source_topics"] = single

    w0, w1 = result["window"][0], result["window"][-1]
    topic_str = "、".join(result["topics"][:3]) if result["topics"] else "无突出议题"
    parts = [
        f"样本主要集中于 {w0} 至 {w1}（{cumulative}/{total}，{share:.0%}），"
        f"集中议题为{topic_str}",
        f"相关讨论来自 {len(platforms)} 个平台（{'、'.join(platforms[:6])}）"
        if platforms else "未见有效平台信息",
    ]
    if result["relay_suspect"]:
        parts.append(result["relay_note"].rstrip("。"))
    if single:
        parts.append("「" + "、".join(single[:3]) + "」仅见于单一平台，暂无法独立核实")
    result["summary"] = "；".join(parts) + "。"
    return result


def build_report(entity: str, source: str, analyzed: list[AnalyzedPost],
                 recent_days: int = 0, engine: str = "") -> Report:
    if not analyzed:
        raise ValueError("无有效帖子，无法生成报告。")

    sentiment_index = _sentiment_index(analyzed)

    labels = [a.label for a in analyzed]
    total = len(labels)
    positive_ratio = labels.count("正面") / total
    negative_ratio = labels.count("负面") / total
    neutral_ratio = labels.count("中性") / total
    unclear_ratio = labels.count("方向不明") / total

    signals = _signal_stats(analyzed)
    sig_map = {s.key: s for s in signals}
    consensus = _consensus(analyzed)
    level, confidence = _decide(
        sentiment_index, consensus, sig_map, positive_ratio, negative_ratio, neutral_ratio)
    verdict = _compose_verdict(
        sentiment_index, consensus, signals, positive_ratio, negative_ratio)

    return Report(
        entity=entity,
        generated_at=_now_iso(),
        source=source,
        post_count=len(analyzed),
        analyzed_count=len(analyzed),
        sentiment_index=round(sentiment_index, 4),
        positive_ratio=round(positive_ratio, 3),
        negative_ratio=round(negative_ratio, 3),
        neutral_ratio=round(neutral_ratio, 3),
        consensus=consensus,
        verdict=verdict,
        verdict_level=level,
        confidence=confidence,
        engine=engine,
        direction_unclear_ratio=round(unclear_ratio, 3),
        signals=signals,
        timeline=_timeline(analyzed, recent_days),
        concentration=_concentration(analyzed),
        evidence=_evidence(analyzed, signals),
        risks=_risks(signals),
        notes="本报告基于公开讨论的情绪解读，属行业情绪尽调，不构成投资建议，"
              "亦不能替代财务/法律等传统尽调。",
    )
