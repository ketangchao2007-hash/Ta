@echo off
chcp 65001 >nul
title 微信聊天导出工具
cd /d "%~dp0"
start "微信聊天导出工具" python app.py
timeout /t 2 /nobreak >nul
start http://127.0.0.1:8001

