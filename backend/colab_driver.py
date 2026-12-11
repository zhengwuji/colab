"""Dual-mode Colab runtime driver: real Google Colab OAuth API assign, real keep-alive, and real kernel execution."""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

from colab_cli.auth import PUBLIC_SCOPES
from colab_cli.client import ACCEPT_JSON_HEADER, Accelerator, COLAB_CLIENT_AGENT_HEADER, Client, Prod, Shape, TUN_ENDPOINT, Variant
from colab_cli.runtime import ColabRuntime
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

from .config import GPU_TIER_MAP, REGION_MAP
from .database import db_cursor, get_setting, new_id, utc_now_iso
from .security import decrypt_secret, encrypt_secret


@dataclass
class ProbeResult:
    ok: bool
    proxy_failed: bool = False
    rate_limited: bool = False
    allocated_gpu: str = ""
    allocated_vram_gb: float = 0.0
    runtime_id: str = ""
    endpoint_url: str = ""
    proxy_url: str = ""
    proxy_token: str = ""
    token_expires_at: str = ""
    error: str = ""
    latency_ms: int = 120


_SECRET_PAT = re.compile(r"(1//[0-9A-Za-z_-]{16,}|ya29\.[0-9A-Za-z._-]{16,}|AIza[0-9A-Za-z_-]{16,}|(?:token|key|secret)=[^\s&\"']+)", re.IGNORECASE)


def sanitize_error_text(raw: str, max_len: int = 220) -> str:
    cleaned = _SECRET_PAT.sub("[REDACTED]", str(raw or ""))
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def format_probe_error_cn(raw: str) -> str:
    """Translate noisy Google Colab / HTTP / proxy errors into clean Simplified Chinese without tripping false proxy alerts."""
    sanitized = sanitize_error_text(raw, 220)
    if not sanitized:
        return "探测未命中，将按策略继续轮询"
    low = sanitized.lower()
    if "谷歌机房分配显卡等待超时" in sanitized or "暂无空闲" in sanitized or "通道健康" in sanitized:
        return sanitized
    if any(k in low for k in ("proxyerror", "unable to connect to proxy", "socks", "proxy", "connection refused")) and "503" not in low:
        return f"区域代理出口连接失败（{sanitized[:90]}）"
    if "503" in low or "service unavailable" in low or "no backends" in low or "unavailable" in low:
        return "目标机房当前无空闲显卡库存（503，代理通道健康）"
    if "429" in low or "too many" in low or "quota" in low or "usage limit" in low or "exhausted" in low:
        return "触发 Google Colab 临时限流或配额上限（429），已自动冷却切换"
    if "401" in low or "403" in low or "unauthenticated" in low or "invalid_grant" in low:
        return "Google OAuth 凭据已失效或权限不足，请在账号池重新一键授权"
    if "read timed out" in low or "readtimeout" in low or "deadline" in low:
        return "谷歌机房分配显卡等待超时（代理通道健康，不误熔断）"
    return sanitized


def _is_proxy_transport_error(exc: Exception, err_txt: str, has_proxy: bool) -> bool:
    """Strictly separate proxy dial/connect failures from upstream Google HTTP 503/429/ReadTimeout responses."""
    if not has_proxy:
        return False
    low = err_txt.lower()
    exc_name = type(exc).__name__.lower()
    # Explicit HTTP status errors from Colab API mean the tunnel connected fine!
    if any(code in low for code in ("http 503", "503 service unavailable", "429 ", "401 ", "403 ", "400 ", "read timed out", "readtimeout")):
        return False
    if "proxyerror" in exc_name or "proxy" in low or "socks" in low:
        return True
    if ("connecttimeout" in exc_name or "connect timed out" in low or "connection refused" in low or "127.0.0.1" in low) and "colab.research.google.com" not in low:
        return True
    return False


def check_allocation_rejection(
    gpu_priorities: list[str],
    min_vram_gb: float,
    allocated_gpu: str,
    verified_vram_gb: float,
) -> str:
    """Reject allocated runtimes that fall short of min_vram_gb or A100-80G exact capacity requirements."""
    if min_vram_gb > 0 and verified_vram_gb > 0 and verified_vram_gb + 0.5 < min_vram_gb:
        return f"实测显存 {verified_vram_gb:.1f} GB 低于下限 {min_vram_gb:.1f} GB，已安全退回重抢"
    upper_gpu = (allocated_gpu or "").upper()
    wants_only_a100_80 = ("A100-80GB" in gpu_priorities) and ("A100-40GB" not in gpu_priorities)
    if wants_only_a100_80 and "A100" in upper_gpu and verified_vram_gb > 0 and verified_vram_gb < 60.0 and len(gpu_priorities) == 1:
        return f"实测为 A100-40GB（{verified_vram_gb:.1f} GB），未达 80GB 档位要求"
    return ""


