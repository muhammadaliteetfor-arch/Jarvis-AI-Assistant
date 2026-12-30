@echo off
cd /d "%~dp0"
set "PY_EXE=python"
if exist ".venv\Scripts\python.exe" (
    set "PY_EXE=.venv\Scripts\python.exe"
) else if exist "venv\Scripts\python.exe" (
    set "PY_EXE=venv\Scripts\python.exe"
)
echo Checking PyInstaller...
"%PY_EXE%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo Installing PyInstaller...
    "%PY_EXE%" -m pip install pyinstaller
)
"%PY_EXE%" -m PyInstaller --noconfirm --windowed --name "JARVIS" ^
    --icon="jarvis.ico" ^
    --add-data "core;core" ^
    --add-data "Features;Features" ^
    --add-data "models;models" ^
    --add-data "security;security" ^
    --add-data "jarvis.ico;." ^
    "Assistant-hud.py"
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)
echo Built standalone app at dist\JARVIS\JARVIS.exe
pause
