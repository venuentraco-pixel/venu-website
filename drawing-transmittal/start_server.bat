@echo off
REM Double-click this file on the server PC to start the Drawing Transmittal app.
cd /d "%~dp0"
call venv\Scripts\activate.bat
python run_server.py
pause