def _probe_real_gpu_spec_sync(proxy_url: str, proxy_token: str) -> tuple[str, float] | None:
    """Best-effort fast hardware check on newly assigned Colab runtime to distinguish A100-40G vs 80G."""
    if not proxy_url or not proxy_token:
        return None
    rt = ColabRuntime(proxy_url, proxy_token, session_name="devil-hw-check")
    try:
        out_chunks: list[str] = []
        outputs = rt.execute_code(
            "import subprocess\n"
            "r = subprocess.run('nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits', shell=True, capture_output=True, text=True)\n"
            "print(r.stdout.strip())\n",
            timeout=8.0,
        )
        for o in outputs:
            if o.get("output_type") == "stream":
                txt = o.get("text", "")
                out_chunks.append("".join(txt) if isinstance(txt, list) else str(txt))
        raw = "".join(out_chunks).strip()
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                try:
                    return parts[0], round(float(parts[1]) / 1024.0, 1)
                except ValueError:
                    continue
    except Exception:
        return None
    finally:
        try:
            rt.stop(shutdown_kernel=False)
        except Exception:
            pass
    return None


def build_authorized_session(account_id: str, proxy_port: int | None = None) -> tuple[dict[str, Any], Credentials, AuthorizedSession] | None:
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not row:
        return None
    acc = dict(row)
    enc_tok = acc.get("encrypted_token") or ""
    if not enc_tok:
        return None
    dec = decrypt_secret(enc_tok)
    if not dec.strip().startswith("{"):
        return None

    creds = Credentials.from_authorized_user_info(json.loads(dec), PUBLIC_SCOPES)
    session = AuthorizedSession(creds)
    if proxy_port:
        purl = f"http://127.0.0.1:{proxy_port}"
        session.proxies = {"http": purl, "https": purl}
    if not creds.valid and creds.expired and creds.refresh_token:
        creds.refresh(Request(session=session))
        with db_cursor() as cur:
            cur.execute(
                "UPDATE accounts SET encrypted_token = ?, updated_at = ? WHERE id = ?",
                (encrypt_secret(creds.to_json()), utc_now_iso(), account_id),
            )
    return acc, creds, session


async def probe_colab_gpu(
    account: dict[str, Any],
    target_gpu: str,
    region_code: str,
    proxy_node: dict[str, Any] | None,
    round_num: int,
    high_ram: bool = True,
) -> ProbeResult:
    driver_mode = get_setting("driver_mode", "real_cli")
    if driver_mode == "real_cli":
        return await asyncio.to_thread(_assign_via_oauth_sync, account, target_gpu, proxy_node, high_ram)
    return await _probe_simulation(account, target_gpu, region_code, proxy_node, round_num)


def _assign_via_oauth_sync(
    account: dict[str, Any],
    target_gpu: str,
    proxy_node: dict[str, Any] | None,
    high_ram: bool = True,
) -> ProbeResult:
    t0 = time.perf_counter()
    built = build_authorized_session(account["id"], proxy_port=proxy_node.get("local_port") if proxy_node else None)
    if not built:
        return ProbeResult(ok=False, error=f"账号「{account['alias']}」尚未绑定有效的 Google OAuth 凭据，请先一键授权")

    _, _, session = built
    try:
        tier = GPU_TIER_MAP.get(target_gpu, GPU_TIER_MAP["T4-16GB"])
        variant = getattr(Variant, tier.get("colab_variant", "GPU"), Variant.GPU)
        accel = getattr(Accelerator, tier.get("colab_accel", "T4"), Accelerator.T4)
        use_high = bool(high_ram and tier.get("supports_high_ram", False))
        shape = Shape.HIGH_RAM if use_high else Shape.STANDARD

        client = Client(Prod(), session)
        resp = client.assign(uuid.uuid4(), variant=variant, accelerator=accel, shape=shape)
        lat_ms = int((time.perf_counter() - t0) * 1000)
        endpoint = str(resp.endpoint)
        pinfo = getattr(resp, "runtime_proxy_info", None)
        p_url = str(getattr(pinfo, "url", "") or "")
        p_tok = str(getattr(pinfo, "token", "") or "")
        exp_sec = int(getattr(pinfo, "token_expires_in_seconds", 3600) or 3600)
        exp_iso = (datetime.now(timezone.utc) + timedelta(seconds=exp_sec)).strftime("%Y-%m-%dT%H:%M:%SZ")

        detected_gpu = target_gpu
        verified_vram = float(tier["vram_gb"])
        if target_gpu in {"A100-80GB", "A100-40GB"} and p_url and p_tok:
            spec = _probe_real_gpu_spec_sync(p_url, p_tok)
            if spec:
                hw_name, hw_vram = spec
                if hw_vram > 0:
                    verified_vram = hw_vram
                if "A100" in hw_name.upper():
                    detected_gpu = "A100-80GB" if hw_vram >= 65.0 else "A100-40GB"

        return ProbeResult(
            ok=True,
            allocated_gpu=detected_gpu,
            allocated_vram_gb=verified_vram,
            runtime_id=endpoint,
            endpoint_url=f"http://127.0.0.1:8765/runtime/{endpoint}",
            proxy_url=p_url,
            proxy_token=p_tok,
            token_expires_at=exp_iso,
            latency_ms=lat_ms,
        )
    except Exception as exc:
        lat_ms = int((time.perf_counter() - t0) * 1000)
        err_txt = str(exc)
        low = err_txt.lower()
        is_proxy = _is_proxy_transport_error(exc, err_txt, proxy_node is not None)
        is_rate_limit = any(k in low for k in ("429", "too many", "quota", "usage limit", "exhausted", "cooldown"))
        return ProbeResult(
            ok=False,
            proxy_failed=is_proxy,
            rate_limited=is_rate_limit,
            error=format_probe_error_cn(err_txt),
            latency_ms=lat_ms,
        )


