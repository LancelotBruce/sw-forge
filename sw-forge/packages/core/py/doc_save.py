# -*- coding: utf-8 -*-
"""保存 op 的编排与保存守卫（从 ops_document.save 拆出）。

职责边界：
- 参数解析：precheck/strict、rebuild、verify、verify_interference 与互斥校验；
- 保存前动作：运动算例复位、脏引用文档预保存；
- 保存守卫：抓取基线、重建/写盘后对账、恢复内存状态、回滚磁盘文件并重开；
- 两条落盘路径：原地 Save2 与另存 SaveAs，负责备份、回滚、清理与回包拼装。

调用入口由 ops_document.save 提供；本模块不注册 op，不改变对外参数、错误码与回包字段。
"""
from __future__ import annotations

import math
import os
import time

import sw_com


class SaveOptions:
    __slots__ = (
        "path", "precheck_on", "rebuild_on", "verify_on",
        "verify_interference_on", "interference_tol",
    )

    def __init__(self, path, precheck_on, rebuild_on, verify_on,
                 verify_interference_on, interference_tol):
        self.path = path
        self.precheck_on = precheck_on
        self.rebuild_on = rebuild_on
        self.verify_on = verify_on
        self.verify_interference_on = verify_interference_on
        self.interference_tol = interference_tol


def parse_options(args, bool_arg, error_cls, save_guard):
    """按原 save 入口口径解析参数并做互斥校验。"""
    path = str(args.get("path") or "").strip()
    precheck_on = bool_arg(args, "precheck", False)
    if "strict" in args and "precheck" not in args:
        precheck_on = bool_arg(args, "strict", False)
    rebuild_on = bool_arg(args, "rebuild", True)
    verify_on = bool_arg(args, "verify", True)
    verify_interference_on = bool_arg(args, "verify_interference", False)
    if precheck_on and not rebuild_on:
        raise error_cls(
            "BAD_REQUEST：rebuild=false 与 precheck=true 不兼容（precheck 本身需要重建）")
    if verify_interference_on and not verify_on:
        raise error_cls("BAD_REQUEST：verify_interference=true 需要 verify=true")
    tol_raw = args.get("interference_tol_mm3")
    if tol_raw is None or tol_raw == "":
        interference_tol = save_guard.INTERFERENCE_TOL_MM3
    else:
        try:
            interference_tol = float(tol_raw)
        except (TypeError, ValueError):
            raise error_cls("BAD_REQUEST：interference_tol_mm3 必须是数字")
        if not math.isfinite(interference_tol) or interference_tol < 0:
            raise error_cls("BAD_REQUEST：interference_tol_mm3 必须是非负有限数值")
    return SaveOptions(path, precheck_on, rebuild_on, verify_on,
                       verify_interference_on, interference_tol)


