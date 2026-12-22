@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0college-schedule-glass"
title KEUP Schedule Site
py -3.13 -u schedule_server.py
