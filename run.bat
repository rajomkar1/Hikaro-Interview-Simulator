@echo off
cd /d %~dp0
python --version >nul 2>&1 || (echo Python 3.10+ not found. Install it and enable Add to PATH.& pause & exit /b)
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || (echo Installation failed.& pause & exit /b)
if not exist .env copy .env.example .env
if not exist listener_server\.env copy listener_server\.env.example listener_server\.env
echo.
echo PRACTICE SESSION - Hikaro Interview Simulator
 echo Trainer portal + preparation + AI provider services are in listener_server\.env. Start the server first.
echo If server is not running, open listener_server\run_server.bat first.
echo.
REM The start window asks for the session code.
python capture\main.py --stt --listener --answer --coach
pause
