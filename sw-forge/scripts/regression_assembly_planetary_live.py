# -*- coding: utf-8 -*-
"""P2 行星齿轮箱装配实机回归（需要正在运行的 SW Forge 桥 + SolidWorks）。

安全边界：
  - 只复制 work/out/行星齿轮箱_v1.SLDASM 到 work/tmp 下唯一副本再打开；
  - 全程只操作副本，关闭时显式 save:false 丢弃改动，最后删掉副本；
  - 不保存、不改动用户原装配。

覆盖：
  - list：7 组件 / 17 配合 / 位姿回读
  - interference：选择集恢复 + dirty 回执 + 位姿恢复
  - close(save:false) → 重开 → 再核对 7 组件 / 17 配合 → 清理
  - --gear：解压缩后建角度配合 + 齿轮配合，gear_check 驱动验证传动比并恢复初始相位

口径：样本 行星齿轮箱_v1.SLDASM 已是 T57 的正式总装（6 同心 + 5 重合 + 4 gear +
LimitAngle1 + Distance1 = 17 配合）。这里原先写的是齿轮配合补建前的 11 配合，
样本升级后没跟着改，2027-01-01 实机跑出「初次 list 配合数=17，期望 11」——属基线过期。
同时把自拼 HTTP 的 call() 换成统一 sw_call（自动轮询 pending + BUSY 等待重试）：
同一轮实机里「interference 后 list」撞到过一次并行会话争用的 BUSY 被误判 FAIL。

用法：
    python.exe scripts\\regression_assembly_planetary_live.py
    python.exe scripts\\regression_assembly_planetary_live.py --gear
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sw_call  # noqa: E402

BRIDGE = os.environ.get("SW_FORGE_BRIDGE", sw_call.default_base_url()).rstrip("/")
PLANETARY_NAME = "行星齿轮箱_v1.SLDASM"


def _bridge_work_dir():
    """问运行中的桥"你的工作根在哪"（/health.paths.workDir）。

    本机共享一份 work（当前在 E:/SW Forge/work），运行副本 D:/Forge Dock 旁边
    没有 work 目录，所以"仓旁 work/out"在 D 侧永远是空——不能靠猜目录布局，
    直接取运行实例的自报值，和桥/子进程用同一个数据根。
    """
    try:
        with urllib.request.urlopen(BRIDGE + "/health", timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        paths = (data.get("data") or {}).get("paths") or {}
        wd = paths.get("workDir")
        return Path(wd) if wd else None
    except Exception:  # noqa: BLE001 —— 桥没起时按约定继续往后找
        return None


def _planetary_src() -> Path:
    """找行星齿轮箱源装配：显式 env → SW_FORGE_WORK → 桥自报 workDir → 仓旁 work/out → 旧沙箱。

    原先写死旧沙箱 work/out 下的绝对路径，那是旧沙箱的工作根；样本现在在
    `E:/SW Forge/work/out`（桥的工作根），于是两条行星回归恒 FAIL
    "源装配不存在"——路径过期被当成回归失败，纯误导。
    """
    explicit = os.environ.get("SW_FORGE_PLANETARY_ASM")
    cands = []
    if explicit:
        cands.append(Path(explicit))
    work_env = os.environ.get("SW_FORGE_WORK")
    if work_env:
        cands.append(Path(work_env) / "out" / PLANETARY_NAME)
    bridge_work = _bridge_work_dir()
    if bridge_work is not None:
        cands.append(bridge_work / "out" / PLANETARY_NAME)
    cands.append(ROOT / "work" / "out" / PLANETARY_NAME)
    cands.append(ROOT.parents[1] / "work" / "out" / PLANETARY_NAME)  # 仓旁 work（源仓布局）
    cands.append(Path(r"C:\Temp\sw-forge\work\out") / PLANETARY_NAME)  # 旧沙箱，留作兼容
    for c in cands:
        if c.exists():
            return c
    return cands[0]


DEFAULT_SRC = _planetary_src()

EXPECTED_COMPONENTS = 7
EXPECTED_MATES = 17
EXPECTED_MATE_COUNTS = {
    "concentric": 6,
    "coincident": 5,
    "gear": 4,
    "limit_angle": 1,
    "distance": 1,
}
EXPECTED_POSITIONS = {
    "行星轮_v1-1": (30.0, 0.0, 0.0),
    "行星轮_v1-2": (-15.0, 25.98, 0.0),
    "行星轮_v1-3": (-15.0, -25.98, 0.0),
    "行星架_v1-1": (0.0, 0.0, -6.0),
    "销轴_v1-1": (0.0, 0.0, 5.0),
    "太阳轮_v1-1": (0.0, 0.0, 0.0),
    "齿圈_v1-1": (0.0, 0.0, 22.0),
}


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def call(op, args=None, timeout=180):
    """走统一 sw_call：自动轮询 pending 长 op，遇 BUSY 按 retryAfterSec 等待重试。

    旧版自己拼 HTTP 请求，既不轮询 pending 也不重试 BUSY：2027-01-01 并行会话
    在跑工程图 op 时，本脚本「interference 后 list」拿到一次 BUSY 就判 FAIL，
    实际是共享桥正常争用（请求根本没执行）。
    """
    return sw_call.call_op(op, args or {}, base_url=BRIDGE, max_wait=timeout + 60,
                           http_timeout=timeout + 60, poll_wait=120,
                           busy_sleep=1.0, op_timeout=timeout)


def expect_ok(res, label):
    if not res.get("ok"):
        raise AssertionError("%s 失败：code=%s message=%s" % (label, res.get("code"), res.get("message")))
    return res.get("data") or {}


def _pos_close(got, want, tol=0.05):
    return got is not None and len(got) == 3 and all(abs(float(got[i]) - float(want[i])) <= tol for i in range(3))


def _check_list(data, label):
    expect(data.get("count") == EXPECTED_COMPONENTS,
           "%s 组件数=%s，期望 %s" % (label, data.get("count"), EXPECTED_COMPONENTS))
    expect(data.get("mateCount") == EXPECTED_MATES,
           "%s 配合数=%s，期望 %s" % (label, data.get("mateCount"), EXPECTED_MATES))
    expect(not data.get("mateReadErrors"), "%s 配合读取报错：%s" % (label, data.get("mateReadErrors")))
    positions = data.get("positionsMm") or {}
    for name, want in EXPECTED_POSITIONS.items():
        expect(name in positions, "%s positionsMm 缺组件 %s" % (label, name))
        expect(_pos_close(positions[name], want),
               "%s 组件 %s 位姿 %s，期望 %s" % (label, name, positions[name], list(want)))
    mate_names = {m.get("name") for m in (data.get("mates") or [])}
    expect(len(mate_names) == EXPECTED_MATES,
           "%s mates 名称去重后 %d 个：%s" % (label, len(mate_names), sorted(mate_names)))
    type_counts = {}
    for m in data.get("mates") or []:
        t = str(m.get("type"))
        type_counts[t] = type_counts.get(t, 0) + 1
    expect(type_counts == EXPECTED_MATE_COUNTS,
           "%s 配合类型分布=%s，期望 %s" % (label, type_counts, EXPECTED_MATE_COUNTS))
    expect(any(m.get("type") == "concentric" for m in data.get("mates") or []),
           "%s mates 缺 concentric" % label)
    expect(any(m.get("type") == "coincident" for m in data.get("mates") or []),
           "%s mates 缺 coincident" % label)


def _try_close(title):
    if not title:
        return
    try:
        res = call("close", {"doc": title, "save": False}, timeout=120)
        if not res.get("ok"):
            sys.stderr.write("清理关闭 %s 返回 %s: %s\n" % (title, res.get("code"), res.get("message")))
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("清理关闭 %s 异常：%s\n" % (title, exc))


def _run_gear(title):
    """解压缩副本组件后建 angle + gear 配合并跑 gear_check。"""
    # 当前落盘的装配有 5 个压缩件；先解压缩（只改副本内存，不保存）。
    import forge_server  # noqa: F401
    import ops_assembly  # noqa: E402
    import sw_com  # noqa: E402

    sw = sw_com.connect()
    doc = sw_com.focus_doc(sw, title)
    comps = ops_assembly._components(doc, top_only=True)
    for comp in comps:
        if sw_com._value(comp, "IsSuppressed"):
            sw_com._value(comp, "SetSuppression2", 2)
    suppressed = [ops_assembly._comp_name(c) for c in comps if sw_com._value(c, "IsSuppressed")]
    expect(not suppressed, "gear 测试前解压缩失败：%s" % suppressed)

    sun = [c for c in comps if "太阳轮" in ops_assembly._comp_name(c)][0]
    planet = [c for c in comps if "行星轮" in ops_assembly._comp_name(c)][0]
    carrier = [c for c in comps if "行星架" in ops_assembly._comp_name(c)][0]
    sun_name = ops_assembly._comp_name(sun)
    planet_name = ops_assembly._comp_name(planet)
    carrier_name = ops_assembly._comp_name(carrier)

    angle_res = expect_ok(call("assembly", {
        "doc": title, "action": "mate", "type": "angle", "angle_deg": 10,
        "a": {"component": sun_name, "plane": "right"},
        "b": {"component": carrier_name, "plane": "right"},
        "own_user_doc": True,
    }), "建角度配合")
    angle_mate = angle_res.get("mate")
    expect(angle_mate, "角度配合未返回名称")
    print("角度配合:", angle_mate, "配合数", angle_res.get("matesBefore"), "->", angle_res.get("matesAfter"))

    gear_res = expect_ok(call("assembly", {
        "doc": title, "action": "mate", "type": "gear",
        "driver_teeth": 20, "driven_teeth": 30,
        "a": {"component": sun_name, "face": {"kind": "cylinder", "radiusMm": 11.8, "axis": [0, 0, 1]}},
        "b": {"component": planet_name, "face": {"kind": "cylinder", "radiusMm": 17.5, "axis": [0, 0, 1]}},
        "own_user_doc": True,
    }), "建齿轮配合")
    gear_mate = gear_res.get("mate")
    expect(gear_mate, "齿轮配合未返回名称")
    expect(gear_res.get("toothRatioMatches") is True, "齿轮配合齿数比回读不匹配：%s" % gear_res.get("definition"))
    print("齿轮配合:", gear_mate, "回读", gear_res.get("definition"))

    check = expect_ok(call("assembly", {
        "doc": title, "action": "gear_check",
        "phase_mate": angle_mate, "gear_mate": gear_mate,
        "phases_deg": [10, 20, 30],
    }, timeout=240), "gear_check")
    print("gear_check: expectedRatio=", check.get("expectedRatio"),
          "passed=", check.get("passed"), "issues=", check.get("issues"))

    samples = check.get("samples") or []
    expect(len(samples) == 3, "gear_check samples 数=%s" % len(samples))
    turned = [s for s in samples if abs(float(s.get("driverTurnDeg") or 0.0)) > 0.01]
    expect(len(turned) >= 2, "gear_check 没有读到驱动轮转角：%s" % samples)
    expected_ratio = float(check.get("expectedRatio"))
    for s in turned:
        expect(s.get("ratioOk") is True,
               "gear_check 相位 %s 传动比未通过：ratio=%s err=%s" % (s.get("phaseDeg"), s.get("ratio"), s.get("ratioError")))
        expect(abs(float(s.get("ratio")) - expected_ratio) <= 0.02,
               "gear_check 相位 %s 传动比 %s 偏离期望 %s" % (s.get("phaseDeg"), s.get("ratio"), expected_ratio))
    restored = check.get("restored") or {}
    expect(restored.get("ok") is True, "gear_check 未恢复初始相位：%s" % restored)
    expect(restored.get("driverPoseRestored") is True and restored.get("drivenPoseRestored") is True,
           "gear_check 驱动/从动轮位姿未恢复：%s" % restored)
    ratio_issues = [i for i in (check.get("issues") or []) if "传动比" in str(i)]
    expect(not ratio_issues, "gear_check 传动比问题：%s" % ratio_issues)
    print("gear_check 传动比验证通过（相位干涉仅作为装配几何告警，不判脚本失败）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="行星齿轮箱源装配路径")
    ap.add_argument("--gear", action="store_true", help="追加角度配合 + 齿轮配合 + gear_check 驱动验证")
    args = ap.parse_args()

    src = Path(args.src)
    if not src.is_file():
        raise SystemExit("实机前置不满足：源装配不存在 %s（缺样本不算回归失败；"
                         "可用 --src 或 SW_FORGE_PLANETARY_ASM 指定真实路径）" % src)
    tmp_dir = src.parent.parent / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dst = tmp_dir / ("regression_assembly_planetary_%s.SLDASM" % uuid.uuid4().hex[:8])
    shutil.copy2(src, dst)
    print("源装配:", src)
    print("测试副本:", dst)

    title = ""
    try:
        opened = expect_ok(call("open", {"path": str(dst)}), "open 测试副本")
        title = opened.get("title") or dst.name
        expect(title, "open 未返回标题")

        list1 = expect_ok(call("assembly", {"doc": title, "action": "list"}), "初次 list")
        _check_list(list1, "初次 list")
        print("初次 list 通过：7 组件 / %d 配合 / 位姿一致" % EXPECTED_MATES)

        inter = expect_ok(call("interference", {"doc": title}, timeout=240), "interference")
        expect(inter.get("selectionRestored") is True,
               "interference 后选择集未恢复：%s" % inter.get("selectionRestore"))
        expect("dirty" in inter and "documentDirty" in inter and "dirtyBefore" in inter and "dirtyAfter" in inter,
               "interference 缺 dirty 回执字段：%s" % sorted(inter.keys()))
        pose_restore = inter.get("poseRestore") or {}
        expect(pose_restore.get("ok") is True, "interference 位姿恢复失败：%s" % pose_restore)
        print("interference 通过：count=%s selectionRestored=%s dirty=%s" % (
            inter.get("count"), inter.get("selectionRestored"), inter.get("dirty")))

        list2 = expect_ok(call("assembly", {"doc": title, "action": "list"}), "interference 后 list")
        _check_list(list2, "interference 后 list")

        expect_ok(call("close", {"doc": title, "save": False}, timeout=120), "首次 close(save:false)")
        title_closed = title
        title = ""
        print("首次 close(save:false) 通过，副本未落盘")

        reopened = expect_ok(call("open", {"path": str(dst)}), "重开测试副本")
        title = reopened.get("title") or dst.name
        list3 = expect_ok(call("assembly", {"doc": title, "action": "list"}), "重开后 list")
        _check_list(list3, "重开后 list")
        print("重开 list 通过：7 组件 / %d 配合 保持不变" % EXPECTED_MATES)
        expect(title == title_closed, "重开后标题变化：%r vs %r" % (title, title_closed))

        if args.gear:
            _run_gear(title)

        expect_ok(call("close", {"doc": title, "save": False}, timeout=120), "最终 close(save:false)")
        title = ""
        print("PASS regression_assembly_planetary_live")
    finally:
        if title:
            _try_close(title)
        try:
            if dst.exists():
                dst.unlink()
                print("已删除副本:", dst)
        except OSError as exc:
            sys.stderr.write("删除副本失败 %s：%s\n" % (dst, exc))


if __name__ == "__main__":
    main()