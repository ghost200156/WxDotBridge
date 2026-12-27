@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
set "PYTHONUTF8=1"
if /i "%~1"=="--network" goto netcheck
".venv\Scripts\python.exe" -B check_local.py
goto done
:netcheck
".venv\Scripts\python.exe" -B check_local.py --network
:done
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
:missing
echo Local Python environment missing. See UPGRADE_GUIDE.md.
pause
exit /b 2
