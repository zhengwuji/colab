"""Pure-local (127.0.0.1 only) HTTP + WebSocket bidirectional reverse-proxy port forwarder to Google Colab runtimes."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import struct
import time
from typing import Any
from urllib.parse import urljoin

import httpx
import websockets

from .database import db_cursor, get_setting
from .security import decrypt_secret

_WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-encoding",
}
_DEFAULT_PROBE_PORTS = [8188, 7860, 8000, 11434]
_PORT_SERVICE_MAP = {
    8188: "ComfyUI",
    7860: "Stable Diffusion WebUI",
    8000: "vLLM / OpenAI API",
    11434: "Ollama",
}
_HTTP_POOL_LIMITS = {"max_connections": 64, "max_keepalive_connections": 16}
_DIAG_GOOGLE_API_URL = "https://colab.research.google.com/"


def _truthy(value: str, default: bool = False) -> bool:
    text = (value or "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def _resolve_runtime_proxy(runtime_id: str) -> tuple[bool, str, str, dict[str, Any] | None]:
    """Read latest runtime row & decrypted Colab proxy token so hourly token rotations stay seamless."""
    with db_cursor() as cur:
        row = cur.execute("SELECT * FROM runtimes WHERE id = ? AND status = 'running'", (runtime_id,)).fetchone()
    if not row:
        return False, "", "", None
    rt = dict(row)
    has_real = bool(rt.get("encrypted_proxy_url") and rt.get("encrypted_proxy_token") and not runtime_id.startswith("rt-"))
    p_url = decrypt_secret(rt["encrypted_proxy_url"]) if has_real else ""
    p_tok = decrypt_secret(rt["encrypted_proxy_token"]) if has_real else ""
    return has_real, p_url, p_tok, rt


def _instance_local_proxy_port(rt: dict[str, Any] | None) -> int:
    """Resolve the local mihomo listener bound to this runtime's region when local-proxy forwarding is enabled."""
    if not rt or not _truthy(get_setting("forward_use_local_proxy", "true"), True):
        return 0
    region = str(rt.get("region_code") or "").strip().upper()
    with db_cursor() as cur:
        row = None
        if region:
            row = cur.execute(
                """
                SELECT local_port FROM proxy_nodes
                WHERE local_port > 0 AND status != 'offline' AND UPPER(country_code) = ?
                ORDER BY CASE WHEN circuit_state = 'closed' THEN 0 ELSE 1 END, health_score DESC, latency_ms ASC
                LIMIT 1
                """,
                (region,),
            ).fetchone()
        if not row:
            row = cur.execute(
                """
                SELECT local_port FROM proxy_nodes
                WHERE local_port > 0 AND status != 'offline'
                ORDER BY CASE WHEN circuit_state = 'closed' THEN 0 ELSE 1 END, health_score DESC, latency_ms ASC
                LIMIT 1
                """
            ).fetchone()
    return int(row["local_port"]) if row and int(row["local_port"] or 0) > 0 else 0


def _service_name(port: int) -> str:
    return _PORT_SERVICE_MAP.get(port, "自定义服务")


def _status_reachable(status_code: int | None) -> bool:
    return status_code is not None and status_code < 500 and status_code not in (502, 503, 504)


def _short_error(exc: BaseException, secret: str = "") -> str:
    text = f"{type(exc).__name__}: {exc}"
    if secret:
        text = text.replace(secret, "***")
    return text[:240]


async def _read_chunked_body(reader: asyncio.StreamReader) -> bytes:
    chunks: list[bytes] = []
    while True:
        size_line = await reader.readline()
        if not size_line:
            break
        size_hex = size_line.split(b";", 1)[0].strip()
        size = int(size_hex, 16)
        if size == 0:
            while True:
                trailer = await reader.readline()
                if trailer in (b"", b"\r\n", b"\n"):
                    break
            break
        chunks.append(await reader.readexactly(size))
        await reader.readexactly(2)
    return b"".join(chunks)


