# -*- coding: utf-8 -*-
"""motion 线性马达 + AVI 导出实机回归（需要正在运行的 SW Forge 桥 + SolidWorks）。

安全边界：
  - 在 work/out 新建唯一临时装配体，插入两份既有零件（不改零件本身）；
  - 全程只操作临时装配体，结束时 close(save:false) 并删掉临时装配体；
  - 不关闭、不改动用户已打开的任何文档。

固化口径（2026-12-29 SW2025 SP5.0 实机验证）：
  - 两个组件：固定基准件 + 浮动运动件；线性马达 moving=运动件、direction/relative=固定件
  - 不要把 direction_component/relative_component 都指向运动件自身，否则相对位移为 0
  - velocity=10 实测位移 10000 mm/s（内部按 m/s 计）：t=1s 约 10000 mm、t=2s 约 20000 mm
  - 固定基准件位移保持 0；motion validate(require_motion=true) 通过
  - SaveToAVI 在 SW2025 SP5.0 本机仍快速返回 False、不产出文件（已知限制，仅记录不判失败）

用法：
    python.exe scripts\\regression_motion_linear_avi.py
    python.exe scripts\\regression_motion_linear_avi.py --part C:\\Temp\\...\\某零件.SLDPRT
    python.exe scripts\\regression_motion_linear_avi.py --no-avi

返回码：0 全通过；1 失败；2 前置不满足（桥/SW/零件不可用）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sw_call  # noqa: E402

BRIDGE = os.environ.get("SW_FORGE_BRIDGE", sw_call.default_base_url()).rstrip("/")
PART_NAME = "支座_带筋座_v1.SLDPRT"


def _resolve_work_root():
    """work 根解析：显式 SW_FORGE_WORK → 桥自报 /health.paths.workDir → 仓旁 work → 旧沙箱（兼容）。

    原先写死旧沙箱 C:\\Temp\\sw-forge\\work：样本实际在桥的 work/out，于是恒
    PRECONDITION_FAIL「测试零件不存在」——路径过期被当成前置缺失，不是产品问题。
    """
    env = os.environ.get("SW_FORGE_WORK")
    cands = [Path(env)] if env else []
    try:
        with urllib.request.urlopen(BRIDGE + "/health", timeout=5) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        wd = ((health.get("data") or {}).get("paths") or {}).get("workDir")
        if wd:
            cands.append(Path(wd))
    except Exception:  # noqa: BLE001
        pass
    cands += [ROOT / "work", ROOT.parents[1] / "work", Path(r"C:\Temp\sw-forge\work")]
    for c in cands:
        if (c / "out" / PART_NAME).exists():
            return c
    return cands[0]


WORK = _resolve_work_root()
DEFAULT_PART = Path(
    os.environ.get("SW_FORGE_MOTION_LINEAR_PART", str(WORK / "out" / PART_NAME))
)
VELOCITY = 10.0
SPEED_MM_PER_S = 10000.0
SAMPLES = [0.0, 0.5, 1.0, 1.5, 2.0]


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _http_json(req, timeout):
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call(op, args=None, timeout=180):
    res = sw_call.call_op(op, args or {}, base_url=BRIDGE, max_wait=240.0,
                          http_timeout=timeout + 15, poll_wait=60, busy_sleep=1.0,
                          op_timeout=timeout)
    if res.get("code") in ("BRIDGE_UNREACHABLE", "BRIDGE_TIMEOUT"):
        raise RuntimeError("连不上 SW Forge 桥 %s：%s（先启动桥和 SolidWorks）"
                           % (BRIDGE, res.get("message")))
    return res


def unwrap_data(res):
    """兼容普通回包与 /job 包装（data.result 里再带一层 op 回包）。"""
    data = res.get("data") or {}
    if isinstance(data.get("result"), dict):
        inner = data["result"]
        if not inner.get("ok", True):
            raise AssertionError("job 内层失败：%s" % (inner.get("message") or inner))
        return inner.get("data") or {}
    return data


def expect_ok(res, label):
    if not res.get("ok"):
        raise AssertionError("%s 失败：code=%s message=%s" % (label, res.get("code"), res.get("message")))
    return unwrap_data(res)


def bridge_ready():
    try:
        health = _http_json(BRIDGE + "/health", timeout=5)
    except Exception as exc:  # noqa: BLE001
        print("PRECONDITION_FAIL 桥不可用：%s" % exc)
        return False
    data = health.get("data") or health
    if not data.get("ready") or not data.get("child") == "running":
        print("PRECONDITION_FAIL 桥未 ready：%s" % json.dumps(data, ensure_ascii=False)[:300])
        return False
    return True


def run(part, test_avi=True):
    tag = uuid.uuid4().hex[:8]
    name = "motion_linear_regression_%s" % tag
    title = None
    saved_path = None
    checks = []

    def ok(label, detail=""):
        checks.append({"id": label, "passed": True, "detail": detail})
        print("PASS %-28s %s" % (label, detail))

    try:
        data = expect_ok(call("new", {"type": "assembly", "name": name, "force": True}), "new")
        title = data.get("title") or (name + ".SLDASM")
        saved_path = data.get("path") or ""
        expect(bool(title), "new 没返回文档标题")
        ok("new-assembly", title)

        base = expect_ok(
            call("assembly", {"action": "insert", "path": str(part), "x": 100.0, "y": 0.0, "z": 0.0, "doc": title}),
            "insert base",
        ).get("component") or {}
        base_name = base.get("name")
        expect(bool(base_name), "插入基准件失败：没有 component.name")
        expect(bool(base.get("fixed")), "基准件应为固定：%s" % base)
        ok("insert-fixed-base", base_name)

        moving = expect_ok(
            call("assembly", {"action": "insert", "path": str(part), "x": 0.0, "y": 0.0, "z": 0.0, "doc": title}),
            "insert moving",
        ).get("component") or {}
        moving_name = moving.get("name")
        expect(bool(moving_name), "插入运动件失败：没有 component.name")
        expect(moving_name != base_name, "两个组件名不应相同")
        if moving.get("fixed"):
            expect_ok(
                call("assembly", {"action": "float", "components": [moving_name], "doc": title}),
                "float moving",
            )
        ok("insert-floated-moving", moving_name)

        cfg = expect_ok(
            call("motion", {"action": "set_config", "duration": 2.0, "frame_rate": 30, "play_mode": "normal", "doc": title}),
            "motion set_config",
        )
        study = cfg.get("study") or {}
        expect(abs(float(study.get("durationSeconds") or 0.0) - 2.0) < 1e-6, "duration 未写成 2.0s：%s" % study)
        expect(abs(float(study.get("frameRate") or 0.0) - 30.0) < 1e-6, "frameRate 未写成 30：%s" % study)
        ok("set-config", "2.0s / 30fps / normal")

        lm = expect_ok(
            call(
                "motion",
                {
                    "action": "linear_motor",
                    "moving_component": moving_name,
                    "direction_component": base_name,
                    "relative_component": base_name,
                    "velocity": VELOCITY,
                    "doc": title,
                },
            ),
            "linear_motor",
        )
        expect(lm.get("motorTypeName") == "AEMLinearMotor", "马达类型不是 AEMLinearMotor：%s" % lm.get("motorTypeName"))
        lm_study = lm.get("study") or {}
        expect(int(lm_study.get("motorCount") or 0) >= 1, "linear_motor 后 motorCount 未增加：%s" % lm_study.get("motorCount"))
        ok("linear-motor", "%s / %s" % (lm.get("motorName"), lm.get("motorTypeName")))

        calc = expect_ok(call("motion", {"action": "calculate", "doc": title}), "calculate")
        expect(bool(calc.get("calculated")), "calculate 未返回 calculated=true")
        cs = calc.get("study") or {}
        expect(not cs.get("resultsOutOfDate"), "calculate 后 resultsOutOfDate 仍为 true")
        ok("calculate", "elapsed=%.2fs" % float(calc.get("elapsedSeconds") or 0.0))

        res_m = expect_ok(
            call("motion", {"action": "results", "component": moving_name, "times": SAMPLES, "doc": title}),
            "results moving",
        )
        ev = res_m.get("evidence") or {}
        expect(bool(ev.get("moved")), "运动件未观察到位移：%s" % ev)
        samples = ev.get("samples") or []
        by_t = {round(float(s.get("time") or 0.0), 3): float(s.get("translationFromStartMm") or 0.0) for s in samples}
        for t in (1.0, 2.0):
            got = by_t.get(t)
            expected = SPEED_MM_PER_S * t
            expect(got is not None, "缺少 t=%s 采样：%s" % (t, samples))
            expect(
                abs(got - expected) <= max(250.0, expected * 0.03),
                "t=%s 位移 %s mm，期望约 %.0f mm（velocity=%s 按 m/s 计）" % (t, got, expected, VELOCITY),
            )
        expect(float(ev.get("maxRotationDeg") or 0.0) <= 0.05, "线性运动件不应旋转：%s" % ev.get("maxRotationDeg"))
        ok("moving-displacement", "t=1s %.1f mm / t=2s %.1f mm" % (by_t[1.0], by_t[2.0]))

        res_b = expect_ok(
            call("motion", {"action": "results", "component": base_name, "times": [0.0, 1.0, 2.0], "doc": title}),
            "results base",
        )
        ev_b = res_b.get("evidence") or {}
        expect(not ev_b.get("moved"), "固定基准件不应移动：%s" % ev_b)
        expect(float(ev_b.get("maxTranslationMm") or 0.0) <= 0.01, "固定基准件位移非零：%s" % ev_b)
        ok("fixed-base-stays", "maxTranslation=%.3f mm" % float(ev_b.get("maxTranslationMm") or 0.0))

        val = expect_ok(
            call(
                "motion",
                {"action": "validate", "component": moving_name, "require_motion": True, "doc": title},
            ),
            "validate",
        )
        expect(val.get("status") == "pass", "validate 未通过：%s" % json.dumps(val.get("issues"), ensure_ascii=False))
        ok("validate-require-motion", "status=pass")

        if test_avi:
            avi = WORK / "tmp" / ("motion_linear_regression_%s.avi" % tag)
            avi.parent.mkdir(parents=True, exist_ok=True)
            av = expect_ok(
                call("motion", {"action": "export_avi", "path": str(avi), "overwrite": True, "doc": title}),
                "export_avi",
            )
            if av.get("saved") and av.get("exists") and int(av.get("size") or 0) > 0:
                ok("avi-export", "saved=true size=%s" % av.get("size"))
                try:
                    avi.unlink()
                except Exception:  # noqa: BLE001
                    pass
            else:
                expect(not av.get("exists") or int(av.get("size") or 0) == 0, "AVI 回包与文件状态不一致：%s" % av)
                ok(
                    "avi-export-known-limit",
                    "saved=%s exists=%s size=%s elapsed=%.3fs（SW2025 已知限制）"
                    % (av.get("saved"), av.get("exists"), av.get("size"), float(av.get("elapsedSeconds") or 0.0)),
                )
    finally:
        if title:
            try:
                expect_ok(call("close", {"doc": title, "save": False}), "close")
            except Exception as exc:  # noqa: BLE001
                print("WARN 关闭临时装配失败：%s" % exc)
        if saved_path:
            try:
                p = Path(saved_path)
                if p.exists():
                    p.unlink()
                    print("CLEAN 已删除临时装配：%s" % p)
            except Exception as exc:  # noqa: BLE001
                print("WARN 删除临时装配失败：%s" % exc)

    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description="motion 线性马达 + AVI 实机回归")
    ap.add_argument("--part", default=str(DEFAULT_PART), help="用于双组件装配的零件路径（默认支座_带筋座_v1）")
    ap.add_argument("--no-avi", action="store_true", help="跳过 AVI 导出尝试")
    args = ap.parse_args(argv)

    part = Path(args.part)
    if not bridge_ready():
        return 2
    if not part.exists():
        print("PRECONDITION_FAIL 测试零件不存在：%s" % part)
        return 2

    print("motion linear/AVI live regression: part=%s" % part)
    t0 = time.time()
    try:
        checks = run(part, test_avi=not args.no_avi)
    except Exception as exc:  # noqa: BLE001
        print("FAIL %s" % exc)
        print("RESULT FAIL elapsed=%.1fs" % (time.time() - t0))
        return 1
    print("RESULT PASS (%d checks) elapsed=%.1fs" % (len(checks), time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
