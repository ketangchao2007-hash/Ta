@echo off
chcp 65001 >nul
title 微信聊天导出工具
cd /d "%~dp0"

set "PYTHON_CMD="
python -c "import sys" >nul 2>nul && set "PYTHON_CMD=python"
if not defined PYTHON_CMD (
    py -3 -c "import sys" >nul 2>nul && set "PYTHON_CMD=py -3"
)

if not defined PYTHON_CMD (
    echo 未找到可用的 Python。
    echo 请先安装 Python 3，或运行 requirements.txt 中的依赖安装步骤。
    pause
    exit /b 1
)

%PYTHON_CMD% "%~dp0start_export.py"
if errorlevel 1 (
    echo.
    echo 程序异常退出，请查看上面的错误信息。
    pause
)

