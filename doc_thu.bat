@echo off
REM Doc thu log may cham cong: KHONG gui len CRM, KHONG khoa may.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
".venv\Scripts\python.exe" zk_local_agent.py --dry-run
pause
