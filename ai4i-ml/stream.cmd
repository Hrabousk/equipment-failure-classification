@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "python.local" set /p PY=<"python.local"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -u stream.py
pause