async def _probe_simulation(
    account: dict[str, Any],
    target_gpu: str,
    region_code: str,
    proxy_node: dict[str, Any] | None,
    round_num: int,
) -> ProbeResult:
    delay = random.uniform(0.32, 0.78)
    await asyncio.sleep(delay)

    if proxy_node is not None:
        health = int(proxy_node.get("health_score", 85))
        proxy_fail_prob = 0.04 if health >= 85 else (0.28 if health >= 60 else 0.65)
        if random.random() < proxy_fail_prob:
            return ProbeResult(
                ok=False,
                proxy_failed=True,
                error="官方 Colab API 经由区域代理连接失败",
                latency_ms=int(delay * 1000),
            )

    tier = GPU_TIER_MAP.get(target_gpu, GPU_TIER_MAP["L4-24GB"])
    region = REGION_MAP.get(region_code, {"base_hit_rate": 0.30})
    rarity_factor = {
        "G4-Blackwell-96GB": 0.42,
        "H100-80GB": 0.35,
        "A100-80GB": 0.48,
        "A100-40GB": 0.62,
        "L4-24GB": 0.78,
        "T4-16GB": 0.90,
        "TPU-v6e-1": 0.65,
        "TPU-v5e-1": 0.75,
        "CPU-HighRAM": 0.96,
    }.get(target_gpu, 0.55)
    round_boost = min(0.45, (round_num - 1) * 0.14)
    hit_prob = min(0.94, region["base_hit_rate"] * rarity_factor + round_boost)

    if random.random() < hit_prob:
        rt_id = new_id("rt")
        vram = round(tier["vram_gb"] - (0.4 if tier["vram_gb"] >= 80 else 0.0), 1)
        return ProbeResult(
            ok=True,
            allocated_gpu=target_gpu,
            allocated_vram_gb=vram,
            runtime_id=rt_id,
            endpoint_url=f"http://127.0.0.1:8765/runtime/{rt_id}",
            latency_ms=int((proxy_node.get("latency_ms", 120) if proxy_node else 85) + random.randint(-12, 18)),
        )

    return ProbeResult(
        ok=False,
        proxy_failed=False,
        error=f"区域 {region_code} 当前暂无空闲 {target_gpu} 配额，已立即进入下一轮探测",
        latency_ms=int((proxy_node.get("latency_ms", 120) if proxy_node else 85) + random.randint(-8, 22)),
    )


