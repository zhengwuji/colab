@echo off
setlocal EnableExtensions
title 魔鬼colab辅助 - 启动服务
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10 及以上版本并勾选添加到 PATH。
    pause
    exit /b 1
)

python backend\launcher.py start %*
if errorlevel 1 (
    echo [提示] 启动过程出现异常，请查看上方提示或 data\server.log。
    pause
    exit /b 1
)

ping -n 3 127.0.0.1 >nul
endlocal