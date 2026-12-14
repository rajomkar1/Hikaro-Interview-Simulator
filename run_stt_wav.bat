@echo off
cd /d %~dp0
call .venv\Scripts\activate
set /p WAV=Enter full path to a recorded WAV file: 
python -m stt.main --wav "%WAV%"
pause
