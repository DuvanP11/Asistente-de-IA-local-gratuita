@echo off
setlocal
set PYTHONIOENCODING=utf-8
cd /d "%USERPROFILE%\Documents\Mark-XXXIX"
start "" /B "%USERPROFILE%\Documents\Mark-XXXIX\.venv\Scripts\pythonw.exe" wake_listener.py
endlocal
