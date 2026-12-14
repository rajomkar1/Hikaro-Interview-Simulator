; Inno Setup script for the student desktop app. Built and signed by packaging\build_windows.bat.
#define AppName "Hikaro Interview Simulator"
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{BC16B2BF-1671-4697-8B2E-CE22822630CE}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Training Center
DefaultDirName={autopf}\HikaroInterviewSimulator
DefaultGroupName={#AppName}
OutputDir=..\dist\installer
OutputBaseFilename=HikaroInterviewSimulatorSetup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
WizardStyle=modern
UninstallDisplayIcon={app}\HikaroInterviewSimulator.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\HikaroInterviewSimulator\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
; Server address/token for every student on this PC. Edit {app}\.env after install (kept on upgrade).
Source: "..\.env.example"; DestDir: "{app}"; DestName: ".env"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\HikaroInterviewSimulator.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\HikaroInterviewSimulator.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\HikaroInterviewSimulator.exe"; Description: "Start a practice session"; Flags: nowait postinstall skipifsilent
