@echo off
setlocal
cd /d "%~dp0"
if exist "WXD_UPGRADE_IN_PROGRESS.json" goto updateincomplete
if not exist ".venv\Scripts\python.exe" goto missinglib
".venv\Scripts\python.exe" -B -c "import qrcode, win32crypt; import appmail" 2>nul
if errorlevel 1 goto missinglib
echo.
echo Use a new Gmail App Password. Do NOT paste it into ChatGPT, emails, or a command line.
echo Generate it here in your own Google account: https://myaccount.google.com/apppasswords
echo The next input is hidden. No Google Cloud project is needed.
echo.
".venv\Scripts\python.exe" bridge.py auth-app-password
if errorlevel 1 goto done
".venv\Scripts\python.exe" bridge.py pair
if errorlevel 1 goto done
".venv\Scripts\python.exe" bridge.py enable
if errorlevel 1 goto done
echo Ready. No listener has started. Double-click START.cmd when ready.
goto done
:missinglib
echo Missing local Python dependencies; see README.md.
:done
pause
exit /b
:updateincomplete
echo Source upgrade is incomplete. Do not start the bridge. See UPGRADE_GUIDE.md.
pause
exit /b 2
