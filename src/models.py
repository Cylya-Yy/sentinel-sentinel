"""核心数据模型。

数据流：Post(原始帖子) -> AnalyzedPost(带情绪与信号) -> SignalStat/Report(聚合产物)。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class Post:
    """一条来自任一平台的原始讨论（帖子/评论/转发）。"""

    id: str
    platform: str            # 平台标识，如 weibo/xueqiu/guba/zhihu/douyin
    author: str
    content: str
    timestamp: str           # ISO 8601，如 2021-01-20T10:30:00
    likes: int = 0
    comments: int = 0
    reposts: int = 0
    url: str = ""

    @property
    def engagement(self) -> int:
        """互动热度权重：评论>转发>点赞，反映讨论的实际影响面。"""
        return self.likes + self.comments * 3 + self.reposts * 2

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Post":
        known = {f: d.get(f) for f in cls.__dataclass_fields__ if f in d}
        return cls(**known)  # type: ignore[arg-type]


@dataclass
class AnalyzedPost:
    """一条经过分析、附带情绪与信号标签的帖子。"""

    post: Post
    sentiment: float          # -1(极度负面) ~ 1(极度正面)
    intensity: float          # 0 ~ 1，情绪强度（措辞激烈程度）
    signals: list[str] = field(default_factory=list)       # 命中的信号维度 key
    matched_keywords: list[str] = field(default_factory=list)
    rationale: str = ""       # 判定理由（规则命中说明或 LLM 解读）
    direction_unclear: bool = False   # 方向不明：指代不清/疑问句式，无法判定褒贬

    @property
    def label(self) -> str:
        if self.direction_unclear:
            return "方向不明"
        if self.sentiment >= 0.25:
            return "正面"
        if self.sentiment <= -0.25:
            return "负面"
        return "中性"


@dataclass
class SignalStat:
    """单个信号维度的聚合统计。"""

    key: str
    name: str
    description: str
    post_count: int           # 命中帖子数
    weighted_count: float     # 按互动热度加权后的覆盖量
    strength: float           # 0 ~ 1，归一化后的信号强度
    avg_sentiment: float      # 命中帖子的平均情绪
    top_posts: list[AnalyzedPost] = field(default_factory=list)


@dataclass
class Report:
    """一份完整的行业情绪尽调报告。"""

    entity: str
    generated_at: str
    source: str
    post_count: int
    analyzed_count: int

    # 总体情绪
    sentiment_index: float            # -1 ~ 1，加权情绪指数
    positive_ratio: float
    negative_ratio: float
    neutral_ratio: float
    consensus: float                  # 0 ~ 1，共识度（越高越一致）

    # 结论
    verdict: str                      # 结论等级
    verdict_level: str                # safe/watch/warning
    confidence: float                 # 0 ~ 1

    source_detail: str = ""           # 多源场景下的来源明细（如 "news / bing / guba"）
    engine: str = ""                  # 分析引擎：rule（离线规则库）/ llm（语义增强）
    direction_unclear_ratio: float = 0.0   # 方向不明占比（不计入正/负/中性三档）
    signals: list[SignalStat] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    concentration: dict[str, Any] = field(default_factory=dict)  # 讨论集中度核查结果
    evidence: list[AnalyzedPost] = field(default_factory=list)   # 关键证据链
    risks: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
