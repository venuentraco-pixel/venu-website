@echo off
REM ============================================================
REM  Drawing Transmittal - ONE TIME SETUP
REM  Double-click this file once on the server PC.
REM  Needs internet (to download the libraries).
REM ============================================================
cd /d "%~dp0"
echo.
echo  Drawing Transmittal - first time setup
echo  Folder: %CD%
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo  [ERROR] Python is not installed, or not added to PATH.
  echo  Install Python 3.12 or newer from python.org and TICK "Add Python to PATH".
  echo  Then run this setup again.
  goto end
)
python --version

if not exist app.py (
  echo  [ERROR] app.py not found in this folder.
  echo  Extract the ZIP fully first. Do not run this from inside the ZIP window.
  goto end
)

if not exist venv\Scripts\python.exe (
  echo.
  echo  Step 1 of 3: creating virtual environment...
  python -m venv venv
  if errorlevel 1 ( echo  [ERROR] Could not create venv. & goto end )
)

echo.
echo  Step 2 of 3: installing libraries (needs internet, takes 1-2 minutes)...
venv\Scripts\python.exe -m pip install --upgrade pip >nul
venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
  echo  [ERROR] Library install failed. Check internet / office proxy and run setup again.
  goto end
)

echo.
echo  Step 3 of 3: database and admin user
venv\Scripts\python.exe app.py init
if errorlevel 1 ( echo  [ERROR] Database setup failed. & goto end )

echo.
echo  ============================================================
echo   SETUP COMPLETE. Now double-click start_server.bat
echo  ============================================================

:end
echo.
pause
