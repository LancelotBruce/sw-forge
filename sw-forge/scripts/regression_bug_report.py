# -*- coding: utf-8 -*-
"""离线回归：bug_report / sw_forge_bug_report。

不连 SolidWorks、不真发邮件：在临时工作区造日志，验证
  - create 生成 report.md/json/bundle.zip/bug_report.eml
  - 收件人固定，入参传 to/recipient 会被拒
  - 日志与路径/token/邮箱脱敏
  - .eml 为未发送草稿（X-Unsent:1），带 zip 附件
  - list / show / email 重出邮件与补填 reporter_email
  - 不填 reporter_email 时正文留填写位
"""
from __future__ import annotations

import email
import io
import json
import os
import sys
import tempfile
import zipfile
from email import policy

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PY_DIR = os.path.join(ROOT, "packages", "core", "py")
if PY_DIR not in sys.path:
    sys.path.insert(0, PY_DIR)


def main():
    with tempfile.TemporaryDirectory(prefix="sw-forge-bug-") as tmp:
        work = os.path.join(tmp, "work")
        logs = os.path.join(work, "logs")
        bugs = os.path.join(work, "bugs")
        os.makedirs(logs, exist_ok=True)
        os.environ["SW_FORGE_WORK"] = work
        os.environ["SW_FORGE_LOG_DIR"] = logs
        os.environ["SW_FORGE_BUGS_DIR"] = bugs
        os.environ["SW_FORGE_CONFIG"] = os.path.join(tmp, "no-such-config.json")
        os.environ.pop("SW_FORGE_BUG_MAIL_TO", None)

        run_log = os.path.join(logs, "run-20261223-190000-1.jsonl")
        with open(run_log, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": "op", "op": "feat_edit", "ok": False,
                                 "code": "EDIT_NOT_SUPPORTED", "seq": 7,
                                 "t": "2026-12-23 19:00:00.000",
                                 "msg": "失败路径 C:\\Users\\Alice\\Documents\\secret.SLDPRT "
                                        "token=abc123 email alice@example.com"},
                                ensure_ascii=False) + "\n")
            fh.write(json.dumps({"kind": "mark", "note": "测试标记", "seq": 8},
                                ensure_ascii=False) + "\n")
        with open(os.path.join(logs, "forge_mcp.log"), "w", encoding="utf-8") as fh:
            fh.write("Authorization: Bearer secret-token-123\n"
                     "path C:\\Temp\\MyWork\\proj\\part.SLDPRT\n")
        with open(os.path.join(logs, "sw-bridge-stderr.log"), "w", encoding="utf-8") as fh:
            fh.write("password=hunter2 and api_key=zzz999\n")
        with open(os.path.join(logs, "bridge-events-20261223.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": 1, "kind": "job_end", "ok": False,
                                 "msg": "C:\\Users\\Bob\\x fail"}, ensure_ascii=False) + "\n")

        import ops_bug
        import sw_com

        assert ops_bug.BUG_MAIL_TO_DEFAULT == "lancelotbruce@users.noreply.github.com", \
            ops_bug.BUG_MAIL_TO_DEFAULT

        res = ops_bug.bug_report({
            "action": "create",
            "title": "编辑失败 C:\\Temp\\internal\\work\\x.SLDPRT",
            "description": "在 C:\\Users\\Bob\\x 上传失败 token=leak-me",
            "steps": ["打开模型", "调用 feat_edit"],
            "expected": "保存成功",
            "actual": "报错 C:\\Users\\Bob\\m.SLDPRT password=pw1",
            "severity": "high",
            "component": "feature",
            "op": "feat_edit",
            "errorCode": "EDIT_NOT_SUPPORTED",
            "errorMessage": "bad C:\\Users\\Bob\\m.SLDPRT pass=abc",
            "reporter_email": "tester@example.test",
            "include_health": False,
            "log_lines": 30,
            "open_mail": False,
        })
        assert res.get("ok") is True, res
        bug_id = res["bugId"]
        assert bug_id.startswith("BUG-"), bug_id
        for key in ("reportJson", "reportMd", "bundleZip", "eml"):
            path = res["files"][key]
            assert os.path.isfile(path) and os.path.getsize(path) > 0, (key, path)
        assert res["mail"]["to"] == ops_bug.BUG_MAIL_TO_DEFAULT, res["mail"]
        assert res["mail"]["attachmentIncluded"] is True, res["mail"]

        with open(res["files"]["reportJson"], "r", encoding="utf-8") as fh:
            report = json.load(fh)
        assert report["bugId"] == bug_id
        assert report["reporterEmail"] == "tester@example.test"
        assert report["recentErrors"] and report["recentErrors"][0]["code"] == "EDIT_NOT_SUPPORTED"
        assert report["environment"]["swForgeVersion"], report["environment"]
        # 报告字段脱敏
        blob = json.dumps(report, ensure_ascii=False)
        for leaked in ("C:\\Temp", "C:\\Users", "Alice", "Bob", "leak-me", "pw1", "abc123"):
            assert leaked not in blob, (leaked, blob)
        assert "<PATH>" in report["description"] or "<SW_FORGE_WORK>" in report["description"], \
            report["description"]

        # .eml 结构
        with open(res["files"]["eml"], "rb") as fh:
            msg = email.message_from_bytes(fh.read(), policy=policy.default)
        assert str(msg["To"]) == ops_bug.BUG_MAIL_TO_DEFAULT
        assert str(msg["X-Unsent"]) == "1"
        assert str(msg["Reply-To"]) == "tester@example.test"
        assert bug_id in str(msg["Subject"]) and "SW-Forge Bug" in str(msg["Subject"])
        body = msg.get_body(preferencelist=("plain",)).get_content()
        assert "tester@example.test" in body, body
        assert "EDIT_NOT_SUPPORTED" in body, body
        atts = [p for p in msg.iter_attachments()]
        assert len(atts) == 1, len(atts)
        assert atts[0].get_filename().startswith("bundle-") and atts[0].get_filename().endswith(".zip")
        bundle = atts[0].get_payload(decode=True)
        with zipfile.ZipFile(io.BytesIO(bundle)) as zf:
            names = zf.namelist()
            assert "report.json" in names and "report.md" in names, names
            log_names = [n for n in names if n.startswith("logs/")]
            assert log_names, names
            assert any("run-20261223" in n for n in log_names), log_names
            joined = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in log_names)
            for leaked in ("Alice", "Bob", "abc123", "hunter2", "secret-token-123",
                           "zzz999", "alice@example.com", "pw1"):
                assert leaked not in joined, (leaked, joined)
            assert "<REDACTED>" in joined and "<PATH>" in joined, joined

        # 收件人不能通过入参修改
        try:
            ops_bug.bug_report({"action": "create", "title": "x", "to": "evil@example.test",
                                 "include_health": False})
            raise AssertionError("to 参数应被拒绝")
        except sw_com.SwError as exc:
            assert "BAD_REQUEST" in str(exc), exc

        # list / show
        listed = ops_bug.bug_report({"action": "list"})
        assert listed["total"] == 1 and listed["bugs"][0]["bugId"] == bug_id, listed
        shown = ops_bug.bug_report({"action": "show", "bugId": bug_id})
        assert shown["ok"] and shown["report"]["bugId"] == bug_id
        assert shown["mail"]["to"] == ops_bug.BUG_MAIL_TO_DEFAULT

        # email：补填反馈人邮箱并重出 .eml
        mailed = ops_bug.bug_report({"action": "email", "bugId": bug_id,
                                      "reporterEmail": "new@example.test"})
        with open(mailed["emlPath"], "rb") as fh:
            msg2 = email.message_from_bytes(fh.read(), policy=policy.default)
        assert str(msg2["To"]) == ops_bug.BUG_MAIL_TO_DEFAULT
        assert str(msg2["Reply-To"]) == "new@example.test"
        assert "new@example.test" in msg2.get_body(preferencelist=("plain",)).get_content()

        # 不填 reporter_email：正文留空位、无 Reply-To
        res2 = ops_bug.bug_report({"action": "create", "title": "无邮箱测试",
                                    "include_logs": False, "include_health": False})
        with open(res2["files"]["eml"], "rb") as fh:
            msg3 = email.message_from_bytes(fh.read(), policy=policy.default)
        assert msg3["Reply-To"] is None
        body3 = msg3.get_body(preferencelist=("plain",)).get_content()
        assert "请在此填写你的邮箱" in body3, body3
        assert "bundle.zip" in body3

        # 非法邮箱
        try:
            ops_bug.bug_report({"action": "create", "title": "x",
                                 "reporter_email": "bad mail", "include_health": False})
            raise AssertionError("非法邮箱应被拒绝")
        except sw_com.SwError as exc:
            assert "BAD_REQUEST" in str(exc), exc

        # 运行期无主路径污染
        readme = open(res["files"]["reportMd"], "r", encoding="utf-8").read()
        for leaked in ("C:\\Users\\", "C:\\Temp\\", "Alice", "Bob", "abc123", "pw1"):
            assert leaked not in readme, (leaked, readme)

    print("PASS regression_bug_report：9 组断言通过（create/固定收件人/脱敏/eml/list/show/email/无邮箱/非法邮箱）")


if __name__ == "__main__":
    main()