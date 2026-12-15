"""流水线编排：采集 -> 清洗 -> 分析 -> 聚合 -> 出报告。

用法见 main.py。
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .analyzer import LLMAnalyzer, build_analyzer
from .collectors import build_collector
from .models import AnalyzedPost, Post, Report
from .report import render_markdown
from .scorer import build_report
from .taxonomy import NOISE_PATTERNS

DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "outputs")
_TZ = timezone(timedelta(hours=8))
_WS = re.compile(r"\s+")
_MENTION = re.compile(r"@[\w\u4e00-\u9fa5\-]+")
_TOPIC = re.compile(r"#([^#]{1,30})#")

# 话题同义词扩展：用户输入的关键词如果命中任一同义词组，自动补上同组其它词，
# 避免「财报」漏检「三季报 / 年报 / 营收」这类本质相同的表达。
_TOPIC_SYNONYMS: list[list[str]] = [
    ["财报", "业绩", "营收", "利润", "年报", "季报", "三季报", "半年报", "盈利", "亏损", "净利润"],
    ["股价", "股票", "涨跌", "涨停", "跌停", "市值", "行情", "收盘"],
    ["新品", "发布", "上市", "发售", "发布会", "新品发布", "产品发布"],
    ["整改", "监管", "处罚", "罚款", "调查", "立案", "合规", "反垄断", "约谈"],
    ["合作", "签约", "战略", "并购", "收购", "投资", "入股"],
    ["裁员", "优化", "降本", "缩编", "下岗", "劝退"],
    ["ai", "大模型", "人工智能", "生成式", "gpt"],
    ["直播", "带货", "主播", "电商"],
    ["手机", "汽车", "电动车", "新能源车", "芯片", "半导体"],
]

# 实体消歧：目标词存在同形异义时，命中这些模式的帖子属于另一实体，应剔除。
# key 用小写子串匹配用户输入的 entity；value 是"属于另一实体"的判定模式。
_ENTITY_DISAMBIGUATION: list[tuple[re.Pattern, list[re.Pattern]]] = [
    (re.compile(r"恒大"), [
        re.compile(r"恒大高新|宝乐互动|SZ002591|002591"),  # 另一家 A 股算力公司
        re.compile(r"算力|AI服务器|AI 服务器|服务器|组装机|显卡|英伟达|昇腾|IDC|封测|钠电池|固态电池"),
    ]),
    (re.compile(r"小米"), [
        re.compile(r"沁州黄小米|黄小米|杂粮|一粒小米|小米产业|小米种植|小米加工"),  # 杂粮
    ]),
]

# 多品牌泛选购 SEO：标题把多个品牌并列罗列，目标实体只是其中之一，
# 这类内容不带针对该实体的明确情绪，应剔除（防止稀释指数）。
_MULTIBRAND_SEO = re.compile(
    r"哪个牌子好|哪个品牌|怎么选|如何选|选哪款|买哪款|推荐哪款|值得买吗|"
    r"横评|全解析|六强|四强|闭眼选|闭眼入|避坑指南|分人群|5个维度|3个维度")
_COMPETING_BRANDS = re.compile(
    r"华为|荣耀|OPPO|vivo|苹果|一加|realme|格力|美的|海尔|海信|TCL|创维|飞利浦|"
    r"德施曼|凯迪仕|问界|理想|蔚来|小鹏|极氪|零跑|宝马|奥迪|比亚迪|岚图|尚界|坦克|"
    r"阿里|美团|百度|腾讯|京东")


def clean_posts(posts: list[Post]) -> list[Post]:
    """去噪与去重：剔除空/超短内容，归一化文本，去掉完全重复的讨论。"""
    seen: set[str] = set()
    out: list[Post] = []
    for p in posts:
        text = _WS.sub(" ", _MENTION.sub("", p.content)).strip()
        text = _TOPIC.sub(r"\1", text)
        if len(text) < 4:
            continue
        fingerprint = text[:40]
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        p.content = text
        out.append(p)
    return out


def filter_noise(posts: list[Post], entity: str) -> list[Post]:
    """语义降噪：剔除与目标实体无关的同形噪音与广告垃圾。

    三层过滤（任一命中即剔除）：
    1) 通用噪音：网络小说/资源广告、房产租售、游戏私服/渠道服等，任何实体都该剔除；
    2) 实体消歧：目标词存在同形异义时，剔除明确属于另一实体的讨论
       （如搜"恒大"时剔除"恒大高新"算力股、搜"小米"时剔除"沁州黄小米"杂粮）；
    3) 多品牌泛选购 SEO：标题把多个品牌并列罗列、目标实体只是其中之一，
       这类内容不带针对该实体的明确情绪，防止稀释指数。
    """
    entity_lower = entity.lower()
    disambig: list[re.Pattern] = []
    for key, patterns in _ENTITY_DISAMBIGUATION:
        if key.search(entity_lower):
            disambig.extend(patterns)

    out: list[Post] = []
    for p in posts:
        text = p.content
        # 1) 通用噪音
        if any(n in text for n in NOISE_PATTERNS):
            continue
        # 2) 实体消歧
        if any(pat.search(text) for pat in disambig):
            continue
        # 3) 多品牌泛选购 SEO（需同时命中 SEO 套话 + 至少一个竞品品牌）
        if _MULTIBRAND_SEO.search(text) and _COMPETING_BRANDS.search(text):
            continue
        out.append(p)
    return out


def filter_recent(posts: list[Post], days: int) -> list[Post]:
    """只保留最近 days 天（含今天）的讨论；days<=0 表示不限时间。

    这是"只关注最新情绪"的落地：把"已平安落地"之类陈年旧事挡在窗口之外，
    让情绪指数、信号与结论都基于近期讨论。无法解析时间的帖子在限定时会被剔除。
    """
    if days <= 0:
        return posts
    cutoff = datetime.now(_TZ).date() - timedelta(days=days - 1)
    kept: list[Post] = []
    for p in posts:
        try:
            day = date.fromisoformat((p.timestamp or "")[:10])
        except ValueError:
            continue
        if day >= cutoff:
            kept.append(p)
    return kept


def expand_topic_tokens(topic: str) -> list[str]:
    """把用户输入的话题切分为关键词，并做同义词扩展。

    用户输入「财报」时，自动补上「业绩/营收/利润/年报/季报…」等同义表达，
    避免因措辞不同漏检相关讨论。返回的关键词已去重并保留原大小写。
    """
    raw = [t for t in re.split(r"[\s,，、;；/|·]+", topic.strip()) if len(t) >= 2]
    if not raw:
        return []
    expanded: list[str] = list(raw)
    for t in raw:
        tl = t.lower()
        for group in _TOPIC_SYNONYMS:
            if any(tl == g.lower() for g in group):
                expanded.extend(group)
    # 去重，保持顺序
    seen: set[str] = set()
    out: list[str] = []
    for t in expanded:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def filter_topic(posts: list[Post], topic: str) -> list[Post]:
    """只保留与指定事件/话题相关的讨论（关键词匹配，含同义词扩展）。

    这是"进一步讨论"的落地：在整体情绪分析之后，用户可以就某行业的**具体话题**
    继续追问。话题按空白/标点切分为多个关键词，并自动扩展同义词；命中了其中任意
    一个关键词的讨论即保留。这样"财报"会同时覆盖"业绩/营收/年报"等相关表达。
    """
    tokens = expand_topic_tokens(topic)
    if not tokens:
        return posts
    lowered = [t.lower() for t in tokens]
    return [p for p in posts if any(t in p.content.lower() for t in lowered)]


def run(entity: str, source: str = "sample", config: dict[str, Any] | None = None,
        out_dir: str = DEFAULT_OUT, verbose: bool = True,
        recent_days: int = 30, topic: str | None = None,
        label: str | None = None,
        return_analyzed: bool = False) -> tuple[Report, str, str] | tuple[Report, str, str, list[AnalyzedPost]]:
    config = config or {}
    collector = build_collector(source, config)

    if verbose:
        print(f"[1/5] 采集（来源：{source}）…")
    entity_name, raw_posts = collector.fetch(entity)
    if label:
        entity_name = label
    if verbose:
        print(f"      行业：{entity_name}　原始帖子：{len(raw_posts)} 条")

    if verbose:
        print("[2/5] 清洗去噪…")
    posts = clean_posts(raw_posts)
    posts = filter_noise(posts, entity_name)
    if verbose:
        print(f"      清洗后：{len(posts)} 条")
    if not posts:
        raise ValueError("清洗后无有效帖子，请检查数据源或关键词。")

    if recent_days > 0:
        posts = filter_recent(posts, recent_days)
        if verbose:
            print(f"      近 {recent_days} 天：{len(posts)} 条")
        if not posts:
            raise ValueError(f"近 {recent_days} 天内无相关讨论，"
                             f"请放宽时间范围（--recent-days）或更换数据源。")

    if topic:
        posts = filter_topic(posts, topic)
        if verbose:
            print(f"      话题「{topic}」：{len(posts)} 条")
        if not posts:
            raise ValueError(f"未找到与话题「{topic}」相关的讨论，"
                             f"可换用更常见的关键词（多个关键词用空格分隔）。")

    if verbose:
        print("[3/5] 分析（情绪 + 信号）…")
    analyzer = build_analyzer(config, verbose=verbose)
    if verbose:
        print(f"      引擎：{analyzer.name}")
    if isinstance(analyzer, LLMAnalyzer):
        analyzed = analyzer.analyze(posts, entity_name)
    else:
        analyzed = analyzer.analyze(posts)

    if verbose:
        print("[4/5] 聚合与结论…")
    report = build_report(entity_name, source, analyzed, recent_days=recent_days,
                          engine=analyzer.name)

    # 结论文案"现场总结"：启用 LLM 时由大模型生成，否则沿用规则组合的结果。
    try:
        summary = analyzer.summarize({
            "entity": entity_name,
            "window": recent_days if recent_days > 0 else "不限",
            "sentiment": f"{report.sentiment_index:+.2f}",
            "pos": f"{report.positive_ratio:.0%}",
            "neu": f"{report.neutral_ratio:.0%}",
            "neg": f"{report.negative_ratio:.0%}",
            "consensus": f"{report.consensus:.0%}",
            "signals": "、".join(s.name for s in report.signals[:3]) or "无明显主导信号",
        })
    except Exception:  # noqa: BLE001 —— 增强失败不影响主流程
        summary = None
    if summary:
        report.verdict = summary

    used = getattr(collector, "used", None)
    if used:
        report.source_detail = " / ".join(used)
        failed = getattr(collector, "failed", {}) or {}
        if failed and verbose:
            print(f"      多源命中：{report.source_detail}（未命中：{', '.join(failed)}）")

    if verbose:
        print("[5/5] 生成报告…")
    os.makedirs(out_dir, exist_ok=True)
    slug = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", entity_name).strip("_") or "report"
    md_path = os.path.join(out_dir, f"{slug}_行业情绪尽调报告.md")
    json_path = os.path.join(out_dir, f"{slug}_行业情绪尽调报告.json")

    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(report.to_dict(), fh, ensure_ascii=False, indent=2)

    if verbose:
        print(f"      结论：{report.verdict}（情绪指数 {report.sentiment_index:+.2f}）")
        print(f"      报告：{md_path}")
    if return_analyzed:
        return report, md_path, json_path, analyzed
    return report, md_path, json_path


def run_followup(entity: str, topic: str, analyzed: list[AnalyzedPost],
                 source: str = "all", recent_days: int = 30,
                 out_dir: str = DEFAULT_OUT, verbose: bool = False,
                 label: str | None = None, engine: str = "") -> tuple[Report, str, str, int, int]:
    """「进一步讨论」快速路径：基于已分析的帖子，按话题过滤后重新生成报告。

    与 `run()` 的区别：
    - 不重新采集数据，直接复用上次分析得到的 `analyzed` 列表（含逐帖情绪/信号）；
    - 只按话题关键词过滤帖子子集，再调用 `build_report` 重新聚合；
    - 速度从"重新采集+分析"的数十秒降到毫秒级，适合网页上连续追问不同事件。

    返回：(report, md_path, json_path, matched_count, total_count)
    """
    total = len(analyzed)
    tokens = expand_topic_tokens(topic)
    lowered = [t.lower() for t in tokens]
    if lowered:
        filtered = [a for a in analyzed
                    if any(t in a.post.content.lower() for t in lowered)]
    else:
        filtered = list(analyzed)
    matched = len(filtered)

    if not filtered:
        raise ValueError(
            f"未找到与话题「{topic}」相关的讨论，可换用更常见的关键词"
            f"（多个关键词用空格分隔，如「财报 业绩」）。")

    name = label or f"{entity} · {topic}"
    report = build_report(name, source, filtered, recent_days=recent_days, engine=engine)

    os.makedirs(out_dir, exist_ok=True)
    slug = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", name).strip("_") or "report"
    md_path = os.path.join(out_dir, f"{slug}_行业情绪尽调报告.md")
    json_path = os.path.join(out_dir, f"{slug}_行业情绪尽调报告.json")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(report.to_dict(), fh, ensure_ascii=False, indent=2)

    if verbose:
        print(f"[followup] 话题「{topic}」命中 {matched}/{total} 条，"
              f"情绪指数 {report.sentiment_index:+.2f}")
    return report, md_path, json_path, matched, total
