@echo off
setlocal
cd /d "%~dp0"
title FinSight - close this window to stop the website
if not exist ".venv\Scripts\python.exe" (
    echo Python environment is missing. See README.md for setup.
    pause
    exit /b 1
)
echo FinSight local website
echo Open the address printed by the server.
echo Keep this window open while using the website.
echo Close this window or press Ctrl+C to stop the server.
echo.
".venv\Scripts\python.exe" -X utf8 app.py
