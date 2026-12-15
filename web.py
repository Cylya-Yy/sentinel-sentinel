"""哨兵 Sentinel · 网页版服务端（纯标准库，无需第三方依赖）。

启动：
    python web.py                 # 默认 http://127.0.0.1:8000
    python web.py --port 8080     # 指定端口

浏览器打开后，输入行业与数据源，即可在网页上完成行业情绪尽调。

接口：
    GET  /api/meta             -> 可用数据源、内置案例
    POST /api/analyze          -> {entity, source, recent_days} 运行流水线并返回报告
    POST /api/followup         -> {entity, source, recent_days, topic} 就该行业的具体话题继续分析情绪
    静态：/  /style.css  /app.js
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from main import _SOURCE_DESC  # noqa: E402  —— 复用命令行里的数据源说明
from src.collectors import SOURCES, SampleCollector  # noqa: E402
from src.pipeline import DEFAULT_OUT, run, run_followup  # noqa: E402

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}

# 进程内缓存：key = "entity|source|recent_days"，value = 已分析帖子列表。
# 「进一步讨论」复用它，避免每次追问都重新采集+分析（all 源可能要数十秒）。
_ANALYZED_CACHE: dict[str, list] = {}

# 服务端配置：LLM 语义分析设置。本机读 config.json；密钥也可用环境变量
# SENTINEL_LLM_API_KEY 注入（避免明文写进文件）。
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


def _cache_key(entity: str, source: str, recent_days: int) -> str:
    return f"{entity}|{source}|{recent_days}"


def _load_config() -> dict:
    cfg: dict = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh) or {}
        except (ValueError, OSError):
            cfg = {}
    env_key = os.environ.get("SENTINEL_LLM_API_KEY")
    if env_key:
        llm = cfg.setdefault("llm", {})
        llm["api_key"] = env_key
        llm["enabled"] = True
    return cfg


def _save_llm_settings(llm: dict) -> None:
    cfg: dict = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh) or {}
        except (ValueError, OSError):
            cfg = {}
    current = cfg.get("llm") or {}
    for key in ("enabled", "base_url", "model", "api_key", "timeout"):
        if key in llm and llm[key] != "":
            current[key] = llm[key]
    if "enabled" in llm:
        current["enabled"] = bool(llm["enabled"])
    cfg["llm"] = current
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    _ANALYZED_CACHE.clear()  # 配置变更后丢弃旧的分析缓存


def _safe_llm_cfg(cfg: dict) -> dict:
    llm = (cfg or {}).get("llm") or {}
    return {
        "enabled": bool(llm.get("enabled")),
        "base_url": llm.get("base_url", ""),
        "model": llm.get("model", ""),
        "has_key": bool(llm.get("api_key")),
    }


def _meta() -> dict:
    return {
        "cases": SampleCollector().available(),
        "sources": [{"key": s, "desc": _SOURCE_DESC.get(s, "")} for s in SOURCES],
        "default_source": "all",
        "llm": _safe_llm_cfg(_load_config()),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "SentinelWeb/1.0"

    def log_message(self, fmt: str, *args) -> None:  # 精简访问日志
        print("[web] " + (fmt % args))

    # ---------- 基础应答 ----------
    def _send(self, data: bytes, ctype: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: dict, status: int = 200) -> None:
        self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", status)

    # ---------- 路由 ----------
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/meta":
            return self._send_json(_meta())
        if path in _STATIC:
            name, ctype = _STATIC[path]
            fp = os.path.join(WEB_DIR, name)
            if not os.path.exists(fp):
                return self.send_error(404, "静态资源缺失")
            with open(fp, "rb") as fh:
                return self._send(fh.read(), ctype)
        self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        # LLM 设置：其他机器可在网页里填入自己的 API 并保存
        if path == "/api/config":
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except ValueError:
                return self._send_json({"error": "请求体不是合法 JSON"}, 400)
            llm = payload.get("llm") or {}
            if not isinstance(llm, dict):
                return self._send_json({"error": "llm 字段必须是对象"}, 400)
            _save_llm_settings(llm)
            return self._send_json({"ok": True, "llm": _safe_llm_cfg(_load_config())})
        if path not in ("/api/analyze", "/api/followup"):
            return self.send_error(404)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return self._send_json({"error": "请求体不是合法 JSON"}, 400)

        entity = str(payload.get("entity") or "").strip()
        source = str(payload.get("source") or "all").strip()
        try:
            recent_days = int(payload.get("recent_days", 30))
        except (TypeError, ValueError):
            recent_days = 30
        if not entity:
            return self._send_json({"error": "请填写行业名称"}, 400)
        if source not in SOURCES:
            return self._send_json({"error": f"未知数据源：{source}"}, 400)

        # 进一步讨论：就某行业的具体话题继续做情绪分析
        topic = str(payload.get("topic") or "").strip()
        cache_key = _cache_key(entity, source, recent_days)

        try:
            if path == "/api/followup":
                if not topic:
                    return self._send_json({"error": "请输入要深入分析的事件或话题"}, 400)
                analyzed = _ANALYZED_CACHE.get(cache_key)
                if analyzed:
                    # 快速路径：复用上次已分析的帖子，只做话题过滤+重新聚合
                    llm = (_load_config().get("llm") or {})
                    engine = "llm" if (llm.get("enabled") and llm.get("api_key")) else "rule"
                    report, md_path, _json_path, matched, total = run_followup(
                        entity, topic, analyzed, source=source, recent_days=recent_days,
                        verbose=False, engine=engine)
                    with open(md_path, "r", encoding="utf-8") as fh:
                        markdown = fh.read()
                    return self._send_json({
                        "report": report.to_dict(),
                        "markdown": markdown,
                        "topic": topic,
                        "matched_count": matched,
                        "total_count": total,
                        "from_cache": True,
                    })
                # 兜底：没有缓存时走完整流程（仍可用，但较慢）
                run_kwargs = {"topic": topic, "label": f"{entity} · {topic}"}
            else:
                run_kwargs = {}

            report, md_path, _json_path, analyzed = run(
                entity, source, _load_config(), DEFAULT_OUT, verbose=False,
                recent_days=recent_days, return_analyzed=True, **run_kwargs)
            _ANALYZED_CACHE[cache_key] = analyzed
            with open(md_path, "r", encoding="utf-8") as fh:
                markdown = fh.read()
        except Exception as exc:  # noqa: BLE001 —— 面向前端的友好错误
            return self._send_json({"error": str(exc)}, 400)

        return self._send_json({"report": report.to_dict(), "markdown": markdown,
                                "topic": topic, "from_cache": False})


def main() -> int:
    ap = argparse.ArgumentParser(description="哨兵 Sentinel · 网页版")
    ap.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"), help="监听地址")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")),
                    help="监听端口")
    args = ap.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print("=" * 56)
    print("  哨兵 Sentinel · 网页版已启动")
    print(f"  本机访问：http://{shown}:{args.port}")
    print(f"  监听地址：{args.host}:{args.port}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 56)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
