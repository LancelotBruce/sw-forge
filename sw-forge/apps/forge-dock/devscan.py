# -*- coding: utf-8 -*-
"""ForgeDock 开发者模式：本地 / 云端 sw-forge 工具扫描与对比。

只读：
- 本地扫描直接读取当前工作区代码，不依赖 contract.json 是否同步。
- 云端扫描先 git fetch，再从 origin/<branch> 的提交里读取代码，不 checkout、不改工作区。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

GIT_TIMEOUT = 20
FETCH_TIMEOUT = 30
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------- git helpers

def _run_git(cwd, args, *, timeout=GIT_TIMEOUT, binary=False):
    env = os.environ.copy()
    env.update(_GIT_ENV)
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def _git_text(cwd, args, *, timeout=GIT_TIMEOUT):
    proc = _run_git(cwd, args, timeout=timeout, binary=False)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(msg or "git %s 失败（退出码 %s）" % (" ".join(args), proc.returncode))
    return proc.stdout.strip()


def _git_bytes(cwd, args, *, timeout=GIT_TIMEOUT):
    proc = _run_git(cwd, args, timeout=timeout, binary=True)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(msg or "git %s 失败（退出码 %s）" % (" ".join(args), proc.returncode))
    return proc.stdout


def _git_context(repo):
    repo = Path(repo)
    top = _git_text(repo, ["rev-parse", "--show-toplevel"])
    prefix = _git_text(repo, ["rev-parse", "--show-prefix"]).strip()
    try:
        upstream = _git_text(repo, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    except Exception:  # noqa: BLE001
        upstream = ""
    if "/" in upstream:
        remote_name, branch = upstream.split("/", 1)
    else:
        remote_name, branch = "origin", "main"
    ref = upstream or ("%s/%s" % (remote_name, branch))
    return top, prefix, remote_name, branch, ref


# ---------------------------------------------------------------- scanner

def _load_contract_module(repo):
    path = Path(repo) / "scripts" / "contract.py"
    if not path.is_file():
        raise FileNotFoundError("找不到 scripts/contract.py：%s" % path)
    spec = importlib.util.spec_from_file_location("forge_dock_contract_scan", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _content_hash(path):
    """按 LF 归一化后哈希，避免 Windows 换行符导致本地/远端全量误判为改动。"""
    try:
        raw = Path(path).read_bytes().replace(b"\r\n", b"\n")
        return hashlib.sha256(raw).hexdigest()
    except OSError:
        return ""


def _scan_repo(repo, contract_mod=None):
    repo = Path(repo)
    if contract_mod is None:
        contract_mod = _load_contract_module(repo)
    contract, issues = contract_mod.build_contract(str(repo))

    tools = []
    for t in contract.get("tools") or []:
        tools.append({
            "name": str(t.get("name") or ""),
            "package": str(t.get("package") or ""),
            "file": str(t.get("file") or ""),
            "ops": list(t.get("ops") or []),
        })
    ops = []
    for o in contract.get("ops") or []:
        ops.append({
            "name": str(o.get("name") or ""),
            "package": str(o.get("package") or ""),
            "file": str(o.get("file") or ""),
            "doc": str(o.get("doc") or ""),
        })

    file_hashes = {}
    for item in tools + ops:
        rel = item.get("file") or ""
        if not rel or rel in file_hashes:
            continue
        file_hashes[rel] = _content_hash(repo / rel)

    return {
        "counts": contract.get("counts") or {},
        "tools": tools,
        "ops": ops,
        "opOnly": list(contract.get("opOnly") or []),
        "issues": issues or {},
        "files": file_hashes,
    }


def scan_local(repo):
    """扫描本地工作区（含未提交、未入库的新工具）。"""
    try:
        data = _scan_repo(repo)
        data.update({
            "ok": True,
            "scannedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        return data
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def scan_remote(repo, *, fetch=True, fetch_timeout=FETCH_TIMEOUT):
    """扫描远端分支（默认 origin/main）；fetch 失败时回退到本地缓存的远端 ref。"""
    repo = Path(repo)
    result = {
        "ok": False,
        "fetchOk": False,
        "fetchError": "",
        "stale": False,
        "ref": "",
        "commit": "",
        "shortCommit": "",
        "ahead": None,
        "behind": None,
        "dirty": 0,
        "remoteUrl": "",
        "scannedAt": "",
    }
    try:
        top, prefix, remote_name, branch, ref = _git_context(repo)
        result["ref"] = ref
        try:
            result["remoteUrl"] = _git_text(repo, ["remote", "get-url", remote_name])
        except Exception:  # noqa: BLE001
            result["remoteUrl"] = ""

        fetch_error = ""
        if fetch:
            try:
                proc = _run_git(repo, ["fetch", "--prune", remote_name, branch], timeout=fetch_timeout)
                if proc.returncode == 0:
                    result["fetchOk"] = True
                else:
                    fetch_error = (proc.stderr or proc.stdout or "").strip() or "git fetch 失败"
            except subprocess.TimeoutExpired:
                fetch_error = "git fetch 超时（%ss）" % fetch_timeout
            except Exception as exc:  # noqa: BLE001
                fetch_error = "%s: %s" % (type(exc).__name__, exc)

        try:
            commit = _git_text(repo, ["rev-parse", "--verify", "%s^{commit}" % ref])
        except Exception as exc:  # noqa: BLE001
            result["fetchError"] = fetch_error
            result["error"] = "远端引用不可用（%s）：%s" % (ref, exc)
            return result

        result["commit"] = commit
        result["shortCommit"] = commit[:10]
        result["fetchError"] = fetch_error
        result["stale"] = bool(fetch and not result["fetchOk"])

        try:
            counts = _git_text(repo, ["rev-list", "--left-right", "--count", "HEAD...%s" % ref]).split()
            if len(counts) == 2:
                result["ahead"] = int(counts[0])
                result["behind"] = int(counts[1])
        except Exception:  # noqa: BLE001
            pass

        try:
            pathspec = prefix.rstrip("/") or "."
            proc = _run_git(top, ["status", "--porcelain", "--untracked-files=all", "--", pathspec])
            if proc.returncode == 0:
                result["dirty"] = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
        except Exception:  # noqa: BLE001
            pass

        archive_path = (prefix + "packages") if prefix else "packages"
        contract_mod = _load_contract_module(repo)
        blob = _git_bytes(top, ["archive", "--format=zip", commit, "--", archive_path])
        with tempfile.TemporaryDirectory(prefix="forgedock-remote-") as tmp:
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                zf.extractall(tmp)
            base = Path(tmp) / prefix.rstrip("/") if prefix else Path(tmp)
            if not (base / "packages").is_dir():
                raise RuntimeError("远端提交里没有 packages 目录：%s" % archive_path)
            data = _scan_repo(base, contract_mod=contract_mod)

        result.update(data)
        result["ok"] = True
        result["scannedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return result
    except Exception as exc:  # noqa: BLE001
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result


# ---------------------------------------------------------------- compare

def _brief_counts(data):
    if not data or not data.get("ok"):
        return None
    c = data.get("counts") or {}
    return {
        "tools": int(c.get("tools") or 0),
        "ops": int(c.get("ops") or 0),
        "mcpTools": int(c.get("mcpTools") or 0),
        "opOnly": int(c.get("opOnly") or 0),
        "byPackage": c.get("byPackage") or {},
    }


def _flatten(data):
    if not data or not data.get("ok"):
        return []
    hashes = data.get("files") or {}
    out = []
    for t in data.get("tools") or []:
        name = str(t.get("name") or "")
        if not name:
            continue
        out.append({
            "key": "tool:" + name,
            "name": name,
            "type": "tool",
            "package": str(t.get("package") or ""),
            "file": str(t.get("file") or ""),
            "hash": hashes.get(str(t.get("file") or ""), ""),
        })
    for o in data.get("ops") or []:
        name = str(o.get("name") or "")
        if not name:
            continue
        out.append({
            "key": "op:" + name,
            "name": name,
            "type": "op",
            "package": str(o.get("package") or ""),
            "file": str(o.get("file") or ""),
            "hash": hashes.get(str(o.get("file") or ""), ""),
        })
    return out


def compare(local, remote):
    """按工具 / op 名称对比本地与云端，并检查同名项所在文件是否有本地改动。"""
    local_items = _flatten(local)
    remote_items = _flatten(remote)
    remote_ok = bool(remote and remote.get("ok"))
    remote_map = {item["key"]: item for item in remote_items} if remote_ok else {}

    summary = {
        "local": _brief_counts(local),
        "remote": _brief_counts(remote) if remote_ok else None,
        "unuploaded": {"tools": 0, "ops": 0, "total": 0},
        "uploaded": {"tools": 0, "ops": 0, "total": 0},
        "uploadedDirty": {"tools": 0, "ops": 0, "total": 0},
        "remoteOnly": {"tools": 0, "ops": 0, "total": 0},
    }

    rows = []
    local_keys = set()
    for item in local_items:
        local_keys.add(item["key"])
        row = {k: item[k] for k in ("name", "type", "package", "file")}
        row["key"] = item["key"]
        if not remote_ok:
            row["status"] = "unknown"
        elif item["key"] not in remote_map:
            row["status"] = "unuploaded"
            summary["unuploaded"][item["type"] + "s"] += 1
            summary["unuploaded"]["total"] += 1
        else:
            ritem = remote_map[item["key"]]
            lh, rh = item.get("hash") or "", ritem.get("hash") or ""
            if lh and rh and lh != rh:
                row["status"] = "uploaded_dirty"
                summary["uploadedDirty"][item["type"] + "s"] += 1
                summary["uploadedDirty"]["total"] += 1
            else:
                row["status"] = "uploaded"
                summary["uploaded"][item["type"] + "s"] += 1
                summary["uploaded"]["total"] += 1
        rows.append(row)

    remote_only = []
    if remote_ok:
        for item in remote_items:
            if item["key"] in local_keys:
                continue
            row = {k: item[k] for k in ("name", "type", "package", "file")}
            row["key"] = item["key"]
            row["status"] = "remote_only"
            remote_only.append(row)
            summary["remoteOnly"][item["type"] + "s"] += 1
            summary["remoteOnly"]["total"] += 1

    order = {"unuploaded": 0, "uploaded_dirty": 1, "unknown": 2, "uploaded": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["type"], r["package"], r["name"]))
    return {
        "summary": summary,
        "items": rows,
        "remoteOnly": remote_only,
    }


# ---------------------------------------------------------------- watch

def local_signature(repo):
    """本地仓库轻量指纹：packages/** 与 scripts/contract.py 的 mtime + size。

    用 os.scandir 一次读取目录项并复用 DirEntry.stat()，比 os.walk + Path.stat/relative_to
    少很多 Windows 路径解析开销；输出顺序与旧实现一致，指纹不变。
    """
    repo = Path(repo)
    entries = []
    packages = repo / "packages"
    skip_dirs = {"__pycache__", "node_modules", ".git", "library"}

    def walk(abs_dir: str, rel_dir: str):
        try:
            with os.scandir(abs_dir) as it:
                items = list(it)
        except OSError:
            return
        dirs = []
        files = []
        for entry in items:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if entry.name not in skip_dirs:
                    dirs.append(entry)
            elif entry.name.endswith((".js", ".py")):
                files.append(entry)
        dirs.sort(key=lambda e: e.name)
        files.sort(key=lambda e: e.name)
        for entry in files:
            try:
                st = entry.stat()
            except OSError:
                continue
            entries.append("%s/%s|%s|%s" % (rel_dir, entry.name, st.st_mtime_ns, st.st_size))
        for entry in dirs:
            walk(entry.path, rel_dir + "/" + entry.name)

    try:
        is_packages_dir = packages.is_dir()
    except OSError:
        is_packages_dir = False
    if is_packages_dir:
        walk(str(packages), "packages")
    for rel in ("scripts/contract.py",):
        p = repo / rel
        try:
            st = p.stat()
            entries.append("%s|%s|%s" % (rel, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return hashlib.sha1("\n".join(entries).encode("utf-8", errors="replace")).hexdigest()