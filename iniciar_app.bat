@echo off
setlocal EnableExtensions
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo Error: No se encontro el entorno virtual .venv\Scripts\pythonw.exe
    exit /b 1
)
start "" /D "%~dp0" "%~dp0.venv\Scripts\pythonw.exe" -E -s "%~dp0ui_app.py"
exit /b 0
