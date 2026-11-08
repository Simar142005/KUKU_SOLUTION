@echo off
REM Double-click this file to start Kuku Promo Finder. Nothing needs to be installed except Python itself.
cd /d "%~dp0"
set "PY="
py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  echo.
  echo  Python was not found on this computer.
  echo  1. Download it from https://www.python.org/downloads/
  echo  2. During install, TICK the box "Add python.exe to PATH"
  echo  3. Then double-click this file again.
  echo.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info>=(3,8) else 1)" >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Your Python is too old. Please install Python 3.8 or newer from https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)
%PY% server.py
if errorlevel 1 (
  echo.
  echo  The app stopped because of an error. Read the message above, or open app_log.txt in this folder.
  echo.
)
pause
