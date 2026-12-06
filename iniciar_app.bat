@echo off
setlocal
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0ui_app.py"
exit /b 0
