# -*- coding: utf-8 -*-
"""T38 真机验收：保存前验证（precheck）与落盘校验、超时语义。

对应优化清单 T38 的验收项：
  1. `save precheck:true` 正常实体件通过，回包带 precheck 明细（solidCount/volume_mm3）；
  2. 特征错误件被 `SAVE_PRECHECK_FAILED` 拦住，且**目标文件不落盘**；
  3. 纯曲面件不误拦（surfaceOnly=true 放行）；
  4. 装配体 / 工程图只做重建 + 特征错误校验，不按零件口径卡实体/体积；
  5. 正常落盘 `bytes>0` 且与磁盘实际大小一致（零字节已被离线回归判死）；
  6. `OPERATION_TIMEOUT` 语义：`legacy_code=TIMEOUT`、`outcome=UNKNOWN_OR_RUNNING`、
     `retryable=false`、`requires_outcome_check=true`，且之后 `status` 仍可用。

不覆盖（只能离线判）：`SaveAs errors` 非零回滚、`EMPTY_OUTPUT` 零字节判死 ——
见 `scripts/regression_save_precheck.py`，那两条靠 monkeypatch 精确判卷。

用法：
    # 预演：只校验桥/op/临时目录，不碰 SolidWorks
    D:\\Python\\python.exe scripts\\regression_save_precheck_live.py --dry-run
    # 真跑（SolidWorks 必须先空闲：/health 的 busy 为 0）
    D:\\Python\\python.exe scripts\\regression_save_precheck_live.py
    # 只跑某几例
    D:\\Python\\python.exe scripts\\regression_save_precheck_live.py --only normal,error

清理：每个用例自己的件用 `dev_close {delete:true}` 收尾；工程图 `close save:false`；
临时文件在 %TEMP%\\sw-forge-t38\\ 下，脚本结束不删目录，便于回看证据。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.request

BASE = "http://127.0.0.1:47901"
TMP = os.path.join(tempfile.gettempdir(), "sw-forge-t38")
PURPOSE = "T38 保存前验证真机验收（precheck/落盘/超时语义）"
REQUIRED_OPS = ["dev_new", "dev_close", "build", "sketch_face", "save", "close",
                "inspect", "status", "feat_suppress", "feat_unsuppress",
                "drawing", "surf_extrude"]

RESULTS = []


# ---------------------------------------------------------------- 基础设施

def call(op, args=None, timeout=600):
    body = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + "/op", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read().decode("utf-8"))
    if isinstance(resp, dict) and resp.get("pending"):
        jid = resp.get("jobId")
        t0 = time.time()
        while time.time() - t0 < timeout:
            with urllib.request.urlopen(BASE + "/job?jobId=%s&wait=120" % jid,
                                        timeout=timeout + 60) as r:
                j = json.loads(r.read().decode("utf-8"))
            d = j.get("data") if isinstance(j, dict) else None
            d = d if isinstance(d, dict) else {}
            if d.get("result") is not None:
                return d["result"]
            state = d.get("state") or d.get("status")
            if state in ("done", "error", "failed") or (isinstance(j, dict) and j.get("ok") is False):
                return d.get("result") or j
        return {"ok": False, "code": "TIMEOUT", "message": "job poll timeout"}
    return resp


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


class Skip(Exception):
    pass


def record(name, state, detail=""):
    RESULTS.append({"case": name, "state": state, "detail": detail})
    print("[%-4s] %s %s" % (state, name, ("— " + detail) if detail else ""))


def data_of(reply, code=None):
    """取回包 data；失败时把 code/message 抛成断言信息。"""
    if not isinstance(reply, dict):
        raise AssertionError("回包不是对象：%r" % (reply,))
    if reply.get("ok") is False:
        raise AssertionError("%s 失败：%s %s" % (code or reply.get("op") or "op",
                                                reply.get("code"), reply.get("message")))
    return reply.get("data") or {}


def dev_part(name):
    d = data_of(call("dev_new", {"name": name, "type": "part", "purpose": PURPOSE}), "dev_new")
    title = d.get("title")
    expect(title, "dev_new 没回 title：%r" % (d,))
    return title, str(d.get("path") or d.get("filePath") or "")


def dev_asm(name):
    d = data_of(call("dev_new", {"name": name, "type": "assembly", "purpose": PURPOSE}), "dev_new")
    title = d.get("title")
    expect(title, "dev_new(assembly) 没回 title：%r" % (d,))
    return title, str(d.get("path") or d.get("filePath") or "")


def drop(title):
    try:
        call("dev_close", {"doc": title, "delete": True})
    except Exception as exc:  # noqa: BLE001
        print("   清理失败（不掩盖主结论）：%s" % exc)


def block_body(title):
    """底板 100×50×12 + 顶面 Ø30 凸台高 20。"""
    r = call("build", {"doc": title, "atomic": True, "steps": [
        {"op": "sketch", "on": "top",
         "entities": [{"type": "rectangle", "center": [0, 0], "corner": [50, 25]}]},
        {"op": "extrude", "depth": 12},
    ]})
    data_of(r, "build 底板")
    r = call("sketch_face", {
        "doc": title, "face_point_mm": [0, 12, 0], "face_normal": [0, 1, 0],
        "entities": [{"type": "circle", "center": [0, 0], "radius": 15}],
    })
    data_of(r, "sketch_face 凸台")
    r = call("build", {"doc": title, "atomic": True, "steps": [{"op": "extrude", "depth": 20}]})
    d = data_of(r, "build 凸台")
    created = (d.get("created") or [])
    return [str(c.get("name") or "") for c in created if c.get("name")]


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ---------------------------------------------------------------- 用例

def case_normal_precheck():
    """① 正常实体件：precheck 通过、有明细、落盘 bytes>0 且与磁盘一致。"""
    title, _ = dev_part("T38保存前验证")
    target = os.path.join(TMP, "t38_normal.SLDPRT")
    try:
        block_body(title)
        # 默认不 precheck：回包不得多出 precheck 明细（默认关闭不变）
        plain_target = os.path.join(TMP, "t38_plain.SLDPRT")
        plain = call("save", {"doc": title, "path": plain_target, "overwrite": True})
        pd = data_of(plain, "save(默认)")
        expect("precheck" not in pd, "默认 save 不该带 precheck：%r" % (pd,))
        expect(int(pd.get("bytes") or 0) > 0, "默认 save bytes 非正：%r" % (pd,))

        saved = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        d = data_of(saved, "save(precheck)")
        pre = d.get("precheck")
        expect(isinstance(pre, dict), "precheck=true 必须回 precheck 明细：%r" % (d,))
        expect(pre.get("ok") is True, "正常件 precheck 应通过：%r" % (pre,))
        expect(pre.get("blockers") == [], "正常件阻塞项应为空：%r" % (pre,))
        expect(pre.get("docType"), "precheck 缺 docType：%r" % (pre,))
        expect(isinstance(pre.get("solidCount"), int) and pre["solidCount"] > 0,
               "precheck 实体数不合预期：%r" % (pre,))
        expect(isinstance(pre.get("volume_mm3"), (int, float)) and pre["volume_mm3"] > 0,
               "precheck 体积不合预期：%r" % (pre,))
        expect(pre.get("needsRebuild") is not True, "重建后仍待重建：%r" % (pre,))
        expect(pre.get("featureErrorScan", {}).get("ok") is True, "特征错误扫描失败：%r" % (pre,))

        size = file_size(target)
        expect(size is not None and size > 0, "目标文件没落盘或为 0 字节：%r" % (size,))
        expect(int(d.get("bytes") or -1) == size,
               "回包 bytes=%r 与磁盘 %r 不一致" % (d.get("bytes"), size))
        record("normal", "ok", "precheck 通过，bytes=%d，体积=%.1f mm3"
               % (size, float(pre["volume_mm3"])))
    finally:
        drop(title)


def case_feature_error_blocked():
    """② 特征错误件：SAVE_PRECHECK_FAILED 拦住且不写盘。"""
    title, _ = dev_part("T38特征错误拦截")
    target = os.path.join(TMP, "t38_feature_error.SLDPRT")
    if os.path.exists(target):
        os.remove(target)
    try:
        created = block_body(title)
        expect(len(created) >= 1, "拿不到特征名：%r" % (created,))
        base = created[0]
        sup = call("feat_suppress", {"doc": title, "names": [base]})
        data_of(sup, "feat_suppress 基体")
        reply = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        if isinstance(reply, dict) and reply.get("ok") is True:
            raise Skip("压缩 %s 没让下游特征报错，本机无法构造特征错误件" % base)
        expect(reply.get("code") == "SAVE_PRECHECK_FAILED",
               "期望 SAVE_PRECHECK_FAILED，实际 %s：%s" % (reply.get("code"), reply.get("message")))
        blockers = (reply.get("data") or {}).get("blockers") or []
        expect(any(str(b).startswith("FEATURE_ERRORS") for b in blockers),
               "阻塞项里没有 FEATURE_ERRORS：%r" % (blockers,))
        expect(not os.path.exists(target), "precheck 失败却写了盘：%s" % target)
        record("error", "ok", "被拦：%s" % "；".join(blockers)[:120])
    finally:
        try:
            call("feat_unsuppress", {"doc": title, "names": [created[0]]})
        except Exception:  # noqa: BLE001
            pass
        drop(title)


def case_surface_only():
    """③ 纯曲面件：surfaceOnly=true 放行，不按零件实体口径误拦。"""
    title, _ = dev_part("T38纯曲面放行")
    target = os.path.join(TMP, "t38_surface.SLDPRT")
    try:
        r = call("build", {"doc": title, "atomic": True, "steps": [
            {"op": "sketch", "on": "top",
             "entities": [{"type": "rectangle", "center": [0, 0], "corner": [40, 20]}]},
        ]})
        d = data_of(r, "build 曲面草图")
        created = [str(c.get("name")) for c in (d.get("created") or []) if c.get("name")]
        expect(created, "拿不到曲面草图名：%r" % (d,))
        r = call("surf_extrude", {"doc": title, "sketch": created[-1], "depth": 10})
        data_of(r, "surf_extrude")
        reply = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        if isinstance(reply, dict) and reply.get("ok") is False \
                and reply.get("code") == "SAVE_PRECHECK_FAILED":
            blockers = (reply.get("data") or {}).get("blockers") or []
            raise AssertionError("纯曲面件被误拦：%r" % (blockers,))
        d = data_of(reply, "save(纯曲面)")
        pre = d.get("precheck") or {}
        expect(pre.get("surfaceOnly") is True,
               "纯曲面件 surfaceOnly 应为 true：%r" % (pre,))
        expect(pre.get("ok") is True, "纯曲面件 precheck 应通过：%r" % (pre,))
        expect(file_size(target) and file_size(target) > 0, "曲面件没落盘")
        record("surface", "ok", "surfaceOnly=true，放行，bytes=%d" % file_size(target))
    finally:
        drop(title)


def case_assembly():
    """④ 装配体：只做重建 + 特征错误校验，不卡实体/体积。"""
    title, _ = dev_asm("T38装配保存")
    target = os.path.join(TMP, "t38_asm.SLDASM")
    try:
        reply = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        if isinstance(reply, dict) and reply.get("ok") is False:
            blockers = (reply.get("data") or {}).get("blockers") or []
            expect(not any(str(b).startswith("NO_VALID_SOLID") for b in blockers),
                   "装配体被零件口径误拦：%r" % (blockers,))
            raise AssertionError("装配体保存失败：%s %s" % (reply.get("code"), reply.get("message")))
        d = data_of(reply, "save(装配)")
        pre = d.get("precheck") or {}
        expect(pre.get("ok") is True, "装配 precheck 应通过：%r" % (pre,))
        expect(pre.get("docType") and "装配" in str(pre.get("docType")),
               "装配 docType 不合预期：%r" % (pre,))
        expect(not any(str(b).startswith("NO_VALID_SOLID") for b in (pre.get("blockers") or [])),
               "装配体不应报 NO_VALID_SOLID：%r" % (pre,))
        record("asm", "ok", "docType=%s，未按零件口径拦截" % pre.get("docType"))
    finally:
        drop(title)


def case_drawing(model_path):
    """④ 工程图：同样只做重建 + 特征错误校验。"""
    target = os.path.join(TMP, "t38_drawing.SLDDRW")
    reply = call("drawing", {"model": model_path, "views": ["front", "top"], "paper": "a4"})
    if isinstance(reply, dict) and reply.get("ok") is False:
        raise Skip("出图不可用（%s）：%s" % (reply.get("code"), str(reply.get("message"))[:80]))
    d = data_of(reply, "drawing")
    title = d.get("title") or d.get("doc") or ""
    expect(title, "drawing 没回图纸标题：%r" % (d,))
    try:
        saved = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        sd = data_of(saved, "save(工程图)")
        pre = sd.get("precheck") or {}
        expect(pre.get("ok") is True, "工程图 precheck 应通过：%r" % (pre,))
        expect(not any(str(b).startswith("NO_VALID_SOLID") for b in (pre.get("blockers") or [])),
               "工程图不应报 NO_VALID_SOLID：%r" % (pre,))
        record("drawing", "ok", "docType=%s，bytes=%s" % (pre.get("docType"), sd.get("bytes")))
    finally:
        call("close", {"doc": title, "save": False})


def case_timeout_semantics():
    """⑥ 超时语义：预算 5 秒打只读 status，超时回包字段与后续可用性。"""
    r = call("status", {"budget_s": 5})
    if not (isinstance(r, dict) and r.get("code") == "OPERATION_TIMEOUT"):
        raise Skip("status 5 秒内完成，未触发超时（拿到 %s）——换大件或调小预算再验"
                   % (r.get("code") or "ok"))
    expect(r.get("legacy_code") == "TIMEOUT", "缺 legacy_code=TIMEOUT：%r" % (r,))
    expect(r.get("outcome") == "UNKNOWN_OR_RUNNING", "缺 outcome=UNKNOWN_OR_RUNNING：%r" % (r,))
    expect(r.get("retryable") is False, "超时必须 retryable=false：%r" % (r,))
    expect(r.get("requires_outcome_check") is True, "缺 requires_outcome_check：%r" % (r,))
    expect(r.get("hint"), "超时回包应带 hint：%r" % (r,))
    # 子进程已被杀，下一次请求应自动重启并可用
    after = call("status", {}, timeout=300)
    data_of(after, "超时后 status")
    record("timeout", "ok", "OPERATION_TIMEOUT/legacy TIMEOUT/outcome UNKNOWN_OR_RUNNING，续跑正常")


# ---------------------------------------------------------------- 预演

def busy_count(hd):
    """桥的 /health 用 busyCount 记最近窗口里的 BUSY 次数，另查 /jobs 的 active。"""
    try:
        n = int(hd.get("busyCount") or 0)
    except (TypeError, ValueError):
        n = 0
    active = 0
    try:
        jobs = get("/jobs").get("data") or {}
        active = len(jobs.get("active") or [])
    except Exception:  # noqa: BLE001
        pass
    return max(active, 1 if n else 0), n


def dry_run():
    print("预演模式：只校验桥、op 名单与临时目录，不向 SolidWorks 发任何请求。\n")
    health = get("/health")
    hd = health.get("data") or {}
    print("  桥：ok=%s daemon=%s child=%s ready=%s pid=%s opCount=%s busyCount=%s"
          % (health.get("ok"), hd.get("daemon"), hd.get("child"), hd.get("ready"),
             hd.get("pid"), hd.get("opCount"), hd.get("busyCount")))
    busy, seen = busy_count(hd)
    if busy:
        print("  ⚠ 最近窗口有 %s 次 BUSY / 有在跑的任务：真跑前必须等 SolidWorks 空闲" % seen)
    ops = get("/ops").get("data") or {}
    names = set()
    for items in (ops.get("byFile") or {}).values():
        for it in items or []:
            if isinstance(it, str):
                names.add(it)
            elif isinstance(it, dict):
                names.update(k for k in (it.get("ops") or []) if isinstance(k, str))
                if it.get("name"):
                    names.add(it["name"])
    missing = [o for o in REQUIRED_OPS if names and o not in names]
    if names:
        print("  op 名单：%d 个（扫描自 %d 个文件）" % (ops.get("total") or len(names),
                                                      len(ops.get("byFile") or {})))
        print("  必需 op 缺失：%s" % (missing or "无"))
    else:
        print("  op 名单：/ops 未回可解析结构，跳过名单校验（真跑时会以 UNKNOWN_OP 立现）")
    os.makedirs(TMP, exist_ok=True)
    probe = os.path.join(TMP, "_probe.tmp")
    with open(probe, "wb") as fh:
        fh.write(b"1")
    print("  临时目录：%s（可写，%d 字节探针已清）" % (TMP, os.path.getsize(probe)))
    os.remove(probe)
    plan = [
        ("normal", "dev_new 实体件 → save 默认(无 precheck 明细) → save precheck → bytes>0 且等于磁盘"),
        ("error", "同件压缩基体件 → save precheck 期望 SAVE_PRECHECK_FAILED + FEATURE_ERRORS + 目标不存在"),
        ("surface", "sketch+surf_extrude 纯曲面件 → precheck 放行且 surfaceOnly=true"),
        ("asm", "dev_new assembly → save precheck 通过且无 NO_VALID_SOLID"),
        ("drawing", "drawing 两视图 → save precheck 通过且无 NO_VALID_SOLID（图纸可用才跑）"),
        ("timeout", "status 带 budget_s=5 → OPERATION_TIMEOUT/legacy TIMEOUT/outcome 未知/不可重试 + 续跑可用"),
    ]
    print("\n  用例计划：")
    for name, desc in plan:
        print("    %-8s %s" % (name, desc))
    print("\n  不覆盖（离线回归判）：SaveAs errors 非零回滚、EMPTY_OUTPUT 零字节 → "
          "scripts/regression_save_precheck.py")
    print("\n预演通过：脚本可执行、依赖就绪。真跑请等 SW 空闲后去掉 --dry-run。")
    return 0


# ---------------------------------------------------------------- 主流程

def main(argv):
    only = None
    for i, a in enumerate(argv):
        if a == "--only" and i + 1 < len(argv):
            only = {x.strip() for x in argv[i + 1].split(",") if x.strip()}
    if "--dry-run" in argv or "--preview" in argv:
        return dry_run()

    os.makedirs(TMP, exist_ok=True)
    hd = get("/health").get("data") or {}
    busy, seen = busy_count(hd)
    if busy:
        print("桥最近窗口有 %s 次 BUSY 或仍有任务在跑：SolidWorks 正被占用，先别跑真机验收。"
              % seen)
        return 2

    handlers = {
        "normal": case_normal_precheck,
        "error": case_feature_error_blocked,
        "surface": case_surface_only,
        "asm": case_assembly,
    }
    order = ["normal", "error", "surface", "asm"]
    model_for_drawing = None
    for name in order:
        if only and name not in only:
            continue
        try:
            handlers[name]()
            if name == "normal":
                model_for_drawing = os.path.join(TMP, "t38_normal.SLDPRT")
        except Skip as exc:
            record(name, "SKIP", str(exc))
        except Exception as exc:  # noqa: BLE001
            record(name, "FAIL", "%s: %s" % (type(exc).__name__, exc))

    if (not only or "drawing" in only) and model_for_drawing and os.path.exists(model_for_drawing):
        try:
            case_drawing(model_for_drawing)
        except Skip as exc:
            record("drawing", "SKIP", str(exc))
        except Exception as exc:  # noqa: BLE001
            record("drawing", "FAIL", "%s: %s" % (type(exc).__name__, exc))
    elif not only or "drawing" in only:
        record("drawing", "SKIP", "没有可用的已存零件（normal 未跑到）")

    if not only or "timeout" in only:
        try:
            case_timeout_semantics()
        except Skip as exc:
            record("timeout", "SKIP", str(exc))
        except Exception as exc:  # noqa: BLE001
            record("timeout", "FAIL", "%s: %s" % (type(exc).__name__, exc))

    ok = sum(1 for r in RESULTS if r["state"] == "ok")
    skip = sum(1 for r in RESULTS if r["state"] == "SKIP")
    fail = sum(1 for r in RESULTS if r["state"] == "FAIL")
    print("\nT38 真机验收：ok=%d skip=%d fail=%d（证据目录 %s）" % (ok, skip, fail, TMP))
    for r in RESULTS:
        if r["state"] != "ok":
            print("  %-4s %s：%s" % (r["state"], r["case"], r["detail"]))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
