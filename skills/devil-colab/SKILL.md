---
name: devil-colab
description: |
  操作本机「魔鬼colab辅助」（仅本地 127.0.0.1:8765，路径通过 ~/.devil-colab-path.json 与 /api/ai-manifest 实时自动检测）来管理 Google Colab 多账号算力池、实时同步 CU 余额、多区域并发抢卡、代理节点健康预检、导入与编辑 .ipynb 剧本、一键推送到 Google Drive 并在 Colab 打开、以及实时流式执行 Notebook 单元格。
---

# 魔鬼colab辅助 — AI 极简操控技能（便携自适应路径）

- 实时安装目录会自动写入 `%USERPROFILE%\.devil-colab-path.json`，每次启动服务时同步刷新全局 Skill 与 `http://127.0.0.1:8765/llms.txt`。
- MCP Server：`python <app_dir>/backend/mcp_server.py`
- 统一 JSON CLI：`python <app_dir>/cli.py --help`
- 一键启停：`start.bat` / `stop.bat`
