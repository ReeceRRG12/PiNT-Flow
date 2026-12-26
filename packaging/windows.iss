; Local, per-user installation of the complete PyInstaller directory.
[Setup]
AppId={{60B23DED-83CB-457B-AE4F-E8BE6B2B9BE5}
AppName=PiNT Flow
AppVersion=0.6.4
VersionInfoVersion=0.6.4.0
AppPublisher=Pi Network Tools
DefaultDirName={localappdata}\Programs\PiNT Flow
DefaultGroupName=PiNT Flow
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 version 1809, the minimum for Qt 6.12 on x64.
MinVersion=10.0.17763
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=PiNT-Flow-0.6.4-Windows-x64
SetupIconFile=..\build\app.ico
UninstallDisplayIcon={app}\PiNT Flow.exe
LicenseFile=..\LICENSE
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Files]
Source: "..\dist\PiNT Flow\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\PiNT Flow"; Filename: "{app}\PiNT Flow.exe"; WorkingDir: "{app}"
