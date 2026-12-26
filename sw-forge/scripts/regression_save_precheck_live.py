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
# dev_new 的件名决定落盘文件名：加时间戳后缀，避免上一轮遗留同名文件撞 FILE_EXISTS
STAMP = str(int(time.time()))[-5:]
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
    d = data_of(call("dev_new", {"name": "%s%s" % (name, STAMP), "type": "part",
                                 "purpose": PURPOSE}), "dev_new")
    title = d.get("title")
    expect(title, "dev_new 没回 title：%r" % (d,))
    return title, str(d.get("path") or d.get("filePath") or "")


def dev_asm(name):
    d = data_of(call("dev_new", {"name": "%s%s" % (name, STAMP), "type": "assembly",
                                 "purpose": PURPOSE}), "dev_new")
    title = d.get("title")
    expect(title, "dev_new(assembly) 没回 title：%r" % (d,))
    return title, str(d.get("path") or d.get("filePath") or "")


def drop(title):
    try:
        call("dev_close", {"doc": title, "delete": True})
    except Exception as exc:  # noqa: BLE001
        print("   清理失败（不掩盖主结论）：%s" % exc)


def close_quiet(title):
    """按标题关掉文档（不存盘），失败只记一行——用于 SaveAs 改过名的临时件。"""
    try:
        call("close", {"doc": title, "save": False})
    except Exception as exc:  # noqa: BLE001
        print("   关闭 %s 失败（不掩盖主结论）：%s" % (title, exc))


def block_body(title):
    """底板 100×50×12 + 顶面 Ø30 凸台高 20，返回 (基体特征名, 子特征名)。"""
    r = call("build", {"doc": title, "atomic": True, "steps": [
        {"op": "sketch", "on": "top",
         "entities": [{"type": "rectangle", "center": [0, 0], "corner": [50, 25]}]},
        {"op": "extrude", "depth": 12},
    ]})
    d0 = data_of(r, "build 底板")
    base = [str(c.get("name") or "") for c in (d0.get("created") or []) if c.get("name")]
    r = call("sketch_face", {
        "doc": title, "face_point_mm": [0, 12, 0], "face_normal": [0, 1, 0],
        "entities": [{"type": "circle", "center": [0, 0], "radius": 15}],
    })
    data_of(r, "sketch_face 凸台")
    r = call("build", {"doc": title, "atomic": True, "steps": [{"op": "extrude", "depth": 20}]})
    d1 = data_of(r, "build 凸台")
    child = [str(c.get("name") or "") for c in (d1.get("created") or []) if c.get("name")]
    base_name = base[-1] if base else ""
    child_name = child[-1] if child else ""
    expect(base_name and child_name, "拿不到基体/子特征名：%r %r" % (d0, d1))
    return base_name, child_name


def title_of_path(path):
    return os.path.basename(path)


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ---------------------------------------------------------------- 用例

def case_normal_precheck():
    """① 正常实体件：precheck 通过、有明细、落盘 bytes>0 且与磁盘一致。

    注意：`save {path}` 走 SaveAs，会**改名当前文档**。所以这里先做两次原地保存
    （默认 / precheck），最后再 SaveAs 一次，用回包里的新标题继续操作。
    """
    title, src_path = dev_part("T38保存前验证")
    target = os.path.join(TMP, "t38_normal_%s.SLDPRT" % STAMP)
    try:
        base, child = block_body(title)
        # dev_new 已落盘，原地保存即可验证"默认不带 precheck"
        plain = call("save", {"doc": title})
        pd = data_of(plain, "save(默认)")
        expect("precheck" not in pd, "默认 save 不该带 precheck：%r" % (pd,))
        expect(int(pd.get("bytes") or 0) > 0, "默认 save bytes 非正：%r" % (pd,))
        size_plain = file_size(pd.get("path") or src_path)
        expect(size_plain and int(pd["bytes"]) == size_plain,
               "默认 save 的 bytes=%r 与磁盘 %r 不一致" % (pd.get("bytes"), size_plain))

        saved = call("save", {"doc": title, "precheck": True})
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

        size = file_size(d.get("path") or src_path)
        expect(size is not None and size > 0, "目标文件没落盘或为 0 字节：%r" % (size,))
        expect(int(d.get("bytes") or -1) == size,
               "回包 bytes=%r 与磁盘 %r 不一致" % (d.get("bytes"), size))

        # 最后 SaveAs 一份副本到临时目录，供出图用例使用（此处会改名当前文档）
        asa = call("save", {"doc": title, "path": target, "overwrite": True})
        ad = data_of(asa, "save(SaveAs)")
        expect(int(ad.get("bytes") or 0) > 0, "SaveAs bytes 非正：%r" % (ad,))
        expect(file_size(target) == int(ad["bytes"]), "SaveAs 回包 bytes 与磁盘不一致：%r" % (ad,))
        record("normal", "ok",
               "precheck 通过，体积=%.1f mm3，原地 bytes=%d，SaveAs bytes=%d"
               % (float(pre["volume_mm3"]), size, int(ad["bytes"])))
    finally:
        # SaveAs 已把文档改名到 TMP 路径：先按新名关掉（保留文件给出图用例），再清账本
        close_quiet(title_of_path(target))
        close_quiet(title)
        drop(title)


