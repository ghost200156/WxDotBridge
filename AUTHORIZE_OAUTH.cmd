@echo off
setlocal
cd /d "%~dp0"
if exist "WXD_UPGRADE_IN_PROGRESS.json" goto updateincomplete
if not exist ".venv\Scripts\python.exe" goto missinglib
if not exist "%~dp0private-state\client_secret.json" goto missingfile
".venv\Scripts\python.exe" -B -c "import qrcode, win32crypt, google_auth_oauthlib" 2>nul
if errorlevel 1 goto missinglib
".venv\Scripts\python.exe" bridge.py auth-gmail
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
:missingfile
echo Save your own OAuth desktop client file as private-state\client_secret.json first.
pause
exit /b
:updateincomplete
echo Source upgrade is incomplete. Do not start the bridge. See UPGRADE_GUIDE.md.
pause
exit /b 2
