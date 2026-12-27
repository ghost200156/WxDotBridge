@echo off
setlocal
cd /d "%~dp0"
if exist "WXD_UPGRADE_IN_PROGRESS.json" goto updateincomplete
if not exist ".venv\Scripts\python.exe" goto no_setup
".venv\Scripts\python.exe" bridge.py run
pause
exit /b
:no_setup
echo Read README.md first to authorize your own accounts. Nothing has been sent.
pause
exit /b
:updateincomplete
echo Source upgrade is incomplete. Do not start the bridge. See UPGRADE_GUIDE.md.
pause
exit /b 2
