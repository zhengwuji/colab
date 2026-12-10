# 魔鬼colab辅助 (Devil Colab Assistant)

仅本机运行（`http://127.0.0.1:8765`，零公网暴露）的 Google Colab 多账号算力调度、高内存并发抢卡、`.ipynb` 剧本可视化与云端实时流式运行、代理内核托管、纯本地端口直通与 AI 原生控制工作台。

## 核心功能

1. **算力总览与云端算力卡恢复**：全池剩余计算单元（CU）、实时燃烧速率、最短单卡木桶续航、24h/7d/30d 消耗曲线、**已抢算力卡置顶卡片（点击直接跑剧本 / 进工作台 / 本地端口直通）**、一键「同步云端算力卡」与实测费率自动校准、安全体检中心、算力换算器与本地 AES-256-GCM 加密快照。
2. **账号与算力池**：官方 Google OAuth 2.0 浏览器跳转一键授权、实时同步官方 CU 余额、AES-256-GCM 本地凭据加密、4 种智能选号策略。
3. **多区域并发抢卡（9 档全支持 + 高内存）**：
   - 支持 Google Colab 全部 9 档算力规格：`G4-Blackwell-96GB` / `H100-80GB` / `A100-80GB` / `A100-40GB` / `L4-24GB` / `T4-16GB` / `TPU-v6e-1` / `TPU-v5e-1` / `CPU-HighRAM`。
   - 支持 **高内存 High-RAM（默认开启）/ 标准内存** 切换并实时展示官方每小时点数消耗（点/小时）。
   - 支持 **多卡目标抢卡（1~5 张）**、单号限流 90 秒冷却轮转、抢卡胜出后 **持续声音提醒 + Windows 原生桌面强提醒弹窗 + Webhook 推送**、以及 **胜出后自动预热指定 `.ipynb` 剧本**。
   - **永久保活铁律**：抢到算力卡后默认持续发送真机 `/keep-alive` 保活心跳，除非用户手动停机，绝不自动释放或丢卡。
4. **代理节点池与内置 `mihomo` 托管**：支持 VMess / VLESS / Trojan / SS / Clash YAML 订阅解析、全池 Colab 预检打分、熔断器自动恢复、内置 `mihomo` 多端口代理内核一键启停（`stop.bat` 自动清理）。
5. **Notebook 剧本 (`.ipynb`) 与实时流式运行**：本地磁盘导入 / 拖拽上传 `.ipynb`、自动解析全部 `#@param` 可视化表单（写回副本不改动源文件）、复用已抢真机内核逐格流式查看 `stdout`/`stderr`。
6. **远端工作台与纯本地端口直通**：Web 终端直连真实 Colab 实例执行命令与 `nvidia-smi` 遥测、文件管理、无感热迁移续命，以及 **纯本地 `127.0.0.1:<端口>` 转发直连远端 ComfyUI (`8188`) / WebUI (`7860`)**（零公网暴露）。
7. **网盘与产出 (Google Drive)**：查看已授权账号 Drive 容量、检索/下载云端文件至本地 `data/downloads/`，支持自定义 GCP 配额项目 ID。
8. **模型配方广场 / 统一 OpenAI 网关 / 算力账本审计**：显存适配计算器、OpenAI 兼容 `/v1/chat/completions` 与并发压测、UTC 自动对账与 CSV/JSON 导出。
9. **AI 原生控制接口**：内置 MCP Server（`backend/mcp_server.py`）、统一 JSON CLI（`cli.py`）、实时 `/llms.txt` 与 `/api/ai-manifest`、首页一键复制 AI 操控提示词（便携自适应当前安装目录）。

## 快速开始（Windows）

```powershell
# 1. 安装后端 Python 依赖
pip install -r requirements.txt

# 2. 构建前端界面（首次克隆后执行一次即可）
cd frontend && npm install && npm run build && cd ..

# 3. 双击或命令行一键启动（仅监听 127.0.0.1:8765，就绪后自动打开浏览器）
.\start.bat

# 4. 安全停止本地服务及托管代理内核
.\stop.bat
```

### 开发与测试

```powershell
# 运行隔离后端自动化测试（使用临时目录，不污染 data/）
python -m pytest -v tests/test_api.py

# 重新构建前端（仅修改 frontend/src/ 后需要）
cd frontend && npm install && npm run build
```

## 隐私与安全说明

- 所有真实 Google OAuth 凭据、加密密钥（`data/.master.key`）、数据库（`data/devil_colab.db`）、导入的 `.ipynb` 副本、日志与下载产物均保存在本地 `data/` 目录并已被 `.gitignore` 严格忽略，不会随代码提交。
- 服务仅监听 `127.0.0.1:8765`，无任何公网访问或第三方公网隧道。
