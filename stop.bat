@echo off
setlocal EnableExtensions
title 魔鬼colab辅助 - 停止服务
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，正在尝试按端口强制清理...
    for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8765 ^| findstr LISTENING') do taskkill /PID %%a /T /F >nul 2>&1
    echo [魔鬼colab辅助] 已清理端口 8765。
    pause
    exit /b 0
)

python backend\launcher.py stop
echo.
ping -n 3 127.0.0.1 >nul
endlocal