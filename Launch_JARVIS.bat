@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "Assistant-hud.py"
) else if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "Assistant-hud.py"
) else (
    python "Assistant-hud.py"
)
if errorlevel 1 pause