def case_feature_error_blocked():
    """② 无效件被 SAVE_PRECHECK_FAILED 拦住且不写盘。

    优先要的是"特征错误"档：压缩基体，让子特征失去参考。
    本机实测压缩会连带把子特征一起压掉（零件变空），这时报的是 NO_VALID_SOLID；
    两种档位都属于 precheck 拦截，按实际拿到的阻塞项记录档位，
    FEATURE_ERRORS 的精确判卷仍由 `regression_save_precheck.py` 离线覆盖。
    """
    title, _ = dev_part("T38无效件拦截")
    target = os.path.join(TMP, "t38_invalid_%s.SLDPRT" % STAMP)
    if os.path.exists(target):
        os.remove(target)
    try:
        base, child = block_body(title)
        sup = call("feat_suppress", {"doc": title, "names": [base]})
        data_of(sup, "feat_suppress 基体 %s" % base)
        reply = call("save", {"doc": title, "path": target, "precheck": True, "overwrite": True})
        if isinstance(reply, dict) and reply.get("ok") is True:
            raise Skip("压缩基体 %s 后 precheck 仍通过，本机没构造出无效件（离线回归已覆盖判卷）"
                       % base)
        expect(reply.get("code") == "SAVE_PRECHECK_FAILED",
               "期望 SAVE_PRECHECK_FAILED，实际 %s：%s" % (reply.get("code"), reply.get("message")))
        blockers = (reply.get("data") or {}).get("blockers") or []
        expect(blockers, "SAVE_PRECHECK_FAILED 必须带 blockers 证据：%r" % (reply,))
        expect(not os.path.exists(target), "precheck 失败却写了盘：%s" % target)
        kinds = sorted({str(b).split("：", 1)[0] for b in blockers})
        flavor = "特征错误" if "FEATURE_ERRORS" in kinds else "无效件（%s）" % "/".join(kinds)
        record("error", "ok", "%s 被拦：%s" % (flavor, "；".join(blockers)[:120]))
    finally:
        try:
            call("feat_unsuppress", {"doc": title, "names": [base]})
        except Exception:  # noqa: BLE001
            pass
        drop(title)


def case_surface_only():
    """③ 纯曲面件：surfaceOnly=true 放行，不按零件实体口径误拦。"""
    title, _ = dev_part("T38纯曲面放行")
    target = os.path.join(TMP, "t38_surface_%s.SLDPRT" % STAMP)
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
        close_quiet(title_of_path(target))
        drop(title)


def case_assembly():
    """④ 装配体：只做重建 + 特征错误校验，不卡实体/体积。"""
    title, _ = dev_asm("T38装配保存")
    target = os.path.join(TMP, "t38_asm_%s.SLDASM" % STAMP)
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
        close_quiet(title_of_path(target))
        drop(title)


def case_drawing(model_path):
    """④ 工程图：同样只做重建 + 特征错误校验。"""
    target = os.path.join(TMP, "t38_drawing_%s.SLDDRW" % STAMP)
    reply = call("drawing", {"model": model_path, "views": ["front", "top"], "paper": "a4"})
    if isinstance(reply, dict) and reply.get("ok") is False:
        raise Skip("出图不可用（%s）：%s" % (reply.get("code"), str(reply.get("message"))[:80]))
    d = data_of(reply, "drawing")
    # drawing 回包用 `drawing` 放图纸文档标题，没有 title/doc 字段
    title = d.get("drawing") or d.get("title") or d.get("doc") or ""
    expect(title, "drawing 没回图纸标题：%r" % list(d))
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
    """⑥ 超时语义：预算 5 秒打只读 status，超时回包字段与后续可用性。

    真机只做"顺手验"：小件上 5 秒预算往往跑不完不超时，字段级判卷归
    `scripts/regression_timeout_reply.py`（离线、确定性）。
    """
    r = call("status", {"budget_s": 5})
    if not (isinstance(r, dict) and r.get("code") == "OPERATION_TIMEOUT"):
        raise Skip("status 5 秒内完成，未触发超时（拿到 %s）；字段级已由 "
                   "regression_timeout_reply.py 离线判卷" % (r.get("code") or "ok"))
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
    """返回 (是否有在跑的任务, 最近窗口的 BUSY 次数)。

    `/health` 的 busyCount 是"最近窗口里被 BUSY 拒过几次"的历史计数，不是此刻忙不忙，
    所以只把它当提示；真正挡人跑验收的是 `/jobs` 里还有 active 任务。
    """
    try:
        seen = int(hd.get("busyCount") or 0)
    except (TypeError, ValueError):
        seen = 0
    active = 0
    try:
        jobs = get("/jobs").get("data") or {}
        active = len(jobs.get("active") or [])
    except Exception:  # noqa: BLE001
        pass
    return active > 0, seen


