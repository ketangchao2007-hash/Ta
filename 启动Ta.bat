@echo off
chcp 65001 >nul
title Ta
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo 没有找到 Python。
  echo 请先安装 Python 3.10 或更高版本，安装时勾选 "Add Python to PATH"。
  echo.
  pause
  exit /b 1
)

echo 正在启动 Ta...
python app.py
pause
