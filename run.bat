@echo off
REM One command to run the whole system on Windows:  double-click run.bat  (or  .\run.bat  in PowerShell)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating Python virtual environment...
  where py >nul 2>nul && (py -3 -m venv .venv) || (python -m venv .venv)
  if errorlevel 1 (
    echo Python 3.10+ was not found. Install it from python.org and run again.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" launcher.py %*
if errorlevel 1 pause
