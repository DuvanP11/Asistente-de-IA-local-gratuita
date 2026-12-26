@echo off
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
start "" /B "%~dp0.venv\Scripts\pythonw.exe" wake_listener.py
endlocal
