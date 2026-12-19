"""Pure-ASGI local-only access guard: Host allow-list (DNS rebinding defense) and optional local access token."""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from typing import Any
from urllib.parse import parse_qs

from .config import DATA_DIR
from .database import get_setting

_TOKEN_FILE = DATA_DIR / ".access_token"
_TOKEN_LOCK = threading.Lock()
_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_DEFAULT_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}
_EXEMPT_PATHS = {"/api/health", "/api/accounts/oauth/callback"}
_TRUTHY = {"1", "true", "yes", "on"}


def _setting_enabled(key: str, default: str = "false") -> bool:
    return get_setting(key, default).strip().lower() in _TRUTHY


def is_token_guard_enabled() -> bool:
    """Whether local API calls must present the local access token."""
    return _setting_enabled("local_access_token_enabled", "false")


def get_or_create_local_token() -> str:
    """Read data/.access_token, generating a 32-byte random hex token on first use."""
    with _TOKEN_LOCK:
        try:
            existing = _TOKEN_FILE.read_text(encoding="utf-8").strip()
            if _TOKEN_RE.fullmatch(existing):
                return existing.lower()
        except OSError:
            pass

        token = secrets.token_hex(32)
        tmp_path = _TOKEN_FILE.with_name(f".access_token.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            tmp_path.write_text(token, encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, _TOKEN_FILE)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return token


def read_local_token() -> str:
    """Read the existing local access token without creating one; empty string when absent."""
    try:
        existing = _TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return existing.lower() if _TOKEN_RE.fullmatch(existing) else ""


def rotate_local_token() -> str:
    """Generate and atomically persist a brand-new 32-byte hex local access token."""
    with _TOKEN_LOCK:
        token = secrets.token_hex(32)
        tmp_path = _TOKEN_FILE.with_name(f".access_token.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.write_text(token, encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, _TOKEN_FILE)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return token


def token_preview(token: str) -> str:
    """Short masked preview for UI display."""
    if not token:
        return ""
    if len(token) <= 8:
        return token[:2] + "***"
    return f"{token[:4]}...{token[-4:]}"


def local_auth_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Attach the local X-Devil-Token when data/.access_token exists and the caller did not set one."""
    out = dict(headers or {})
    if any(str(k).lower() == "x-devil-token" for k in out):
        return out
    token = read_local_token()
    if token:
        out["X-Devil-Token"] = token
    return out


def _normalize_host(raw_host: str) -> str:
    host = raw_host.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end >= 0 else host
    if host.count(":") == 1:
        return host.rsplit(":", 1)[0]
    return host


def _allowed_hosts() -> set[str]:
    allowed = set(_DEFAULT_ALLOWED_HOSTS)
    raw = get_setting("allowed_hosts", "").strip()
    if not raw:
        return allowed
    entries: list[str] = []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                entries = [str(item) for item in parsed if str(item).strip()]
        except (TypeError, ValueError):
            entries = []
    if not entries:
        entries = [part for part in re.split(r"[\s,;]+", raw) if part.strip()]
    for entry in entries:
        value = entry.strip()
        if "://" in value:
            value = value.split("://", 1)[1].split("/", 1)[0]
        normalized = _normalize_host(value)
        if normalized:
            allowed.add(normalized)
    return allowed


def _header(scope: dict[str, Any], name: bytes) -> str:
    target = name.lower()
    for key, value in scope.get("headers") or []:
        if bytes(key).lower() == target:
            return bytes(value).decode("latin-1")
    return ""


def _is_protected_path(path: str) -> bool:
    normalized = path.rstrip("/") or "/"
    if normalized in _EXEMPT_PATHS:
        return False
    return normalized == "/api" or normalized.startswith("/api/") or normalized == "/v1" or normalized.startswith("/v1/")


def _request_token(scope: dict[str, Any]) -> str:
    direct = _header(scope, b"x-devil-token").strip()
    if direct:
        return direct

    auth = _header(scope, b"authorization").strip()
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token:
            return token

    query = bytes(scope.get("query_string") or b"").decode("latin-1")
    if query:
        values = parse_qs(query, keep_blank_values=False).get("token") or []
        if values and values[0].strip():
            return values[0].strip()

    cookie_header = _header(scope, b"cookie")
    for part in cookie_header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip() == "devil_token":
            token = value.strip().strip('"')
            if token:
                return token
    return ""


def _token_matches(candidate: str, expected: str) -> bool:
    if not candidate or not expected:
        return False
    return secrets.compare_digest(candidate.strip().lower(), expected.strip().lower())


class LocalAccessGuardMiddleware:
    """Reject non-loopback Host headers on API routes and optionally enforce a local access token."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "/")
        if not _is_protected_path(path):
            await self.app(scope, receive, send)
            return

        raw_host = _header(scope, b"host")
        if not raw_host or _normalize_host(raw_host) not in _allowed_hosts():
            if scope.get("type") == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": "Host not allowed"})
            else:
                await self._json_error(
                    send,
                    403,
                    "Host 头不在本地白名单内，已拒绝潜在 DNS rebinding 请求",
                    "invalid_host",
                )
            return

        if is_token_guard_enabled():
            expected = get_or_create_local_token()
            if not _token_matches(_request_token(scope), expected):
                if scope.get("type") == "websocket":
                    await send({"type": "websocket.close", "code": 1008, "reason": "Invalid local token"})
                else:
                    await self._json_error(
                        send,
                        401,
                        "本地访问令牌缺失或无效：请使用 X-Devil-Token、Authorization: Bearer、token 查询参数或 devil_token Cookie",
                        "invalid_token",
                    )
                return

        await self.app(scope, receive, send)

    @staticmethod
    async def _json_error(send: Any, status: int, detail: str, error: str) -> None:
        body = json.dumps({"detail": detail, "error": error}, ensure_ascii=False).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
