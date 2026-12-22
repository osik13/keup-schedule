@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title KEUP Telegram bot
if not exist "myenv\Scripts\python.exe" (
    py -3.13 -m venv myenv || exit /b 1
    myenv\Scripts\python.exe -m pip install -r requirements.txt || exit /b 1
)
myenv\Scripts\python.exe -u tyumkeup.py
