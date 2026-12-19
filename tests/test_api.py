"""Automated integration tests for 魔鬼colab辅助 (Devil Colab Assistant)."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

# Isolate test database & backups before importing backend
_TMP_DIR = Path(tempfile.mkdtemp(prefix="devil_colab_test_"))
os.environ["DEVIL_COLAB_DATA_DIR"] = str(_TMP_DIR)
os.environ["DEVIL_COLAB_DB"] = str(_TMP_DIR / "test.db")
os.environ["DEVIL_COLAB_SEED_DEMO"] = "1"

from fastapi.testclient import TestClient  # noqa: E402
from backend.main import app  # noqa: E402


def test_full_platform_workflow(tmp_path: Path):
    with TestClient(app) as client:
        # 1. Health & Overview
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["app"] == "魔鬼colab辅助"

        ov = client.get("/api/overview?range=30d").json()
        assert ov["kpis"]["account_count"] == 5
        assert ov["kpis"]["online_gpu_count"] == 2
        assert ov["kpis"]["min_barrel_ttl_hours"] < ov["kpis"]["theoretical_runway_hours"]
        # Security score must reflect the 1 unacknowledged failed login (< 100)
        assert ov["security"]["unack_failed_logins"] == 1
        assert ov["security"]["score"] < 100

        # Acknowledge failed login -> score rises
        prev_score = ov["security"]["score"]
        ack = client.post("/api/security/acknowledge-logins").json()
        assert ack["security"]["unack_failed_logins"] == 0
        assert ack["security"]["score"] > prev_score

        # 2. CU Converter & Encrypted Backup/Restore
        conv = client.post("/api/tools/cu-convert", json={"cu_amount": 500}).json()
        assert conv["cny"] > 0 and len(conv["hours_by_gpu"]) == 9

        bkp = client.post("/api/backups", json={"note": "pytest快照"}).json()
        assert bkp["filename"].endswith(".enc.json")
        res_bkp = client.post("/api/backups/restore", json={"filename": bkp["filename"]}).json()
        assert res_bkp["restored"] is True

        # 3. Accounts CRUD, Smart Policy & Google OAuth2 Redirect Start/Status
        oauth_st = client.post("/api/accounts/oauth/start", json={"alias": "G1", "preferred_region": "US"})
        assert oauth_st.status_code == 200
        oauth_data = oauth_st.json()
        assert "accounts.google.com" in oauth_data["auth_url"]
        assert "select_account" in oauth_data["auth_url"]
        assert "code_challenge=" in oauth_data["auth_url"]
        assert "/api/accounts/oauth/callback" in oauth_data["redirect_uri"]
        assert client.get(f"/api/accounts/oauth/status/{oauth_data['state']}").json()["status"] == "pending"
        cb_cancel = client.get(f"/api/accounts/oauth/callback?state={oauth_data['state']}&error=access_denied")
        assert cb_cancel.status_code == 200
        assert client.get(f"/api/accounts/oauth/status/{oauth_data['state']}").json()["status"] == "error"

        acc = client.post(
            "/api/accounts",
            json={"alias": "A9", "email": "a9@example.com", "cu_balance": 420.0, "oauth_token": "synthetic-test-token-placeholder"},
        ).json()["account"]
        assert acc["token_encrypted"] is True
        pol = client.post("/api/accounts/policy", json={"policy": "exclude_primary"}).json()
        assert pol["selection_policy"] == "exclude_primary"
        assert client.post(f"/api/accounts/{acc['id']}/sync-cu").json()["synced"] is True
        assert client.delete(f"/api/accounts/{acc['id']}").json()["deleted"] is True

        # 4. Proxy Pool: Import, Preflight, Reset Circuits, Mihomo YAML
        imp = client.post(
            "/api/proxies/subscriptions",
            json={
                "name": "测试订阅",
                "url": "",
                "content": "vless://uuid@se-test.local:443#瑞典-测试-01\ntrojan://pwd@jp-test.local:443#日本-测试-02",
            },
        ).json()
        assert imp["imported_count"] == 2
        pf = client.post("/api/proxies/preflight", json={}).json()
        assert pf["checked"] >= 40
        yaml_cfg = client.get("/api/proxies/mihomo-config").text
        assert "mixed-port: 17890" in yaml_cfg

        # 5. Concurrent Multi-Region GPU Race Engine (all 9 Colab tiers + persistent win alert acknowledgment)
        init_race = client.get("/api/race/state").json()
        assert len(init_race["gpu_tiers"]) == 9
        tier_ids = {g["id"] for g in init_race["gpu_tiers"]}
        assert {"G4-Blackwell-96GB", "H100-80GB", "A100-80GB", "A100-40GB", "L4-24GB", "T4-16GB", "TPU-v6e-1", "TPU-v5e-1", "CPU-HighRAM"} <= tier_ids

        start_r = client.post(
            "/api/race/start",
            json={
                "gpu_priorities": ["L4-24GB", "T4-16GB", "TPU-v6e-1"],
                "regions": ["SE", "US", "JP"],
                "poll_interval_sec": 1,
                "max_rounds": 8,
                "sticky_geo": True,
                "concurrency": 3,
            },
        )
        assert start_r.status_code == 200
        task_id = start_r.json()["task_id"]

        # Wait up to 8s for simulation race to finish
        finished = False
        final_st = {}
        for _ in range(40):
            final_st = client.get("/api/race/state").json()
            if not final_st["running"]:
                finished = True
                break
            time.sleep(0.2)
        assert finished is True
        # When won, unacknowledged_wins should contain task_id until user explicitly acknowledges
        if any(t["id"] == task_id and t["status"] == "won" for t in final_st["tasks"]):
            assert any(t["id"] == task_id for t in final_st["unacknowledged_wins"])
            ack_w = client.post(f"/api/race/tasks/{task_id}/acknowledge")
            assert ack_w.status_code == 200
            after_ack = client.get("/api/race/state").json()
            assert not any(t["id"] == task_id for t in after_ack["unacknowledged_wins"])
        logs = client.get(f"/api/race/tasks/{task_id}/logs").json()["logs"]
        assert len(logs) >= 2

        # 6. Workbench: Terminal, File CRUD, Idle Watchdog, Zero-Downtime Relay
        rts = client.get("/api/runtimes").json()["runtimes"]
        assert len(rts) >= 2
        target_rt = rts[0]["id"]
        term = client.post(f"/api/runtimes/{target_rt}/terminal", json={"command": "nvidia-smi"}).json()
        assert "NVIDIA-SMI" in term["output"]

        assert client.post(f"/api/runtimes/{target_rt}/files", json={"path": "/workspace/test.txt", "content": "hello"}).json()["saved"] is True
        files = client.get(f"/api/runtimes/{target_rt}/files").json()["files"]
        assert any(f["path"] == "/workspace/test.txt" for f in files)
        assert client.delete(f"/api/runtimes/{target_rt}/files?path=/workspace/test.txt").json()["deleted"] is True

        relay = client.post(f"/api/runtimes/{target_rt}/relay", json={}).json()
        assert relay["relayed"] is True

        # 7. Recipes VRAM Calculator, Co-host Deploy, OpenAI Gateway, Arena & Benchmark
        vram = client.post("/api/recipes/vram-calc", json={"params_b": 32, "quantization": "FP8", "context_k": 32}).json()
        assert vram["total_vram_gb"] > 30

        chat = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "你好"}]}).json()
        assert chat["choices"][0]["message"]["content"]

        vid = client.post("/v1/videos/generations", json={"prompt": "霓虹城市夜景", "duration_sec": 5}).json()
        assert vid["status"] == "succeeded"

        arena = client.post("/api/gateway/arena", json={"prompt": "对比测试"}).json()
        assert arena["left"]["choices"] and arena["right"]["choices"]

        models = client.get("/api/models").json()["models"]
        assert len(models) >= 1
        bench = client.post(f"/api/models/{models[0]['id']}/benchmark", json={"concurrency": 4, "prompt_tokens": 256}).json()
        assert bench["aggregate_tps"] > 0

        # 8. Ledger, CSV Export, Search, Settings & Webhook
        ledger = client.get("/api/ledger").json()
        assert ledger["summary"]["total_saved_cny"] > 0
        csv_resp = client.get("/api/ledger/export?fmt=csv")
        assert csv_resp.status_code == 200 and "UTC日期" in csv_resp.text

        search = client.get("/api/search?q=Qwen").json()
        assert len(search["results"]) >= 1

        wh = client.post("/api/settings/test-webhook", json={"provider": "feishu", "url": ""}).json()
        assert wh["ok"] is True

        # 9. Notebook (.ipynb) Import from local path, #@param Edit, Recipe Export, and Cell Runner
        import json as _json
        sample_nb = tmp_path / "sample_comfy_colab.ipynb"
        sample_nb.write_text(
            _json.dumps(
                {
                    "nbformat": 4,
                    "nbformat_minor": 5,
                    "metadata": {},
                    "cells": [
                        {
                            "cell_type": "code",
                            "metadata": {},
                            "source": [
                                "#@title 启动服务配置\n",
                                "PORT = 8188 #@param {type:'integer'}\n",
                                "MODEL_NAME = 'flux-dev' #@param {type:'string'}\n",
                                "print('PORT=', PORT, 'MODEL=', MODEL_NAME)\n",
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        imp_nb = client.post("/api/notebooks/import-path", json={"file_path": str(sample_nb)})
        assert imp_nb.status_code == 200
        nb_obj = imp_nb.json()["notebook"]
        assert nb_obj["code_cell_count"] == 1
        assert nb_obj["param_count"] == 2
        assert nb_obj["detected_port"] == 8188
        patch_res = client.patch(
            f"/api/notebooks/{nb_obj['id']}/params",
            json={"updates": [{"cell_index": 0, "name": "PORT", "value": 8189}]},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["changed_count"] == 1
        assert client.post(f"/api/notebooks/{nb_obj['id']}/to-recipe").status_code == 200
        assert client.delete(f"/api/notebooks/{nb_obj['id']}").json()["deleted"] is True

        # 10. Real-Time Local Python Notebook Cell Streaming + /llms.txt + /api/ai-manifest + MCP tools
        mini_nb = {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {},
            "cells": [
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": ["#@title 实时输出测试单元\n", "MSG = 'hello-live-stream' #@param {type:'string'}\n", "print('LINE1:', MSG)\n", "print('LINE2: OK')\n"],
                }
            ],
        }
        up = client.post(
            "/api/notebooks/import-upload",
            files={"file": ("stream_test.ipynb", _json.dumps(mini_nb).encode("utf-8"), "application/x-ipynb+json")},
        )
        assert up.status_code == 200
        mini_id = up.json()["notebook"]["id"]
        run_r = client.post(f"/api/notebooks/{mini_id}/run", json={"cell_indices": [0], "exec_mode": "local_python"})
        assert run_r.status_code == 200
        for _ in range(30):
            st = client.get(f"/api/notebooks/{mini_id}/run-state").json()
            if not st["running"] and st["cells"].get("0", {}).get("status") == "completed":
                break
            time.sleep(0.15)
        st = client.get(f"/api/notebooks/{mini_id}/run-state").json()
        assert st["cells"]["0"]["status"] == "completed"
        assert "LINE1: hello-live-stream" in st["cells"]["0"]["output"]
        assert "LINE2: OK" in st["cells"]["0"]["output"]
        assert client.delete(f"/api/notebooks/{mini_id}").json()["deleted"] is True

        llms = client.get("/llms.txt")
        assert llms.status_code == 200 and "魔鬼colab辅助" in llms.text
        manifest = client.get("/api/ai-manifest").json()
        assert "devil-colab" in manifest["mcp_config"]["mcpServers"]
        assert Path(manifest["app_dir"]).resolve() == Path(__file__).resolve().parent.parent
        assert manifest["app_dir"] in manifest["ai_prompt"]
        assert Path(manifest["pointer_file"]).exists()

        from backend.mcp_server import mcp as _mcp
        assert len(_mcp._tool_manager.list_tools()) >= 14

        # 11. P0+P1 Upgrades: Local Port Forwarder, Managed mihomo Kernel, Cloud Sync, Desktop Notify, Multi-Win Race
        rts_now = client.get("/api/runtimes").json()["runtimes"]
        assert len(rts_now) >= 1
        fwd_rt_id = rts_now[0]["id"]
        fwd_start = client.post(f"/api/runtimes/{fwd_rt_id}/forward", json={"local_port": 18188, "remote_port": 8188})
        assert fwd_start.status_code == 200
        assert fwd_start.json()["local_url"] == "http://127.0.0.1:18188"
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:18188/", timeout=5) as fresp:
            assert fresp.status == 200
            body_html = fresp.read().decode("utf-8", errors="ignore")
            assert "127.0.0.1:18188" in body_html
        fwd_stop = client.delete(f"/api/runtimes/{fwd_rt_id}/forward")
        assert fwd_stop.status_code == 200 and fwd_stop.json()["stopped"] is True

        k_st = client.get("/api/proxies/kernel/status").json()
        assert "binary_found" in k_st and "expected_bin_dir" in k_st
        k_start = client.post("/api/proxies/kernel/start").json()
        assert "config_path" in k_start
        k_stop = client.post("/api/proxies/kernel/stop").json()
        assert k_stop["ok"] is True

        sync_cloud = client.post("/api/runtimes/sync-cloud").json()
        assert "restored_total" in sync_cloud and "calibrated_total" in sync_cloud

        dn = client.post("/api/settings/test-desktop-notify").json()
        assert "ok" in dn

        # Multi-win race (target_win_count=2) in simulation mode
        client.patch("/api/settings", json={"updates": {"driver_mode": "simulation", "desktop_notify_enabled": "false"}})
        mw_start = client.post(
            "/api/race/start",
            json={
                "gpu_priorities": ["T4-16GB", "L4-24GB"],
                "regions": ["SE", "US", "JP"],
                "poll_interval_sec": 1,
                "max_rounds": 10,
                "concurrency": 3,
                "target_win_count": 2,
                "high_ram": True,
            },
        )
        assert mw_start.status_code == 200
        mw_tid = mw_start.json()["task_id"]
        mw_done = False
        for _ in range(25):
            st_mw = client.get("/api/race/state").json()
            if not st_mw["running"]:
                mw_done = True
                break
            time.sleep(0.35)
        assert mw_done, "Multi-win simulation race did not finish in time"
        mw_task = next(t for t in st_mw["tasks"] if t["id"] == mw_tid)
        assert mw_task["target_win_count"] == 2
        assert mw_task["won_count"] >= 1
        assert mw_task["status"] == "won"

        # 12. Colab-Fleet Adopted Features: CU Batches, Presets, VRAM Check, Error Separation, Workbench cd/templates, Proxy HTML Guard
        from backend.colab_driver import _is_proxy_transport_error, check_allocation_rejection, format_probe_error_cn
        from backend.cu_batches import deduct_cu_fifo
        from backend.notebook_manager import _extract_jupyter_images, _merge_carriage_returns

        assert _is_proxy_transport_error(Exception("503 Service Unavailable"), "HTTP 503 Service Unavailable", has_proxy=True) is False
        assert _is_proxy_transport_error(Exception("ProxyError: Cannot connect to proxy"), "Unable to connect to proxy 127.0.0.1", has_proxy=True) is True
        assert "503" in format_probe_error_cn("HTTP 503 Service Unavailable")
        assert "A100-40GB" in check_allocation_rejection(["A100-80GB"], 0.0, "A100-40GB", 40.0)
        assert "低于下限" in check_allocation_rejection(["L4-24GB"], 40.0, "L4-24GB", 24.0)
        assert check_allocation_rejection(["A100-80GB", "L4-24GB"], 24.0, "L4-24GB", 24.0) == ""

        # Rich outputs: \r progress overwrite & image/png extraction
        merged_cr = _merge_carriage_returns("Downloading\n10%", "\r50%\r100%\nDone")
        assert "10%" not in merged_cr and "100%" in merged_cr and "Done" in merged_cr
        imgs = _extract_jupyter_images({"output_type": "display_data", "data": {"image/png": "iVBORw0KGgo="}})
        assert len(imgs) == 1 and imgs[0].startswith("data:image/png;base64,")

        # CU Batches (90-day + 14-day expiring warning + FIFO deduction)
        acc_id = client.get("/api/accounts").json()["accounts"][0]["id"]
        b1 = client.post(f"/api/accounts/{acc_id}/cu-batches", json={"granted_cu": 50.0, "expires_days": 5, "note": "临期5天测试包"})
        assert b1.status_code == 200 and b1.json()["expiring_soon_cu"] >= 50.0
        b2 = client.post(f"/api/accounts/{acc_id}/cu-batches", json={"granted_cu": 100.0, "expires_days": 90, "note": "90天主力包"})
        assert b2.status_code == 200 and b2.json()["active_total_cu"] >= 150.0
        ov_soon = client.get("/api/overview").json()
        assert ov_soon["kpis"]["expiring_soon_cu"] >= 50.0
        deducted = deduct_cu_fifo(acc_id, 60.0)
        assert deducted == 60.0
        after_b = client.get(f"/api/accounts/{acc_id}/cu-batches").json()
        assert after_b["batches"][0]["remaining_cu"] == 0.0
        assert after_b["batches"][1]["remaining_cu"] == 90.0

        # Racer Presets CRUD + duplicate guard
        p_create = client.post(
            "/api/race/presets",
            json={"name": "测试旗舰96G", "gpu_priorities": ["G4-Blackwell-96GB"], "min_vram_gb": 80.0, "regions": ["SE", "US"]},
        )
        assert p_create.status_code == 200 and p_create.json()["preset"]["min_vram_gb"] == 80.0
        assert client.post("/api/race/presets", json={"name": "测试旗舰96G", "gpu_priorities": ["L4-24GB"]}).status_code == 409
        pid = p_create.json()["preset"]["id"]
        assert client.delete(f"/api/race/presets/{pid}").json()["deleted"] is True

        # Workbench persistent cd + 8 ops templates + file read + path traversal rejection + outputs ZIP
        tpls = client.get("/api/runtimes/ops-templates").json()["templates"]
        assert len(tpls) == 8
        cd_res = client.post(f"/api/runtimes/{fwd_rt_id}/terminal", json={"command": "cd /workspace/sub", "language": "bash"}).json()
        assert cd_res["cwd"] == "/workspace/sub"
        pwd_res = client.post(f"/api/runtimes/{fwd_rt_id}/terminal", json={"command": "pwd", "language": "bash"}).json()
        assert pwd_res["output"] == "/workspace/sub"
        client.post(f"/api/runtimes/{fwd_rt_id}/files", json={"path": "/workspace/note.txt", "content": "ok-data", "is_dir": False})
        fread = client.post(f"/api/runtimes/{fwd_rt_id}/files/read", json={"path": "/workspace/note.txt"})
        assert fread.status_code == 200 and fread.json()["content"] == "ok-data"
        escape_try = client.post(f"/api/runtimes/{fwd_rt_id}/files/read", json={"path": "../../etc/passwd"})
        assert escape_try.status_code == 400
        outs = client.get(f"/api/runtimes/{fwd_rt_id}/outputs")
        assert outs.status_code == 200 and len(outs.json()["items"]) >= 1
        zres = client.post(f"/api/runtimes/{fwd_rt_id}/outputs/zip", json={"output_dir": "/workspace", "paths": []})
        assert zres.status_code == 200 and zres.json()["packed"] is True
        dl_zip = client.get(zres.json()["download_url"])
        assert dl_zip.status_code == 200 and dl_zip.content[:2] == b"PK"

        # WebSocket port forwarding handshake check + MCP aligned tool count >= 18
        fwd_ws = client.post(f"/api/runtimes/{fwd_rt_id}/forward", json={"local_port": 18189, "remote_port": 8188})
        assert fwd_ws.status_code == 200 and fwd_ws.json()["websocket_ready"] is True
        import socket as _sock
        with _sock.create_connection(("127.0.0.1", 18189), timeout=3) as ws_conn:
            ws_conn.sendall(
                b"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:18189\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            ws_resp = ws_conn.recv(1024).decode("latin-1", errors="ignore")
            assert "101 Switching Protocols" in ws_resp and "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in ws_resp
        client.delete(f"/api/runtimes/{fwd_rt_id}/forward")
        assert len(_mcp._tool_manager.list_tools()) >= 18

        # Proxy HTML firewall detection + Sing-box/hy2 parser diagnostics
        html_sub = client.post("/api/proxies/subscriptions", json={"name": "CF网页测试", "content": "<!DOCTYPE html><html>Just a moment...</html>"})
        assert html_sub.status_code == 400
        json_sub = client.post(
            "/api/proxies/subscriptions",
            json={"name": "SingBox测试", "content": _json.dumps({"outbounds": [{"type": "direct", "tag": "direct"}, {"type": "hysteria2", "tag": "JP-Tokyo-01", "server": "1.2.3.4", "server_port": 443}]})},
        )
        assert json_sub.status_code == 200 and json_sub.json()["imported_count"] == 1


# ---------------------------------------------------------------------------
# Wave 2 regression tests: gateway auth, multi-port forwarding, notebook
# presets + serial queue, env snapshots, account health matrix, local access
# guard (Host + token), backup prune and manual alert check.
# ---------------------------------------------------------------------------

from backend.database import db_cursor  # noqa: E402


def _first_running_runtime(client: TestClient) -> str:
    runtimes = client.get("/api/runtimes").json().get("runtimes", [])
    assert runtimes, "demo seed 需要至少一个运行中的 runtime"
    return runtimes[0]["id"]


def _free_local_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_unified_gateway_api_key_auth_and_sse():
    with TestClient(app) as client:
        models = client.get("/api/models").json()["models"]
        assert any(m.get("category") == "chat" and m.get("status") == "running" for m in models)

        create = client.post(
            "/api/gateway/keys",
            json={"name": "pytest-gateway-key", "rate_limit_rpm": 120, "monthly_quota_tokens": 500000},
        )
        assert create.status_code == 200
        key_obj = create.json()["key"]
        key_id, key_secret = key_obj["id"], key_obj["api_key"]
        assert key_secret.startswith("sk-devil-colab-")
        hdr = {"Authorization": f"Bearer {key_secret}"}
        body_payload = {"messages": [{"role": "user", "content": "hi"}]}

        try:
            assert client.patch("/api/settings", json={"updates": {"gateway_require_api_key": "true"}}).status_code == 200

            # 1) missing key -> 401, wrong key -> 401
            assert client.post("/v1/chat/completions", json=body_payload).status_code == 401
            wrong = client.post(
                "/v1/chat/completions",
                json=body_payload,
                headers={"Authorization": "Bearer sk-devil-colab-wrong-key"},
            )
            assert wrong.status_code == 401
            # gateway auth never blocks the health endpoint
            assert client.get("/api/health").status_code == 200
            assert client.get("/v1/models", headers=hdr).status_code == 200

            # 2) disabled key -> 403
            with db_cursor() as cur:
                cur.execute("UPDATE gateway_keys SET enabled = 0 WHERE id = ?", (key_id,))
            r = client.post("/v1/chat/completions", json=body_payload, headers=hdr)
            assert r.status_code == 403
            with db_cursor() as cur:
                cur.execute("UPDATE gateway_keys SET enabled = 1 WHERE id = ?", (key_id,))

            # 3) monthly quota exhausted -> 429
            with db_cursor() as cur:
                cur.execute("UPDATE gateway_keys SET used_tokens = monthly_quota_tokens WHERE id = ?", (key_id,))
            r = client.post("/v1/chat/completions", json=body_payload, headers=hdr)
            assert r.status_code == 429
            with db_cursor() as cur:
                cur.execute("UPDATE gateway_keys SET used_tokens = 0 WHERE id = ?", (key_id,))

            # 4) SSE streaming (demo runtime falls back to local_fallback with data: [DONE])
            with client.stream(
                "POST",
                "/v1/chat/completions",
                headers={**hdr, "Content-Type": "application/json"},
                json={"messages": [{"role": "user", "content": "hello gateway"}], "stream": True},
            ) as resp:
                assert resp.status_code == 200
                assert resp.headers.get("x-devil-gateway-mode") == "local_fallback"
                assert "text/event-stream" in resp.headers.get("content-type", "")
                sse_body = "".join(resp.iter_text())
            assert "chat.completion.chunk" in sse_body
            assert "data: [DONE]" in sse_body

            # 5) RPM limit -> 429 inside the 60s sliding window
            rpm_key = client.post(
                "/api/gateway/keys",
                json={"name": "pytest-rpm-key", "rate_limit_rpm": 2, "monthly_quota_tokens": 500000},
            ).json()["key"]
            rpm_hdr = {"Authorization": f"Bearer {rpm_key['api_key']}"}
            assert client.get("/v1/models", headers=rpm_hdr).status_code == 200
            assert client.get("/v1/models", headers=rpm_hdr).status_code == 200
            assert client.get("/v1/models", headers=rpm_hdr).status_code == 429
            client.delete(f"/api/gateway/keys/{rpm_key['id']}")
        finally:
            client.patch("/api/settings", json={"updates": {"gateway_require_api_key": "false"}})
            client.delete(f"/api/gateway/keys/{key_id}")

        # With auth off again, requests without any key still work
        assert client.post("/v1/chat/completions", json=body_payload).status_code == 200


def test_multi_port_forward_and_diagnostics():
    with TestClient(app) as client:
        rt_id = _first_running_runtime(client)
        p1, p2 = _free_local_port(), _free_local_port()
        try:
            r1 = client.post(f"/api/runtimes/{rt_id}/forward", json={"local_port": p1, "remote_port": 8188})
            r2 = client.post(f"/api/runtimes/{rt_id}/forward", json={"local_port": p2, "remote_port": 8189})
            assert r1.status_code == 200, r1.text
            assert r2.status_code == 200, r2.text

            forwards = client.get("/api/runtimes/forwards").json()["forwards"]
            mine = [f for f in forwards if f["runtime_id"] == rt_id]
            by_remote = {int(f["remote_port"]): f for f in mine}
            assert 8188 in by_remote and 8189 in by_remote
            for f in (by_remote[8188], by_remote[8189]):
                for field in ("runtime_id", "local_port", "remote_port", "local_url", "mode", "websocket_ready"):
                    assert field in f, f"forwards 缺字段 {field}"
                assert str(f["local_url"]).startswith("http://127.0.0.1:")
                assert f["websocket_ready"] is True
            assert by_remote[8188]["local_port"] == p1 and by_remote[8189]["local_port"] == p2

            # stop only one remote port; the other forward must stay alive
            stopped = client.delete(f"/api/runtimes/{rt_id}/forward", params={"remote_port": 8188})
            assert stopped.status_code == 200, stopped.text
            sj = stopped.json()
            assert sj["stopped"] is True and int(sj["remote_port"]) == 8188
            remaining = [f for f in client.get("/api/runtimes/forwards").json()["forwards"] if f["runtime_id"] == rt_id]
            remaining_remotes = {int(f["remote_port"]) for f in remaining}
            assert 8188 not in remaining_remotes and 8189 in remaining_remotes

            # probe-ports (demo runtime -> local_preview with per-port results)
            probe = client.get(f"/api/runtimes/{rt_id}/probe-ports", params={"ports": "8188,8189"})
            assert probe.status_code == 200, probe.text
            pj = probe.json()
            assert pj["runtime_id"] == rt_id
            assert pj["mode"] in {"local_preview", "real_colab_proxy"}
            assert [int(item["port"]) for item in pj["ports"]] == [8188, 8189]
            assert len(pj["results"]) == 2
            assert client.get(f"/api/runtimes/{rt_id}/probe-ports", params={"ports": "0,99999"}).status_code == 400
            assert client.get("/api/runtimes/no-such-runtime/probe-ports").status_code == 404

            # diagnose chain (4 hops reported; demo cards short-circuit before any network probe)
            diag = client.get(f"/api/runtimes/{rt_id}/diagnose", params={"remote_port": 8188})
            assert diag.status_code == 200, diag.text
            dj = diag.json()
            assert dj["runtime_id"] == rt_id and int(dj["remote_port"]) == 8188
            assert isinstance(dj["hops"], list) and len(dj["hops"]) == 4
            assert [h["hop"] for h in dj["hops"]] == ["local_mihomo", "google_api", "colab_proxy_url", "remote_port"]
            assert isinstance(dj["overall_ok"], bool)
        finally:
            # legacy no-arg stop-all behavior still works
            client.delete(f"/api/runtimes/{rt_id}/forward")
        left = [f for f in client.get("/api/runtimes/forwards").json()["forwards"] if f["runtime_id"] == rt_id]
        assert left == []


def test_notebook_presets_and_serial_queue():
    import json as _json

    with TestClient(app) as client:
        rt_id = _first_running_runtime(client)
        nb = {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {},
            "cells": [
                {
                    "cell_type": "code",
                    "metadata": {},
                    "source": [
                        "#@title pytest 预设队列\n",
                        "MSG = 'base-value' #@param {type:'string'}\n",
                        "print('MSG=', MSG)\n",
                    ],
                }
            ],
        }
        up = client.post(
            "/api/notebooks/import-upload",
            files={"file": ("preset_queue_test.ipynb", _json.dumps(nb).encode("utf-8"), "application/x-ipynb+json")},
        )
        assert up.status_code == 200
        nb_id = up.json()["notebook"]["id"]
        preset_id = ""
        job_id = ""
        try:
            # create preset
            pr = client.post(
                f"/api/notebooks/{nb_id}/presets",
                json={"name": "高清预设", "description": "pytest", "params": {"MSG": "preset-value-42"}},
            )
            assert pr.status_code == 200, pr.text
            preset_id = pr.json()["preset"]["id"]
            # list
            lst = client.get(f"/api/notebooks/{nb_id}/presets").json()
            assert any(p["id"] == preset_id for p in lst["presets"]) and lst["total"] >= 1
            # update in place
            pr2 = client.post(
                f"/api/notebooks/{nb_id}/presets",
                json={"preset_id": preset_id, "name": "高清预设v2", "description": "pytest-2", "params": {"MSG": "preset-value-77"}},
            )
            assert pr2.status_code == 200 and pr2.json()["preset"]["name"] == "高清预设v2"
            # apply to managed copy
            ap = client.post(f"/api/notebooks/{nb_id}/presets/{preset_id}/apply")
            assert ap.status_code == 200, ap.text
            aj = ap.json()
            assert aj["applied"] is True and "MSG" in aj["applied_params"]
            detail = client.get(f"/api/notebooks/{nb_id}").json()["notebook"]
            params = [p for cell in detail["cells"] for p in (cell.get("params") or [])]
            msg_param = next(p for p in params if p["name"] == "MSG")
            assert str(msg_param.get("value")) == "preset-value-77"

            # serial queue with 2 steps on a demo runtime (auto_stop_runtime stays False)
            q = client.post(
                "/api/notebooks/queue",
                json={
                    "runtime_id": rt_id,
                    "items": [
                        {"notebook_id": nb_id, "preset_id": preset_id, "name": "step-1"},
                        {"notebook_id": nb_id, "name": "step-2"},
                    ],
                    "auto_zip_outputs": False,
                    "notify_on_step": False,
                },
            )
            assert q.status_code == 200, q.text
            job = q.json().get("job") or q.json()
            job_id = job["id"]
            final = None
            for _ in range(120):
                state = client.get("/api/notebooks/queue").json()["queue"]
                final = next((j for j in state["jobs"] if j["id"] == job_id), None)
                if final and final["status"] not in {"queued", "running"}:
                    break
                time.sleep(0.25)
            assert final is not None and final["status"] == "completed", final
            results = final["results"]
            assert [r["index"] for r in results] == [0, 1]
            assert all(r["status"] == "completed" for r in results)
            assert results[0].get("preset_applied") is True
            assert results[0].get("exec_mode") == "dry_run"
            assert results[1].get("exec_mode") == "dry_run"
            # 保活铁律：队列结束后算力卡仍在运行
            rts = client.get("/api/runtimes").json()["runtimes"]
            assert any(rt["id"] == rt_id and rt["status"] == "running" for rt in rts)

            # delete preset (and 404 on repeat)
            dele = client.delete(f"/api/notebooks/presets/{preset_id}")
            assert dele.status_code == 200 and dele.json()["deleted"] is True
            assert client.delete(f"/api/notebooks/presets/{preset_id}").status_code == 404
        finally:
            if preset_id:
                client.delete(f"/api/notebooks/presets/{preset_id}")
            if job_id:
                client.delete(f"/api/notebooks/queue/{job_id}")
            client.delete(f"/api/notebooks/{nb_id}")


def test_env_snapshot_lifecycle():
    with TestClient(app) as client:
        rt_id = _first_running_runtime(client)
        client.post(
            f"/api/runtimes/{rt_id}/files",
            json={"path": "/workspace/snapshot_me.txt", "content": "snapshot-data", "is_dir": False},
        )
        snap = client.post(f"/api/runtimes/{rt_id}/env-snapshots", json={"name": "pytest 环境快照"})
        assert snap.status_code == 200, snap.text
        sj = snap.json()
        snap_id = (sj.get("snapshot") or sj)["id"]
        assert (sj.get("snapshot") or sj)["file_exists"] is True

        listed = client.get("/api/env-snapshots")
        assert listed.status_code == 200
        assert any(s["id"] == snap_id for s in listed.json()["snapshots"])

        restore = client.post(f"/api/env-snapshots/{snap_id}/restore", json={"target_runtime_id": rt_id})
        assert restore.status_code == 200, restore.text
        rj = restore.json()
        assert rj["restored"] is True and rj["files_restored"] >= 1

        dl = client.get(f"/api/env-snapshots/{snap_id}/download")
        assert dl.status_code == 200 and dl.content[:2] == b"PK"

        dele = client.delete(f"/api/env-snapshots/{snap_id}")
        assert dele.status_code == 200 and dele.json()["deleted"] is True
        assert all(s["id"] != snap_id for s in client.get("/api/env-snapshots").json()["snapshots"])
        assert client.get(f"/api/env-snapshots/{snap_id}/download").status_code == 404


def test_account_health_matrix_and_heatmap():
    with TestClient(app) as client:
        r = client.get("/api/accounts/health-matrix")
        assert r.status_code == 200
        data = r.json()
        accounts = data["accounts"]
        assert isinstance(accounts, list) and len(accounts) >= 1
        for acc in accounts:
            assert "health_score" in acc and "risk_level" in acc
            assert acc["risk_level"] in {"healthy", "warn", "critical", "unknown"}
        hm = data["heatmap"]
        assert hm["hours"] == list(range(24)) and len(hm["hours_utc"]) == 24
        assert len(hm["regions"]) >= 1
        assert len(hm["matrix"]) == 24
        assert all(len(row) == len(hm["regions"]) for row in hm["matrix"])
        assert len(hm["cells"]) == 24 * len(hm["regions"])
        assert isinstance(hm["top5"], list) and len(hm["top5"]) <= 5
        for region in hm["regions"]:
            assert len(hm["rates_by_region"][region]) == 24
        summary = data["summary"]
        assert summary["total_accounts"] == len(accounts)
        assert summary["risk_counts"] == data["risk_counts"]
        assert 0 <= float(summary["average_health_score"]) <= 100


def test_local_guard_host_whitelist_and_token_switch():
    from backend.local_guard import local_auth_headers, read_local_token

    with TestClient(app) as client:
        # 1) Host allow-list: illegal Host header is rejected before routing
        assert client.get("/api/overview", headers={"Host": "evil.example.com"}).status_code == 403
        assert client.get("/api/health").status_code == 200  # health is never blocked
        try:
            assert client.patch("/api/settings", json={"updates": {"allowed_hosts": "console.local"}}).status_code == 200
            assert client.get("/api/overview", headers={"Host": "console.local"}).status_code == 200
            assert client.get("/api/overview", headers={"Host": "evil.example.com"}).status_code == 403
        finally:
            client.patch("/api/settings", json={"updates": {"allowed_hosts": ""}})

        # 2) Token switch
        tok = client.get("/api/settings/security-token").json()["token"]
        assert len(tok) == 64
        current_tok = tok
        try:
            assert client.patch("/api/settings", json={"updates": {"local_access_token_enabled": "true"}}).status_code == 200
            assert client.get("/api/overview").status_code == 401
            assert client.get("/api/overview", headers={"X-Devil-Token": tok}).status_code == 200
            assert client.get("/api/overview", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
            assert client.get("/api/overview", params={"token": tok}).status_code == 200
            assert client.get("/api/overview", headers={"Cookie": f"devil_token={tok}"}).status_code == 200
            assert client.get("/api/health").status_code == 200  # always exempt from token
            assert client.get("/api/accounts/oauth/callback").status_code != 401  # callback also exempt

            # rotate token
            rot = client.post("/api/settings/security-token/rotate", headers={"X-Devil-Token": tok})
            assert rot.status_code == 200, rot.text
            new_tok = rot.json()["token"]
            assert new_tok != tok and len(new_tok) == 64 and rot.json()["rotated"] is True
            current_tok = new_tok
            assert client.get("/api/overview", headers={"X-Devil-Token": tok}).status_code == 401
            assert client.get("/api/overview", headers={"X-Devil-Token": new_tok}).status_code == 200

            # CLI / MCP helper auto-attaches X-Devil-Token from data/.access_token
            assert read_local_token() == new_tok
            auto_headers = local_auth_headers({})
            assert auto_headers.get("X-Devil-Token") == new_tok
            explicit = local_auth_headers({"x-devil-token": "caller-supplied"})
            assert explicit["x-devil-token"] == "caller-supplied" and "X-Devil-Token" not in explicit
        finally:
            client.patch(
                "/api/settings",
                json={"updates": {"local_access_token_enabled": "false"}},
                headers={"X-Devil-Token": current_tok},
            )
        assert client.get("/api/overview").status_code == 200


def test_backup_prune_and_manual_alert_check():
    with TestClient(app) as client:
        client.patch(
            "/api/settings",
            json={"updates": {"desktop_notify_enabled": "false", "webhook_url": "", "auto_backup_enabled": "false"}},
        )
        try:
            created = []
            for i in range(3):
                res = client.post("/api/backups", json={"note": f"pytest-backup-{i}"})
                assert res.status_code == 200, res.text
                created.append(res.json()["filename"])
                if i < 2:
                    time.sleep(1.05)
            assert len(set(created)) == 3

            prune = client.post("/api/backups/prune", json={"keep_last": 1})
            assert prune.status_code == 200, prune.text
            pj = prune.json()
            assert pj["keep_last"] == 1 and pj["kept_count"] == 1
            assert pj["deleted_count"] >= 2 and pj["failed"] == []
            assert set(pj["kept"]).issubset(set(created))
            assert len(client.get("/api/backups").json()["backups"]) == 1

            # auto-run when scheduler disabled still forces one backup + prune
            time.sleep(1.05)
            auto = client.post("/api/backups/auto-run")
            assert auto.status_code == 200, auto.text
            aj = auto.json()
            assert aj["ran"] is True and aj["forced"] is True
            assert aj["backup"]["filename"]
            names = {b["filename"] for b in client.get("/api/backups").json()["backups"]}
            assert aj["backup"]["filename"] in names

            # prune without body uses auto_backup_keep_last setting
            prune_default = client.post("/api/backups/prune")
            assert prune_default.status_code == 200 and prune_default.json()["keep_last"] == 10

            # manual alert check: force low-CU alerts and confirm dedupe + no runtime stop
            client.patch("/api/settings", json={"updates": {"alert_low_cu_threshold": "99999", "alert_expiry_days": "3", "alert_low_ttl_hours": "2.0"}})
            first = client.post("/api/settings/check-alerts")
            assert first.status_code == 200, first.text
            fj = first.json()
            assert isinstance(fj["alerts"], list) and fj["alert_count"] >= 1
            kinds = {a["kind"] for a in fj["alerts"]}
            assert "low_cu" in kinds
            for alert in fj["alerts"]:
                msg = alert["message"]
                assert ("不会自动停卡" in msg) or ("绝不自动释放" in msg) or ("不会触发停卡" in msg)
            assert fj["accounts_checked"] >= 1
            again = client.post("/api/settings/check-alerts").json()
            assert again["skipped_duplicates"] >= 1
            # alerts never stop any GPU runtime
            rts = client.get("/api/runtimes").json()["runtimes"]
            assert len(rts) >= 1 and all(rt["status"] == "running" for rt in rts)
        finally:
            client.patch(
                "/api/settings",
                json={"updates": {"desktop_notify_enabled": "true", "alert_low_cu_threshold": "50"}},
            )
