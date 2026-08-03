@echo off
REM ═══════════════════════════════════════════════════════════════════
REM   NOVA - arranque unico (Windows)
REM
REM       start_nova.bat            arranca Nova
REM       start_nova.bat --check    solo diagnostica, no arranca
REM       start_nova.bat --setup    instala dependencias y sale
REM       start_nova.bat --test     ejecuta los tests
REM
REM   El script avisa de lo que falta pero no se planta: Nova esta
REM   hecha para funcionar en modo reducido.
REM ═══════════════════════════════════════════════════════════════════

setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo   ╔═══════════════════════════════════════════════╗
echo   ║   N O V A   -   asistente local               ║
echo   ╚═══════════════════════════════════════════════╝
echo.

set "MODO=%~1"
if "%MODO%"=="" set "MODO=run"

REM ── 1. Python ──────────────────────────────────────────────────────
echo ^> Entorno de Python

set "PYTHON="
if exist ".venv\Scripts\python.exe" (
    set "PYTHON=.venv\Scripts\python.exe"
    echo   [ok] entorno virtual .venv
) else if exist "venv\Scripts\python.exe" (
    set "PYTHON=venv\Scripts\python.exe"
    echo   [ok] entorno virtual venv
) else if "%MODO%"=="--setup" (
    REM Maquina nueva: se crea el entorno aqui. Instalar las dependencias en
    REM el Python del sistema es la forma mas rapida de romper otra cosa.
    where python >nul 2>&1
    if errorlevel 1 (
        echo   [X] no hay Python instalado. Instalalo desde https://python.org
        pause
        exit /b 1
    )
    echo   [.] creando entorno virtual .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo   [X] no pude crear el entorno virtual
        pause
        exit /b 1
    )
    set "PYTHON=.venv\Scripts\python.exe"
    echo   [ok] entorno virtual .venv creado
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo   [X] no hay Python instalado. Instalalo desde https://python.org
        pause
        exit /b 1
    )
    set "PYTHON=python"
    echo   [!] sin entorno virtual - se usara el Python del sistema
    echo       crear uno:  start_nova.bat --setup
)

for /f "delims=" %%v in ('"%PYTHON%" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2^>nul') do set "PY_VER=%%v"
echo   [.] Python !PY_VER!

"%PYTHON%" -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>&1
if errorlevel 1 (
    echo   [X] Nova necesita Python 3.11 o superior ^(tienes !PY_VER!^)
    pause
    exit /b 1
)

REM ── 2. Instalacion ─────────────────────────────────────────────────
if "%MODO%"=="--setup" (
    echo.
    echo ^> Instalando dependencias
    "%PYTHON%" -m pip install --upgrade pip -q
    "%PYTHON%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo   [X] fallo la instalacion de dependencias
        pause
        exit /b 1
    )
    echo   [ok] paquetes de Python instalados
    "%PYTHON%" -m playwright install chromium
    echo   [ok] Chromium para Playwright

    echo.
    echo ^> Configuracion
    if not exist ".env" if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo   [ok] .env creado desde la plantilla
    )
    if not exist "data"             mkdir "data"
    if not exist "data\faces"       mkdir "data\faces"
    if not exist "logs"             mkdir "logs"
    if not exist "workspace"        mkdir "workspace"
    if not exist "browser_profiles" mkdir "browser_profiles"
    echo   [ok] carpetas de trabajo creadas

    echo.
    echo ^> Cerebro local ^(Ollama^)
    where ollama >nul 2>&1
    if errorlevel 1 (
        echo   [!] Ollama no esta instalado
        echo       descargalo de https://ollama.com/download y luego:
        echo           ollama pull qwen3:14b
        echo           ollama pull nomic-embed-text
        echo       Sin Ollama, Nova funciona igual: el texto lo razona Gemini.
    ) else (
        echo   [ok] Ollama encontrado
        echo.
        set /p RESPUESTA="  Descargo el modelo qwen3:14b? Son unos 9 GB. [s/N]: "
        if /i "!RESPUESTA!"=="s" (
            ollama pull qwen3:14b
            ollama pull nomic-embed-text
            echo   [ok] modelos listos
        ) else (
            echo   [.] saltado. Cuando quieras:  ollama pull qwen3:14b
        )
    )

    echo.
    echo ^> Comprobacion
    "%PYTHON%" -m pytest tests\ -q --no-header

    echo.
    echo   [ok] instalacion terminada
    echo.
    echo   [.] Falta la clave de Gemini ^(la voz la necesita^): Nova te la
    echo       pedira en una ventana la primera vez que arranques.
    echo       Se consigue gratis en https://aistudio.google.com/apikey
    echo.
    echo   Arranca con: start_nova.bat
    pause
    exit /b 0
)

