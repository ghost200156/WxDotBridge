@echo off
setlocal
cd /d "%~dp0"
if exist "WXD_UPGRADE_IN_PROGRESS.json" goto updateincomplete
where py >nul 2>nul
if errorlevel 1 goto no_python
py -3 -B bridge.py demo
pause
exit /b
:no_python
echo Install Python 3.10 or newer with its Windows launcher first.
pause
exit /b
:updateincomplete
echo Source upgrade is incomplete. Do not start the bridge. See UPGRADE_GUIDE.md.
pause
exit /b 2
