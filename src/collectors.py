"""采集层：负责把"各平台的讨论"统一成 Post 列表。

设计原则：采集器可插拔。内置：
  - SampleCollector   —— 内置演示数据集，保证离线可跑通全流程。
  - NewsRSSCollector  —— Google News RSS（免密钥，支持中文，实体定向）。
  - WeiboHotCollector —— 微博热搜榜（免密钥，实时中文热点）。
  - HNCollector       —— Hacker News 讨论（免密钥，海外科技/中概视角）。
  - GubaCollector     —— 东方财富股吧帖子（免密钥，评论级中文散户讨论）。
  - BingNewsCollector —— Bing 新闻 RSS（免密钥，多语言资讯）。
  - ThsNewsCollector  —— 同花顺实时财经资讯（免密钥，GBK 页面抓取）。
  - TiebaCollector    —— 百度贴吧讨论（免密钥，移动端 JSON，大众讨论）。
  - WebSearchCollector —— Bing 网页搜索 RSS（免密钥，覆盖论坛/博客/资讯的大众讨论）。
  - V2exCollector     —— V2EX 社区讨论（免密钥，sov2ex 搜索，评论级网友讨论）。
  - JuejinCollector   —— 掘金社区讨论（免密钥，公开搜索 API，开发者/科技圈讨论）。
  - CsdnCollector     —— CSDN 社区讨论（免密钥，公开搜索 API，问答/博客泛讨论）。
  - MultiCollector    —— 多源聚合（all），一次并发合并多个免密钥源，最大化情绪样本。
  - SearchCollector   —— 通用搜索/舆情接口（对接真实数据供应商，需配置 endpoint）。

"评论级"数据（股吧帖子 / 贴吧 / V2EX / 掘金 / CSDN / HN 等）情绪最丰富：
这些社区已内置免密钥采集，是"网友讨论"的主力来源，不受限于新闻与报道。
微博正文、雪球、Reddit 等需登录/鉴权或存在 WAF/SSL 的平台，建议接入合规的
第三方舆情 API，通过 SearchCollector 统一进入分析链路。
选型与合规要求见 docs/采集方案设计.md。
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree as ET

from .models import Post

SAMPLE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "samples")
_TZ = timezone(timedelta(hours=8))
_TAG = re.compile(r"<[^>]+>")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def _http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _clean(text: str | None) -> str:
    if not text:
        return ""
    return _TAG.sub("", text).replace("&nbsp;", " ").strip()


def _iso(dt: datetime | None) -> str:
    return dt.astimezone(_TZ).strftime("%Y-%m-%dT%H:%M:%S") if dt else ""


def _dig(obj: Any, path: str) -> Any:
    """按点号路径取嵌套字段，如 'user.screen_name'；缺失返回 None。"""
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _int(v: Any) -> int:
    """宽松转整数：兼容 '12' / '12.0' / None / 非数字。"""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


class Collector:
    """采集器基类。"""

    name = "base"

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        """返回 (解析后的实体名, 帖子列表)。"""
        raise NotImplementedError


class SampleCollector(Collector):
    """从内置演示数据集加载讨论。"""

    name = "sample"

    def __init__(self, data_dir: str = SAMPLE_DIR):
        self.data_dir = data_dir

    def available(self) -> list[str]:
        if not os.path.isdir(self.data_dir):
            return []
        return sorted(
            f[:-5] for f in os.listdir(self.data_dir) if f.endswith(".json")
        )

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        key = entity.strip()
        path = os.path.join(self.data_dir, f"{key}.json")
        if not os.path.exists(path):
            hits = [c for c in self.available() if key in c]
            if len(hits) == 1:
                path = os.path.join(self.data_dir, f"{hits[0]}.json")
            else:
                raise FileNotFoundError(
                    f"未找到演示案例 '{key}'。可用案例：{', '.join(self.available()) or '（无）'}"
                )
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        entity_name = payload.get("entity", key)
        posts = [Post.from_dict(p) for p in payload.get("posts", [])]
        return entity_name, posts


class NewsRSSCollector(Collector):
    """Google News RSS 采集器（免密钥）。

    以实体名为关键词检索全球资讯（默认中文语境），把新闻标题作为情绪载体。
    传媒报道的口径本身携带"政策解读 / 资本动作 / 权威接触"等信号。
    也可通过 feed_url 接入任意 RSS/Atom 源（如自建 RSSHub 或数据供应商 feed）。
    """

    name = "news"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.feed_url: str = cfg.get("feed_url", "")
        self.hl: str = cfg.get("lang", "zh-CN")
        self.gl: str = cfg.get("region", "CN")
        self.ceid: str = cfg.get("ceid", "CN:zh-Hans")
        self.max_results: int = cfg.get("max_results", 100)
        self.timeout: int = cfg.get("timeout", 15)

    def _url(self, entity: str) -> str:
        if self.feed_url:
            return self.feed_url
        return ("https://news.google.com/rss/search?q="
                f"{urllib.parse.quote(entity)}&hl={self.hl}&gl={self.gl}&ceid={self.ceid}")

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        raw = _http_get(self._url(entity), timeout=self.timeout)
        root = ET.fromstring(raw)
        items = root.findall(".//item")[: self.max_results]
        posts: list[Post] = []
        for i, it in enumerate(items):
            title = _clean(it.findtext("title"))
            if not title:
                continue
            source = it.find("source")
            author = _clean(source.text) if source is not None else "媒体"
            link = (it.findtext("link") or "").strip()
            try:
                pub = parsedate_to_datetime(it.findtext("pubDate") or "")
            except (TypeError, ValueError):
                pub = None
            desc = _clean(it.findtext("description"))
            # 标题承载主要情绪信息；描述若与标题不同则补充
            content = title if desc in ("", title) else f"{title}。{desc}"
            posts.append(Post(
                id=(it.findtext("guid") or f"news-{i}")[:80],
                platform="news",
                author=author,
                content=content,
                timestamp=_iso(pub),
                url=link,
            ))
        return entity, posts


class WeiboHotCollector(Collector):
    """微博热搜榜采集器（免密钥）。

    抓取微博实时热搜词条，并按实体关键词过滤，用于捕捉突发舆情与热搜话题。
    注意：只包含"话题词"，不含博文正文；深度情绪请配合 news 或第三方评论 API。
    """

    name = "weibo"

    HOT_URL = "https://weibo.com/ajax/side/hotSearch"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.max_results: int = cfg.get("max_results", 50)
        self.timeout: int = cfg.get("timeout", 15)

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        raw = _http_get(self.HOT_URL, headers={"Referer": "https://weibo.com/"}, timeout=self.timeout)
        data = json.loads(raw.decode("utf-8")).get("data", {})
        entries = list(data.get("realtime", [])) + list(data.get("hotgovs", []))

        key = entity.strip().lower()
        now = _iso(datetime.now(_TZ))
        posts: list[Post] = []
        for i, e in enumerate(entries):
            word = _clean(e.get("word") or e.get("name") or "")
            note = _clean(e.get("note") or "")
            if not word:
                continue
            if key and key not in word.lower() and key not in note.lower():
                continue
            heat = int(e.get("num") or e.get("raw_hot") or 0)
            text = word if not note else f"{word} {note}"
            posts.append(Post(
                id=f"weibo-hot-{i}",
                platform="weibo",
                author="微博热搜",
                content=text,
                timestamp=now,
                likes=heat,
                url=f"https://s.weibo.com/weibo?q={urllib.parse.quote(word)}",
            ))
        if not posts:
            raise ValueError(
                f"微博实时热搜中未找到与 '{entity}' 相关的词条。"
                "热搜为全网公共榜，实体需正处热点才会出现；建议改用 --source news。")
        return entity, posts[: self.max_results]


class HNCollector(Collector):
    """Hacker News 讨论采集器（免密钥，Algolia 公开 API）。

    适合观察海外科技圈与中概股相关讨论的情绪。返回真实帖子与热度。
    """

    name = "hn"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.max_results: int = cfg.get("max_results", 100)
        self.timeout: int = cfg.get("timeout", 15)
        self.tags: str = cfg.get("tags", "story")

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        url = ("https://hn.algolia.com/api/v1/search?"
               f"query={urllib.parse.quote(entity)}&tags={self.tags}&hitsPerPage={self.max_results}")
        data = json.loads(_http_get(url, timeout=self.timeout).decode("utf-8"))
        posts: list[Post] = []
        for h in data.get("hits", []):
            title = _clean(h.get("title") or h.get("story_title"))
            if not title:
                continue
            oid = str(h.get("objectID"))
            body = _clean(h.get("story_text"))
            posts.append(Post(
                id=oid,
                platform="hn",
                author=h.get("author") or "anonymous",
                content=title if not body else f"{title}。{body}",
                timestamp=(h.get("created_at") or "")[:19],
                likes=int(h.get("points") or 0),
                comments=int(h.get("num_comments") or 0),
                url=h.get("url") or f"https://news.ycombinator.com/item?id={oid}",
            ))
        return entity, posts


class GubaCollector(Collector):
    """东方财富股吧采集器（免密钥，评论级：股吧帖子）。

    股吧是 A股/港股/美股散户讨论最集中的社区，帖子标题即"网友评论"，
    情绪与信号远比热搜词条丰富。流程：实体名 -> 证券代码（东方财富搜索接口）
    -> 股吧板块列表页（内嵌 article_list JSON）。
    """

    name = "guba"

    LIST_URL = "https://guba.eastmoney.com/list,{code},f_{page}.html"
    SUGGEST_URL = "https://searchapi.eastmoney.com/api/suggest/get"
    _TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"   # 东方财富公开搜索 token
    _ARTICLE = re.compile(r"article_list\s*=\s*(\{.*?\});", re.S)
    _TYPE_ORDER = {"沪A": 0, "深A": 0, "京A": 0, "港股": 1, "美股": 2}

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.code: str = str(cfg.get("code") or "").strip()
        self.pages: int = int(cfg.get("pages", 2))
        self.max_results: int = int(cfg.get("max_results", 100))
        self.timeout: int = int(cfg.get("timeout", 15))

    def _resolve_code(self, entity: str) -> str:
        if self.code:
            return self.code
        key = entity.strip()
        if re.fullmatch(r"\d{5,6}|[A-Za-z]{1,6}", key):   # 已是代码
            return key.upper()
        url = (f"{self.SUGGEST_URL}?input={urllib.parse.quote(key)}"
               f"&type=14&token={self._TOKEN}&count=10")
        data = json.loads(_http_get(url, timeout=self.timeout).decode("utf-8"))
        rows = (data.get("QuotationCodeTable") or {}).get("Data") or []
        if not rows:
            raise ValueError(f"东方财富未找到与 '{entity}' 匹配的证券；可用 config.guba.code 直接指定代码。")
        rows.sort(key=lambda r: self._TYPE_ORDER.get(r.get("SecurityTypeName"), 9))
        return str(rows[0].get("Code"))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        code = self._resolve_code(entity)
        posts: list[Post] = []
        for page in range(1, self.pages + 1):
            html = _http_get(self.LIST_URL.format(code=code, page=page),
                             timeout=self.timeout).decode("utf-8", "ignore")
            m = self._ARTICLE.search(html)
            if not m:
                if page == 1:
                    raise ValueError(f"股吧板块 {code} 未返回帖子数据（可能代码无效）。")
                break
            for it in json.loads(m.group(1)).get("re", []):
                title = _clean(it.get("post_title"))
                if not title:
                    continue
                pid = str(it.get("post_id"))
                posts.append(Post(
                    id=f"guba-{pid}",
                    platform="guba",
                    author=_clean(it.get("user_nickname")) or "股吧用户",
                    content=title,
                    timestamp=(it.get("post_publish_time") or "").replace(" ", "T"),
                    likes=int(it.get("post_click_count") or 0),
                    comments=int(it.get("post_comment_count") or 0),
                    reposts=int(it.get("post_forward_count") or 0),
                    url=it.get("art_unique_url") or f"https://guba.eastmoney.com/news,{code},{pid}.html",
                ))
            if len(posts) >= self.max_results:
                break
        if not posts:
            raise ValueError(f"股吧板块 {code} 暂无有效帖子。")
        return entity, posts[: self.max_results]


class SearchCollector(Collector):
    """通用搜索/舆情接口采集器。

    对接任意返回 JSON 的搜索接口：配置 endpoint、鉴权头与字段映射即可。
    这样设计是为了避免把某个平台的专用逻辑硬编码进来 —— 真实接入时，
    你可以让上游服务（自建爬虫、第三方舆情 API、数据供应商）统一输出本智能体
    约定的 JSON 结构，本类只负责拉取与字段归一化。
    """

    name = "search"

    def __init__(self, config: dict[str, Any]):
        self.cfg = config
        self.endpoint: str = config["endpoint"]
        self.method: str = config.get("method", "GET").upper()
        self.headers: dict[str, str] = config.get("headers", {})
        self.params: dict[str, Any] = config.get("params", {})
        self.query_field: str = config.get("query_field", "q")
        self.results_path: str = config.get("results_path", "data")
        # 把接口返回的字段映射到 Post 字段
        self.field_map: dict[str, str] = config.get("field_map", {
            "id": "id", "content": "content", "author": "author",
            "timestamp": "created_at", "platform": "platform",
            "likes": "like_count", "comments": "comment_count",
            "reposts": "repost_count", "url": "url",
        })
        self.max_results: int = config.get("max_results", 200)
        # 可选分页：{"param": "page", "start": 1, "pages": 3,
        #          "page_size_param": "limit", "page_size": 50}
        self.pagination: dict[str, Any] = config.get("pagination") or {}

    def _request(self, entity: str, extra: dict[str, Any] | None = None) -> Any:
        params = dict(self.params)
        params[self.query_field] = entity
        if extra:
            params.update(extra)
        headers = {"Accept": "application/json", **self.headers}

        if self.method == "POST":
            body = json.dumps(params).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
            req = urllib.request.Request(self.endpoint, data=body, headers=headers, method="POST")
        else:
            url = f"{self.endpoint}?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url, headers=headers, method="GET")

        with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 20)) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _extract_list(self, payload: Any) -> list[dict]:
        cur = payload
        for part in self.results_path.split("."):
            if not part:
                continue
            if isinstance(cur, dict):
                cur = cur.get(part, [])
            else:
                break
        if isinstance(cur, dict):
            cur = list(cur.values())
        return list(cur) if isinstance(cur, list) else []

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        rows: list[dict] = []
        if self.pagination:
            param = self.pagination.get("param", "page")
            start = int(self.pagination.get("start", 1))
            pages = int(self.pagination.get("pages", 1))
            size_param = self.pagination.get("page_size_param")
            size = self.pagination.get("page_size")
            for i in range(pages):
                extra: dict[str, Any] = {param: start + i}
                if size_param and size is not None:
                    extra[size_param] = size
                batch = self._extract_list(self._request(entity, extra))
                if not batch:
                    break
                rows.extend(batch)
                if len(rows) >= self.max_results:
                    break
        else:
            rows = self._extract_list(self._request(entity))
        rows = rows[: self.max_results]
        posts: list[Post] = []
        for i, row in enumerate(rows):
            try:
                fields = {}
                for target, src_col in self.field_map.items():
                    fields[target] = _dig(row, src_col)
                fields["id"] = str(fields.get("id") or f"search-{i}")
                fields["content"] = (fields.get("content") or "").strip()
                if not fields["content"]:
                    continue
                posts.append(Post(
                    id=fields["id"],
                    platform=fields.get("platform") or "search",
                    author=fields.get("author") or "匿名",
                    content=fields["content"],
                    timestamp=str(fields.get("timestamp") or ""),
                    likes=int(fields.get("likes") or 0),
                    comments=int(fields.get("comments") or 0),
                    reposts=int(fields.get("reposts") or 0),
                    url=fields.get("url") or "",
                ))
            except (TypeError, ValueError):
                continue
        return entity, posts


class BingNewsCollector(Collector):
    """Bing 新闻 RSS 采集器（免密钥，多语言）。

    与 Google News RSS 互补：可切换市场（mkt）覆盖中英文语境，
    作为资讯侧的第二路情绪来源。
    """

    name = "bing"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.mkt: str = cfg.get("mkt", "")
        self.max_results: int = cfg.get("max_results", 100)
        self.timeout: int = cfg.get("timeout", 15)

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        url = f"https://www.bing.com/news/search?q={urllib.parse.quote(entity)}&format=RSS"
        if self.mkt:
            url += f"&mkt={self.mkt}"
        raw = _http_get(url, headers={"Accept-Language": "zh-CN,zh;q=0.9"}, timeout=self.timeout)
        root = ET.fromstring(raw)
        posts: list[Post] = []
        for i, it in enumerate(root.findall(".//item")[: self.max_results]):
            title = _clean(it.findtext("title"))
            if not title:
                continue
            desc = _clean(it.findtext("description"))
            link = (it.findtext("link") or "").strip()
            try:
                pub = parsedate_to_datetime(it.findtext("pubDate") or "")
            except (TypeError, ValueError):
                pub = None
            content = title if desc in ("", title) else f"{title}。{desc}"
            posts.append(Post(
                id=f"bing-{i}",
                platform="bing",
                author="Bing新闻",
                content=content,
                timestamp=_iso(pub),
                url=link,
            ))
        return entity, posts


class ThsNewsCollector(Collector):
    """同花顺实时快讯采集器（免密钥，JSON 接口，多页抓取 + 关键词过滤）。

    同花顺"实时快讯"聚合上市公司公告/资本动作/政策等硬信息，
    标题与摘要携带"资本动作 / 政策解读"信号；按实体关键词跨页过滤后入库。
    """

    name = "ths"

    URL = "https://news.10jqka.com.cn/tapp/news/push/stock/"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.pages: int = int(cfg.get("pages", 5))
        self.page_size: int = int(cfg.get("page_size", 50))
        self.max_results: int = int(cfg.get("max_results", 100))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        key = entity.strip()
        posts: list[Post] = []
        for page in range(1, self.pages + 1):
            url = f"{self.URL}?page={page}&pagesize={self.page_size}"
            raw = _http_get(url, headers={"Referer": "https://news.10jqka.com.cn/"},
                            timeout=self.timeout)
            items = (json.loads(raw.decode("utf-8", "ignore")).get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                title = _clean(it.get("title"))
                digest = _clean(it.get("digest"))
                hay = f"{title} {digest} {it.get('stock') or ''}"
                if not title or (key and key not in hay):
                    continue
                ctime = it.get("ctime")
                try:
                    ts = datetime.fromtimestamp(int(ctime), _TZ).strftime("%Y-%m-%dT%H:%M:%S")
                except (TypeError, ValueError):
                    ts = ""
                posts.append(Post(
                    id=f"ths-{it.get('id')}",
                    platform="ths",
                    author=_clean(it.get("source")) or "同花顺快讯",
                    content=title if not digest else f"{title}。{digest}",
                    timestamp=ts,
                    url=it.get("url") or "",
                ))
            if len(posts) >= self.max_results:
                break
        if not posts:
            raise ValueError(f"同花顺快讯中未找到与 '{entity}' 相关的条目。")
        return entity, posts[: self.max_results]


class TiebaCollector(Collector):
    """百度贴吧采集器（免密钥，移动端 JSON，评论级大众讨论）。

    贴吧是围绕行业 / 公司 / 产品的"大众讨论聚集地"，与股吧的散户视角互补：
    这里既有投资者，也有消费者与普通网友，适合捕捉对某行业整体、龙头企业、
    主要产品的讨论与情绪。接口：移动端搜索 thread JSON（data.post_list）。
    """

    name = "tieba"

    SEARCH_URL = "https://tieba.baidu.com/mo/q/search/thread"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.pages: int = int(cfg.get("pages", 2))
        self.page_size: int = int(cfg.get("page_size", 20))
        self.max_results: int = int(cfg.get("max_results", 100))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        posts: list[Post] = []
        for page in range(self.pages):
            query = urllib.parse.urlencode({"word": entity, "pn": page, "rn": self.page_size})
            raw = _http_get(f"{self.SEARCH_URL}?{query}",
                            headers={"Referer": "https://tieba.baidu.com/"}, timeout=self.timeout)
            items = (json.loads(raw.decode("utf-8", "ignore")).get("data") or {}).get("post_list") or []
            if not items:
                break
            for it in items:
                title = _clean(it.get("title"))
                content = _clean(it.get("content"))
                text = title if not content else f"{title}。{content}"
                if not text:
                    continue
                pid = it.get("pid") or it.get("tid") or f"{page}-{len(posts)}"
                try:
                    stamp = datetime.fromtimestamp(
                        int(it.get("time") or it.get("create_time")), _TZ
                    ).strftime("%Y-%m-%dT%H:%M:%S")
                except (TypeError, ValueError):
                    stamp = ""
                tid = it.get("tid") or ""
                posts.append(Post(
                    id=f"tieba-{pid}",
                    platform="tieba",
                    author=str(_dig(it, "user.user_name") or "贴吧用户"),
                    content=text,
                    timestamp=stamp,
                    likes=int(it.get("agree") or 0),
                    comments=int(it.get("reply_num") or 0),
                    url=it.get("url") or (f"https://tieba.baidu.com/p/{tid}" if tid else ""),
                ))
            if len(posts) >= self.max_results:
                break
        if not posts:
            raise ValueError(f"贴吧中未找到与 '{entity}' 相关的讨论。")
        return entity, posts[: self.max_results]


class WebSearchCollector(Collector):
    """网页搜索采集器（免密钥，Bing Web RSS）。

    面向"行业 / 龙头企业 / 主要产品"的大众讨论：网页搜索覆盖论坛、博客、
    门户与资讯，突破股吧"只谈股票"的边界，补充行业口碑、企业评价等泛讨论信号。
    """

    name = "web"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.mkt: str = cfg.get("mkt", "")
        self.max_results: int = int(cfg.get("max_results", 100))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        url = f"https://www.bing.com/search?q={urllib.parse.quote(entity)}&format=RSS"
        if self.mkt:
            url += f"&mkt={self.mkt}"
        raw = _http_get(url, headers={"Accept-Language": "zh-CN,zh;q=0.9"}, timeout=self.timeout)
        root = ET.fromstring(raw)
        posts: list[Post] = []
        for i, it in enumerate(root.findall(".//item")[: self.max_results]):
            title = _clean(it.findtext("title"))
            if not title:
                continue
            desc = _clean(it.findtext("description"))
            link = (it.findtext("link") or "").strip()
            try:
                pub = parsedate_to_datetime(it.findtext("pubDate") or "")
            except (TypeError, ValueError):
                pub = None
            content = title if desc in ("", title) else f"{title}。{desc}"
            posts.append(Post(
                id=f"web-{i}",
                platform="web",
                author="网页搜索",
                content=content,
                timestamp=_iso(pub),
                url=link,
            ))
        return entity, posts


class V2exCollector(Collector):
    """V2EX 社区讨论采集器（免密钥，sov2ex 搜索 API，评论级）。

    V2EX 是中文互联网里"网友真实讨论"最集中的社区之一：既有技术，也有投资、
    生活等泛话题。接口返回帖子标题、正文与回复摘要，属于**评论级**数据，
    能补充股吧/贴吧之外的另一类网友声音。
    """

    name = "v2ex"

    SEARCH_URL = "https://www.sov2ex.com/api/search"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.size: int = int(cfg.get("size", 30))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        url = f"{self.SEARCH_URL}?q={urllib.parse.quote(entity)}&size={self.size}"
        data = json.loads(_http_get(url, timeout=self.timeout).decode("utf-8", "ignore"))
        posts: list[Post] = []
        for h in data.get("hits", []):
            src = h.get("_source") or {}
            title = _clean(src.get("title"))
            body = _clean(src.get("content"))
            if not title and not body:
                continue
            tid = str(src.get("id") or h.get("_id") or len(posts))
            posts.append(Post(
                id=f"v2ex-{tid}",
                platform="v2ex",
                author=str(src.get("member") or "V2EX 用户"),
                content=title if not body else f"{title}。{body}",
                timestamp=str(src.get("created") or "")[:19],
                comments=_int(src.get("replies")),
                url=f"https://www.v2ex.com/t/{tid}",
            ))
        if not posts:
            raise ValueError(f"V2EX 中未找到与 '{entity}' 相关的讨论。")
        return entity, posts


class JuejinCollector(Collector):
    """掘金社区讨论采集器（免密钥，公开搜索 API）。

    掘金聚集了大量开发者与科技从业者，帖子标题+摘要承载对科技行业、产品、
    企业的真实评价，属于**评论级**网友讨论，对科技类行业尤其有价值。
    """

    name = "juejin"

    SEARCH_URL = "https://api.juejin.cn/search_api/v1/search"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.limit: int = int(cfg.get("limit", 30))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        url = (f"{self.SEARCH_URL}?key_word={urllib.parse.quote(entity)}"
               f"&id_type=0&cursor=0&limit={self.limit}")
        data = json.loads(_http_get(url, timeout=self.timeout).decode("utf-8", "ignore"))
        posts: list[Post] = []
        for item in data.get("data") or []:
            rm = item.get("result_model") or {}
            art = rm.get("article_info") or {}
            title = _clean(art.get("title"))
            brief = _clean(art.get("brief_content"))
            if not title:
                continue
            aid = str(art.get("article_id") or len(posts))
            try:
                ts = datetime.fromtimestamp(int(art.get("ctime")), _TZ).strftime("%Y-%m-%dT%H:%M:%S")
            except (TypeError, ValueError):
                ts = ""
            posts.append(Post(
                id=f"juejin-{aid}",
                platform="juejin",
                author=str(_dig(rm, "author_user_info.user_name") or "掘金用户"),
                content=title if not brief else f"{title}。{brief}",
                timestamp=ts,
                likes=_int(art.get("digg_count")),
                comments=_int(art.get("comment_count")),
                url=f"https://juejin.cn/post/{aid}",
            ))
        if not posts:
            raise ValueError(f"掘金中未找到与 '{entity}' 相关的讨论。")
        return entity, posts


class CsdnCollector(Collector):
    """CSDN 社区讨论采集器（免密钥，公开搜索 API）。

    CSDN 的博客/问答/帖子标题与摘要反映技术圈对产品、行业、事件的讨论，
    作为"网友讨论"的补充维度接入聚合链路。
    """

    name = "csdn"

    SEARCH_URL = "https://so.csdn.net/api/v3/search"

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.pages: int = int(cfg.get("pages", 1))
        self.timeout: int = int(cfg.get("timeout", 15))

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        posts: list[Post] = []
        for page in range(1, self.pages + 1):
            url = f"{self.SEARCH_URL}?q={urllib.parse.quote(entity)}&t=all&p={page}"
            raw = _http_get(url, headers={"Referer": "https://so.csdn.net/"},
                            timeout=self.timeout)
            rows = json.loads(raw.decode("utf-8", "ignore")).get("result_vos") or []
            if not rows:
                break
            for it in rows:
                title = _clean(it.get("title"))
                desc = _clean(it.get("description") or it.get("digest"))
                if not title:
                    continue
                pid = str(it.get("id") or len(posts))
                try:
                    ts = datetime.fromtimestamp(
                        int(it.get("create_time")) / 1000, _TZ
                    ).strftime("%Y-%m-%dT%H:%M:%S")
                except (TypeError, ValueError):
                    ts = ""
                posts.append(Post(
                    id=f"csdn-{pid}",
                    platform="csdn",
                    author=str(it.get("author") or it.get("nickname") or "CSDN 用户"),
                    content=title if not desc else f"{title}。{desc}",
                    timestamp=ts,
                    likes=_int(it.get("digg")),
                    comments=_int(it.get("comment")),
                    url=it.get("url") or "",
                ))
        if not posts:
            raise ValueError(f"CSDN 中未找到与 '{entity}' 相关的讨论。")
        return entity, posts


class MultiCollector(Collector):
    """多源聚合采集器（source = "all"）：把多个免密钥源的讨论合并到一个分析链路。

    这是"尽可能多途径收集情绪"的落地方式：一次尽调同时拉取资讯、社区、
    海外与评论级数据，去重后统一分析，样本更全、情绪更立体。
    子源**并发**抓取（较慢的源不再串行拖累整体），单个子源失败不影响整体
    （记入 failed，便于在报告中标注数据缺口）。
    """

    name = "all"

    DEFAULT_SOURCES = ("guba", "tieba", "v2ex", "juejin", "csdn", "hn", "weibo",
                       "news", "bing", "web", "ths")

    def __init__(self, config: dict[str, Any] | None = None):
        cfg = config or {}
        self.config = cfg
        sub = cfg.get("all", {}) if isinstance(cfg.get("all"), dict) else {}
        self.sources: list[str] = list(sub.get("sources") or self.DEFAULT_SOURCES)
        self.used: list[str] = []
        self.failed: dict[str, str] = {}
        self.max_workers: int = int(cfg.get("all_workers", 8))

    def _fetch_one(self, src: str, entity: str) -> tuple[str, list[Post]]:
        return src, build_collector(src, self.config).fetch(entity)[1]

    def fetch(self, entity: str) -> tuple[str, list[Post]]:
        merged: list[Post] = []
        seen: set[str] = set()
        targets = [s for s in self.sources if s != "search"]   # search 需专用配置，跳过

        with ThreadPoolExecutor(max_workers=max(1, min(self.max_workers, len(targets) or 1))) as ex:
            futures = [(src, ex.submit(self._fetch_one, src, entity)) for src in targets]
            for src, fut in futures:
                try:
                    _, posts = fut.result()
                except Exception as exc:  # noqa: BLE001 —— 子源失败不阻断整体
                    self.failed[src] = str(exc)[:100]
                    continue
                self.used.append(src)
                for p in posts:
                    fp = f"{p.platform}:{p.content[:40]}"
                    if fp in seen:
                        continue
                    seen.add(fp)
                    merged.append(p)
        if not merged:
            detail = "；".join(f"{k}: {v}" for k, v in self.failed.items())
            raise ValueError(f"所有子源均未返回有效数据。{detail}")
        return entity, merged


_BUILDERS = {
    "sample": lambda cfg: SampleCollector(cfg.get("data_dir", SAMPLE_DIR)),
    "news": lambda cfg: NewsRSSCollector(cfg.get("news", {})),
    "weibo": lambda cfg: WeiboHotCollector(cfg.get("weibo", {})),
    "hn": lambda cfg: HNCollector(cfg.get("hn", {})),
    "guba": lambda cfg: GubaCollector(cfg.get("guba", {})),
    "bing": lambda cfg: BingNewsCollector(cfg.get("bing", {})),
    "ths": lambda cfg: ThsNewsCollector(cfg.get("ths", {})),
    "tieba": lambda cfg: TiebaCollector(cfg.get("tieba", {})),
    "web": lambda cfg: WebSearchCollector(cfg.get("web", {})),
    "v2ex": lambda cfg: V2exCollector(cfg.get("v2ex", {})),
    "juejin": lambda cfg: JuejinCollector(cfg.get("juejin", {})),
    "csdn": lambda cfg: CsdnCollector(cfg.get("csdn", {})),
    "all": lambda cfg: MultiCollector(cfg),
}

SOURCES = list(_BUILDERS) + ["search"]


def build_collector(source: str, config: dict | None = None) -> Collector:
    config = config or {}
    if source in _BUILDERS:
        return _BUILDERS[source](config)
    if source == "search":
        if "search" not in config:
            raise ValueError("使用 search 采集器时，config 中需提供 'search' 配置块。")
        return SearchCollector(config["search"])
    raise ValueError(f"未知采集源：{source}（可选：{' / '.join(SOURCES)}）")
