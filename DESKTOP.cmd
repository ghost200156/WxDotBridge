@echo off
setlocal
cd /d "%~dp0"
if exist "WXD_UPGRADE_IN_PROGRESS.json" (
  echo Incomplete source update. See DESKTOP_GUIDE.md.
  pause
  exit /b 2
)
if not exist ".venv\Scripts\pythonw.exe" goto missing
if not exist "app\WxDotBridge.dll" goto missing
if /i "%~1"=="--smoke-test" goto audit
if /i "%~1"=="--demo" goto demo
if /i "%~1"=="--start-listener" goto listener
start "" ".venv\Scripts\pythonw.exe" -E -B "native_desktop.py"
exit /b %errorlevel%
:demo
start "" ".venv\Scripts\pythonw.exe" -E -B "native_desktop.py" --demo
exit /b %errorlevel%
:listener
if /i "%~2"=="--enable-natural-chat" goto natural
start "" ".venv\Scripts\pythonw.exe" -E -B "native_desktop.py" --start-listener
exit /b %errorlevel%
:natural
start "" ".venv\Scripts\pythonw.exe" -E -B "native_desktop.py" --start-listener --enable-natural-chat
exit /b %errorlevel%
:audit
".venv\Scripts\python.exe" -B -E -X utf8 native_desktop.py --smoke-test
exit /b %errorlevel%
:missing
echo Missing local Python or WPF build. See README.md.
pause
exit /b 1
