; Compile only through build.py --installer with Inno Setup 6 or 7.
[Setup]
AppId=XenoX.Desktop
AppName=XenoX
AppPublisher=WizzLabs
VersionInfoCompany=WizzLabs
AppCopyright=Copyright (c) 2026 WizzLabs.
InfoBeforeFile={#Stage}\_internal\licenses\CREDITS.txt
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\XenoX
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
WizardStyle=modern
SetupIconFile={#Stage}\_internal\config\xenox.ico
UninstallDisplayIcon={app}\XenoX.exe
Uninstallable=yes
OutputBaseFilename=XenoX-Setup
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
RestartApplications=no

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\XenoX"; Filename: "{app}\XenoX.exe"; WorkingDir: "{app}"
