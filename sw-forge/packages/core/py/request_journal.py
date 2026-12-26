# -*- coding: utf-8 -*-
"""request_journal —— 写操作请求幂等与“超时未知不重发”账本（纯离线）。

为什么需要它
    SolidWorks COM 写操作可能已经改了模型/写完文件，但响应没回来，桥超时
    杀掉 Python 子进程。调用方看到“超时”若换个请求重发，同一特征会做两遍、
    同一文件会被重复覆盖，日志和模型状态也对不上。

本模块只做三件事，不碰 COM、不碰文件：
  1. 用 `request_id + 规范化参数指纹` 唯一标识一条写请求；
  2. SQLite 持久记录状态：RUNNING / SUCCEEDED / FAILED / UNKNOWN；
  3. 同 ID 同参数：成功可重放，未成功或结果未知拒绝重放；异参冲突。

边界（学自 CAD-Agent-Hub，但不照搬它的坑）：
  - 指纹排除 request_id、预检/确认类临时控制字段，以及响应选项；
  - 不把临时 document_token 放进指纹；目标文档用业务参数里的 doc 表示；
  - 进程被杀后遗留的 RUNNING，按 owner_pid 判死并降为 UNKNOWN；
  - 账本与 SolidWorks 副作用不是原子事务：崩溃后 fail-closed，要求先查状态。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid

try:  # 允许在 scripts 离线回归里直接 import（此时 core/py 已在 sys.path 上）
    import paths
except Exception:  # noqa: BLE001
    paths = None


SCHEMA_VERSION = 1
MAX_CANONICAL_BYTES = 4_000_000
MAX_REQUEST_ID_LEN = 200
_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")

# 不进指纹的字段：请求标识本身、预检/确认开关、调用方运行时声明、响应选项。
CONTROL_KEYS = frozenset({
    "request_id", "plan", "plan_digest", "rebind_doc", "capabilities", "hash",
})

# 第一版纳入账本的写操作；其余按只读处理（doc_guard.is_write 为主，export 补上）。
_EXTRA_WRITE_OPS = frozenset({"export"})


class JournalError(Exception):
    """账本层的结构化拒绝。code 会作为 SwError 的 code 透传。"""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__("%s：%s" % (code, message))
        self.code = str(code or "REQUEST_JOURNAL_ERROR")
        self.message = str(message or "")
        self.details = dict(details or {})


def default_path() -> str:
    """账本默认路径：SW_FORGE_REQUEST_JOURNAL > $SW_FORGE_WORK/request_journal.sqlite3。"""
    raw = os.environ.get("SW_FORGE_REQUEST_JOURNAL", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(os.path.expandvars(raw)))
    base = ""
    if paths is not None:
        try:
            base = paths.work_dir()
        except Exception:  # noqa: BLE001
            base = ""
    if not base:
        base = os.path.join(tempfile.gettempdir(), "sw-forge")
    return os.path.abspath(os.path.join(base, "request_journal.sqlite3"))


def normalize_request_id(raw) -> str:
    """校验并清洗 request_id；空值返回 ''（由调用方决定是否生成新 ID）。"""
    if raw is None:
        return ""
    if isinstance(raw, bool):
        raise JournalError("BAD_REQUEST", "request_id 必须是字符串")
    if isinstance(raw, (int, float)):
        raw = str(raw)
    if not isinstance(raw, str):
        raise JournalError("BAD_REQUEST", "request_id 必须是字符串")
    rid = raw.strip()
    if not rid:
        return ""
    if len(rid) > MAX_REQUEST_ID_LEN:
        raise JournalError(
            "BAD_REQUEST", "request_id 最长 %d 字符" % MAX_REQUEST_ID_LEN)
    if not _ID_RE.match(rid):
        raise JournalError(
            "BAD_REQUEST", "request_id 只允许字母、数字和 . _ : -")
    return rid


def new_request_id() -> str:
    return "req-" + uuid.uuid4().hex


def fingerprint(op, args) -> str:
    """规范化参数指纹：排序键 + 紧凑分隔符 + SHA-256，拒绝 NaN/Infinity。"""
    payload = {}
    if isinstance(args, dict):
        for key, value in args.items():
            if key not in CONTROL_KEYS:
                payload[key] = value
    else:
        payload = args
    try:
        encoded = json.dumps(
            [SCHEMA_VERSION, str(op or ""), payload],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise JournalError("BAD_REQUEST", "请求参数无法生成指纹：%s" % exc)
    if len(encoded.encode("utf-8")) > MAX_CANONICAL_BYTES:
        raise JournalError(
            "BAD_REQUEST",
            "请求参数超过 %d 字节指纹预算" % MAX_CANONICAL_BYTES)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def is_mutating(op, args=None) -> bool:
    """第一版写操作口径：doc_guard 的写分类 + export。

    这样不用把 doc_guard 的写分类改宽（drawing_* 等仍留给后续评估），
    但能覆盖最常见的“保存/导出重发导致重复写盘”风险。
    """
    try:
        import doc_guard
        if doc_guard.is_write(str(op or ""), args):
            return True
    except Exception:  # noqa: BLE001
        pass
    return str(op or "") in _EXTRA_WRITE_OPS


def _pid_alive(pid) -> bool:
    """判断进程是否还活着；读不到就按死进程处理（保守：升级到 UNKNOWN）。"""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, value)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(
                        handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(value, 0)
        return True
    except OSError:
        return False


def _now() -> float:
    return round(time.time(), 3)


class OperationJournal:
    """SQLite 账本；path=None 时退化为进程内字典（离线测试用）。"""

    def __init__(self, path=None):
        self.path = str(path) if path is not None else None
        self._mem: dict[str, dict] = {}
        self._lock = threading.RLock()

    def _connect(self):
        if self.path is None:
            return None
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS operations ("
            "request_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        return conn

    def _read_raw(self, request_id: str, conn=None):
        if self.path is None:
            record = self._mem.get(request_id)
            return copy.deepcopy(record) if record else None
        own = conn is None
        if own:
            conn = self._connect()
        try:
            row = conn.execute(
                "SELECT payload FROM operations WHERE request_id=?",
                (request_id,)).fetchone()
            return json.loads(row[0]) if row else None
        finally:
            if own and conn is not None:
                conn.close()

    def _write_raw(self, request_id: str, record: dict, conn=None):
        data = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        if self.path is None:
            self._mem[request_id] = copy.deepcopy(record)
            return
        own = conn is None
        if own:
            conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO operations (request_id, payload) VALUES (?, ?)",
                (request_id, data))
        finally:
            if own and conn is not None:
                conn.close()

    @staticmethod
    def _normalize_stale(record: dict) -> tuple[dict, bool]:
        """遗留 RUNNING：owner 进程已死 -> UNKNOWN；同进程仍视为运行中。"""
        if not isinstance(record, dict):
            return record, False
        if record.get("state") != "RUNNING":
            return record, False
        owner = record.get("owner_pid")
        if owner != os.getpid() and not _pid_alive(owner):
            record = dict(record)
            record["state"] = "UNKNOWN"
            record["updated_at"] = _now()
            record["error_code"] = record.get("error_code") or "OPERATION_UNKNOWN"
            record["error"] = record.get("error") or "owner process exited before completion"
            return record, True
        return record, False

    @staticmethod
    def _replay_or_raise(rid, record, digest):
        if record.get("fingerprint") != digest:
            raise JournalError(
                "REQUEST_CONFLICT",
                "request_id 已用于另一操作/参数/目标文档；换新 request_id 前先确认旧请求结果",
                {"request_id": rid, "state": record.get("state"),
                 "op": record.get("op")})
        if record.get("state") == "SUCCEEDED":
            return {"action": "replay", "request_id": rid,
                    "reply": copy.deepcopy(record.get("result") or {})}
        raise JournalError(
            "REQUEST_NOT_RETRYABLE",
            "此 request_id 上次未成功或结果未知；先查状态，不要原样重发",
            {"request_id": rid, "state": record.get("state"),
             "error_code": record.get("error_code", ""),
             "error": record.get("error", "")})

    def probe(self, request_id: str, op: str, args):
        """只读预检：已有记录时返回 replay 或抛错；没有记录返回 None。"""
        rid = normalize_request_id(request_id)
        if not rid:
            return None
        record = self._read_raw(rid)
        if not record:
            return None
        normalized, changed = self._normalize_stale(record)
        if changed:
            self._write_raw(rid, normalized)
        digest = fingerprint(op, args)
        return self._replay_or_raise(rid, normalized, digest)

    def begin(self, request_id: str, op: str, args, mutating: bool = True) -> dict:
        """原子检查并登记一条写请求。

        返回 {"action": "run", "request_id": ..., "record": ...} 或
             {"action": "replay", "request_id": ..., "reply": ...}。
        冲突/不可重试抛 JournalError。
        """
        rid = normalize_request_id(request_id)
        if not rid:
            rid = new_request_id()
        digest = fingerprint(op, args)
        now = _now()

        if self.path is None:
            with self._lock:
                record = copy.deepcopy(self._mem.get(rid))
                if record:
                    normalized, changed = self._normalize_stale(record)
                    if changed and normalized:
                        self._mem[rid] = normalized
                    return self._replay_or_raise(rid, normalized, digest)
                fresh = {
                    "schema_version": SCHEMA_VERSION,
                    "request_id": rid,
                    "op": str(op or ""),
                    "fingerprint": digest,
                    "state": "RUNNING",
                    "mutating": bool(mutating),
                    "created_at": now,
                    "updated_at": now,
                    "owner_pid": os.getpid(),
                    "result": None,
                    "error_code": "",
                    "error": "",
                }
                self._mem[rid] = fresh
                return {"action": "run", "request_id": rid, "record": copy.deepcopy(fresh)}

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            record = self._read_raw(rid, conn)
            if record:
                normalized, changed = self._normalize_stale(record)
                if changed and normalized:
                    self._write_raw(rid, normalized, conn)
                replay = self._replay_or_raise(rid, normalized, digest)
                conn.execute("COMMIT")
                return replay
            fresh = {
                "schema_version": SCHEMA_VERSION,
                "request_id": rid,
                "op": str(op or ""),
                "fingerprint": digest,
                "state": "RUNNING",
                "mutating": bool(mutating),
                "created_at": now,
                "updated_at": now,
                "owner_pid": os.getpid(),
                "result": None,
                "error_code": "",
                "error": "",
            }
            self._write_raw(rid, fresh, conn)
            conn.execute("COMMIT")
            return {"action": "run", "request_id": rid, "record": copy.deepcopy(fresh)}
        except JournalError:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise JournalError(
                "REQUEST_JOURNAL_FAILED",
                "请求账本读写失败：%s: %s" % (type(exc).__name__, exc)) from exc
        finally:
            conn.close()

    def finish(self, request_id: str, reply=None, ok: bool = True,
               error_code: str = "", error_message: str = "") -> None:
        """写终态；账本异常不影响主业务回包（调用方决定是否吞掉）。"""
        rid = normalize_request_id(request_id)
        if not rid:
            return
        record = self._read_raw(rid)
        if not record:
            return
        record = dict(record)
        record["updated_at"] = _now()
        if ok:
            record["state"] = "SUCCEEDED"
            record["result"] = copy.deepcopy(reply if reply is not None else {})
            record["error_code"] = ""
            record["error"] = ""
        else:
            record["state"] = "FAILED"
            record["result"] = None
            record["error_code"] = str(error_code or "ERROR")
            record["error"] = str(error_message or "")
        self._write_raw(rid, record)

    def lookup(self, request_id: str) -> dict:
        """只读查询；把已死 owner 的 RUNNING 归并为 UNKNOWN 并落盘。"""
        rid = normalize_request_id(request_id)
        if not rid:
            raise JournalError("BAD_REQUEST", "查询状态必须给 request_id")
        record = self._read_raw(rid)
        if not record:
            return {"request_id": rid, "state": "NOT_FOUND",
                    "replay_available": False}
        normalized, changed = self._normalize_stale(record)
        if changed:
            self._write_raw(rid, normalized)
        result = {
            "request_id": rid,
            "op": normalized.get("op", ""),
            "state": normalized.get("state", ""),
            "replay_available": normalized.get("state") == "SUCCEEDED",
            "error_code": normalized.get("error_code", ""),
            "error": normalized.get("error", ""),
            "created_at": normalized.get("created_at"),
            "updated_at": normalized.get("updated_at"),
        }
        return result


_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def get_journal() -> OperationJournal:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = OperationJournal(default_path())
        return _DEFAULT


def reset_journal(path=None) -> OperationJournal:
    """测试/环境切换用：丢弃默认单例并按新路径重建。"""
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = OperationJournal(path)
        return _DEFAULT