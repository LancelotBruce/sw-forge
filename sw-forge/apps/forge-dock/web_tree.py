# -*- coding: utf-8 -*-
"""ForgeDock 技能树的本地 HTTP 网页服务（纯标准库，不引入 WebView 依赖）。

复用 skilltree.py 的数据加载与热力口径：
  - 架构分层：skilltree.load_arch_data(repo)
  - 能力包视图：skilltree.load_tree_data(contract.json, package.json)
  - 频次热力：在服务端按当前时间窗 / 成功失败口径直接算好，前端只负责展示

浏览器打开 http://127.0.0.1:<port>/ 即可；页面支持搜索、风险过滤、左侧层链固定、
右侧分叉与技能叶 2/3 列网格、详情卡，以及近7天/近30天/累计热力切换。
"""
from __future__ import annotations

import copy
import json
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import skilltree
import slim_marks

TEMPLATE_PATH = Path(__file__).resolve().parent / "tree_web.html"

# 架构分层每次现场扫仓库约 9 秒；网页服务按仓库 + 视图缓存原始树数据几分钟，
# 避免每次切换热力/轮询都重扫。手动「刷新」传 fresh=True 强制重读。
_DATA_TTL_SECONDS = 300.0
_DATA_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_DATA_CACHE_LOCK = threading.RLock()


def clear_data_cache() -> None:
    with _DATA_CACHE_LOCK:
        _DATA_CACHE.clear()


def seed_data_cache(repo: str | Path, view: str | None, data: dict | None) -> bool:
    """把调用方已经持有的树数据放进缓存，避免网页首次打开重扫仓库。"""
    if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
        return False
    key = (str(Path(repo).resolve()), _normalize_view(view))
    with _DATA_CACHE_LOCK:
        _DATA_CACHE[key] = (time.monotonic(), copy.deepcopy(data))
    return True


def _load_view_data(repo: Path, view_key: str, fresh: bool = False) -> dict:
    key = (str(repo.resolve()), view_key)
    with _DATA_CACHE_LOCK:
        now = time.monotonic()
        if not fresh:
            entry = _DATA_CACHE.get(key)
            if entry and (now - entry[0]) < _DATA_TTL_SECONDS:
                return copy.deepcopy(entry[1])
        if view_key == "arch":
            data = skilltree.load_arch_data(repo)
        else:
            data = skilltree.load_tree_data(repo / "contract.json", repo / "package.json")
        _DATA_CACHE[key] = (time.monotonic(), copy.deepcopy(data))
        return data


def _normalize_view(view: str | None) -> str:
    key = str(view or "").strip().lower()
    if key in ("arch", "architecture", "tree"):
        return "arch"
    if key in ("overview", "home", "global"):
        return "overview"
    return "packages"


def _normalize_heat_mode(mode: str | None) -> str:
    return "failure" if str(mode or "").strip().lower().startswith("fail") else "success"


def _leaf_usage_row(usage_map: dict, leaf: dict) -> dict | None:
    row = skilltree.usage_for_leaf(usage_map, leaf)
    return row if isinstance(row, dict) else None


def _enrich_leaves(packages: list[dict], usage_map: dict, failure_map: dict,
                   mode: str, range_key: str, heat: bool,
                   styles: tuple[dict, ...]) -> None:
    """给每个技能叶补上 _heat，口径与 Qt 画布一致。"""
    for pkg in packages:
        for branch in pkg.get("branches") or []:
            for leaf in branch.get("leaves") or []:
                applicable = leaf.get("heat", True) is not False
                info = {
                    "applicable": bool(applicable),
                    "active": bool(heat and applicable),
                    "count": 0,
                    "level": None,
                    "style": None,
                }
                if heat and applicable:
                    usage_map_used = failure_map if mode == "failure" else usage_map
                    row = _leaf_usage_row(usage_map_used, leaf)
                    count = max(0, int((row or {}).get("count") or 0))
                    level = (skilltree.failure_heat_level(count, range_key)
                             if mode == "failure"
                             else skilltree.heat_level(count, range_key))
                    info["count"] = count
                    info["level"] = level
                    info["style"] = styles[level]
                leaf["_heat"] = info


