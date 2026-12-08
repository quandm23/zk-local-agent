@echo off
REM First-time setup: create virtualenv + install dependencies. Run once.
cd /d "%~dp0"
py -3 -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo Xong. Buoc tiep theo:
echo   1) copy config.example.json thanh config.json roi dien thong tin
echo   2) doc thu:   doc_thu.bat  (chua gui len CRM)
echo   3) xem README.md de dat lich chay tu dong bang Task Scheduler
pause
