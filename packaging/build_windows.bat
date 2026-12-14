@echo off
REM Builds the signed student app and installer on a Windows build PC.
REM Requirements: Python 3.10+, Inno Setup 6 (iscc on PATH), Windows SDK signtool on PATH,
REM and a code-signing certificate. Signing settings (set before running):
REM   SIGN_CERT_THUMBPRINT=<cert thumbprint in the Windows certificate store>   (recommended, e.g. hardware token)
REM   or SIGN_CERT_PATH=<path\to\cert.pfx> and SIGN_CERT_PASSWORD=<password>
REM   SIGN_TIMESTAMP_URL (default http://timestamp.digicert.com)
REM   APP_VERSION (default 1.0.0)
setlocal
cd /d %~dp0\..
if "%APP_VERSION%"=="" set APP_VERSION=1.0.0
if "%SIGN_TIMESTAMP_URL%"=="" set SIGN_TIMESTAMP_URL=http://timestamp.digicert.com

if not exist .venv-build python -m venv .venv-build || goto :error
call .venv-build\Scripts\activate || goto :error
python -m pip install --upgrade pip || goto :error
python -m pip install -r requirements.txt pyinstaller || goto :error
if "%INCLUDE_WHISPER%"=="1" python -m pip install -r requirements-whisper.txt || goto :error

python -m PyInstaller --noconfirm --clean packaging\interview_practice.spec || goto :error

call :sign "dist\HikaroInterviewSimulator\HikaroInterviewSimulator.exe" || goto :error
iscc /DAppVersion=%APP_VERSION% packaging\installer.iss || goto :error
call :sign "dist\installer\HikaroInterviewSimulatorSetup-%APP_VERSION%.exe" || goto :error

echo.
echo Built and signed: dist\installer\HikaroInterviewSimulatorSetup-%APP_VERSION%.exe
exit /b 0

:sign
if not "%SIGN_CERT_THUMBPRINT%"=="" (
  signtool sign /sha1 %SIGN_CERT_THUMBPRINT% /fd SHA256 /tr %SIGN_TIMESTAMP_URL% /td SHA256 %1 || exit /b 1
) else if not "%SIGN_CERT_PATH%"=="" (
  signtool sign /f "%SIGN_CERT_PATH%" /p "%SIGN_CERT_PASSWORD%" /fd SHA256 /tr %SIGN_TIMESTAMP_URL% /td SHA256 %1 || exit /b 1
) else (
  echo ERROR: no signing certificate configured. Set SIGN_CERT_THUMBPRINT or SIGN_CERT_PATH.
  exit /b 1
)
signtool verify /pa %1 || exit /b 1
exit /b 0

:error
echo Build failed.
exit /b 1