async def _read_ws_frame(reader: asyncio.StreamReader) -> tuple[bool, int, bytes] | None:
    try:
        hdr = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b1, b2 = hdr[0], hdr[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length > 0 else b""
    if masked and payload:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


def _encode_ws_frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
    b1 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    n = len(payload)
    if n < 126:
        header = bytes([b1, n])
    elif n < 65536:
        header = struct.pack("!BBH", b1, 126, n)
    else:
        header = struct.pack("!BBQ", b1, 127, n)
    return header + payload


async def _bridge_websocket(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    ws_url: str,
    proxy_token: str,
    client_key: str,
    subprotocol: str = "",
) -> None:
    accept_val = base64.b64encode(hashlib.sha1((client_key.strip() + _WS_MAGIC_GUID).encode("ascii")).digest()).decode("ascii")
    extra_headers = {"X-Colab-Runtime-Proxy-Token": proxy_token}
    subprotos = [subprotocol.strip()] if subprotocol.strip() else None

    async with websockets.connect(
        ws_url,
        additional_headers=extra_headers,
        subprotocols=subprotos,  # type: ignore[arg-type]
        max_size=None,
        open_timeout=15.0,
    ) as upstream_ws:
        resp_hdr = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_val}\r\n"
        )
        if upstream_ws.subprotocol:
            resp_hdr += f"Sec-WebSocket-Protocol: {upstream_ws.subprotocol}\r\n"
        resp_hdr += "\r\n"
        writer.write(resp_hdr.encode("latin-1"))
        await writer.drain()

        async def _c2u() -> None:
            frag_opcode = 0
            frag_buf: list[bytes] = []
            while True:
                res = await _read_ws_frame(reader)
                if res is None:
                    await upstream_ws.close()
                    break
                fin, opcode, data = res
                if opcode == 0x8:
                    await upstream_ws.close()
                    break
                if opcode == 0x9:
                    writer.write(_encode_ws_frame(0xA, data))
                    await writer.drain()
                    continue
                if opcode == 0xA:
                    continue
                if opcode != 0x0 and not fin:
                    frag_opcode = opcode
                    frag_buf = [data]
                    continue
                if opcode == 0x0:
                    frag_buf.append(data)
                    if not fin:
                        continue
                    data = b"".join(frag_buf)
                    opcode = frag_opcode
                    frag_buf = []
                if opcode == 0x1:
                    await upstream_ws.send(data.decode("utf-8", errors="replace"))
                elif opcode == 0x2:
                    await upstream_ws.send(data)

        async def _u2c() -> None:
            async for msg in upstream_ws:
                if isinstance(msg, str):
                    writer.write(_encode_ws_frame(0x1, msg.encode("utf-8")))
                else:
                    writer.write(_encode_ws_frame(0x2, bytes(msg)))
                await writer.drain()
            writer.write(_encode_ws_frame(0x8, b""))
            await writer.drain()

        t1 = asyncio.create_task(_c2u())
        t2 = asyncio.create_task(_u2c())
        _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def _probe_tcp(port: int, timeout: float = 1.5) -> tuple[bool, float, str]:
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout=timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
        return True, latency_ms, f"本地 mihomo 监听 127.0.0.1:{port} 可连接"
    except (asyncio.TimeoutError, TimeoutError):
        latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
        return False, latency_ms, f"连接 127.0.0.1:{port} 超时"
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
        return False, latency_ms, f"连接 127.0.0.1:{port} 失败：{_short_error(exc)}"


