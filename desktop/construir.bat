@echo off
rem Crea dist\Flux\Flux.exe
cd /d "%~dp0"
.venv\Scripts\python.exe -m pip install -q pyinstaller
.venv\Scripts\python.exe -m PyInstaller --noconfirm --windowed --name Flux --icon recursos\flux.ico --paths . --add-data "flux\web;flux\web" --hidden-import keyring.backends.Windows --exclude-module pytest --exclude-module numpy recursos\lanzar.py
.venv\Scripts\python.exe recursos\licencias.py