def _annotate_packages(packages: list[dict]) -> int:
    total_leaves = 0
    for pkg in packages:
        branches = pkg.get("branches") or []
        leaf_total = sum(len(br.get("leaves") or []) for br in branches)
        pkg["_ui"] = {
            "leafTotal": leaf_total,
            "branchTotal": len(branches),
            "descLine": pkg.get("meta") or pkg.get("desc") or "",
            "subLine": pkg.get("desc") or "",
            "titleText": pkg.get("label") or pkg.get("title") or pkg.get("key") or "",
        }
        total_leaves += leaf_total
    return total_leaves


def _usage_meta(snapshot: dict, heat: bool, mode_key: str, range_k: str) -> dict:
    failure_mode = mode_key == "failure"
    styles = skilltree.FAIL_HEAT_STYLES if failure_mode else skilltree.HEAT_STYLES
    bins = skilltree.heat_bin_labels(mode_key, range_k)
    return {
        "available": bool(snapshot),
        "heatmap": bool(heat),
        "mode": mode_key,
        "range": range_k,
        "rangeLabel": skilltree.HEAT_RANGE_LABELS.get(range_k, "累计"),
        "bins": list(bins),
        "styles": [dict(row) for row in styles],
        "updatedAt": str(snapshot.get("updatedAt") or ""),
    }


