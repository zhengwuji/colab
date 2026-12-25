# AGENTS.md — 魔鬼colab辅助 (Devil Colab Assistant)

本仓库是仅本地运行（`http://127.0.0.1:8765`，无公网暴露）的 Google Colab 多账号算力与 `.ipynb` 剧本调度控制台。

## AI 快捷操作入口（优先使用）

1. **MCP Server**：`python backend/mcp_server.py`（stdio 模式，工具名称、说明与副作用标签以 `backend/tool_catalog.py` 及 `/api/ai-manifest` 的 `tools` / `tool_count` 为单一真相源）。
2. **统一 JSON CLI**：`python cli.py <status|accounts|nb|proxies|runtime|vram-calc|ledger>`（所有命令返回结构化 UTF-8 JSON）。
3. **实时 AI 自发现手册**：服务运行后访问 `http://127.0.0.1:8765/llms.txt` 与 `http://127.0.0.1:8765/api/ai-manifest`。
4. **启停脚本**：`start.bat`（GBK 编码，就绪后自动开浏览器）、`stop.bat`（清理 8765 端口）。

## 开发与测试命令

- 后端测试（完全隔离临时 DB，不污染真实账号数据）：`python -m pytest -v tests/test_api.py`
- 前端构建：`cd frontend && npm run build`

## 安全约定

- `data/devil_colab.db` 存放用户真实 Google OAuth 加密凭据与导入的 `.ipynb`，绝不随意清空或提交至版本库。
- 修改 `.ipynb` 的 `#@param` 仅写回 `data/notebooks/` 副本，严禁覆盖用户磁盘上的源文件。
- **算力卡永久保活铁律**：已抢到的 GPU 算力卡默认持续保活（`auto_stop_runtime=False`、`scale_to_zero_enabled=false`、`auto_shutdown_idle_min=0`），除非用户明确要求手动停止，严禁自动释放或任何操作导致已抢算力卡丢失、断开或停止。