class LocalPortForwarder:
    """Binds strictly to 127.0.0.1:<local_port> — ZERO public exposure, multi-port per runtime, HTTP + WebSocket ready."""

    def __init__(self) -> None:
        self._servers: dict[tuple[str, int], dict[str, Any]] = {}
        self._http_clients: dict[tuple[int, int], tuple[asyncio.AbstractEventLoop, int, httpx.AsyncClient]] = {}

    def _get_http_client(self, proxy_port: int = 0) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        port = int(proxy_port or 0)
        key = (id(loop), port)
        cached = self._http_clients.get(key)
        if cached is not None and cached[0] is loop and not cached[2].is_closed:
            return cached[2]
        proxy_url = f"http://127.0.0.1:{port}" if port > 0 else None
        client = httpx.AsyncClient(
            proxy=proxy_url,
            limits=httpx.Limits(**_HTTP_POOL_LIMITS),
            timeout=httpx.Timeout(60.0, read=120.0),
            follow_redirects=False,
            trust_env=False,
        )
        self._http_clients[key] = (loop, port, client)
        return client

    async def _close_http_clients(self) -> None:
        current_loop = asyncio.get_running_loop()
        entries = list(self._http_clients.values())
        self._http_clients.clear()
        for loop, _, client in entries:
            try:
                if client.is_closed:
                    continue
                if loop is current_loop:
                    await client.aclose()
            except Exception:
                pass

    def list_forwards(self) -> list[dict[str, Any]]:
        return [
            {
                "runtime_id": rt_id,
                "local_port": info["local_port"],
                "remote_port": info["remote_port"],
                "local_url": f"http://127.0.0.1:{info['local_port']}",
                "mode": info["mode"],
                "websocket_ready": True,
            }
            for (rt_id, _remote_port), info in list(self._servers.items())
        ]

    async def start_forward(self, runtime_id: str, local_port: int = 8188, remote_port: int = 8188) -> dict[str, Any]:
        if local_port < 1024 or local_port > 65535 or local_port == 8765:
            raise ValueError("本地转发端口需在 1024~65535 之间且不能与控制台端口 8765 冲突")
        if remote_port < 1 or remote_port > 65535:
            raise ValueError("远端转发端口需在 1~65535 之间")

        has_real, _, _, rt = _resolve_runtime_proxy(runtime_id)
        if rt is None:
            raise KeyError("未找到运行中的目标算力卡")

        key = (runtime_id, int(remote_port))
        if key in self._servers:
            await self.stop_forward(runtime_id, int(remote_port))

        for other_key, info in list(self._servers.items()):
            if info["local_port"] == local_port:
                raise ValueError(
                    f"本地端口 {local_port} 已被 {other_key[0]} 的远端端口 {other_key[1]} 占用，请换一个本地端口（如 {local_port + 1}）"
                )

        async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
                head_text = raw_head.decode("latin-1", errors="ignore")
                req_lines = head_text.split("\r\n")
                if not req_lines:
                    return
                parts = req_lines[0].split(" ")
                method = parts[0] if len(parts) > 0 else "GET"
                path = parts[1] if len(parts) > 1 else "/"

                req_headers: dict[str, str] = {}
                low_headers: dict[str, str] = {}
                content_len = 0
                is_chunked = False
                for line in req_lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        kl = k.strip().lower()
                        val = v.strip()
                        low_headers[kl] = val
                        if kl == "content-length":
                            try:
                                content_len = int(val)
                            except ValueError:
                                content_len = 0
                        elif kl == "transfer-encoding" and "chunked" in val.lower():
                            is_chunked = True
                        if kl not in {"host", "connection", "accept-encoding"}:
                            req_headers[k.strip()] = val

                live_real, p_url, p_tok, latest_rt = _resolve_runtime_proxy(runtime_id)

                if low_headers.get("upgrade", "").lower() == "websocket":
                    ws_key = low_headers.get("sec-websocket-key", "")
                    if live_real and p_url and p_tok and ws_key:
                        ws_base = p_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1).rstrip("/")
                        ws_target = f"{ws_base}/proxy/{remote_port}/{path.lstrip('/')}"
                        await _bridge_websocket(
                            reader,
                            writer,
                            ws_target,
                            p_tok,
                            ws_key,
                            subprotocol=low_headers.get("sec-websocket-protocol", ""),
                        )
                        return
                    if ws_key:
                        accept_val = base64.b64encode(hashlib.sha1((ws_key + _WS_MAGIC_GUID).encode("ascii")).digest()).decode("ascii")
                        writer.write(
                            (
                                "HTTP/1.1 101 Switching Protocols\r\n"
                                "Upgrade: websocket\r\n"
                                "Connection: Upgrade\r\n"
                                f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
                            ).encode("latin-1")
                        )
                        await writer.drain()
                        return

                body = await _read_chunked_body(reader) if is_chunked else (await reader.readexactly(content_len) if content_len > 0 else b"")

                if live_real and p_url and p_tok:
                    target = urljoin(p_url.rstrip("/") + "/", f"proxy/{remote_port}/{path.lstrip('/')}")
                    req_headers["X-Colab-Runtime-Proxy-Token"] = p_tok
                    proxy_port = _instance_local_proxy_port(latest_rt or rt)
                    client = self._get_http_client(proxy_port)
                    async with client.stream(method, target, headers=req_headers, content=body) as resp:
                        status_line = f"HTTP/1.1 {resp.status_code} {resp.reason_phrase or 'OK'}\r\n"
                        hdr_lines = [status_line]
                        for hk, hv in resp.headers.multi_items():
                            if hk.lower() in _HOP_BY_HOP or hk.lower() == "content-length":
                                continue
                            hdr_lines.append(f"{hk}: {hv}\r\n")
                        if "content-length" in {k.lower() for k in resp.headers.keys()}:
                            raw_body = await resp.aread()
                            hdr_lines.append(f"Content-Length: {len(raw_body)}\r\nConnection: close\r\n\r\n")
                            writer.write("".join(hdr_lines).encode("latin-1") + raw_body)
                            await writer.drain()
                        else:
                            hdr_lines.append("Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                            writer.write("".join(hdr_lines).encode("latin-1"))
                            await writer.drain()
                            async for chunk in resp.aiter_bytes():
                                if not chunk:
                                    continue
                                writer.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                                await writer.drain()
                            writer.write(b"0\r\n\r\n")
                            await writer.drain()
                else:
                    disp_rt = latest_rt or rt
                    html = (
                        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                        f"<title>魔鬼colab辅助 · 本地端口直通 :{local_port}</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
                        ".box{max-width:540px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:28px;line-height:1.7}"
                        "code{background:#0f172a;padding:2px 6px;border-radius:6px;color:#38bdf8}</style></head><body><div class='box'>"
                        f"<h2 style='margin-top:0'>🔗 纯本地端口直通已就绪 (127.0.0.1:{local_port})</h2>"
                        f"<p>当前绑定算力卡：<strong>{disp_rt['gpu_tier']}</strong>（账号 <code>{disp_rt['account_alias']}</code> · 远端端口 <code>:{remote_port}</code>）</p>"
                        "<p>已启用 <strong>HTTP 流式代理 + WebSocket (/ws) 双向隧道 + Token 每小时自动热刷新</strong>，严格仅监听本机 <code>127.0.0.1</code>。当该算力卡为真实 Google Colab 实例且云端 ComfyUI/vLLM 已在对应端口启动时，本页会自动透明反代显示远端 WebUI。</p>"
                        "</div></body></html>"
                    ).encode("utf-8")
                    header = (
                        "HTTP/1.1 200 OK\r\n"
                        "Content-Type: text/html; charset=utf-8\r\n"
                        f"Content-Length: {len(html)}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("latin-1")
                    writer.write(header + html)
                    await writer.drain()
            except Exception:
                pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        try:
            server = await asyncio.start_server(_handle_client, host="127.0.0.1", port=local_port)
        except OSError as exc:
            raise ValueError(f"无法监听本地端口 127.0.0.1:{local_port}（可能已被占用）：{exc}") from exc

        mode = "real_colab_proxy" if has_real else "local_preview"
        self._servers[key] = {
            "server": server,
            "runtime_id": runtime_id,
            "local_port": local_port,
            "remote_port": remote_port,
            "mode": mode,
        }
        with db_cursor() as cur:
            cur.execute(
                "UPDATE runtimes SET local_forward_port = ?, remote_forward_port = ? WHERE id = ?",
                (local_port, remote_port, runtime_id),
            )
        return {
            "started": True,
            "runtime_id": runtime_id,
            "local_port": local_port,
            "remote_port": remote_port,
            "local_url": f"http://127.0.0.1:{local_port}",
            "mode": mode,
            "websocket_ready": True,
        }

    async def stop_forward(self, runtime_id: str, remote_port: int | None = None) -> dict[str, Any]:
        keys = [
            key
            for key in list(self._servers.keys())
            if key[0] == runtime_id and (remote_port is None or key[1] == int(remote_port))
        ]
        stopped_ports: list[int] = []
        for key in keys:
            info = self._servers.pop(key, None)
            if not info:
                continue
            stopped_ports.append(key[1])
            srv: asyncio.AbstractServer = info["server"]
            srv.close()
            try:
                await srv.wait_closed()
            except Exception:
                pass

        remaining = [
            info
            for (rt_id, _rp), info in self._servers.items()
            if rt_id == runtime_id
        ]
        if remaining:
            latest = remaining[-1]
            local_port = latest["local_port"]
            remote = latest["remote_port"]
        else:
            local_port = 0
            remote = 0
        with db_cursor() as cur:
            cur.execute(
                "UPDATE runtimes SET local_forward_port = ?, remote_forward_port = ? WHERE id = ?",
                (local_port, remote, runtime_id),
            )
        return {
            "stopped": True,
            "runtime_id": runtime_id,
            "remote_port": remote_port,
            "stopped_ports": stopped_ports,
            "stopped_count": len(stopped_ports),
        }

    async def stop_all(self) -> None:
        stopped_runtime_ids: set[str] = set()
        keys = list(self._servers.keys())
        for key in keys:
            info = self._servers.pop(key, None)
            if not info:
                continue
            stopped_runtime_ids.add(key[0])
            srv: asyncio.AbstractServer = info["server"]
            srv.close()
            try:
                await srv.wait_closed()
            except Exception:
                pass
        if stopped_runtime_ids:
            with db_cursor() as cur:
                for runtime_id in stopped_runtime_ids:
                    cur.execute(
                        "UPDATE runtimes SET local_forward_port = 0, remote_forward_port = 0 WHERE id = ?",
                        (runtime_id,),
                    )
        await self._close_http_clients()

    @staticmethod
    def _preview_port_result(port: int, detail: str) -> dict[str, Any]:
        return {
            "port": port,
            "service": _service_name(port),
            "reachable": False,
            "status_code": None,
            "latency_ms": 0.0,
            "detail": detail,
        }

    async def _probe_one_remote_port(
        self,
        client: httpx.AsyncClient,
        p_url: str,
        p_tok: str,
        port: int,
    ) -> dict[str, Any]:
        service = _service_name(port)
        target = urljoin(p_url.rstrip("/") + "/", f"proxy/{port}/")
        start = time.perf_counter()
        status_code: int | None = None
        try:
            async with client.stream(
                "GET",
                target,
                headers={"X-Colab-Runtime-Proxy-Token": p_tok},
                timeout=httpx.Timeout(5.0, connect=3.0),
            ) as resp:
                status_code = resp.status_code
            latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
            reachable = _status_reachable(status_code)
            if reachable:
                detail = f"HTTP {status_code}，{service} 端口可达"
            else:
                detail = f"HTTP {status_code}，{service} 上游未监听或 Colab 代理网关暂不可用"
            return {
                "port": port,
                "service": service,
                "reachable": reachable,
                "status_code": status_code,
                "latency_ms": latency_ms,
                "detail": detail,
            }
        except httpx.TimeoutException:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
            detail = "探测超时：远端服务未启动、代理链路拥塞或网络受限"
        except Exception as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
            detail = f"探测失败：{_short_error(exc, p_tok)}"
        return {
            "port": port,
            "service": service,
            "reachable": False,
            "status_code": status_code,
            "latency_ms": latency_ms,
            "detail": detail,
        }

    async def probe_runtime_ports(self, runtime_id: str, ports: list[int] | None = None) -> dict[str, Any]:
        """Probe common model-serving ports through the Colab runtime proxy (or report local_preview for demo cards)."""
        if ports is None:
            requested_ports = list(_DEFAULT_PROBE_PORTS)
        else:
            requested_ports = [int(port) for port in ports]
        for port in requested_ports:
            if port < 1 or port > 65535:
                raise ValueError("待探测端口需在 1~65535 之间")

        has_real, p_url, p_tok, rt = _resolve_runtime_proxy(runtime_id)
        if rt is None:
            raise KeyError("未找到运行中的目标算力卡")

        mode = "real_colab_proxy" if (has_real and p_url and p_tok) else "local_preview"
        if mode == "local_preview":
            results = [
                self._preview_port_result(
                    port,
                    "离线演示卡（rt- 前缀或未配置真实 Colab 代理），没有可探测的远端服务端口",
                )
                for port in requested_ports
            ]
            return {
                "runtime_id": runtime_id,
                "mode": mode,
                "reachable": False,
                "proxy_port": 0,
                "ports": results,
                "results": results,
            }

        proxy_port = _instance_local_proxy_port(rt)
        client = self._get_http_client(proxy_port)
        results = list(
            await asyncio.gather(
                *(self._probe_one_remote_port(client, p_url, p_tok, port) for port in requested_ports)
            )
        )
        return {
            "runtime_id": runtime_id,
            "mode": mode,
            "reachable": any(item["reachable"] for item in results),
            "proxy_port": proxy_port,
            "ports": results,
            "results": results,
        }

    async def _probe_http_hop(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 6.0,
    ) -> tuple[bool, int | None, float, str]:
        start = time.perf_counter()
        status_code: int | None = None
        try:
            async with client.stream(
                "GET",
                url,
                headers=headers or {},
                timeout=httpx.Timeout(timeout, connect=min(3.0, timeout)),
            ) as resp:
                status_code = resp.status_code
            latency_ms = round((time.perf_counter() - start) * 1000.0, 1)
            reachable = _status_reachable(status_code)
            detail = f"HTTP {status_code}，目标返回响应" if reachable else f"HTTP {status_code}，目标不可用"
            return reachable, status_code, latency_ms, detail
        except httpx.TimeoutException:
            return False, None, round((time.perf_counter() - start) * 1000.0, 1), "请求超时"
        except Exception as exc:
            return False, None, round((time.perf_counter() - start) * 1000.0, 1), f"请求失败：{_short_error(exc)}"

    async def diagnose_runtime_chain(self, runtime_id: str, remote_port: int = 8188) -> dict[str, Any]:
        """Check local_mihomo -> google_api -> colab_proxy_url -> remote_port hop by hop."""
        if remote_port < 1 or remote_port > 65535:
            raise ValueError("远端端口需在 1~65535 之间")
        has_real, p_url, p_tok, rt = _resolve_runtime_proxy(runtime_id)
        if rt is None:
            raise KeyError("未找到运行中的目标算力卡")

        def _hop(name: str, reachable: bool, latency_ms: float, detail: str, **extra: Any) -> dict[str, Any]:
            return {
                "hop": name,
                "name": name,
                "reachable": reachable,
                "latency_ms": latency_ms,
                "detail": detail,
                **extra,
            }

        local_proxy_enabled = _truthy(get_setting("forward_use_local_proxy", "true"), True)
        proxy_port = _instance_local_proxy_port(rt) if local_proxy_enabled else 0
        hops: list[dict[str, Any]] = []

        if not local_proxy_enabled:
            local_ok = True
            hops.append(
                _hop(
                    "local_mihomo",
                    True,
                    0.0,
                    "forward_use_local_proxy=false，已按设置直连，跳过本地 mihomo 检查",
                    skipped=True,
                )
            )
        elif proxy_port <= 0:
            local_ok = False
            hops.append(_hop("local_mihomo", False, 0.0, "未在 proxy_nodes 中找到带本地端口的可用代理节点"))
        else:
            local_ok, local_latency, local_detail = await _probe_tcp(proxy_port)
            hops.append(_hop("local_mihomo", local_ok, local_latency, local_detail, port=proxy_port))

        if not local_ok:
            for hop_name, detail in (
                ("google_api", "本地 mihomo 不可达，跳过 Google API 探测"),
                ("colab_proxy_url", "本地 mihomo 不可达，跳过 Colab 代理 URL 探测"),
                ("remote_port", "本地 mihomo 不可达，跳过远端端口探测"),
            ):
                hops.append(_hop(hop_name, False, 0.0, detail))
                if hop_name == "remote_port":
                    hops[-1]["port"] = remote_port
            return {
                "runtime_id": runtime_id,
                "remote_port": remote_port,
                "overall_ok": False,
                "hops": hops,
            }

        client = self._get_http_client(proxy_port if local_proxy_enabled else 0)

        google_ok, google_status, google_latency, google_detail = await self._probe_http_hop(
            client, _DIAG_GOOGLE_API_URL, timeout=6.0
        )
        hops.append(
            _hop(
                "google_api",
                google_ok,
                google_latency,
                google_detail,
                status_code=google_status,
                url=_DIAG_GOOGLE_API_URL,
            )
        )

        if not (has_real and p_url and p_tok):
            hops.append(
                _hop(
                    "colab_proxy_url",
                    False,
                    0.0,
                    "离线演示卡或未配置真实 Colab 代理 URL/Token",
                )
            )
            hops.append(
                _hop(
                    "remote_port",
                    False,
                    0.0,
                    "没有真实 Colab 代理，无法探测远端端口",
                    port=remote_port,
                    service=_service_name(remote_port),
                )
            )
            return {
                "runtime_id": runtime_id,
                "remote_port": remote_port,
                "overall_ok": False,
                "hops": hops,
            }

        proxy_url = p_url.rstrip("/") + "/"
        colab_ok, colab_status, colab_latency, colab_detail = await self._probe_http_hop(
            client,
            proxy_url,
            headers={"X-Colab-Runtime-Proxy-Token": p_tok},
            timeout=6.0,
        )
        hops.append(
            _hop(
                "colab_proxy_url",
                colab_ok,
                colab_latency,
                colab_detail,
                status_code=colab_status,
            )
        )

        remote_result = await self._probe_one_remote_port(client, p_url, p_tok, int(remote_port))
        hops.append(
            _hop(
                "remote_port",
                bool(remote_result["reachable"]),
                float(remote_result["latency_ms"]),
                str(remote_result["detail"]),
                port=remote_port,
                service=remote_result["service"],
                status_code=remote_result["status_code"],
            )
        )

        return {
            "runtime_id": runtime_id,
            "remote_port": remote_port,
            "overall_ok": all(bool(hop["reachable"]) for hop in hops),
            "hops": hops,
        }


port_forwarder = LocalPortForwarder()
