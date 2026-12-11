"""Pure-local (127.0.0.1 only) HTTP + WebSocket bidirectional reverse-proxy port forwarder to Google Colab runtimes."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import struct
from typing import Any
from urllib.parse import urljoin

import httpx
import websockets

from .database import db_cursor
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


class LocalPortForwarder:
    """Binds strictly to 127.0.0.1:<local_port> — ZERO public exposure, HTTP streaming & WebSocket ready."""

    def __init__(self) -> None:
        self._servers: dict[str, dict[str, Any]] = {}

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
            for rt_id, info in list(self._servers.items())
        ]

    async def start_forward(self, runtime_id: str, local_port: int = 8188, remote_port: int = 8188) -> dict[str, Any]:
        if local_port < 1024 or local_port > 65535 or local_port == 8765:
            raise ValueError("本地转发端口需在 1024~65535 之间且不能与控制台端口 8765 冲突")

        has_real, _, _, rt = _resolve_runtime_proxy(runtime_id)
        if rt is None:
            raise KeyError("未找到运行中的目标算力卡")

        if runtime_id in self._servers:
            await self.stop_forward(runtime_id)

        for other_id, info in list(self._servers.items()):
            if info["local_port"] == local_port and other_id != runtime_id:
                raise ValueError(f"本地端口 {local_port} 已被另一张卡 ({other_id}) 占用，请换一个本地端口（如 {local_port + 1}）")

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
                    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, read=120.0), follow_redirects=False) as client:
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

        self._servers[runtime_id] = {
            "server": server,
            "local_port": local_port,
            "remote_port": remote_port,
            "mode": "real_colab_proxy" if has_real else "local_preview",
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
            "mode": self._servers[runtime_id]["mode"],
            "websocket_ready": True,
        }

    async def stop_forward(self, runtime_id: str) -> dict[str, Any]:
        info = self._servers.pop(runtime_id, None)
        if info:
            srv: asyncio.AbstractServer = info["server"]
            srv.close()
            try:
                await srv.wait_closed()
            except Exception:
                pass
        with db_cursor() as cur:
            cur.execute(
                "UPDATE runtimes SET local_forward_port = 0, remote_forward_port = 0 WHERE id = ?",
                (runtime_id,),
            )
        return {"stopped": True, "runtime_id": runtime_id}

    async def stop_all(self) -> None:
        for rt_id in list(self._servers.keys()):
            await self.stop_forward(rt_id)


port_forwarder = LocalPortForwarder()
