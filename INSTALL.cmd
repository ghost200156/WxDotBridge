@echo off
setlocal
cd /d "%~dp0"
py -3.13 -E -B -X utf8 "%~dp0install_windows.py" %*
set "RESULT=%ERRORLEVEL%"
if /i not "%~1"=="--target" pause
exit /b %RESULT%
