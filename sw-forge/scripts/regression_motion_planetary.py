# -*- coding: utf-8 -*-
"""P1/T57 行星齿轮箱运动副实机回归（需要正在运行的 SW Forge 桥 + SolidWorks）。

安全边界：
  - 只复制 work/out/行星齿轮箱_v1.SLDASM 到 work/tmp 下唯一副本再打开；
  - 全程只操作副本，关闭时显式 save:false 丢弃改动，最后删掉副本；
  - 不保存、不改动用户原装配。

固化口径（2026-12-29 实机验证）：
  - 7 组件 / 17 配合（6 同心 + 5 重合 + 4 gear + LimitAngle1 + Distance1）
  - 4 gear：3×太阳轮-行星轮 10:20 外啮合 + 1×齿圈-行星轮1 50:20 内啮合
  - 仅齿圈固定；其它组件均浮动
  - 太阳轮驱动 +6/+12/+30/+60/+90/+150°：
      行星架同向 +1/6；行星轮相对太阳 -0.25 倍；齿圈 0°；行星架 z=-6 mm 不漂移
  - 回 0° 后所有组件位姿/角度复位到初始基线
  - close(save:false) 重开后结构、配合、运动关系复测通过（重开后首个写 op 带 rebind_doc:true）
  - 为什么最大相位是 150 而不是 180（2027-01-01 实测）：LimitAngle1 的 D1 范围 0~360，
    180° 正好是 ±180 读数翻转与「回 0 走回头路 / 经 360 再转一圈」两条等长路径的退化点。
    实测同一副本上 [6,12,30,60,90,180] 序列回零落在另一支路：太阳轮≡0°（多转一整圈）、
    行星架 −60°、行星轮 +90°（传动关系照样成立，物理上就是太阳轮多转了一圈），
    而 [90,180]、[60,90,180] 又碰巧回得来；[6,90,180] 还会把读数读成 +180 判「未同向」。
    这是 SW 求解器在退化点上的择路，不是 drive_angle 的代码行为（该函数被改前后逐字节一致）。
    默认相位因此把 180 换成 150（150/179 序列实测全过）；要试 180 用 --phases 显式给。

用法：
    python.exe scripts\\regression_motion_planetary.py
    python.exe scripts\\regression_motion_planetary.py --src C:\\Temp\\...\\行星齿轮箱_v1.SLDASM
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PY = ROOT / "packages" / "core" / "py"
if str(CORE_PY) not in sys.path:
    sys.path.insert(0, str(CORE_PY))

BRIDGE = os.environ.get("SW_FORGE_BRIDGE", "http://127.0.0.1:47901").rstrip("/")
PLANETARY_NAME = "行星齿轮箱_v1.SLDASM"

# 与 regression_assembly_planetary_live.py 同一口径（两条回归共用同一个样本）：
# 原先这里写死旧沙箱路径 C:\Temp\sw-forge\work\out\...，样本实际在仓旁 work/out，
# 于是恒 FAIL「源装配不存在」——路径过期被当成回归失败。
def _bridge_work_dir():
    """问运行中的桥它的工作根（/health.paths.workDir）：共享 work 不在仓旁，
    D 侧运行副本没有 work 目录，靠猜布局找不到样本。"""
    try:
        with urllib.request.urlopen(BRIDGE + "/health", timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        wd = ((data.get("data") or {}).get("paths") or {}).get("workDir")
        return Path(wd) if wd else None
    except Exception:  # noqa: BLE001
        return None


_SRC_CANDIDATES = []
if os.environ.get("SW_FORGE_PLANETARY_ASM"):
    _SRC_CANDIDATES.append(Path(os.environ["SW_FORGE_PLANETARY_ASM"]))
if os.environ.get("SW_FORGE_WORK"):
    _SRC_CANDIDATES.append(Path(os.environ["SW_FORGE_WORK"]) / "out" / PLANETARY_NAME)
_BW = _bridge_work_dir()
if _BW is not None:
    _SRC_CANDIDATES.append(_BW / "out" / PLANETARY_NAME)
_SRC_CANDIDATES += [
    ROOT / "work" / "out" / PLANETARY_NAME,
    ROOT.parents[1] / "work" / "out" / PLANETARY_NAME,
    Path(r"C:\Temp\sw-forge\work\out") / PLANETARY_NAME,
]
DEFAULT_SRC = next((p for p in _SRC_CANDIDATES if p.exists()), _SRC_CANDIDATES[0])

EXPECTED_COMPONENTS = 7
EXPECTED_MATES = 17
EXPECTED_FIXED = ["齿圈_v1-1"]
EXPECTED_COMPONENT_NAMES = {
    "太阳轮_v1-1",
    "行星轮_v1-1",
    "行星轮_v1-2",
    "行星轮_v1-3",
    "行星架_v1-1",
    "销轴_v1-1",
    "齿圈_v1-1",
}
EXPECTED_POSITIONS = {
    "太阳轮_v1-1": (0.0, 0.0, 0.0),
    "行星轮_v1-1": (30.0, 0.0, 0.0),
    "行星轮_v1-2": (-15.0, 25.98, 0.0),
    "行星轮_v1-3": (-15.0, -25.98, 0.0),
    "行星架_v1-1": (0.0, 0.0, -6.0),
    "销轴_v1-1": (0.0, 0.0, 5.0),
    "齿圈_v1-1": (0.0, 0.0, 22.0),
}
EXPECTED_MATE_COUNTS = {
    "concentric": 6,
    "coincident": 5,
    "gear": 4,
    "limit_angle": 1,
    "distance": 1,
}
# (规范化实体对) -> (numerator, denominator, ratio, reverse)
EXPECTED_GEAR_DEFS = {
    ("太阳轮_v1-1", "行星轮_v1-1"): (20.0, 10.0, 2.0, False),
    ("太阳轮_v1-1", "行星轮_v1-2"): (20.0, 10.0, 2.0, False),
    ("太阳轮_v1-1", "行星轮_v1-3"): (20.0, 10.0, 2.0, False),
    ("行星轮_v1-1", "齿圈_v1-1"): (20.0, 50.0, 0.4, False),
}
PHASE_MATE = "LimitAngle1"
# 默认最大相位 150 而非 180：180 是 D1(0~360) 回零的退化点，实测会落支路（见文件头）。
DEFAULT_PHASES = [6.0, 12.0, 30.0, 60.0, 90.0, 150.0]
STATE_COMPONENTS = [
    "太阳轮_v1-1",
    "行星架_v1-1",
    "行星轮_v1-1",
    "行星轮_v1-2",
    "行星轮_v1-3",
    "齿圈_v1-1",
    "销轴_v1-1",
]
PLANET_NAMES = ["行星轮_v1-1", "行星轮_v1-2", "行星轮_v1-3"]


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def call(op, args=None, timeout=180):
    payload = json.dumps({"op": op, "args": args or {}, "timeout": timeout}, ensure_ascii=False).encode("utf-8")
    deadline = time.time() + 120.0
    while True:
        req = urllib.request.Request(
            BRIDGE + "/op",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout + 15) as resp:
                res = json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError("连不上 SW Forge 桥 %s：%s（先启动桥和 SolidWorks）" % (BRIDGE, exc))
        # 全局单实例：别的会话/面板在跑 op 时桥会回 BUSY（请求尚未执行），等 retryAfterSec 后原样重发。
        if res.get("ok") is False and res.get("code") == "BUSY" and time.time() < deadline:
            wait = float(res.get("retryAfterSec") or 1.0)
            time.sleep(max(0.5, min(wait, 5.0)))
            continue
        return res


def expect_ok(res, label):
    if not res.get("ok"):
        raise AssertionError("%s 失败：code=%s message=%s" % (label, res.get("code"), res.get("message")))
    return res.get("data") or {}


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_com():
    import forge_server  # noqa: F401  # 注入 runtime 路径
    import ops_assembly  # noqa: E402
    import sw_com  # noqa: E402

    return ops_assembly, sw_com


def _focus_doc(title):
    _, sw_com = _load_com()
    sw = sw_com.connect()
    doc = sw_com.focus_doc(sw, title)
    expect(doc is not None, "找不到测试装配文档：%s" % title)
    return doc


def _comp_map(doc, ops_assembly):
    return {ops_assembly._comp_name(c): c for c in ops_assembly._components(doc, top_only=True)}


def _is_suppressed(sw_com, comp):
    try:
        return bool(sw_com._value(comp, "IsSuppressed"))
    except Exception:  # noqa: BLE001
        return False


def _ensure_components_active(title):
    """落盘件可能带压缩态；只在副本内存里解压缩，不保存。"""
    ops_assembly, sw_com = _load_com()
    doc = _focus_doc(title)
    comps = ops_assembly._components(doc, top_only=True)
    suppressed_before = [ops_assembly._comp_name(c) for c in comps if _is_suppressed(sw_com, c)]
    if suppressed_before:
        for comp in comps:
            if _is_suppressed(sw_com, comp):
                sw_com._value(comp, "SetSuppression2", 2)
    remaining = [ops_assembly._comp_name(c) for c in comps if _is_suppressed(sw_com, c)]
    expect(not remaining, "副本解压缩失败，仍处于压缩态：%s" % remaining)
    return suppressed_before


def _raw_transform(sw_com, comp):
    raw = [float(v) for v in sw_com._value(sw_com._value(comp, "Transform2"), "ArrayData")]
    expect(len(raw) >= 12, "Transform2 ArrayData 长度不足：%s" % len(raw))
    # SolidWorks Transform2.ArrayData 在本机实测口径：绕 +Z 的带符号转角取
# atan2(-raw[3], raw[0])；用它计算时与组件原点随行星架公转的位置方向一致
# （LimitAngle1 写 +6° 时太阳轮/行星架实测绕 +Z 为 -6°/-1°，同向）。
    deg = math.degrees(math.atan2(-raw[3], raw[0]))
    pos = [round(raw[9] * 1000.0, 4), round(raw[10] * 1000.0, 4), round(raw[11] * 1000.0, 4)]
    return {"deg": deg, "pos": pos, "raw": raw[:12]}


def _read_state(title):
    ops_assembly, sw_com = _load_com()
    doc = _focus_doc(title)
    comps = _comp_map(doc, ops_assembly)
    out = {}
    for name in STATE_COMPONENTS:
        expect(name in comps, "读位姿时缺组件：%s" % name)
        out[name] = _raw_transform(sw_com, comps[name])
    return out


def _unwrap(deg):
    return (float(deg) + 180.0) % 360.0 - 180.0


def _angle_diff(a, b):
    return _unwrap(float(a) - float(b))


def _near(a, b, tol):
    return abs(float(a) - float(b)) <= tol


def _pos_close(got, want, tol=0.05):
    return got is not None and len(got) == 3 and all(abs(float(got[i]) - float(want[i])) <= tol for i in range(3))


def _pair_key(entities):
    names = []
    for ent in entities or []:
        if isinstance(ent, dict):
            names.append(str(ent.get("component") or ""))
        else:
            names.append(str(ent))
    return tuple(sorted(n for n in names if n))


def _read_gear_defs(title):
    ops_assembly, _ = _load_com()
    doc = _focus_doc(title)
    out = {}
    for name, feat in ops_assembly._find_gear_mate_feature(doc):
        info = ops_assembly._gear_mate_info(feat)
        out[name] = info
    return out


def _check_structure(title, label):
    data = expect_ok(call("assembly", {"doc": title, "action": "list"}), "%s list" % label)
    expect(data.get("count") == EXPECTED_COMPONENTS,
           "%s 组件数=%s，期望 %s" % (label, data.get("count"), EXPECTED_COMPONENTS))
    expect(data.get("mateCount") == EXPECTED_MATES,
           "%s 配合数=%s，期望 %s" % (label, data.get("mateCount"), EXPECTED_MATES))
    expect(not data.get("mateReadErrors"), "%s 配合读取报错：%s" % (label, data.get("mateReadErrors")))

    components = data.get("components") or []
    names = {c.get("name") for c in components}
    expect(names == EXPECTED_COMPONENT_NAMES,
           "%s 组件名集合=%s，期望 %s" % (label, sorted(names), sorted(EXPECTED_COMPONENT_NAMES)))
    fixed = sorted(c.get("name") for c in components if c.get("fixed"))
    expect(fixed == EXPECTED_FIXED, "%s 固定件=%s，期望仅 %s" % (label, fixed, EXPECTED_FIXED))

    positions = data.get("positionsMm") or {}
    for name, want in EXPECTED_POSITIONS.items():
        expect(name in positions, "%s positionsMm 缺组件 %s" % (label, name))
        expect(_pos_close(positions[name], want),
               "%s 组件 %s 位姿 %s，期望 %s" % (label, name, positions[name], list(want)))

    mates = data.get("mates") or []
    counts = Counter(str(m.get("type")) for m in mates)
    for mtype, want in EXPECTED_MATE_COUNTS.items():
        expect(counts.get(mtype, 0) == want,
               "%s 配合类型 %s=%s，期望 %s；实际分布=%s" % (label, mtype, counts.get(mtype, 0), want, dict(counts)))
    expect(sum(counts.values()) == EXPECTED_MATES, "%s mates 总数=%s" % (label, sum(counts.values())))
    expect(not any(m.get("suppressed") for m in mates), "%s 存在被压缩的配合" % label)

    by_name = {m.get("name"): m for m in mates}
    limit = by_name.get(PHASE_MATE)
    expect(limit is not None and limit.get("type") == "limit_angle",
           "%s 缺驱动限位角度配合 %s：%s" % (label, PHASE_MATE, limit))
    expect(set(_pair_key(limit.get("entities")) ) == {"太阳轮_v1-1", "齿圈_v1-1"},
           "%s %s 引用组件=%s" % (label, PHASE_MATE, limit.get("entities")))
    dist = by_name.get("距离1") or next((m for m in mates if m.get("type") == "distance"), None)
    expect(dist is not None and dist.get("type") == "distance",
           "%s 缺 Distance1（行星架-齿圈轴向定位）" % label)
    expect(set(_pair_key(dist.get("entities"))) == {"行星架_v1-1", "齿圈_v1-1"},
           "%s 距离配合引用组件=%s" % (label, dist.get("entities")))

    gear_mates = [m for m in mates if m.get("type") == "gear"]
    expect(len(gear_mates) == 4, "%s gear 配合数=%s，期望 4" % (label, len(gear_mates)))
    list_pairs = {_pair_key(m.get("entities")) for m in gear_mates}
    expect(list_pairs == set(EXPECTED_GEAR_DEFS),
           "%s gear 引用对=%s，期望 %s" % (label, sorted(list_pairs), sorted(EXPECTED_GEAR_DEFS)))

    gear_defs = _read_gear_defs(title)
    expect(len(gear_defs) == 4, "%s COM 读到 gear 配合=%s，期望 4" % (label, len(gear_defs)))
    defs_by_pair = {}
    for name, info in gear_defs.items():
        expect(info.get("readBack") is True, "%s gear %s 回读失败：%s" % (label, name, info))
        pair = _pair_key(info.get("entities"))
        defs_by_pair[pair] = (name, info)
    expect(set(defs_by_pair) == set(EXPECTED_GEAR_DEFS),
           "%s COM gear 引用对=%s，期望 %s" % (label, sorted(defs_by_pair), sorted(EXPECTED_GEAR_DEFS)))
    for pair, (want_num, want_den, want_ratio, want_reverse) in EXPECTED_GEAR_DEFS.items():
        name, info = defs_by_pair[pair]
        expect(_near(info.get("numerator"), want_num, 1e-6),
               "%s gear %s(%s) numerator=%s，期望 %s" % (label, name, pair, info.get("numerator"), want_num))
        expect(_near(info.get("denominator"), want_den, 1e-6),
               "%s gear %s(%s) denominator=%s，期望 %s" % (label, name, pair, info.get("denominator"), want_den))
        expect(_near(info.get("ratio"), want_ratio, 1e-6),
               "%s gear %s(%s) ratio=%s，期望 %s" % (label, name, pair, info.get("ratio"), want_ratio))
        expect(bool(info.get("reverse")) is want_reverse,
               "%s gear %s(%s) reverse=%s，期望 %s" % (label, name, pair, info.get("reverse"), want_reverse))
    print("%s 结构通过：7 组件 / 17 配合 / 4 gear / 仅齿圈固定" % label)
    return data, gear_defs


def _check_pose_restored(before, after, label, tol_deg=0.05, tol_mm=0.05):
    for name in STATE_COMPONENTS:
        ddeg = _angle_diff(after[name]["deg"], before[name]["deg"])
        expect(abs(ddeg) <= tol_deg,
               "%s 回零后 %s 角度漂移 %.4f°（基线 %.4f°，当前 %.4f°）"
               % (label, name, ddeg, before[name]["deg"], after[name]["deg"]))
        for i in range(3):
            diff = float(after[name]["pos"][i]) - float(before[name]["pos"][i])
            expect(abs(diff) <= tol_mm,
                   "%s 回零后 %s 位置轴 %d 漂移 %.4f mm（基线 %s，当前 %s）"
                   % (label, name, i, diff, before[name]["pos"], after[name]["pos"]))


def _run_motion(title, phases, label, rebind_first=False):
    suppressed_before = _ensure_components_active(title)
    if suppressed_before:
        print("%s 提示：落盘件压缩组件=%s；已在副本内存解压缩（不保存）" % (label, suppressed_before))

    init_args = {"doc": title, "action": "drive_angle", "mate": PHASE_MATE, "angle_deg": 0.0}
    if rebind_first:
        # 关闭重开后文档身份绑定会变（update_stamp/PID），首个写 op 显式重新绑定。
        init_args["rebind_doc"] = True
    init = expect_ok(call("assembly", init_args, timeout=120), "%s 初始回零" % label)
    expect(init.get("accepted") is True and init.get("status") == "applied",
           "%s 初始回零状态异常：%s" % (label, init))
    expect(_near(init.get("appliedDeg"), 0.0, 0.01),
           "%s 初始回零 appliedDeg=%s" % (label, init.get("appliedDeg")))
    expect(init.get("previousDeg") is None or _near(init.get("previousDeg"), 0.0, 0.1),
           "%s 初始 D1 不在 0°：previousDeg=%s" % (label, init.get("previousDeg")))

    base = _read_state(title)
    print("%s 基线角度：%s" % (label, json.dumps(
        {n: round(base[n]["deg"], 4) for n in STATE_COMPONENTS}, ensure_ascii=False)))

    rows = []
    for phase in phases:
        res = expect_ok(call("assembly", {
            "doc": title, "action": "drive_angle", "mate": PHASE_MATE, "angle_deg": phase,
        }, timeout=180), "%s 驱动 %s°" % (label, phase))
        expect(res.get("accepted") is True and res.get("status") == "applied" and res.get("clamped") is not True,
               "%s 驱动 %s° 未正常写入：%s" % (label, phase, res))
        expect(_near(res.get("appliedDeg"), phase, 0.05),
               "%s 驱动 %s° 回读=%s" % (label, phase, res.get("appliedDeg")))
        cur = _read_state(title)

        ds = _angle_diff(cur["太阳轮_v1-1"]["deg"], base["太阳轮_v1-1"]["deg"])
        dc = _angle_diff(cur["行星架_v1-1"]["deg"], base["行星架_v1-1"]["deg"])
        expect(abs(ds) > 0.1,
               "%s 相位 %s° 太阳轮没有转动：ds=%.4f°" % (label, phase, ds))
        expect(_near(abs(ds), abs(phase), 0.15),
               "%s 相位 %s° 太阳轮实际转角=%.4f°" % (label, phase, ds))
        expect(ds * dc > 0,
               "%s 相位 %s° 行星架未同向：sun=%.4f° carrier=%.4f°" % (label, phase, ds, dc))
        carrier_ratio = dc / ds
        expect(_near(carrier_ratio, 1.0 / 6.0, 0.005),
               "%s 相位 %s° 行星架/太阳轮传动比=%.6f，期望 0.166667" % (label, phase, carrier_ratio))
        expect(_near(dc, ds / 6.0, 0.08),
               "%s 相位 %s° 行星架转角=%.4f°，期望 %.4f°" % (label, phase, dc, ds / 6.0))

        planet_rows = {}
        for pname in PLANET_NAMES:
            dp = _angle_diff(cur[pname]["deg"], base[pname]["deg"])
            rel = dp / ds
            expect(dp * ds < 0,
                   "%s 相位 %s° %s 未反向：dp=%.4f° ds=%.4f°" % (label, phase, pname, dp, ds))
            expect(_near(rel, -0.25, 0.005),
                   "%s 相位 %s° %s/太阳轮=%.6f，期望 -0.25" % (label, phase, pname, rel))
            expect(_near(dp, -ds / 4.0, 0.08),
                   "%s 相位 %s° %s 转角=%.4f°，期望 %.4f°" % (label, phase, pname, dp, -ds / 4.0))
            planet_rows[pname] = {"deg": round(dp, 4), "overSun": round(rel, 6)}
        ring_deg = _angle_diff(cur["齿圈_v1-1"]["deg"], base["齿圈_v1-1"]["deg"])
        expect(abs(ring_deg) <= 0.05,
               "%s 相位 %s° 齿圈未保持固定：%.4f°" % (label, phase, ring_deg))
        for name in ("太阳轮_v1-1", "行星架_v1-1", "齿圈_v1-1", "销轴_v1-1"):
            for i in range(3):
                drift = float(cur[name]["pos"][i]) - float(base[name]["pos"][i])
                expect(abs(drift) <= 0.05,
                       "%s 相位 %s° %s 位置轴 %d 漂移 %.4f mm" % (label, phase, name, i, drift))
        # 行星轮随行星架绕 z 公转：原点 xy 按行星架转角旋转，z 不漂移。
        rad = math.radians(dc)
        for pname in PLANET_NAMES:
            bx, by, bz = [float(v) for v in base[pname]["pos"]]
            cx, cy, cz = [float(v) for v in cur[pname]["pos"]]
            ex = bx * math.cos(rad) - by * math.sin(rad)
            ey = bx * math.sin(rad) + by * math.cos(rad)
            expect(abs(cz - bz) <= 0.05,
                   "%s 相位 %s° %s z 漂移 %.4f mm" % (label, phase, pname, cz - bz))
            expect(abs(cx - ex) <= 0.12 and abs(cy - ey) <= 0.12,
                   "%s 相位 %s° %s 公转位置 (%.4f,%.4f)，期望 (%.4f,%.4f)"
                   % (label, phase, pname, cx, cy, ex, ey))
        expect(_near(cur["行星架_v1-1"]["pos"][2], -6.0, 0.05),
               "%s 相位 %s° 行星架 z=%.4f，期望 -6.0" % (label, phase, cur["行星架_v1-1"]["pos"][2]))

        row = {
            "phase": phase,
            "sunDeg": round(ds, 4),
            "carrierDeg": round(dc, 4),
            "carrierOverSun": round(carrier_ratio, 6),
            "planets": planet_rows,
            "ringDeg": round(ring_deg, 4),
            "carrierZ": cur["行星架_v1-1"]["pos"][2],
        }
        rows.append(row)
        print("%s 相位 %s°：sun=%+.4f° carrier=%+.4f° ratio=%.6f planets=%s ring=%+.4f° carrierZ=%.4f"
              % (label, phase, ds, dc, carrier_ratio,
                 {k: v["deg"] for k, v in planet_rows.items()}, ring_deg, cur["行星架_v1-1"]["pos"][2]))

    back = expect_ok(call("assembly", {
        "doc": title, "action": "drive_angle", "mate": PHASE_MATE, "angle_deg": 0.0,
    }, timeout=120), "%s 回零" % label)
    expect(back.get("accepted") is True and back.get("status") == "applied",
           "%s 回零状态异常：%s" % (label, back))
    expect(_near(back.get("appliedDeg"), 0.0, 0.01),
           "%s 回零 appliedDeg=%s" % (label, back.get("appliedDeg")))
    end = _read_state(title)
    _check_pose_restored(base, end, label)
    print("%s 回零复位通过：7 组件角度/位置均回到基线" % label)
    return {"suppressedBefore": suppressed_before, "baselineDeg": {n: round(base[n]["deg"], 4) for n in STATE_COMPONENTS},
            "samples": rows}


def _try_close(title):
    if not title:
        return
    try:
        res = call("close", {"doc": title, "save": False}, timeout=120)
        if not res.get("ok"):
            sys.stderr.write("清理关闭 %s 返回 %s: %s\n" % (title, res.get("code"), res.get("message")))
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("清理关闭 %s 异常：%s\n" % (title, exc))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(DEFAULT_SRC), help="行星齿轮箱源装配路径")
    ap.add_argument("--phases", default=",".join(str(int(x)) for x in DEFAULT_PHASES),
                    help="驱动相位角列表（度，逗号分隔）")
    args = ap.parse_args()
    phases = [float(x) for x in args.phases.split(",") if x.strip()]

    src = Path(args.src)
    if not src.is_file():
        raise SystemExit("实机前置不满足：源装配不存在 %s（缺样本不算回归失败；"
                         "可用 --src 或 SW_FORGE_PLANETARY_ASM 指定真实路径）" % src)
    tmp_dir = src.parent.parent / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dst = tmp_dir / ("regression_motion_planetary_%s.SLDASM" % uuid.uuid4().hex[:8])
    shutil.copy2(src, dst)
    copy_sha = _sha256(dst)
    print("源装配:", src)
    print("测试副本:", dst)
    print("副本 SHA256:", copy_sha)

    title = ""
    try:
        opened = expect_ok(call("open", {"path": str(dst)}), "open 测试副本")
        title = opened.get("title") or dst.name
        expect(title, "open 未返回标题")

        # 第一次打开：落盘态结构 + 完整运动扫角 + 回零复位
        raw_list = expect_ok(call("assembly", {"doc": title, "action": "list"}), "初次 list")
        suppressed_at_open = [
            c.get("name") for c in (raw_list.get("components") or []) if c.get("suppressed")
        ]
        print("初次打开压缩组件:", suppressed_at_open)
        _check_structure(title, "初次打开")
        run1 = _run_motion(title, phases, "初次打开")

        # 关闭时丢弃内存改动（含解压缩/驱动），验证盘上 17 配合/4 gear 保存态可复现
        expect_ok(call("close", {"doc": title, "save": False}, timeout=120), "首次 close(save:false)")
        title = ""
        sha_after_close = _sha256(dst)
        expect(sha_after_close == copy_sha,
               "close(save:false) 后副本变化：%s -> %s" % (copy_sha, sha_after_close))
        print("首次 close(save:false) 通过，副本未落盘")

        reopened = expect_ok(call("open", {"path": str(dst)}), "重开测试副本")
        title = reopened.get("title") or dst.name
        raw_list2 = expect_ok(call("assembly", {"doc": title, "action": "list"}), "重开后 list")
        suppressed_at_reopen = [
            c.get("name") for c in (raw_list2.get("components") or []) if c.get("suppressed")
        ]
        print("重开压缩组件:", suppressed_at_reopen)
        _check_structure(title, "重开后")
        run2 = _run_motion(title, phases, "重开后", rebind_first=True)

        expect_ok(call("close", {"doc": title, "save": False}, timeout=120), "最终 close(save:false)")
        title = ""
        sha_final = _sha256(dst)
        expect(sha_final == copy_sha, "回归后副本变化：%s -> %s" % (copy_sha, sha_final))
        print("PASS regression_motion_planetary（17 配合 / 4 gear / 仅齿圈固定 / 传动比 1/6 同向 / 行星轮 -0.25 / 回零复位 / 重开复测）")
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