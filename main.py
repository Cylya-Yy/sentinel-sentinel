"""哨兵 · 行业情绪尽调智能体 —— 命令行入口。

用法示例：
    python main.py --list                                  # 列出演示案例与可用数据源
    python main.py --case jack_ma --recent-days 0           # 回看演示案例（不限时间）
    python main.py --source news --entity "新能源汽车"       # 用真实资讯做尽调（免密钥）
    python main.py --source weibo --entity "新能源汽车"      # 用微博实时热搜做尽调
    python main.py --source hn --entity "ev battery"        # 用 Hacker News 讨论做尽调
    python main.py --source guba --entity "白酒"             # 用东方财富股吧帖子做尽调（评论级）
    python main.py --source bing --entity "光伏"             # 用 Bing 新闻 RSS 做尽调
    python main.py --source ths --entity "半导体"            # 用同花顺实时财经资讯做尽调
    python main.py --source tieba --entity "白酒"            # 用百度贴吧大众讨论做尽调
    python main.py --source web --entity "新能源汽车 产业链"  # 用网页搜索覆盖论坛/博客的泛讨论
    python main.py --source v2ex --entity "人工智能"          # 用 V2EX 网友讨论做尽调（评论级）
    python main.py --source juejin --entity "人工智能"        # 用掘金开发者讨论做尽调
    python main.py --source csdn --entity "人工智能"          # 用 CSDN 社区讨论做尽调
    python main.py --source all --entity "新能源汽车"         # 多源聚合，尽可能多途径收集情绪
    python main.py --source all --entity "白酒" --topic "政策 库存"   # 进一步讨论：只看某具体话题
    python main.py --source search --config config.json --entity "某行业"   # 接数据供应商 API
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.collectors import SOURCES, SampleCollector  # noqa: E402
from src.pipeline import DEFAULT_OUT, run  # noqa: E402

_SOURCE_DESC = {
    "sample": "内置演示数据集（离线，用于快速体验）",
    "news": "Google News RSS 真实资讯（免密钥，支持中文，实体定向）",
    "weibo": "微博实时热搜榜（免密钥，中文热点）",
    "hn": "Hacker News 讨论（免密钥，海外科技/中概视角）",
    "guba": "东方财富股吧帖子（免密钥，评论级中文散户讨论）",
    "bing": "Bing 新闻 RSS（免密钥，多语言资讯）",
    "ths": "同花顺实时快讯（免密钥，JSON 接口）",
    "tieba": "百度贴吧讨论（免密钥，大众讨论：行业/公司/产品）",
    "web": "Bing 网页搜索 RSS（免密钥，覆盖论坛/博客/资讯的泛讨论）",
    "v2ex": "V2EX 社区讨论（免密钥，网友讨论：技术/投资/生活，评论级）",
    "juejin": "掘金社区讨论（免密钥，开发者/科技圈对行业与产品的讨论）",
    "csdn": "CSDN 社区讨论（免密钥，问答/博客的泛网友讨论）",
    "all": "多源聚合（并发）：一次合并 guba/tieba/v2ex/juejin/csdn/hn/weibo/news/bing/web/ths，最大化网友讨论样本",
    "search": "通用搜索/舆情接口（对接数据供应商，需 config 提供 search 块）",
}


def _print_banner() -> None:
    print("=" * 64)
    print("  哨兵 Sentinel · 行业情绪尽调智能体")
    print("  从网友讨论中提取行业情绪，补足传统尽调看不到的信号")
    print("=" * 64)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="行业情绪尽调智能体：采集公开讨论 -> 情绪与信号分析 -> 尽调报告")
    parser.add_argument("--entity", help="目标行业名称或演示案例 key")
    parser.add_argument("--case", help="内置演示案例 key（等同 --entity）")
    parser.add_argument("--source", default="sample", choices=SOURCES,
                        help="数据来源：sample / news / weibo / hn / guba / bing / ths / tieba / web / "
                             "v2ex / juejin / csdn / all / search")
    parser.add_argument("--config", help="配置文件路径（JSON），用于 search 源或开启 LLM")
    parser.add_argument("--recent-days", type=int, default=30,
                        help="只分析最近 N 天的讨论（默认 30；填 0 表示不限，可完整回看历史案例）")
    parser.add_argument("--topic", help="进一步讨论：只分析某个具体事件/话题的情绪"
                                        "（多个关键词用空格分隔，如 --topic \"蚂蚁 整改\"）")
    parser.add_argument("--out", default=DEFAULT_OUT, help="报告输出目录")
    parser.add_argument("--list", action="store_true", help="列出演示案例与可用数据源")
    parser.add_argument("--quiet", action="store_true", help="精简输出")
    args = parser.parse_args()

    if args.list:
        cases = SampleCollector().available()
        print("内置演示案例（--case）：")
        for c in cases:
            print(f"  - {c}")
        print("\n可用数据源（--source）：")
        for s in SOURCES:
            print(f"  - {s:<7} {_SOURCE_DESC.get(s, '')}")
        return 0

    entity = args.case or args.entity
    if not entity:
        parser.error("请通过 --entity 或 --case 指定行业，或使用 --list 查看演示案例。")

    config = {}
    if args.config:
        with open(args.config, "r", encoding="utf-8") as fh:
            config = json.load(fh)

    verbose = not args.quiet
    if verbose:
        _print_banner()

    try:
        report, md_path, json_path = run(entity, args.source, config, args.out, verbose,
                                         recent_days=args.recent_days, topic=args.topic,
                                         label=(f"{entity} · {args.topic}" if args.topic else None))
    except Exception as exc:  # 面向 CLI 的友好错误
        print(f"\n[错误] {exc}", file=sys.stderr)
        return 1

    if verbose:
        print("-" * 64)
    print(f"结论：{report.verdict}")
    print(f"情绪指数：{report.sentiment_index:+.2f} | 共识度：{report.consensus:.0%} | 置信度：{report.confidence:.0%}")
    if verbose:
        print(f"Markdown 报告：{md_path}")
        print(f"JSON 数据：{json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