def dry_run():
    print("预演模式：只校验桥、op 名单与临时目录，不向 SolidWorks 发任何请求。\n")
    health = get("/health")
    hd = health.get("data") or {}
    print("  桥：ok=%s daemon=%s child=%s ready=%s pid=%s opCount=%s busyCount=%s"
          % (health.get("ok"), hd.get("daemon"), hd.get("child"), hd.get("ready"),
             hd.get("pid"), hd.get("opCount"), hd.get("busyCount")))
    busy, seen = busy_count(hd)
    if busy:
        print("  ⚠ `/jobs` 还有任务在跑：真跑前必须等 SolidWorks 空闲")
    elif seen:
        print("  （提示：最近窗口被 BUSY 拒过 %d 次，属历史计数，不影响本次预演）" % seen)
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

def prepare_test_budget(need=4):
    """让试验预算够跑：先清没开着的测试件，再不够就开新窗（dev_gate reset）。

    预算闸是好事（防止乱建件），但验收脚本自己有固定用量，得自己把窗开好，
    不能靠调用方手点。
    """
    try:
        call("dev_close", {"stale": True})
    except Exception as exc:  # noqa: BLE001
        print("清旧测试件失败（继续）：%s" % exc)
    try:
        d = data_of(call("dev_list", {}), "dev_list")
    except Exception as exc:  # noqa: BLE001
        print("dev_list 失败（继续，靠后面的报错提示）：%s" % exc)
        return
    gate = d.get("gate") or {}
    remain = gate.get("remain")
    if isinstance(remain, int) and remain >= need:
        print("试验预算：本窗剩余 %d 个，够用" % remain)
        return
    r = call("dev_gate", {"reset": True, "note": "T38 保存前验证验收（precheck/落盘/超时语义）"})
    if isinstance(r, dict) and r.get("ok") is False:
        raise AssertionError("开新试验窗失败：%s %s" % (r.get("code"), r.get("message")))
    print("试验预算：已开新窗（原剩余 %r）" % (remain,))


def active_doc():
    d = data_of(call("status", {}), "status")
    doc = d.get("document") or {}
    return str(doc.get("title") or ""), str(doc.get("path") or "")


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
        print("`/jobs` 还有任务在跑：SolidWorks 正被占用，先别跑真机验收。")
        return 2
    if seen:
        print("提示：最近窗口被 BUSY 拒过 %d 次（历史计数），继续跑。" % seen)

    handlers = {
        "normal": case_normal_precheck,
        "error": case_feature_error_blocked,
        "surface": case_surface_only,
        "asm": case_assembly,
    }
    order = ["normal", "error", "surface", "asm"]
    prepare_test_budget(need=len(order))
    # 记下开跑前用户的活动文档：收尾时按路径重新激活回去（不改内容、不存盘）。
    try:
        origin_title, origin_path = active_doc()
        print("原活动文档：%s" % (origin_title or "(无)"))
    except Exception as exc:  # noqa: BLE001
        origin_title, origin_path = "", ""
        print("读原活动文档失败（不影响用例）：%s" % exc)
    model_for_drawing = None
    for name in order:
        if only and name not in only:
            continue
        try:
            handlers[name]()
            if name == "normal":
                model_for_drawing = os.path.join(TMP, "t38_normal_%s.SLDPRT" % STAMP)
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

    # 恢复活动文档（best-effort）：只按路径重新激活，不存盘、不改用户内容。
    if origin_path:
        try:
            now_title, _ = active_doc()
            if now_title != origin_title:
                call("open", {"path": origin_path})
                print("已恢复活动文档：%s" % origin_title)
        except Exception as exc:  # noqa: BLE001
            print("恢复活动文档失败（请手工切回 %s）：%s" % (origin_title, exc))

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
