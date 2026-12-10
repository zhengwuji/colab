"""Pure-local (127.0.0.1 only) HTTP reverse-proxy port forwarder to Google Colab runtime web ports (e.g. ComfyUI :8188)."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urljoin

import httpx

from .database import db_cursor
from .security import decrypt_secret


class LocalPortForwarder:
    """Binds strictly to 127.0.0.1:<local_port> — ZERO public exposure, ZERO third-party tunnels."""

    def __init__(self) -> None:
        self._servers: dict[str, dict[str, Any]] = {}  # runtime_id -> {server, local_port, remote_port}

    def list_forwards(self) -> list[dict[str, Any]]:
        out = []
        for rt_id, info in list(self._servers.items()):
            out.append(
                {
                    "runtime_id": rt_id,
                    "local_port": info["local_port"],
                    "remote_port": info["remote_port"],
                    "local_url": f"http://127.0.0.1:{info['local_port']}",
                    "mode": info["mode"],
                }
            )
        return out

    async def start_forward(self, runtime_id: str, local_port: int = 8188, remote_port: int = 8188) -> dict[str, Any]:
        if local_port < 1024 or local_port > 65535 or local_port == 8765:
            raise ValueError("本地转发端口需在 1024~65535 之间且不能与控制台端口 8765 冲突")

        with db_cursor() as cur:
            row = cur.execute("SELECT * FROM runtimes WHERE id = ? AND status = 'running'", (runtime_id,)).fetchone()
            if not row:
                raise KeyError("未找到运行中的目标算力卡")
            rt = dict(row)

        # Stop previous forward for this runtime if any
        if runtime_id in self._servers:
            await self.stop_forward(runtime_id)

        # Ensure local_port is not already bound by another runtime in our registry
        for other_id, info in list(self._servers.items()):
            if info["local_port"] == local_port and other_id != runtime_id:
                raise ValueError(f"本地端口 {local_port} 已被另一张卡 ({other_id}) 占用，请换一个本地端口（如 {local_port + 1}）")

        has_real = bool(rt.get("encrypted_proxy_url") and rt.get("encrypted_proxy_token") and not runtime_id.startswith("rt-"))
        p_url = decrypt_secret(rt["encrypted_proxy_url"]) if has_real else ""
        p_tok = decrypt_secret(rt["encrypted_proxy_token"]) if has_real else ""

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
                content_len = 0
                for line in req_lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        kl = k.strip().lower()
                        if kl == "content-length":
                            try:
                                content_len = int(v.strip())
                            except ValueError:
                                content_len = 0
                        if kl not in ("host", "connection", "accept-encoding"):
                            req_headers[k.strip()] = v.strip()

                body = await reader.readexactly(content_len) if content_len > 0 else b""

                if has_real and p_url and p_tok:
                    target = urljoin(p_url.rstrip("/") + "/", f"proxy/{remote_port}/{path.lstrip('/')}")
                    req_headers["X-Colab-Runtime-Proxy-Token"] = p_tok
                    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
                        resp = await client.request(method, target, headers=req_headers, content=body)
                    resp_body = resp.content
                    ct = resp.headers.get("content-type", "application/octet-stream")
                    status_line = f"HTTP/1.1 {resp.status_code} OK\r\n"
                    out_headers = (
                        f"Content-Type: {ct}\r\n"
                        f"Content-Length: {len(resp_body)}\r\n"
                        f"Connection: close\r\n\r\n"
                    )
                    writer.write((status_line + out_headers).encode("latin-1") + resp_body)
                    await writer.drain()
                else:
                    html = (
                        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                        f"<title>魔鬼colab辅助 · 本地端口直通 :{local_port}</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
                        ".box{max-width:520px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:28px;line-height:1.7}"
                        "code{background:#0f172a;padding:2px 6px;border-radius:6px;color:#38bdf8}</style></head><body><div class='box'>"
                        f"<h2 style='margin-top:0'>🔗 纯本地端口直通已就绪 (127.0.0.1:{local_port})</h2>"
                        f"<p>当前绑定算力卡：<strong>{rt['gpu_tier']}</strong>（账号 <code>{rt['account_alias']}</code> · 远端端口 <code>:{remote_port}</code>）</p>"
                        "<p>本通道严格仅监听本机 <code>127.0.0.1</code>，不经过任何第三方公网隧道。当该算力卡为真实 Google Colab 实例且云端 ComfyUI/vLLM 已在对应端口启动时，本页会自动透明反代显示远端 WebUI。</p>"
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
