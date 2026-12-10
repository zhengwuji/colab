"""Official Google Colab OAuth 2.0 loopback browser redirect login & live CCU balance fetcher."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from importlib import resources
from typing import Any
from urllib.parse import urljoin

import requests
from colab_cli.auth import PUBLIC_SCOPES
from colab_cli.client import ACCEPT_JSON_HEADER, COLAB_CLIENT_AGENT_HEADER, Prod, TUN_ENDPOINT, XSSI_PREFIX
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

_OAUTH_LOCK = threading.Lock()
_PENDING_SESSIONS: dict[str, dict[str, Any]] = {}
_SESSION_TTL_SEC = 600


def load_oauth_client_config() -> dict[str, Any]:
    override_path = os.path.expanduser("~/.colab-cli-oauth-config.json")
    if os.path.exists(override_path):
        with open(override_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    config_res = resources.files("colab_cli").joinpath("oauth_config.json")
    if config_res.is_file():
        return json.loads(config_res.read_text(encoding="utf-8"))
    raise FileNotFoundError("未找到官方 Google Colab OAuth 客户端配置（请确认已安装 google-colab-cli）")


def _cleanup_expired_sessions() -> None:
    now = time.time()
    expired = [k for k, v in _PENDING_SESSIONS.items() if now - v["created_at"] > _SESSION_TTL_SEC]
    for k in expired:
        _PENDING_SESSIONS.pop(k, None)


def start_browser_oauth(
    redirect_uri: str,
    meta: dict[str, Any],
    login_hint: str = "",
) -> dict[str, str]:
    """
    Create a Google OAuth 2.0 authorization URL with PKCE + loopback redirect URI.
    Uses `prompt="select_account consent"` so the browser opens Google's account chooser directly.
    """
    client_config = load_oauth_client_config()
    flow = InstalledAppFlow.from_client_config(
        client_config,
        scopes=PUBLIC_SCOPES,
        autogenerate_code_verifier=True,
    )
    flow.redirect_uri = redirect_uri

    state = secrets.token_urlsafe(24)
    kwargs: dict[str, Any] = {
        "state": state,
        "access_type": "offline",
        "prompt": "select_account consent",
        "include_granted_scopes": "true",
    }
    if login_hint.strip():
        kwargs["login_hint"] = login_hint.strip()

    auth_url, _ = flow.authorization_url(**kwargs)

    with _OAUTH_LOCK:
        _cleanup_expired_sessions()
        _PENDING_SESSIONS[state] = {
            "state": state,
            "flow": flow,
            "meta": meta,
            "status": "pending",
            "error": "",
            "account": None,
            "created_at": time.time(),
        }

    return {"state": state, "auth_url": auth_url, "redirect_uri": redirect_uri}


def get_oauth_session_status(state: str) -> dict[str, Any]:
    with _OAUTH_LOCK:
        _cleanup_expired_sessions()
        sess = _PENDING_SESSIONS.get(state)
        if not sess:
            return {"status": "not_found", "error": "授权会话已过期或不存在，请重新发起授权"}
        return {
            "status": sess["status"],
            "error": sess["error"],
            "account": sess["account"],
        }


def fetch_userinfo_and_ccu(creds: Credentials) -> dict[str, Any]:
    """Fetch authenticated Google email/name and live Google Colab Compute Units balance."""
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request())

    email = ""
    display_name = ""
    try:
        u_resp = requests.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {creds.token}"},
            timeout=10,
        )
        if u_resp.ok:
            uj = u_resp.json()
            email = str(uj.get("email") or "").strip()
            display_name = str(uj.get("name") or "").strip()
    except Exception:
        pass

    balance = 0.0
    rate_hourly = 0.0
    eligible_gpus: list[str] = []
    tier_label = "Colab"
    ccu_error = ""

    try:
        session = AuthorizedSession(creds)
        env = Prod()
        url = urljoin(env.domain, f"{TUN_ENDPOINT}/ccu-info")
        resp = session.get(
            url,
            params={"authuser": "0"},
            headers={
                ACCEPT_JSON_HEADER["key"]: ACCEPT_JSON_HEADER["value"],
                COLAB_CLIENT_AGENT_HEADER["key"]: COLAB_CLIENT_AGENT_HEADER["value"],
            },
            timeout=12,
        )
        if resp.ok:
            txt = resp.text
            if txt.startswith(XSSI_PREFIX):
                txt = txt[len(XSSI_PREFIX):]
            raw = json.loads(txt)
            balance = round(float(raw.get("currentBalance", 0.0)), 2)
            rate_hourly = round(float(raw.get("consumptionRateHourly", 0.0)), 2)
            eligible_gpus = list(raw.get("eligibleGpus") or [])
            if balance >= 400 or any("A100" in g or "H100" in g or "G4" in g for g in eligible_gpus):
                tier_label = "Pro+" if balance >= 300 else "Pro"
            elif balance > 0:
                tier_label = "Pro"
            else:
                tier_label = "Free"
        else:
            ccu_error = f"HTTP {resp.status_code}"
    except Exception as exc:
        ccu_error = str(exc)

    return {
        "email": email,
        "display_name": display_name,
        "cu_balance": balance,
        "rate_hourly": rate_hourly,
        "eligible_gpus": eligible_gpus,
        "tier_label": tier_label,
        "ccu_error": ccu_error,
    }


def exchange_oauth_callback(state: str, code: str) -> tuple[dict[str, Any], Credentials, dict[str, Any]]:
    """Exchange Google's authorization code for OAuth credentials and fetch live profile + Colab CU balance."""
    with _OAUTH_LOCK:
        sess = _PENDING_SESSIONS.get(state)
    if not sess:
        raise ValueError("授权会话已失效或超时，请回到控制台重新点击「一键授权」")

    flow: InstalledAppFlow = sess["flow"]
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        err_msg = str(exc)
        if "scope" in err_msg.lower():
            err_msg = "未勾选全部所需权限，请在 Google 授权页勾选「全选」后重试"
        with _OAUTH_LOCK:
            sess["status"] = "error"
            sess["error"] = err_msg
        raise ValueError(err_msg) from exc

    creds: Credentials = flow.credentials
    granted = set(creds.scopes or [])
    if granted and "https://www.googleapis.com/auth/colaboratory" not in granted:
        err_msg = "缺少 Google Colaboratory 权限，请重新授权并在权限页勾选全部权限"
        with _OAUTH_LOCK:
            sess["status"] = "error"
            sess["error"] = err_msg
        raise ValueError(err_msg)

    info = fetch_userinfo_and_ccu(creds)
    return sess["meta"], creds, info


def mark_oauth_completed(state: str, account: dict[str, Any]) -> None:
    with _OAUTH_LOCK:
        sess = _PENDING_SESSIONS.get(state)
        if sess:
            sess["status"] = "completed"
            sess["account"] = account
            sess["error"] = ""


def mark_oauth_failed(state: str, error_msg: str) -> None:
    with _OAUTH_LOCK:
        sess = _PENDING_SESSIONS.get(state)
        if sess:
            sess["status"] = "error"
            sess["error"] = error_msg


def sync_live_cu_from_token_json(token_json_str: str) -> dict[str, Any]:
    """Refresh stored OAuth credentials and fetch real-time CU balance from Colab."""
    data = json.loads(token_json_str)
    creds = Credentials.from_authorized_user_info(data, PUBLIC_SCOPES)
    info = fetch_userinfo_and_ccu(creds)
    return {
        "updated_token_json": creds.to_json(),
        **info,
    }
