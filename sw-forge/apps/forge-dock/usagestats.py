# -*- coding: utf-8 -*-
"""ForgeDock 开发者模式：工具使用次数统计。

统计两类成功记录（都只在返回成功时 +1）：
1. 工具调用：SW Forge 桥写出的 run-*.jsonl 里的 ``kind=op`` 且 ``ok=true``：
   - ``build`` 展开的 ``kind=step`` 子步骤不重复计数；
   - 失败、拦截、回滚不计；
   - 录制器本来就不写 ``doc_tree`` / ``journal`` 等内部读取，这里再兜底排除一次。
2. 发现类调用：forge_mcp.log 里的 ``sw_search_tools`` / ``sw_describe_tool``
   成功 END 记录，单独统计，不混入工具总次数（``sw_call_tool`` 对应的实际 op
   已由 run 日志统计，不再重复计）。

同时按契约把工具分为「正式工具 / op-only / 网关辅助 / 未登记」，便于分析
显性暴露与隐性暴露。这是 ForgeDock 自己的开发者功能：状态只写工作目录下的
``forge-dock-usage.json``，不修改 SW Forge 工具包、契约、日志或桥。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

import actions as action_log

EXCLUDED_OPS = frozenset({"doc_tree"})
STATE_VERSION = 1
# 开发者模式每 1.5 秒在 UI 线程轮询一次；单文件/单轮都设上限，避免日志积压时卡住界面。
MAX_FILE_READ_PER_POLL = 256 * 1024
MAX_TOTAL_READ_PER_POLL = 768 * 1024
GATEWAY_TOOLS = frozenset({"sw_search_tools", "sw_describe_tool", "sw_call_tool"})
DISCOVERY_TOOLS = ("sw_search_tools", "sw_describe_tool")
DISCOVERY_LABELS = {
    "sw_search_tools": "搜索工具",
    "sw_describe_tool": "查看工具说明",
}
EXPOSURE_LABELS = {
    "tool": "正式工具",
    "op_only": "op-only",
    "gateway": "网关辅助",
    "unknown": "未登记",
}
_MCP_END_RE = re.compile(
    r"tool_call END id=(\d+) tool=(\S+) target=(\S+) ok=(\w+) code=(\S+) elapsed_ms=(\d+)")
_MCP_TS_RE = re.compile(r"^(\d{2}-\d{2} \d{2}:\d{2}:\d{2})\b")


def _load_op_only() -> frozenset[str]:
    here = Path(__file__).resolve().parent
    candidates = [
        here.parents[1] / "contract.json",
        here.parents[2] / "sw-forge" / "contract.json",
    ]
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        rows = data.get("opOnly") if isinstance(data, dict) else None
        if isinstance(rows, list):
            return frozenset(str(op).strip().lower() for op in rows if str(op).strip())
    return frozenset()


def _load_formal_tools() -> frozenset[str]:
    try:
        names = action_log.OP_TO_TOOL.values()
    except Exception:  # noqa: BLE001
        names = ()
    return frozenset(str(name).strip().lower() for name in names if str(name).strip())


_FORMAL_TOOLS = _load_formal_tools()
_OP_ONLY_OPS = _load_op_only()


def classify_exposure(name: str) -> str:
    """按当前契约把统计名称归类为 tool / op_only / gateway / unknown。"""
    key = str(name or "").strip().lower()
    if key in GATEWAY_TOOLS:
        return "gateway"
    if key in _FORMAL_TOOLS:
        return "tool"
    if key in _OP_ONLY_OPS:
        return "op_only"
    if key and not key.startswith("sw_"):
        return "op_only"
    return "unknown"


def _now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _normalize_mcp_ts(prefix: str) -> str:
    """forge_mcp.log 行首只有 MM-DD HH:MM:SS，补当前年份便于统一排序。"""
    raw = str(prefix or "").strip()
    if not raw:
        return ""
    return "%s-%s" % (time.strftime("%Y"), raw)


def discover_log_folders(logs_dir) -> list[Path]:
    """发现要统计的日志目录，规则与日志监控保持一致。

    主日志目录之外，还会扫描 ``%LOCALAPPDATA%\\sw-forge*\\logs`` 与
    ``sw-forge*\\work\\logs``（例如 SW2024 / SW2025 并行时各自一套桥日志）。
    """
    folders: list[Path] = []
    seen: set[str] = set()

    def add(raw):
        if not raw:
            return
        try:
            path = Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()
        except Exception:  # noqa: BLE001
            return
        key = str(path).lower()
        if key in seen or not path.is_dir():
            return
        seen.add(key)
        folders.append(path)

    primary_raw = str(logs_dir or "").strip()
    primary = Path(os.path.expandvars(os.path.expanduser(primary_raw))) if primary_raw else None
    add(primary)
    local = os.environ.get("LOCALAPPDATA") or ""
    if primary is not None and local:
        try:
            local_path = Path(local).resolve()
            under_local = primary.resolve().is_relative_to(local_path)
        except Exception:  # noqa: BLE001
            under_local = False
        if under_local:
            try:
                for root in sorted(local_path.glob("sw-forge*")):
                    if root.is_dir():
                        add(root / "logs")
                        add(root / "work" / "logs")
            except Exception:  # noqa: BLE001
                pass
    return folders


def _discover_files(logs_dir, patterns: tuple[str, ...]) -> list[Path]:
    files: list[Path] = []
    seen: set[str] = set()
    for folder in discover_log_folders(logs_dir):
        for pattern in patterns:
            try:
                candidates = list(folder.glob(pattern))
            except Exception:  # noqa: BLE001
                continue
            for path in candidates:
                try:
                    if not path.is_file():
                        continue
                    # Windows 上 Path.resolve() 会逐文件调用 realpath，195 个日志文件可达 1 秒；
                    # 日志发现只需规范化绝对路径用于去重，无需解析符号链接。
                    resolved = Path(os.path.abspath(str(path)))
                    key = os.path.normcase(str(resolved))
                    if key in seen:
                        continue
                    seen.add(key)
                    files.append((resolved.stat().st_mtime, resolved.name, resolved))
                except OSError:
                    continue
    files.sort(key=lambda row: (row[0], row[1], str(row[2])))
    return [row[2] for row in files]


def discover_run_files(logs_dir) -> list[Path]:
    """列出所有 run-*.jsonl，按修改时间升序（越旧越先读）。"""
    return _discover_files(logs_dir, ("run-*.jsonl",))


def discover_mcp_files(logs_dir) -> list[Path]:
    """列出所有 forge_mcp.log，按修改时间升序。"""
    return _discover_files(logs_dir, ("forge_mcp.log",))


def _load_offset_map(raw_map) -> dict:
    clean = {}
    if not isinstance(raw_map, dict):
        return clean
    for path, row in raw_map.items():
        if not isinstance(path, str) or not isinstance(row, dict):
            continue
        try:
            offset = max(0, int(row.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        clean[path] = {"offset": offset}
    return clean


def _baseline_offsets(files: list[Path]) -> dict:
    files_map = {}
    for path in files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        files_map[str(path)] = {"offset": int(size)}
    return files_map


class UsageCounter:
    """增量读取 run-*.jsonl 与 forge_mcp.log 并持久化成功计数。"""

    def __init__(self, logs_dir, state_path, *, excluded_ops=None, tool_mapper=None):
        self._logs_dir = str(logs_dir or "")
        self._state_path = Path(state_path)
        self._excluded = set(EXCLUDED_OPS if excluded_ops is None else excluded_ops)
        self._tool_mapper = tool_mapper or action_log.tool_name_for_op
        self._lock = threading.RLock()
        self._state_dirty = False
        self._state = self._load_state()
        if self._state_dirty:
            self._save_state(force=True)
            self._state_dirty = False

    def set_logs_dir(self, logs_dir) -> None:
        with self._lock:
            self._logs_dir = str(logs_dir or "")

    def _empty_discovery(self) -> dict:
        return {name: {"count": 0, "last": ""} for name in DISCOVERY_TOOLS}

    def _empty_state(self) -> dict:
        return {
            "version": STATE_VERSION,
            "initialized": False,
            "mcpInitialized": False,
            "startedAt": "",
            "failureStartedAt": "",
            "updatedAt": "",
            "total": 0,
            "tools": {},
            "failures": {},
            "failureCodes": {},
            "discovery": self._empty_discovery(),
            "files": {},
            "mcpFiles": {},
        }

    def _canonical_tool(self, name) -> str:
        raw = str(name or "").strip()
        if not raw:
            return ""
        try:
            mapped = str(self._tool_mapper(raw) or raw)
        except Exception:  # noqa: BLE001
            mapped = raw
        return mapped.strip() or raw

    def _load_state(self) -> dict:
        try:
            if self._state_path.is_file():
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and int(raw.get("version") or 0) == STATE_VERSION:
                    state = self._empty_state()
                    state["initialized"] = bool(raw.get("initialized"))
                    state["mcpInitialized"] = bool(raw.get("mcpInitialized"))
                    state["startedAt"] = str(raw.get("startedAt") or "")
                    state["updatedAt"] = str(raw.get("updatedAt") or "")
                    state["total"] = max(0, int(raw.get("total") or 0))
                    tools = raw.get("tools") if isinstance(raw.get("tools"), dict) else {}
                    clean_tools = {}
                    for name, row in tools.items():
                        if not isinstance(name, str) or not isinstance(row, dict):
                            continue
                        count = max(0, int(row.get("count") or 0))
                        if not count:
                            continue
                        last = str(row.get("last") or "")
                        canonical = self._canonical_tool(name) or name
                        prev = clean_tools.get(canonical)
                        if isinstance(prev, dict):
                            # 旧版状态可能把同一 op 同时记到 op 别名和规范工具名；
                            # 同尾时间同次数视为同一批调用，只保留一份，避免双计。
                            if prev.get("last") == last and int(prev.get("count") or 0) == count:
                                prev["count"] = max(int(prev.get("count") or 0), count)
                            else:
                                prev["count"] = int(prev.get("count") or 0) + count
                            if last and last >= str(prev.get("last") or ""):
                                prev["last"] = last
                        else:
                            clean_tools[canonical] = {"count": count, "last": last}
                    state["tools"] = clean_tools
                    if sum(int(row.get("count") or 0) for row in clean_tools.values()) != state["total"]:
                        state["total"] = sum(int(row.get("count") or 0) for row in clean_tools.values())
                        self._state_dirty = True
                    if len(clean_tools) != len([k for k, v in tools.items()
                                                if isinstance(k, str) and isinstance(v, dict)
                                                and int(v.get("count") or 0) > 0]):
                        self._state_dirty = True
                    raw_failures = raw.get("failures") if isinstance(raw.get("failures"), dict) else {}
                    clean_failures = {}
                    for name, row in raw_failures.items():
                        if not isinstance(name, str) or not isinstance(row, dict):
                            continue
                        count = max(0, int(row.get("count") or 0))
                        if not count:
                            continue
                        canonical = self._canonical_tool(name) or name
                        prev = clean_failures.get(canonical)
                        last = str(row.get("last") or "")
                        code = str(row.get("code") or "UNKNOWN").strip().upper() or "UNKNOWN"
                        msg = str(row.get("msg") or "")
                        if isinstance(prev, dict):
                            if prev.get("last") == last and int(prev.get("count") or 0) == count:
                                prev["count"] = max(int(prev.get("count") or 0), count)
                            else:
                                prev["count"] = int(prev.get("count") or 0) + count
                            if last and last >= str(prev.get("last") or ""):
                                prev["last"] = last
                                prev["code"] = code
                                prev["msg"] = msg
                        else:
                            clean_failures[canonical] = {
                                "count": count, "last": last, "code": code, "msg": msg,
                            }
                    state["failures"] = clean_failures
                    raw_codes = raw.get("failureCodes") if isinstance(raw.get("failureCodes"), dict) else {}
                    clean_codes = {}
                    for code, row in raw_codes.items():
                        if not isinstance(code, str) or not isinstance(row, dict):
                            continue
                        count = max(0, int(row.get("count") or 0))
                        if not count:
                            continue
                        clean_codes[code] = {
                            "count": count,
                            "last": str(row.get("last") or ""),
                        }
                    state["failureCodes"] = clean_codes
                    failure_started = str(raw.get("failureStartedAt") or "")
                    if not failure_started:
                        failure_started = _now_text()
                        self._state_dirty = True
                    state["failureStartedAt"] = failure_started
                    discovery = raw.get("discovery") if isinstance(raw.get("discovery"), dict) else {}
                    for name in DISCOVERY_TOOLS:
                        row = discovery.get(name) if isinstance(discovery.get(name), dict) else {}
                        state["discovery"][name] = {
                            "count": max(0, int(row.get("count") or 0)),
                            "last": str(row.get("last") or ""),
                        }
                    state["files"] = _load_offset_map(raw.get("files"))
                    state["mcpFiles"] = _load_offset_map(raw.get("mcpFiles"))
                    return state
        except Exception:  # noqa: BLE001
            pass
        return self._empty_state()

    def _save_state(self, force: bool = False) -> None:
        if not force and not self._state.get("initialized"):
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = dict(self._state)
            payload["version"] = STATE_VERSION
            tmp = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception:  # noqa: BLE001
            pass

    def _baseline(self, files: list[Path], mcp_files: list[Path]) -> None:
        now = _now_text()
        self._state.update({
            "initialized": True,
            "mcpInitialized": True,
            "startedAt": now,
            "failureStartedAt": now,
            "updatedAt": now,
            "total": 0,
            "tools": {},
            "failures": {},
            "failureCodes": {},
            "discovery": self._empty_discovery(),
            "files": _baseline_offsets(files),
            "mcpFiles": _baseline_offsets(mcp_files),
        })
        self._save_state(force=True)

    def _baseline_mcp(self, mcp_files: list[Path]) -> None:
        """旧版状态文件升级：从当前 forge_mcp.log 末尾开始统计发现调用。"""
        self._state["mcpFiles"] = _baseline_offsets(mcp_files)
        self._state["mcpInitialized"] = True
        self._state.setdefault("discovery", self._empty_discovery())

    def _read_file(self, path: Path, max_bytes: int = MAX_FILE_READ_PER_POLL) -> int:
        """增量读一个 run 文件；返回本轮消费的字节数（0 表示无新数据）。"""
        key = str(path)
        files_map = self._state.setdefault("files", {})
        entry = files_map.get(key) if isinstance(files_map.get(key), dict) else {}
        try:
            size = path.stat().st_size
        except OSError:
            return 0
        offset = max(0, int(entry.get("offset") or 0))
        if size < offset:  # 文件被截断/重建，从头再读
            offset = 0
        if size <= offset:
            return 0
        limit = max(1, int(max_bytes))
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                data = fh.read(limit)
        except OSError:
            return 0
        if not data:
            return 0
        # 只消费完整行，最后一行未写完时留给下一次，避免 JSON 半行被丢弃。
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= limit and size > offset + len(data):
                # 单行异常超长：只丢弃本轮这段残片，避免永远卡在这一行。
                files_map[key] = {"offset": offset + len(data)}
                return len(data)
            return 0
        chunk = data[:end + 1]
        files_map[key] = {"offset": offset + len(chunk)}

        for raw_line in chunk.splitlines():
            if not raw_line.strip():
                continue
            try:
                rec = json.loads(raw_line.decode("utf-8-sig", errors="replace"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(rec, dict) or rec.get("kind") != "op":
                continue
            op = str(rec.get("op") or "").strip().lower()
            if not op or op in self._excluded:
                continue
            try:
                tool = str(self._tool_mapper(op) or op)
            except Exception:  # noqa: BLE001
                tool = op
            ts = str(rec.get("t") or "").strip()
            if rec.get("ok") is True:
                tools = self._state.setdefault("tools", {})
                row = tools.get(tool)
                if not isinstance(row, dict):
                    row = {"count": 0, "last": ""}
                row["count"] = int(row.get("count") or 0) + 1
                if ts and ts >= str(row.get("last") or ""):
                    row["last"] = ts
                tools[tool] = row
                self._state["total"] = int(self._state.get("total") or 0) + 1
                continue
            code = str(rec.get("code") or "UNKNOWN").strip().upper() or "UNKNOWN"
            msg = str(rec.get("msg") or "").strip()
            if len(msg) > 300:
                msg = msg[:300] + "…"
            failures = self._state.setdefault("failures", {})
            frow = failures.get(tool) if isinstance(failures.get(tool), dict) else {}
            frow["count"] = int(frow.get("count") or 0) + 1
            if ts and ts >= str(frow.get("last") or ""):
                frow["last"] = ts
                frow["code"] = code
                frow["msg"] = msg
            elif not frow.get("code"):
                frow["code"] = code
                frow["msg"] = msg
            if not frow.get("last"):
                frow["last"] = ts
            failures[tool] = frow
            codes = self._state.setdefault("failureCodes", {})
            crow = codes.get(code) if isinstance(codes.get(code), dict) else {}
            crow["count"] = int(crow.get("count") or 0) + 1
            if ts and ts >= str(crow.get("last") or ""):
                crow["last"] = ts
            codes[code] = crow
        return len(chunk)

    def _read_mcp_file(self, path: Path, max_bytes: int = MAX_FILE_READ_PER_POLL) -> int:
        """增量读 forge_mcp.log，只统计发现类工具的成功 END 行；返回消费字节数。"""
        key = str(path)
        mcp_map = self._state.setdefault("mcpFiles", {})
        entry = mcp_map.get(key) if isinstance(mcp_map.get(key), dict) else {}
        try:
            size = path.stat().st_size
        except OSError:
            return 0
        offset = max(0, int(entry.get("offset") or 0))
        if size < offset:
            offset = 0
        if size <= offset:
            return 0
        limit = max(1, int(max_bytes))
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                data = fh.read(limit)
        except OSError:
            return 0
        if not data:
            return 0
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= limit and size > offset + len(data):
                mcp_map[key] = {"offset": offset + len(data)}
                return len(data)
            return 0
        chunk = data[:end + 1]
        mcp_map[key] = {"offset": offset + len(chunk)}

        for raw_line in chunk.splitlines():
            line = raw_line.decode("utf-8-sig", errors="replace").strip()
            if not line:
                continue
            match = _MCP_END_RE.search(line)
            if not match:
                continue
            tool = match.group(2)
            if tool not in DISCOVERY_TOOLS:
                continue
            ok_word = match.group(4).lower()
            if ok_word not in ("true", "1", "yes", "ok"):
                continue
            ts_match = _MCP_TS_RE.match(line)
            ts = _normalize_mcp_ts(ts_match.group(1) if ts_match else "")
            discovery = self._state.setdefault("discovery", self._empty_discovery())
            row = discovery.get(tool)
            if not isinstance(row, dict):
                row = {"count": 0, "last": ""}
            row["count"] = int(row.get("count") or 0) + 1
            if ts and ts >= str(row.get("last") or ""):
                row["last"] = ts
            discovery[tool] = row
        return len(chunk)

    def poll(self) -> dict:
        """读新增日志并返回最新快照；首次调用只记录当前文件末尾作为起点。"""
        with self._lock:
            files = discover_run_files(self._logs_dir)
            mcp_files = discover_mcp_files(self._logs_dir)
            if not self._state.get("initialized"):
                self._baseline(files, mcp_files)
                return self.snapshot()
            dirty = False
            budget = MAX_TOTAL_READ_PER_POLL
            for path in files:
                if budget <= 0:
                    break
                used = self._read_file(path, min(MAX_FILE_READ_PER_POLL, budget))
                if used:
                    dirty = True
                    budget -= used
            if not self._state.get("mcpInitialized"):
                self._baseline_mcp(mcp_files)
                dirty = True
            else:
                for path in mcp_files:
                    if budget <= 0:
                        break
                    used = self._read_mcp_file(path, min(MAX_FILE_READ_PER_POLL, budget))
                    if used:
                        dirty = True
                        budget -= used
            if dirty:
                self._state["updatedAt"] = _now_text()
                self._save_state()
            return self.snapshot()

    def reset(self) -> dict:
        """清零并重新以当前日志末尾为统计起点。"""
        with self._lock:
            files = discover_run_files(self._logs_dir)
            mcp_files = discover_mcp_files(self._logs_dir)
            self._baseline(files, mcp_files)
            return self.snapshot()

    def snapshot(self) -> dict:
        with self._lock:
            rows = []
            for name, row in (self._state.get("tools") or {}).items():
                if not isinstance(row, dict):
                    continue
                count = int(row.get("count") or 0)
                if count <= 0:
                    continue
                exposure = classify_exposure(name)
                rows.append({
                    "name": str(name),
                    "count": count,
                    "last": str(row.get("last") or ""),
                    "exposure": exposure,
                    "exposureLabel": EXPOSURE_LABELS.get(exposure, EXPOSURE_LABELS["unknown"]),
                })
            rows.sort(key=lambda row: (-row["count"], row["name"].lower()))
            failure_rows = []
            for name, row in (self._state.get("failures") or {}).items():
                if not isinstance(row, dict):
                    continue
                count = int(row.get("count") or 0)
                if count <= 0:
                    continue
                exposure = classify_exposure(name)
                failure_rows.append({
                    "name": str(name),
                    "count": count,
                    "last": str(row.get("last") or ""),
                    "code": str(row.get("code") or "UNKNOWN"),
                    "msg": str(row.get("msg") or ""),
                    "exposure": exposure,
                    "exposureLabel": EXPOSURE_LABELS.get(exposure, EXPOSURE_LABELS["unknown"]),
                })
            failure_rows.sort(key=lambda row: (-row["count"], row["name"].lower()))
            error_codes = []
            for code, row in (self._state.get("failureCodes") or {}).items():
                if not isinstance(row, dict):
                    continue
                count = int(row.get("count") or 0)
                if count <= 0:
                    continue
                error_codes.append({
                    "code": str(code),
                    "count": count,
                    "last": str(row.get("last") or ""),
                })
            error_codes.sort(key=lambda row: (-row["count"], row["code"].upper()))
            discovery_rows = []
            discovery = self._state.get("discovery") or {}
            for name in DISCOVERY_TOOLS:
                row = discovery.get(name) if isinstance(discovery.get(name), dict) else {}
                discovery_rows.append({
                    "name": name,
                    "label": DISCOVERY_LABELS.get(name, name),
                    "count": max(0, int(row.get("count") or 0)),
                    "last": str(row.get("last") or ""),
                })
            return {
                "initialized": bool(self._state.get("initialized")),
                "startedAt": str(self._state.get("startedAt") or ""),
                "failureStartedAt": str(self._state.get("failureStartedAt") or ""),
                "updatedAt": str(self._state.get("updatedAt") or ""),
                "total": int(self._state.get("total") or 0),
                "tools": rows,
                "failTotal": sum(row["count"] for row in failure_rows),
                "failures": failure_rows,
                "errorCodes": error_codes,
                "discovery": discovery_rows,
                "discoveryTotal": sum(row["count"] for row in discovery_rows),
                "trackedFiles": len(self._state.get("files") or {}),
                "trackedMcpFiles": len(self._state.get("mcpFiles") or {}),
            }