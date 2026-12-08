@echo off
REM Chay 1 luot dong bo cham cong roi thoat. Lich (cai_lich.ps1) goi file nay luc 9h va 18h.
REM Log ghi noi vao agent.log; qua 5MB thi doi ten thanh agent.old.log (giu 1 ban cu).
cd /d "%~dp0"
set PYTHONUTF8=1
for %%F in ("agent.log") do if %%~zF GTR 5000000 move /y "agent.log" "agent.old.log" >nul
".venv\Scripts\python.exe" zk_local_agent.py --once >> "agent.log" 2>&1
