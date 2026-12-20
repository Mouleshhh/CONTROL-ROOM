; CONTROL ROOM v1.0.0 — Inno Setup 6/7 Installer Script
; Installs to Program Files, preserves config\settings.json on upgrade,
; requires Administrator privileges, and ships zero unsigned kernel drivers.

#define MyAppName "CONTROL ROOM"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "CONTROL ROOM"
#define MyAppExeName "ControlRoom.exe"

[Setup]
AppId={{8A9E4E72-5C1B-4C7A-9E63-1585C0FFEE01}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\Output
OutputBaseFilename=CONTROL-ROOM-Setup-{#MyAppVersion}
SetupIconFile=..\assets\control_room.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Bundle PyInstaller output strictly excluding any local/unsigned driver binaries
Source: "..\dist\ControlRoom\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "drivers\*.dll,drivers\*.sys,drivers\*.lib,logs\*.csv,logs\*.log,logs\wv2_*"
; Preserve existing user settings.json on upgrade; install default only if missing
Source: "..\config\settings.json"; DestDir: "{app}\config"; Flags: onlyifdoesntexist uninsneveruninstall

[Dirs]
Name: "{app}\logs"
Name: "{app}\config"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent shellexec

[UninstallDelete]
; Remove runtime logs/profiles while preserving user config backups
Type: filesandordirs; Name: "{app}\logs\wv2_user"
Type: filesandordirs; Name: "{app}\logs\wv2_admin"
