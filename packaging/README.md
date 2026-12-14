# Building the signed Windows installer (student app)

The student app is packaged with PyInstaller (one-folder build), installed with Inno Setup and
signed with `signtool`. The trainer/AI server (`listener_server`) is **not** part of the installer;
it runs on the training center's server.

## One-time setup on the Windows build PC
1. Install Python 3.10+ (64-bit), [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`iscc` on PATH)
   and the Windows SDK (for `signtool`).
2. Get a code-signing certificate (OV or EV) for the training center. With a hardware token or the
   Windows certificate store, note its SHA-1 thumbprint.

## Build
```bat
set SIGN_CERT_THUMBPRINT=<thumbprint>
set APP_VERSION=1.0.0
packaging\build_windows.bat
```
(or `set SIGN_CERT_PATH=C:\certs\center.pfx` and `set SIGN_CERT_PASSWORD=...`).
Set `INCLUDE_WHISPER=1` to bundle the local faster-whisper speech-to-text option (much larger).

Output: `dist\installer\HikaroInterviewSimulatorSetup-<version>.exe`, signed and timestamped; the build
fails if signing or `signtool verify` fails.

## After installing on a student PC
* Edit `C:\Program Files\HikaroInterviewSimulator\.env` once: `LISTENER_API_URL`, `STT_PROXY_URL`,
  `TRAINER_API_URL` (and `LISTENER_SERVER_TOKEN` if the server uses one). No provider keys go here.
* Students start **Hikaro Interview Simulator**, enter the session code and press Start.
* Per-user data (encrypted session logs) is kept in `%LOCALAPPDATA%\HikaroInterviewSimulator\sessions`.
* Background Python code checks need a Python interpreter on the PC (or `PRACTICE_PYTHON`).
* If antivirus flags keyboard/screen capture, whitelist the signed `HikaroInterviewSimulator.exe`.
