# -*- coding: utf-8 -*-
"""ForgeDock 使用次数时间窗回归：每日分桶、近7天/近30天/累计、v1 迁移、热力档位。"""
from __future__ import annotations

import datetime
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps" / "forge-dock"
sys.path.insert(0, str(APPS))

import skilltree  # noqa: E402
import usagestats  # noqa: E402

# 测试目录位于 %LOCALAPPDATA%\Temp，默认发现规则会额外扫本机 sw-forge* 日志；
# 这里限定只看临时 logs 目录，保证回归互不干扰。
def _only_logs_dir(logs_dir):
    path = Path(logs_dir)
    return [path] if path.is_dir() else []


usagestats.discover_log_folders = _only_logs_dir


def _day(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


def _op_line(day: str, op: str, ok: bool = True, code: str = "", hms: str = "12:00:00") -> str:
    rec = {
        "kind": "op",
        "op": op,
        "ok": bool(ok),
        "t": f"{day} {hms}.000",
        "code": code,
        "msg": "boom" if code else "",
    }
    return json.dumps(rec, ensure_ascii=False)


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text)


def _run_case(name: str, fn) -> bool:
    try:
        fn()
        print(f"PASS {name}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        return False


def test_windows_and_persistence() -> None:
    with tempfile.TemporaryDirectory(prefix="swusage-") as tmp:
        root = Path(tmp)
        logs = root / "logs"
        logs.mkdir()
        run = logs / "run-20261229-000000-1.jsonl"
        run.write_text("", encoding="utf-8")
        mcp = logs / "forge_mcp.log"
        state_path = root / "forge-dock-usage.json"
        mapper = lambda raw: {"a": "tool_a", "b": "tool_b"}.get(raw, raw)

        counter = usagestats.UsageCounter(logs, state_path, excluded_ops=set(), tool_mapper=mapper)
        counter.poll()  # 基线：记录当前日志末尾

        today = _day(0)
        _append(run, "\n".join([
            _op_line(_day(0), "a"),       # 近7天
            _op_line(_day(-6), "a"),      # 近7天边界
            _op_line(_day(-7), "a"),      # 仅近30天
            _op_line(_day(-30), "a"),     # 仅累计
            _op_line(_day(-2), "b", ok=False, code="E1"),
            _op_line(_day(-10), "b", ok=False, code="E2"),
        ]) + "\n")
        mmdd = today[5:]
        _append(mcp, f"{mmdd} 01:02:03 tool_call END id=1 tool=sw_search_tools target=x ok=true code=OK elapsed_ms=10\n")

        snap = counter.poll()
        assert snap["total"] == 4, snap["total"]
        assert snap["failTotal"] == 2, snap["failTotal"]
        assert snap["discoveryTotal"] == 1, snap["discoveryTotal"]
        assert snap["windows"]["7"]["total"] == 2, snap["windows"]["7"]["total"]
        assert snap["windows"]["30"]["total"] == 3, snap["windows"]["30"]["total"]
        assert snap["windows"]["all"]["total"] == 4, snap["windows"]["all"]["total"]
        assert snap["windows"]["7"]["failTotal"] == 1, snap["windows"]["7"]["failTotal"]
        assert snap["windows"]["30"]["failTotal"] == 2, snap["windows"]["30"]["failTotal"]
        assert snap["windows"]["7"]["discoveryTotal"] == 1, snap["windows"]["7"]["discoveryTotal"]
        assert snap["dailyDays"] >= 4, snap["dailyDays"]

        # 重启后从磁盘恢复，时间窗不丢
        restored = usagestats.UsageCounter(logs, state_path, excluded_ops=set(), tool_mapper=mapper)
        snap2 = restored.snapshot()
        assert snap2["windows"]["7"]["total"] == 2, snap2["windows"]["7"]["total"]
        assert snap2["windows"]["30"]["total"] == 3, snap2["windows"]["30"]["total"]
        assert snap2["total"] == 4, snap2["total"]

        # 清零会连同每日分桶一起重置
        reset = restored.reset()
        assert reset["total"] == 0 and reset["windows"]["7"]["total"] == 0
        assert reset["dailyDays"] == 0, reset["dailyDays"]


def test_v1_migration_keeps_totals() -> None:
    with tempfile.TemporaryDirectory(prefix="swusage-mig-") as tmp:
        root = Path(tmp)
        logs = root / "logs"
        logs.mkdir()
        today = _day(0)
        started_day = _day(-40)
        started = f"{started_day} 00:00:00"
        updated = f"{today} 23:59:59"
        run = logs / "run-old.jsonl"
        run.write_text("\n".join([
            _op_line(today, "a"),
            _op_line(today, "a"),
            _op_line(today, "a"),
            _op_line(today, "b", ok=False, code="E1"),
        ]) + "\n", encoding="utf-8")
        mcp = logs / "forge_mcp.log"
        mmdd = today[5:]
        mcp.write_text(
            f"{mmdd} 01:02:03 tool_call END id=1 tool=sw_search_tools target=x ok=true code=OK elapsed_ms=10\n",
            encoding="utf-8")
        state_path = root / "forge-dock-usage.json"
        v1 = {
            "version": 1,
            "initialized": True,
            "mcpInitialized": True,
            "startedAt": started,
            "failureStartedAt": started,
            "updatedAt": updated,
            "total": 7,
            "tools": {
                "tool_a": {"count": 5, "last": f"{today} 12:00:00.000"},
                "tool_b": {"count": 2, "last": ""},
            },
            "failures": {
                "tool_b": {"count": 3, "last": f"{today} 12:00:00.000",
                           "code": "E1", "msg": "boom"},
            },
            "failureCodes": {"E1": {"count": 3, "last": f"{today} 12:00:00.000"}},
            "discovery": {
                "sw_search_tools": {"count": 2, "last": f"{today} 01:02:03"},
                "sw_describe_tool": {"count": 0, "last": ""},
            },
            "files": {},
            "mcpFiles": {},
        }
        state_path.write_text(json.dumps(v1, ensure_ascii=False), encoding="utf-8")
        mapper = lambda raw: {"a": "tool_a", "b": "tool_b"}.get(raw, raw)

        counter = usagestats.UsageCounter(logs, state_path, excluded_ops=set(), tool_mapper=mapper)
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        assert int(saved.get("version") or 0) == usagestats.STATE_VERSION
        assert isinstance(saved.get("daily"), dict) and saved["daily"], "daily 未回填"
        snap = counter.snapshot()
        assert snap["total"] == 7, snap["total"]
        assert snap["windows"]["7"]["total"] == 3, snap["windows"]["7"]["total"]
        assert snap["windows"]["30"]["total"] == 3, snap["windows"]["30"]["total"]
        assert snap["windows"]["all"]["total"] == 7, snap["windows"]["all"]["total"]
        assert snap["windows"]["7"]["failTotal"] == 1, snap["windows"]["7"]["failTotal"]
        assert snap["windows"]["7"]["discoveryTotal"] == 1, snap["windows"]["7"]["discoveryTotal"]
        # 旧日志缺失的计数留在统计起点日期桶，30天窗口看不到但累计仍在
        legacy = saved["daily"].get(started_day) or {}
        assert int((legacy.get("tools") or {}).get("tool_a") or 0) == 2, legacy
        assert int((legacy.get("tools") or {}).get("tool_b") or 0) == 2, legacy


def test_heat_thresholds() -> None:
    assert skilltree.heat_level(0, "7") == 0
    assert skilltree.heat_level(4, "7") == 1
    assert skilltree.heat_level(5, "7") == 2
    assert skilltree.heat_level(19, "7") == 2
    assert skilltree.heat_level(20, "7") == 3
    assert skilltree.heat_level(50, "7") == 4
    assert skilltree.heat_level(9, "30") == 1
    assert skilltree.heat_level(10, "30") == 2
    assert skilltree.heat_level(100, "all") == 4
    assert skilltree.failure_heat_level(1, "7") == 1
    assert skilltree.failure_heat_level(3, "7") == 2
    assert skilltree.failure_heat_level(30, "all") == 4
    assert skilltree.heat_bin_labels("success", "7")[-1] == "50+"
    assert skilltree.heat_bin_labels("success", "all")[-1] == "100+"
    assert skilltree.heat_bin_labels("failure", "7")[-1] == "30+"


def test_read_cap_and_partial_line() -> None:
    """单次轮询读盘有上限，积压靠后续轮询追平；无换行的半行不计入。"""
    with tempfile.TemporaryDirectory(prefix="swusage-cap-") as tmp:
        root = Path(tmp)
        logs = root / "logs"
        logs.mkdir()
        run = logs / "run-cap.jsonl"
        state_path = root / "forge-dock-usage.json"
        t = f"{_day(0)} 12:00:00"
        run.write_text(json.dumps({"kind": "session", "run": "r", "seq": 1, "t": t}) + "\n",
                       encoding="utf-8")
        counter = usagestats.UsageCounter(logs, state_path, excluded_ops=set(),
                                         tool_mapper=lambda raw: raw)
        assert counter.poll()["total"] == 0

        lines = [json.dumps({"kind": "op", "op": "inspect", "ok": True, "ms": 1,
                             "t": t, "seq": i + 2, "code": "", "msg": ""}) for i in range(7000)]
        blob = ("\n".join(lines) + "\n").encode("utf-8")
        assert len(blob) > usagestats.MAX_FILE_READ_PER_POLL * 2, len(blob)
        with run.open("ab") as fh:
            fh.write(blob)

        first = counter.poll()
        gen1 = first["total"]
        offset1 = counter._state["files"][str(run.resolve())]["offset"]
        assert 0 < gen1 < 7000, gen1
        assert offset1 <= len(run.read_bytes()), offset1
        # 读盘到上限后回退到最后一个换行边界，偏移量允许比上限少一条行的长度
        assert offset1 >= usagestats.MAX_FILE_READ_PER_POLL - 4096, offset1

        polls = 1
        while counter.poll()["total"] < 7000 and polls < 20:
            polls += 1
        assert counter.poll()["total"] == 7000, (counter.snapshot()["total"], polls)

        # 半行（无换行）先留住，补齐换行后才计数
        with run.open("ab") as fh:
            fh.write(json.dumps({"kind": "op", "op": "inspect", "ok": True, "ms": 1,
                                 "t": t}).encode("utf-8"))
        assert counter.poll()["total"] == 7000
        with run.open("ab") as fh:
            fh.write(b"\n")
        assert counter.poll()["total"] == 7001


def main() -> int:
    cases = [
        ("windows+poll+reset", test_windows_and_persistence),
        ("v1 migration keeps totals", test_v1_migration_keeps_totals),
        ("heat thresholds per range", test_heat_thresholds),
        ("read cap + partial line", test_read_cap_and_partial_line),
    ]
    ok = all([_run_case(name, fn) for name, fn in cases])
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())