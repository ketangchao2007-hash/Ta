@echo off
chcp 65001 >nul
title 微信聊天记录本地读取器
cd /d "%~dp0"

set "PYTHON_CMD="
python -c "import sys" >nul 2>nul && set "PYTHON_CMD=pythonw desktop_app.py"
if not defined PYTHON_CMD (
    pyw -3 -c "import sys" >nul 2>nul && set "PYTHON_CMD=pyw -3 desktop_app.py"
)

if not defined PYTHON_CMD (
    echo 未找到可用的 Python 桌面运行环境。
    echo 请安装 Python 3 和 requirements.txt 中的依赖。
    pause
    exit /b 1
)

start "" %PYTHON_CMD%
