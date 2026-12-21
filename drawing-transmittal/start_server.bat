@echo off
REM Double-click this file on the server PC to start the Drawing Transmittal app.
REM Keep this window open. Closing it stops the app.
cd /d "%~dp0"
title Drawing Transmittal server

if not exist app.py (
  echo [ERROR] app.py not found. Extract the ZIP fully and run from the extracted folder.
  goto end
)
if not exist venv\Scripts\python.exe (
  echo [ERROR] Setup not done yet. Double-click setup.bat first, then run this file again.
  goto end
)

venv\Scripts\python.exe run_server.py
echo.
echo [STOPPED] The server stopped. If you see an error above, send a photo of this window.

:end
echo.
pause
