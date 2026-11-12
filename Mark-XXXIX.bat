@echo off
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%USERPROFILE%\Documents\Mark-XXXIX"
start "Mark-XXXIX" /MIN "%USERPROFILE%\Documents\Mark-XXXIX\.venv\Scripts\python.exe" main.py
endlocal