def send_real_colab_keepalive_sync(runtime_row: dict[str, Any]) -> dict[str, Any]:
    """
    Send a real Google Colab keep-alive HTTP ping + refresh proxy token if near expiration.
    Prevents Google from silently reclaiming an idle runtime after 60-90 minutes.
    """
    rt_id = runtime_row["id"]
    if rt_id.startswith("rt-") or not runtime_row.get("encrypted_proxy_url"):
        return {"real": False, "ok": True}

    built = build_authorized_session(runtime_row["account_id"])
    if not built:
        return {"real": False, "ok": False, "error": "no_oauth"}
    _, _, session = built

    env = Prod()
    ka_url = urljoin(env.domain, f"{TUN_ENDPOINT}/assignments/{rt_id}/keep-alive")
    ok = False
    try:
        resp = session.get(
            ka_url,
            headers={
                ACCEPT_JSON_HEADER["key"]: ACCEPT_JSON_HEADER["value"],
                COLAB_CLIENT_AGENT_HEADER["key"]: COLAB_CLIENT_AGENT_HEADER["value"],
            },
            timeout=10,
        )
        ok = resp.ok or resp.status_code in (200, 204)
    except Exception:
        ok = False

    # Refresh proxy token via list_assignments if expiring within 8 minutes
    need_refresh = False
    exp_str = runtime_row.get("token_expires_at") or ""
    if exp_str:
        try:
            exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00"))
            need_refresh = (exp_dt - datetime.now(timezone.utc)).total_seconds() < 480
        except Exception:
            need_refresh = True
    if need_refresh:
        try:
            client = Client(env, session)
            for item in client.list_assignments():
                if str(item.endpoint) == rt_id and item.runtime_proxy_info:
                    pinfo = item.runtime_proxy_info
                    exp_iso = (
                        datetime.now(timezone.utc) + timedelta(seconds=int(pinfo.token_expires_in_seconds or 3600))
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
                    with db_cursor() as cur:
                        cur.execute(
                            """
                            UPDATE runtimes
                            SET encrypted_proxy_url = ?, encrypted_proxy_token = ?, token_expires_at = ?
                            WHERE id = ?
                            """,
                            (encrypt_secret(pinfo.url), encrypt_secret(pinfo.token), exp_iso, rt_id),
                        )
                    ok = True
                    break
        except Exception:
            pass

    return {"real": True, "ok": ok}


def exec_python_on_real_colab_runtime_sync(runtime_row: dict[str, Any], py_code: str, timeout: float = 35.0) -> str | None:
    """Execute raw Python code directly on a live acquired Google Colab runtime via Jupyter kernel."""
    enc_url = runtime_row.get("encrypted_proxy_url") or ""
    enc_tok = runtime_row.get("encrypted_proxy_token") or ""
    if not enc_url or not enc_tok or runtime_row["id"].startswith("rt-"):
        return None

    p_url = decrypt_secret(enc_url)
    p_tok = decrypt_secret(enc_tok)
    rt = ColabRuntime(p_url, p_tok, session_name=f"devil-py-{runtime_row['id']}")
    chunks: list[str] = []
    try:
        outputs = rt.execute_code(py_code, timeout=timeout)
        for o in outputs:
            otype = o.get("output_type")
            if otype == "stream":
                txt = o.get("text", "")
                chunks.append("".join(txt) if isinstance(txt, list) else str(txt))
            elif otype == "error":
                chunks.append(f"{o.get('ename')}: {o.get('evalue')}\n")
    finally:
        try:
            rt.stop(shutdown_kernel=False)
        except Exception:
            pass
    return "".join(chunks)


def exec_on_real_colab_runtime_sync(runtime_row: dict[str, Any], shell_command: str, timeout: float = 45.0) -> str | None:
    """Execute a real shell command directly on a live acquired Google Colab runtime via Jupyter kernel."""
    py_code = (
        "import subprocess\n"
        f"_r = subprocess.run({shell_command!r}, shell=True, capture_output=True, text=True)\n"
        "if _r.stdout: print(_r.stdout, end='')\n"
        "if _r.stderr: print(_r.stderr, end='')\n"
    )
    return exec_python_on_real_colab_runtime_sync(runtime_row, py_code, timeout=timeout)


def poll_real_nvidia_smi_sync(runtime_row: dict[str, Any]) -> tuple[float, float, float] | None:
    """Return (vram_used_gb, vram_total_gb, gpu_util_pct) from real nvidia-smi on a live Colab GPU."""
    out = exec_on_real_colab_runtime_sync(
        runtime_row,
        "nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits",
        timeout=15.0,
    )
    if not out:
        return None
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            try:
                used_gb = round(float(parts[0]) / 1024.0, 1)
                tot_gb = round(float(parts[1]) / 1024.0, 1)
                util = round(float(parts[2]), 1)
                return used_gb, tot_gb, util
            except ValueError:
                continue
    return None


async def release_colab_runtime(runtime_id: str, account_id: str = "") -> bool:
    """Safely unassign and terminate a Colab runtime (only on explicit manual stop or un-saved race cleanup)."""
    if account_id and not runtime_id.startswith("rt-"):
        try:
            built = await asyncio.to_thread(build_authorized_session, account_id)
            if built:
                _, _, session = built
                client = Client(Prod(), session)
                await asyncio.to_thread(client.unassign, runtime_id)
                return True
        except Exception:
            return False
    await asyncio.sleep(0.05)
    return True


async def release_with_guard(runtime_id: str, account_id: str = "", timeout_sec: float = 15.0) -> bool:
    """Detached-context guarded release so parent task cancellation never leaves a rejected/excess probe orphaned."""
    if not runtime_id:
        return False
    task = asyncio.create_task(release_colab_runtime(runtime_id, account_id=account_id))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout_sec)
    except Exception:
        return False
