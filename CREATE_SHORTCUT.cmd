@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -B create_shortcut.py
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
:missing
echo Upgrade the installed project first, then create the local shortcut.
pause
exit /b 2
