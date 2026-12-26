@echo off
chcp 65001 >nul
title 停止微信聊天导出工具
cd /d "%~dp0"

set "PYTHON_CMD="
python -c "import sys" >nul 2>nul && set "PYTHON_CMD=python"
if not defined PYTHON_CMD (
    py -3 -c "import sys" >nul 2>nul && set "PYTHON_CMD=py -3"
)

if not defined PYTHON_CMD (
    echo 未找到可用的 Python，无法执行停止脚本。
    pause
    exit /b 1
)

%PYTHON_CMD% "%~dp0start_export.py" --stop
echo.
pause
