@echo off
title AI Interview Practice
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 goto nopython
if not exist ".venv\installed.ok" goto install
:run
".venv\Scripts\python.exe" tools\easy.py
pause
exit /b
:install
echo First-time setup: installing everything. This takes 5-10 minutes, please wait...
if not exist ".venv\Scripts\python.exe" python -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt -r listener_server\requirements.txt
if errorlevel 1 goto failed
echo ok> ".venv\installed.ok"
goto run
:nopython
echo Python is not installed. Install Python 3.12 from https://www.python.org/downloads/
echo During install, tick "Add python.exe to PATH". Then double-click this file again.
pause
exit /b
:failed
echo Setup failed. Check your internet connection and double-click this file again.
pause
exit /b