def _usage_top_rows(snapshot: dict, range_key: str, field: str, limit: int = 6) -> list[dict]:
    if not isinstance(snapshot, dict) or not snapshot:
        return []
    windows = snapshot.get("windows") if isinstance(snapshot.get("windows"), dict) else {}
    view = windows.get(range_key) if isinstance(windows.get(range_key), dict) else snapshot
    rows = view.get(field) if isinstance(view, dict) else None
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        try:
            count = max(0, int(row.get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        out.append({"name": name, "count": count})
    out.sort(key=lambda item: (-item["count"], item["name"].lower()))
    return out[:limit]


def build_overview_payload(repo: str | Path, heat: bool = False,
                           mode: str | None = "success",
                           range_key: str | None = "7",
                           usage_snapshot: dict | None = None,
                           fresh: bool = False) -> dict:
    """全局概览数据：六层架构主链 + 能力包汇总 + 热力 Top 项。"""
    repo = Path(repo)
    mode_key = _normalize_heat_mode(mode)
    range_k = skilltree.normalize_heat_range(range_key)
    arch_data = _load_view_data(repo, "arch", fresh=fresh)
    pkg_data = _load_view_data(repo, "packages", fresh=fresh)
    snapshot = usage_snapshot if isinstance(usage_snapshot, dict) else {}

    layers = arch_data.get("packages") or []
    slim_marks.apply_beta_marks(layers, snapshot)
    layer_summary = skilltree.summarize_judged(layers)
    layer_total = _annotate_packages(layers)
    for layer in layers:
        branch_summaries = []
        for br in layer.get("branches") or []:
            branch_summaries.append({
                "name": str(br.get("name") or ""),
                "desc": str(br.get("desc") or ""),
                "count": len(br.get("leaves") or []),
            })
        layer["_ui"]["branches"] = branch_summaries
        layer["_ui"]["topBranches"] = branch_summaries[:4]

    capability_packages = pkg_data.get("packages") or []
    slim_marks.apply_beta_marks(capability_packages, snapshot)
    skilltree.summarize_judged(capability_packages)
    _annotate_packages(capability_packages)

    success_all = _usage_top_rows(snapshot, range_k, "tools", limit=100000)
    failure_all = _usage_top_rows(snapshot, range_k, "failures", limit=100000)
    success_top = success_all[:6]
    failure_top = failure_all[:6]
    counts = dict(arch_data.get("counts") or {})
    counts["layers"] = len(layers)
    counts["packages"] = len(capability_packages)
    counts["leaves"] = layer_total
    for key in ("stable", "beta", "experimental", "toolStable", "toolBeta",
                "opStable", "opBeta", "opExp", "opOnlyStable", "opOnlyBeta", "opOnlyExp"):
        counts[key] = layer_summary[key]

    usage = _usage_meta(snapshot, heat, mode_key, range_k)
    usage.update({
        "successTotal": sum(row["count"] for row in success_all),
        "failureTotal": sum(row["count"] for row in failure_all),
        "successTop": success_top,
        "failureTop": failure_top,
        "topNote": "仅显示有记录的前 6 项",
    })

    return {
        "ok": True,
        "view": "overview",
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "title": "SW Forge 全局概览",
        "subtitle": "六层架构、能力包与热力一屏总览；点击下钻",
        "version": str(arch_data.get("version") or pkg_data.get("version") or ""),
        "updated": str(arch_data.get("updated") or pkg_data.get("updated") or ""),
        "counts": counts,
        "layers": layers,
        "packages": capability_packages,
        "leafStyles": skilltree.LEAF_STYLES,
        "totalLeaves": layer_total,
        "usage": usage,
    }


def build_tree_payload(repo: str | Path, view: str | None = "arch",
                       heat: bool = False, mode: str | None = "success",
                       range_key: str | None = "7",
                       usage_snapshot: dict | None = None,
                       fresh: bool = False) -> dict:
    """读取树数据并计算热力，返回可直接 JSON 序列化的页面数据。"""
    repo = Path(repo)
    view_key = _normalize_view(view)
    if view_key == "overview":
        return build_overview_payload(repo, heat=heat, mode=mode, range_key=range_key,
                                      usage_snapshot=usage_snapshot, fresh=fresh)
    mode_key = _normalize_heat_mode(mode)
    range_k = skilltree.normalize_heat_range(range_key)
    data = _load_view_data(repo, view_key, fresh=fresh)

    snapshot = usage_snapshot if isinstance(usage_snapshot, dict) else {}
    windows = snapshot.get("windows") if isinstance(snapshot.get("windows"), dict) else {}
    usage_view = windows.get(range_k) if isinstance(windows.get(range_k), dict) else snapshot
    usage_map = skilltree.normalize_usage(usage_view) if heat and usage_view else {}
    failure_map = skilltree.normalize_failures(usage_view) if heat and usage_view else {}

    failure_mode = mode_key == "failure"
    styles = skilltree.FAIL_HEAT_STYLES if failure_mode else skilltree.HEAT_STYLES
    bins = skilltree.heat_bin_labels(mode_key, range_k)
    packages = data.get("packages") or []
    slim_marks.apply_beta_marks(packages, snapshot)
    summary = skilltree.summarize_judged(packages)
    counts = dict(data.get("counts") or {})
    for key in ("stable", "beta", "experimental", "toolStable", "toolBeta",
                "opStable", "opBeta", "opExp", "opOnlyStable", "opOnlyBeta", "opOnlyExp"):
        counts[key] = summary[key]
    if heat:
        _enrich_leaves(packages, usage_map, failure_map, mode_key, range_k, True, styles)
    else:
        _enrich_leaves(packages, {}, {}, mode_key, range_k, False, styles)

    title = (data.get("rootTitle")
             or ("SW Forge 架构分层" if view_key == "arch" else "SW Forge 能力树"))
    subtitle = data.get("rootSub") or (
        "L0 原生 COM → L1 底座 → SH 共享层 → L2 语义层 → L3 网关 → L4 消费端"
        if view_key == "arch" else "能力包 → 功能分叉 → 技能叶（工具 / op）")

    total_leaves = _annotate_packages(packages)

    return {
        "ok": True,
        "view": view_key,
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "title": str(title),
        "subtitle": str(subtitle),
        "version": str(data.get("version") or ""),
        "updated": str(data.get("updated") or ""),
        "counts": counts,
        "packages": packages,
        "leafStyles": skilltree.LEAF_STYLES,
        "totalLeaves": total_leaves,
        "usage": _usage_meta(snapshot, heat, mode_key, range_k),
    }


class TreeWebServer:
    """在后台线程里跑一个只绑定 127.0.0.1 的技能树网页服务。"""

    def __init__(self, repo: str | Path, usage_provider=None,
                 host: str = "127.0.0.1", port: int = 0,
                 initial_view: str | None = None, initial_data: dict | None = None):
        self.repo = Path(repo)
        self.usage_provider = usage_provider
        self.host = host
        self.port = int(port)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        if initial_data is not None:
            seed_data_cache(self.repo, initial_view, initial_data)

    @property
    def url(self) -> str:
        port = self.port
        if self._httpd is not None:
            port = int(self._httpd.server_address[1])
        return f"http://{self.host}:{port}/"

    def _snapshot(self) -> dict:
        if callable(self.usage_provider):
            try:
                snap = self.usage_provider()
                return snap if isinstance(snap, dict) else {}
            except Exception:  # noqa: BLE001
                return {}
        return {}

    def payload(self, view: str | None = "overview", heat: bool = False,
                mode: str | None = "success", range_key: str | None = "7",
                fresh: bool = False) -> dict:
        return build_tree_payload(
            self.repo, view=view, heat=heat, mode=mode, range_key=range_key,
            usage_snapshot=self._snapshot(), fresh=fresh,
        )

    def start(self) -> str:
        with self._lock:
            if self._httpd is not None and self._thread is not None and self._thread.is_alive():
                return self.url
            owner = self

            class Handler(BaseHTTPRequestHandler):
                server_version = "ForgeDockTree/1.0"

                def do_GET(self):  # noqa: N802
                    parsed = urlparse(self.path)
                    if parsed.path in ("/", "/index.html"):
                        try:
                            body = TEMPLATE_PATH.read_text(encoding="utf-8").encode("utf-8")
                            self._send(200, "text/html; charset=utf-8", body)
                        except OSError as exc:
                            self._send(500, "text/plain; charset=utf-8",
                                       f"template missing: {exc}".encode("utf-8"))
                        return
                    if parsed.path == "/api/tree":
                        params = parse_qs(parsed.query)
                        def one(name, default):
                            values = params.get(name)
                            return values[-1] if values else default
                        view = one("view", "overview")
                        heat = one("heat", "0").lower() in ("1", "true", "yes", "on")
                        mode = one("mode", "success")
                        rng = one("range", "7")
                        fresh = one("fresh", "0").lower() in ("1", "true", "yes", "on")
                        try:
                            payload = owner.payload(view=view, heat=heat, mode=mode,
                                                    range_key=rng, fresh=fresh)
                            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                            self._send(200, "application/json; charset=utf-8", body)
                        except Exception as exc:  # noqa: BLE001
                            body = json.dumps({"ok": False, "error": str(exc)},
                                              ensure_ascii=False).encode("utf-8")
                            self._send(500, "application/json; charset=utf-8", body)
                        return
                    if parsed.path == "/api/optimized":
                        try:
                            payload = slim_marks.dev_optimized(owner.repo, usage=owner._snapshot())
                            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                            self._send(200, "application/json; charset=utf-8", body)
                        except Exception as exc:  # noqa: BLE001
                            body = json.dumps({"ok": False, "error": str(exc)},
                                              ensure_ascii=False).encode("utf-8")
                            self._send(500, "application/json; charset=utf-8", body)
                        return
                    if parsed.path == "/api/health":
                        body = json.dumps({"ok": True, "viewServer": "forge-dock-tree"}).encode("utf-8")
                        self._send(200, "application/json; charset=utf-8", body)
                        return
                    self._send(404, "text/plain; charset=utf-8", b"not found")

                def _send(self, status: int, content_type: str, body: bytes):
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

                def log_message(self, *_args):
                    return

            class ReuseServer(ThreadingHTTPServer):
                allow_reuse_address = True
                daemon_threads = True

            try:
                httpd = ReuseServer((self.host, self.port), Handler)
            except OSError:
                if self.port == 0:
                    raise
                # 指定端口被占时退回系统自动分配，仍只绑本机回环。
                httpd = ReuseServer((self.host, 0), Handler)
            self._httpd = httpd
            self.port = int(httpd.server_address[1])
            self._thread = threading.Thread(target=httpd.serve_forever, name="forge-dock-tree-web",
                                            daemon=True)
            self._thread.start()
            return self.url

    def stop(self) -> None:
        with self._lock:
            httpd, thread = self._httpd, self._thread
            self._httpd = None
            self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="ForgeDock 技能树网页预览")
    parser.add_argument("--repo", default=".", help="sw-forge 仓库根目录")
    parser.add_argument("--port", type=int, default=0, help="端口，0 表示自动分配")
    parser.add_argument("--no-browser", action="store_true", help="只启动服务不打开浏览器")
    args = parser.parse_args(argv)
    server = TreeWebServer(Path(args.repo), port=args.port)
    url = server.start()
    print(url)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        while True:
            threading.Event().wait(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
