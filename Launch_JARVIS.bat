@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "src\Assistant-hud.py"
) else if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "src\Assistant-hud.py"
) else (
    python "src\Assistant-hud.py"
)
if errorlevel 1 pause