class SaveSession:
    """一次 save 调用的运行时状态与保存守卫。"""

    def __init__(self, args, sw, doc, opts, *, bool_arg, abs_path, receipt_fn,
                 want_hash, extension_save_as, save_precheck, file_locked,
                 own_refresh, log_fn, save_guard, motion_reset_fn):
        self.args = args
        self.sw = sw
        self.doc = doc
        self.opts = opts
        self.bool_arg = bool_arg
        self.abs_path = abs_path
        self.receipt_fn = receipt_fn
        self.want_hash = want_hash
        self.extension_save_as = extension_save_as
        self.save_precheck = save_precheck
        self.file_locked = file_locked
        self.own_refresh = own_refresh
        self.log_fn = log_fn
        self.save_guard = save_guard
        self.motion_reset_fn = motion_reset_fn
        self.guard_before = None
        self.guard_active = False
        self.motion_reset = None
        self.referenced_result = None
        self.recovery = None

    # ------------------------------------------------------------ 保存前动作

    def reset_motion(self):
        if not self.bool_arg(self.args, "resetMotionTime", True):
            return
        try:
            if int(sw_com._doc_type(self.doc)) == sw_com.SW_DOC_ASSEMBLY:
                self.motion_reset = self.motion_reset_fn(self.doc)
        except Exception as exc:  # noqa: BLE001
            self.log_fn("save 前运动算例复位跳过（不阻断保存）：%s" % exc)

    def save_referenced(self):
        if not self.bool_arg(self.args, "saveReferenced", True):
            return
        self.referenced_result = sw_com.save_dirty_referenced(self.sw, self.doc)

    def capture_guard(self):
        if not self.opts.verify_on:
            return
        self.guard_before = self.save_guard.capture(
            self.doc, with_interference=self.opts.verify_interference_on)
        if self.guard_before.get("degraded"):
            raise sw_com.SwError(
                "SAVE_GUARD_UNAVAILABLE：装配体保存前状态对账抓取失败（%s）；"
                "可显式传 verify=false 跳过对账后再保存" % self.guard_before.get("error"))
        if self.guard_before.get("interferenceWanted") and \
                (self.guard_before.get("interference") or {}).get("error"):
            raise sw_com.SwError(
                "SAVE_GUARD_UNAVAILABLE：干涉基线检查失败（%s）；"
                "可传 verify_interference=false 或 verify=false 跳过"
                % self.guard_before["interference"]["error"])
        self.guard_active = bool(self.guard_before.get("active"))

    # ------------------------------------------------------------ 备份与回滚

    def begin_recovery(self, target_path):
        if not self.guard_active:
            return None
        info = self.save_guard.backup_target(target_path)
        if not info.get("ok"):
            raise sw_com.SwError(
                "SAVE_GUARD_BACKUP_FAILED：%s；可显式传 verify=false 跳过保存状态对账"
                % info.get("error"))
        return info

    def cleanup_unused_backup(self, recovery):
        if recovery:
            self.save_guard.commit_target(recovery)

    def rollback_written_target(self, recovery):
        """写盘后校验失败时回滚磁盘；SW 占着原文件时先关闭再回滚并重开。"""
        res = self.save_guard.rollback_target(recovery)
        if res.get("ok"):
            return res
        target = str((recovery or {}).get("path") or sw_com.doc_path(self.doc) or "")
        if not target:
            return res
        first_err = res.get("error") or res.get("action") or "回滚失败"
        try:
            doc_type = int(sw_com._doc_type(self.doc))
        except Exception:  # noqa: BLE001
            doc_type = 0
        if doc_type not in (sw_com.SW_DOC_PART, sw_com.SW_DOC_ASSEMBLY,
                            sw_com.SW_DOC_DRAWING):
            doc_type = {".sldprt": sw_com.SW_DOC_PART,
                        ".sldasm": sw_com.SW_DOC_ASSEMBLY,
                        ".slddrw": sw_com.SW_DOC_DRAWING}.get(
                            os.path.splitext(target)[1].lower(), 0)
        closed = sw_com.close_document(self.sw, self.doc, discard=True)
        release = {"closed": bool(closed.get("closed")),
                   "title": closed.get("title") or "",
                   "dirty": closed.get("dirty"),
                   "error": closed.get("error") or ""}
        res["release"] = release
        if not release["closed"]:
            res["error"] = ("%s；尝试释放 SolidWorks 文件占用失败（%s）"
                            % (first_err, release.get("error") or "CloseDoc 未确认关闭"))
            return res
        # CloseDoc 返回后 Windows 句柄释放可能滞后，短轮询重试 os.replace/copy2。
        last = res
        for attempt in range(20):
            if attempt:
                time.sleep(0.25)
            last = self.save_guard.rollback_target(recovery)
            if last.get("ok"):
                break
        last["release"] = release
        if not last.get("ok"):
            last["error"] = ("%s；已关闭文档但文件仍无法回滚（%s）"
                             % (first_err, last.get("error") or last.get("action")))
            return last
        if recovery.get("existed") and os.path.isfile(target):
            try:
                reopened, err_code, warn_code = sw_com.open_document_by_path(
                    self.sw, target, doc_type, 1)  # Silent，可写
                if reopened is not None:
                    activated = bool(sw_com._activate_doc(reopened))
                    last["reopen"] = {
                        "opened": True,
                        "title": sw_com.doc_title(reopened),
                        "errCode": err_code,
                        "warnCode": warn_code,
                        "activated": activated,
                    }
                    try:
                        self.own_refresh(self.sw)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    last["reopen"] = {
                        "opened": False,
                        "errCode": err_code,
                        "warnCode": warn_code,
                        "error": "OPEN_FAILED",
                    }
            except Exception as exc:  # noqa: BLE001
                last["reopen"] = {
                    "opened": False,
                    "error": "%s: %s" % (type(exc).__name__, exc),
                }
        return last

    def fail_saved(self, recovery, message):
        if recovery:
            # 复用写盘后回滚路径：SW 仍占着原文件（WinError 32）时先关文档、
            # 轮询释放句柄、回滚备份，再重开恢复后的文件。
            rb = self.rollback_written_target(recovery)
            release = rb.get("release") or {}
            reopen_info = rb.get("reopen") or {}
            if not rb.get("ok"):
                message += "；原文件回滚失败：%s" % (rb.get("error") or rb.get("action"))
                if release.get("closed"):
                    message += "（SolidWorks 文档已关闭，需重新 open）"
            elif release.get("closed"):
                message += "；SolidWorks 占用原文件，已关闭文档并回滚恢复保存前文件"
                if reopen_info.get("opened"):
                    message += "，重开成功（%s）" % (reopen_info.get("title") or "")
                elif reopen_info:
                    message += "，但重开失败（%s），请手动 open" % (
                        reopen_info.get("error") or reopen_info.get("errCode") or "OPEN_FAILED")
            elif rb.get("action") != "nothing_to_rollback":
                message += "；已恢复保存前文件"
        raise sw_com.SwError(message)

    # ------------------------------------------------------------ 守卫校验

    def check_guard(self, stage, recovery, file_written):
        if not self.guard_active:
            return
        after_state = self.save_guard.capture(
            self.doc, with_interference=self.opts.verify_interference_on)
        if after_state.get("degraded"):
            cmp = {"ok": False,
                   "changes": {"guardError": after_state.get("error")},
                   "summary": "状态抓取失败：%s" % after_state.get("error")}
        else:
            cmp = self.save_guard.compare(
                self.guard_before, after_state, self.opts.interference_tol)
        if cmp["ok"]:
            return
        restore_res = self.save_guard.restore(self.doc, self.guard_before)
        restored_state = self.save_guard.capture(self.doc, with_interference=False)
        if restored_state.get("degraded"):
            recheck = {"ok": False,
                       "changes": {"guardError": restored_state.get("error")},
                       "summary": "恢复后状态抓取失败：%s" % restored_state.get("error")}
        else:
            recheck = self.save_guard.compare(
                self.guard_before, restored_state, self.opts.interference_tol,
                check_interference=False)
        restore_ok = bool(restore_res.get("ok")) and bool(recheck.get("ok"))
        if file_written and recovery:
            file_res = self.rollback_written_target(recovery)
        elif recovery:
            cleanup = self.save_guard.commit_target(recovery)
            file_res = {"ok": bool(cleanup.get("ok")), "action": "untouched"}
            if not cleanup.get("ok"):
                file_res["backupCleanupError"] = cleanup.get("error")
        else:
            file_res = {"ok": True, "action": "untouched"}
        file_ok = bool(file_res.get("ok"))
        released = bool(file_res.get("release"))
        reopen_info = file_res.get("reopen") or {}
        reopen_failed = bool(reopen_info) and not reopen_info.get("opened")
        stage_label = "保存前重建" if stage == "rebuild" else "写盘"
        tail = self._guard_tail(stage, restore_ok, file_ok, released, reopen_failed,
                                file_res, restore_res, recheck)
        detail = cmp.get("summary") or "装配状态不一致"
        err = sw_com.SwError("SAVE_STATE_CHANGED：%s后%s；%s" % (stage_label, detail, tail))
        err.data = {
            "stage": stage,
            "changes": cmp.get("changes"),
            "summary": detail,
            "stateBefore": self.save_guard.public_state(self.guard_before),
            "stateAfter": self.save_guard.public_state(after_state),
            "restore": restore_res,
            "restoreVerified": restore_ok,
            "restoreDiff": recheck.get("changes"),
            "fileRollback": file_res,
            "saved": False,
        }
        raise err

    @staticmethod
    def _guard_tail(stage, restore_ok, file_ok, released, reopen_failed,
                    file_res, restore_res, recheck):
        if stage == "rebuild":
            if restore_ok:
                return "已中止保存（未写盘），内存状态已恢复"
            return "已中止保存（未写盘），但内存状态恢复不完整；建议关闭不保存后重开磁盘文件"
        if file_ok and restore_ok and not reopen_failed:
            tail = "已回滚磁盘文件并恢复内存状态"
            if released:
                tail += ("（原文件被 SolidWorks 占用，已关闭并重开恢复前文件；"
                         "后续写入若报 SW_INSTANCE_MISMATCH 请带 rebind_doc:true）")
            return tail
        if file_ok and not restore_ok and not reopen_failed:
            return "已回滚磁盘文件，但内存状态恢复不完整；建议关闭不保存后重开"
        if file_ok and reopen_failed:
            reopen_info = file_res.get("reopen") or {}
            return ("已回滚磁盘文件，但关闭后重开失败（%s）；请手动 open %s"
                    % (reopen_info.get("error") or "未知原因",
                       file_res.get("backup") or "该文件"))
        if not file_ok and released:
            return ("已关闭当前文档，但磁盘回滚仍失败（%s）；请保留备份并人工恢复后再重开"
                    % (file_res.get("error") or file_res.get("action")))
        if not file_ok and restore_ok:
            return "内存状态已恢复，但磁盘文件回滚失败（%s）" % (
                file_res.get("error") or file_res.get("action"))
        return "磁盘回滚和内存恢复均未完成，请人工检查（%s）" % (
            file_res.get("error") or file_res.get("action"))

    def run_precheck(self):
        if not self.opts.precheck_on:
            return None
        doc_ref = str(self.args.get("doc") or "").strip() or sw_com.doc_title(self.doc)
        pre = self.save_precheck(self.sw, self.doc, doc_ref)
        if not pre["ok"]:
            err = sw_com.SwError(
                "SAVE_PRECHECK_FAILED：保存前验证未通过：%s" % "；".join(pre["blockers"]))
            err.data = pre
            raise err
        return pre

    def _restore_guard_after_precheck_error(self, recovery):
        if self.guard_active:
            self.save_guard.restore(self.doc, self.guard_before)
        self.cleanup_unused_backup(recovery)

    def _commit_recovery(self):
        cleanup_warning = ""
        if self.recovery:
            cleanup = self.save_guard.commit_target(self.recovery)
            if not cleanup.get("ok"):
                cleanup_warning = "保存状态校验备份清理失败：%s" % cleanup.get("error")
        return cleanup_warning

    def _append_common_out(self, out, precheck_result, cleanup_warning, result, *,
                           include_slow=False):
        if precheck_result is not None:
            out["precheck"] = precheck_result
        if not self.opts.rebuild_on:
            out["rebuildSkipped"] = True
        if self.guard_active:
            out["guard"] = self.save_guard.summary(self.guard_before)
        if cleanup_warning:
            out["warning"] = cleanup_warning
        if include_slow and result.get("slow"):
            out["slow"] = True
            out["hint"] = result.get("hint")
        if result.get("modalDialog"):
            out["modalDialog"] = result.get("modalDialog")
        if self.referenced_result and (
                self.referenced_result.get("saved") or self.referenced_result.get("errors")):
            out["referencedSaved"] = self.referenced_result
        if self.motion_reset is not None:
            out["motionReset"] = self.motion_reset
        return out

    # ------------------------------------------------------------ 两条落盘路径

    def save_in_place(self):
        current = sw_com.doc_path(self.doc)
        if not current:
            raise sw_com.SwError(
                "BAD_REQUEST：这是新建还没命名过的文档，必须给 path 才能保存")
        recovery = self.begin_recovery(current)
        self.recovery = recovery
        precheck_result = None
        if self.opts.precheck_on:
            try:
                precheck_result = self.run_precheck()
            except Exception:
                self._restore_guard_after_precheck_error(recovery)
                raise
            self.check_guard("rebuild", recovery, file_written=False)
            # Save2 返回的是错误码不是布尔：0 才是成功。用 bool() 判断会把成功
            # 当成失败（0.3.0 的老 bug），这里走带回读的封装。
            result = sw_com.save_in_place(self.doc, rebuilt=True)
        elif not self.opts.rebuild_on:
            result = sw_com.save_in_place_no_rebuild(self.doc)
        elif self.guard_active:
            rebuild_error = sw_com._ensure_rebuilt_before_save(self.doc)
            if rebuild_error:
                self.cleanup_unused_backup(recovery)
                raise sw_com.SwError(
                    "SAVE_FAILED：SW 拒绝保存 %s（%s）" % (current, rebuild_error))
            self.check_guard("rebuild", recovery, file_written=False)
            result = sw_com.save_in_place(self.doc, rebuilt=True)
        else:
            result = sw_com.save_in_place(self.doc, rebuilt=False)
        if not result["ok"]:
            self.fail_saved(recovery, "SAVE_FAILED：SW 拒绝保存 %s（%s）" % (current, result["error"]))
        self.check_guard("save", recovery, file_written=True)
        cleanup_warning = self._commit_recovery()
        out = {"ok": True, "path": current, "bytes": os.path.getsize(current),
               "ms": result.get("ms")}
        out["receipt"] = self.receipt_fn(current, self.want_hash)
        return self._append_common_out(
            out, precheck_result, cleanup_warning, result, include_slow=True)

    def save_as(self, target, recovery):
        self.recovery = recovery
        precheck_result = None
        if self.opts.precheck_on:
            try:
                precheck_result = self.run_precheck()
            except Exception:
                self._restore_guard_after_precheck_error(recovery)
                raise
            self.check_guard("rebuild", recovery, file_written=False)
            result = self.extension_save_as(self.doc, target, rebuilt=True)
        elif not self.opts.rebuild_on:
            # rebuilt=True 只表示“调用方已确认不再重建”，这里等价于受控免重建另存。
            result = self.extension_save_as(self.doc, target, rebuilt=True)
        elif self.guard_active:
            rebuild_error = sw_com._ensure_rebuilt_before_save(self.doc)
            if rebuild_error:
                self.cleanup_unused_backup(recovery)
                raise sw_com.SwError(
                    "SAVE_FAILED：另存失败 %s（%s）" % (target, rebuild_error))
            self.check_guard("rebuild", recovery, file_written=False)
            result = self.extension_save_as(self.doc, target, rebuilt=True)
        else:
            result = self.extension_save_as(self.doc, target, rebuilt=False)
        if not result["ok"]:
            hint = ""
            # 2026-12-14 实测：目标文件曾被 SW 打开过、关闭后句柄仍被 SLDWORKS.exe 占着，
            # SaveAs 只回「错误 None / 警告 None」，看不出是文件锁。这里补一句。
            if os.path.exists(target):
                hint = ("；目标已存在且可能仍被 SW 占用（关闭过的文档句柄不会立刻释放），"
                        "重启 SW 或换新文件名再存")
            self.fail_saved(recovery,
                            "SAVE_FAILED：另存失败 %s（错误 %s / 警告 %s）%s"
                            % (target, result.get("errors"), result.get("warnings"), hint))
        self.check_guard("save", recovery, file_written=True)
        cleanup_warning = self._commit_recovery()
        out = {"ok": True, "path": target, "bytes": result["bytes"],
               "receipt": self.receipt_fn(target, self.want_hash)}
        return self._append_common_out(out, precheck_result, cleanup_warning, result)

    def run(self):
        self.reset_motion()
        self.save_referenced()
        self.capture_guard()

        if not self.opts.path:
            return self.save_in_place()

        target = self.abs_path(self.opts.path)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        if os.path.exists(target) and not bool(self.args.get("overwrite", False)):
            raise sw_com.SwError(
                "FILE_EXISTS：目标已存在 %s（要覆盖请传 overwrite=true）" % target)
        # R6：覆盖一个"被别的进程占着"的旧文件，SaveAs 会静默失败并把调用方挂到长尾。
        # 提前探一次锁；目标就是本文档自己的路径时跳过（SW 自己持有句柄属正常）。
        if os.path.exists(target):
            mine = os.path.normcase(os.path.abspath(sw_com.doc_path(self.doc) or "x"))
            if os.path.normcase(target) != mine and self.file_locked(target):
                raise sw_com.SwError(
                    "FILE_LOCKED：目标 %s 正被别的进程占用（常见是 SW 打开过同名文件、"
                    "句柄没释放）。换一个文件名，或先关掉占用它的程序；"
                    "别用 overwrite 反复试——SaveAs 在这种状态下只回「错误 None」" % target
                )
        recovery = self.begin_recovery(target)
        return self.save_as(target, recovery)


def run_save(args, sw, doc, *, bool_arg, abs_path, receipt_fn, want_hash,
             extension_save_as, save_precheck, file_locked, own_refresh, log_fn,
             save_guard, motion_reset_fn):
    """ops_document.save 的委托入口；保留原参数、错误码与回包字段。"""
    opts = parse_options(args, bool_arg, sw_com.SwError, save_guard)
    session = SaveSession(
        args, sw, doc, opts,
        bool_arg=bool_arg,
        abs_path=abs_path,
        receipt_fn=receipt_fn,
        want_hash=want_hash,
        extension_save_as=extension_save_as,
        save_precheck=save_precheck,
        file_locked=file_locked,
        own_refresh=own_refresh,
        log_fn=log_fn,
        save_guard=save_guard,
        motion_reset_fn=motion_reset_fn,
    )
    return session.run()