if "%MODO%"=="--test" (
    echo.
    echo ^> Tests
    "%PYTHON%" -m pytest tests\ -v
    pause
    exit /b 0
)

REM ── 3. Dependencias criticas ───────────────────────────────────────
echo.
echo ^> Dependencias

set "FALTAN="
for %%m in (PyQt6 sounddevice requests) do (
    "%PYTHON%" -c "import %%m" >nul 2>&1
    if errorlevel 1 (
        echo   [X] %%m NO instalado
        set "FALTAN=si"
    ) else (
        echo   [ok] %%m
    )
)
"%PYTHON%" -c "import google.genai" >nul 2>&1
if errorlevel 1 (
    echo   [X] google-genai NO instalado
    set "FALTAN=si"
) else (
    echo   [ok] google-genai
)

if defined FALTAN (
    echo.
    echo   [X] faltan dependencias imprescindibles
    echo       instalalas con:  start_nova.bat --setup
    pause
    exit /b 1
)

for %%m in (playwright chromadb reportlab matplotlib) do (
    "%PYTHON%" -c "import %%m" >nul 2>&1
    if errorlevel 1 (
        echo   [!] %%m ausente - esa capacidad queda desactivada
    ) else (
        echo   [ok] %%m
    )
)

REM ── 4. Configuracion ───────────────────────────────────────────────
echo.
echo ^> Configuracion

if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo   [ok] .env creado desde la plantilla
    ) else (
        echo   [!] sin .env - se usaran los valores por defecto
    )
) else (
    echo   [ok] .env
)

if exist "config\api_keys.json" (
    echo   [ok] config\api_keys.json
) else (
    echo   [!] sin clave de Gemini - Nova la pedira al arrancar
)

if not exist "data"             mkdir "data"
if not exist "logs"             mkdir "logs"
if not exist "workspace"        mkdir "workspace"
if not exist "browser_profiles" mkdir "browser_profiles"
echo   [ok] carpetas de trabajo listas

REM ── 5. Ollama ──────────────────────────────────────────────────────
echo.
echo ^> Cerebro local ^(Ollama^)

curl -sf -m 3 http://localhost:11434/api/version >nul 2>&1
if errorlevel 1 (
    where ollama >nul 2>&1
    if errorlevel 1 (
        echo   [!] Ollama no esta instalado
        echo       instalalo desde https://ollama.com/download
        echo       Nova funcionara igual: el texto ira por Gemini
    ) else (
        echo   [!] Ollama instalado pero apagado - lo arranco
        start "" /b ollama serve
        timeout /t 5 /nobreak >nul
        curl -sf -m 3 http://localhost:11434/api/version >nul 2>&1
        if errorlevel 1 (
            echo   [!] Ollama no respondio a tiempo
        ) else (
            echo   [ok] Ollama arrancado
        )
    )
) else (
    echo   [ok] Ollama responde en http://localhost:11434
)

REM ── 6. Estado de Nova ──────────────────────────────────────────────
echo.
echo ^> Sistemas de Nova
"%PYTHON%" -c "from nova import get_nova; n=get_nova(); n.start(warmup=False); e=n.status(); print('  [ok] paquete modular v'+str(e.get('version','?'))); print('  [.] memoria: '+str(e.get('memory',{}).get('backend','?'))); print('  [.] texto: '+str(e.get('llm',{}).get('effective','?'))); r=n.check_recovery(); print('  [!] hay una sesion anterior sin terminar' if r else '')" 2>nul
if errorlevel 1 echo   [!] paquete modular no disponible - Nova arrancara en modo clasico

REM ── 7. Arranque ────────────────────────────────────────────────────
if "%MODO%"=="--check" (
    echo.
    echo   [.] solo diagnostico ^(--check^): no se arranca Nova
    pause
    exit /b 0
)

echo.
echo ^> Arrancando Nova...
echo   Los registros quedan en logs\ - Ctrl-C para salir
echo.

"%PYTHON%" main.py

endlocal
