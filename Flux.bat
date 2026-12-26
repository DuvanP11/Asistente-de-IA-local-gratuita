@echo off
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
start "Flux" /MIN "%~dp0.venv\Scripts\python.exe" main.py
endlocal
