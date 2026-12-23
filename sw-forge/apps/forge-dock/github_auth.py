# -*- coding: utf-8 -*-
"""ForgeDock GitHub 身份登录（OAuth Device Flow）。

只负责身份登录与本地会话缓存，不在这里做开发者模式门禁/白名单判断。
- Device Flow：桌面端只保存公开的 client_id，不需要 client_secret。
- 会话令牌：Windows 下用 DPAPI 加密保存；界面只展示 GitHub 用户信息。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"
DEVICE_VERIFY_URL = "https://github.com/login/device"
DEFAULT_SCOPE = "read:user read:org"
USER_AGENT = "ForgeDock"
HTTP_TIMEOUT = 20
DPAPI_ENTROPY = b"ForgeDock:github-session:v1"


class GitHubAuthError(RuntimeError):
    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


def resolve_client_id(explicit: str = "", config: dict | None = None) -> str:
    """client_id 解析优先级：显式参数 > 环境变量 > 配置 > UI 本地覆盖。"""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    env = os.environ.get("SW_FORGE_GITHUB_CLIENT_ID", "").strip()
    if env:
        return env
    if isinstance(config, dict):
        for key in ("githubClientId", "github_client_id"):
            val = str(config.get(key) or "").strip()
            if val:
                return val
    return ""


def _request_json(url: str, *, data: dict | None = None, token: str = "",
                  timeout: int = HTTP_TIMEOUT) -> dict:
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        try:
            payload = json.loads(raw) if raw else {}
        except Exception:  # noqa: BLE001
            payload = {}
        msg = str(payload.get("error_description") or payload.get("message") or ("HTTP %s" % exc.code))
        code = "unauthorized" if exc.code in (401, 403) else "http"
        raise GitHubAuthError(msg, code=code) from exc
    except urllib.error.URLError as exc:
        raise GitHubAuthError("无法连接 GitHub：%s" % (exc.reason,), code="network") from exc
    except TimeoutError as exc:
        raise GitHubAuthError("连接 GitHub 超时", code="network") from exc
    try:
        payload = json.loads(raw) if raw else {}
    except Exception as exc:  # noqa: BLE001
        raise GitHubAuthError("GitHub 返回了无法解析的数据", code="bad_response") from exc
    if not isinstance(payload, dict):
        raise GitHubAuthError("GitHub 返回了空响应", code="bad_response")
    return payload


def start_device_flow(client_id: str, scope: str = DEFAULT_SCOPE,
                      timeout: int = HTTP_TIMEOUT) -> dict:
    client_id = str(client_id or "").strip()
    if not client_id:
        raise GitHubAuthError("尚未配置 GitHub OAuth App client_id", code="no_client_id")
    payload = _request_json(
        DEVICE_CODE_URL,
        data={"client_id": client_id, "scope": scope},
        timeout=timeout,
    )
    if payload.get("error"):
        raise GitHubAuthError(
            str(payload.get("error_description") or payload.get("error")),
            code=str(payload.get("error")),
        )
    device_code = str(payload.get("device_code") or "")
    user_code = str(payload.get("user_code") or "")
    verification_uri = str(payload.get("verification_uri") or payload.get("verification_url") or DEVICE_VERIFY_URL)
    if not device_code or not user_code:
        raise GitHubAuthError("GitHub 没有返回设备码", code="bad_response")
    try:
        interval = max(5, int(payload.get("interval") or 5))
    except (TypeError, ValueError):
        interval = 5
    try:
        expires_in = max(60, int(payload.get("expires_in") or 900))
    except (TypeError, ValueError):
        expires_in = 900
    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "interval": interval,
        "expires_in": expires_in,
    }


def poll_device_token(client_id: str, device_code: str,
                      timeout: int = HTTP_TIMEOUT) -> dict:
    """返回 GitHub 原始轮询结果；调用方根据 access_token/error 处理。"""
    payload = _request_json(
        TOKEN_URL,
        data={
            "client_id": str(client_id or "").strip(),
            "device_code": str(device_code or ""),
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        },
        timeout=timeout,
    )
    return payload


def normalize_user(payload: dict) -> dict:
    raw_id = payload.get("id")
    try:
        user_id = int(raw_id) if raw_id is not None else None
    except (TypeError, ValueError):
        user_id = None
    return {
        "id": user_id,
        "login": str(payload.get("login") or ""),
        "name": str(payload.get("name") or ""),
        "avatarUrl": str(payload.get("avatar_url") or ""),
        "htmlUrl": str(payload.get("html_url") or ""),
    }


def fetch_user(token: str, timeout: int = HTTP_TIMEOUT) -> dict:
    token = str(token or "").strip()
    if not token:
        raise GitHubAuthError("没有可用的 GitHub 登录令牌", code="no_token")
    payload = _request_json(USER_URL, token=token, timeout=timeout)
    user = normalize_user(payload)
    if not user.get("login"):
        raise GitHubAuthError("GitHub 没有返回用户信息", code="bad_response")
    return user


# ------------------------------------------------------------------ DPAPI / session

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DATA_BLOB:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob._keepalive = buf  # 防止 buffer 在 DPAPI 调用前被回收
    return blob


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise GitHubAuthError("当前系统不支持 Windows DPAPI", code="no_dpapi")
    if not data:
        return b""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_in = _blob(data)
    entropy = _blob(DPAPI_ENTROPY)
    blob_out = _DATA_BLOB()
    if protect:
        fn = crypt32.CryptProtectData
        fn.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.c_wchar_p, ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DATA_BLOB),
        ]
        fn.restype = ctypes.c_int
        ok = fn(ctypes.byref(blob_in), "ForgeDock GitHub session", ctypes.byref(entropy),
                None, None, 0x1, ctypes.byref(blob_out))  # CRYPTPROTECT_UI_FORBIDDEN
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.POINTER(_DATA_BLOB),
        ]
        fn.restype = ctypes.c_int
        ok = fn(ctypes.byref(blob_in), None, ctypes.byref(entropy),
                None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise GitHubAuthError("Windows DPAPI 加密/解密失败", code="dpapi")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def protect_token(token: str) -> str:
    raw = _dpapi_transform(token.encode("utf-8"), protect=True)
    return base64.b64encode(raw).decode("ascii")


def unprotect_token(encoded: str) -> str:
    raw = base64.b64decode(encoded.encode("ascii"))
    return _dpapi_transform(raw, protect=False).decode("utf-8")


def session_path(work_dir: str | os.PathLike) -> Path:
    base = Path(os.path.expandvars(os.path.expanduser(str(work_dir))))
    return base / "forge-dock-github.json"


def load_session(path: str | os.PathLike) -> dict:
    path = Path(path)
    empty = {
        "user": {}, "token": "", "hasToken": False, "scopes": "",
        "loggedInAt": 0, "path": str(path), "error": "",
    }
    try:
        if not path.is_file():
            return empty
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return empty
        user = normalize_user(raw.get("user") or {}) if isinstance(raw.get("user"), dict) else {}
        token = ""
        error = ""
        encoded = str(raw.get("tokenDpapi") or "")
        if encoded:
            try:
                token = unprotect_token(encoded)
            except Exception as exc:  # noqa: BLE001
                error = "本机登录令牌无法解密：%s" % exc
        return {
            "user": user,
            "token": token,
            "hasToken": bool(token),
            "scopes": str(raw.get("scopes") or ""),
            "loggedInAt": int(raw.get("loggedInAt") or 0),
            "path": str(path),
            "error": error,
        }
    except Exception as exc:  # noqa: BLE001
        empty["error"] = "读取 GitHub 登录状态失败：%s" % exc
        return empty


def save_session(path: str | os.PathLike, token: str, user: dict,
                 scopes: str = DEFAULT_SCOPE, logged_in_at: int | None = None) -> dict:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    token_blob = ""
    token_error = ""
    try:
        token_blob = protect_token(token) if token else ""
    except Exception as exc:  # noqa: BLE001
        token_error = str(exc)
    payload = {
        "version": 1,
        "user": normalize_user(user or {}),
        "scopes": str(scopes or ""),
        "loggedInAt": int(logged_in_at or time.time()),
        "tokenDpapi": token_blob,
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    session = load_session(path)
    if token_error:
        session["error"] = "登录令牌未能保存（%s）；本次仍可使用，重启后需要重新登录" % token_error
    return session


def clear_session(path: str | os.PathLike) -> None:
    path = Path(path)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        pass


def auth_status(path: str | os.PathLike, client_id: str = "") -> dict:
    session = load_session(path)
    user = session.get("user") or {}
    return {
        "clientIdConfigured": bool(str(client_id or "").strip()),
        "loggedIn": bool(user.get("login")),
        "login": user.get("login") or "",
        "userId": user.get("id"),
        "hasToken": bool(session.get("hasToken")),
        "error": session.get("error") or "",
    }