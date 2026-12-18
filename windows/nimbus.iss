; Nimbus-Setup.exe: built by .github/workflows/windows.yml with Inno Setup (ISCC windows\nimbus.iss).
; Per-user install, no admin prompt. The setup carries the app files; windows\install.ps1 then fetches Python
; (through uv) and the packages, adds the shortcuts, installs Claude Code if missing and starts Nimbus.
; NimbusVersion (the commit) is passed in by the build: ISCC /DNimbusVersion=<sha> windows\nimbus.iss

#ifndef NimbusVersion
  #define NimbusVersion "dev"
#endif

[Setup]
AppId={{6C1F4E2B-9F0A-4C55-9B7B-3E5D8C1A7E1B}
AppName=Nimbus
AppVersion={#NimbusVersion}
AppPublisher=Nimbus
AppPublisherURL=https://github.com/Nicolaslahri/Nimbus
DefaultDirName={localappdata}\Nimbus\app
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
; The only page: the optional "control apps that run as administrator" box, then Install.
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Nimbus-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=nimbus.ico
UninstallDisplayIcon={app}\windows\nimbus.ico
CloseApplications=force

[Files]
Source: "..\*"; DestDir: "{app}"; Excludes: ".git\*,.github\*,dist\*,__pycache__\*,*.pyc,design\*,docs\*"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: "elevated"; Description: "Let Nimbus control apps that run as administrator (asks for admin permission once)"; Flags: unchecked

[Run]
; Visible console: the first install downloads Python and Qt (a few minutes), so the user sees it working.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\windows\install.ps1"" -Launch"; StatusMsg: "Setting up Python and the packages (a few minutes the first time)..."; Flags: waituntilterminated; Tasks: not elevated
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\windows\install.ps1"" -Launch -Elevated"; StatusMsg: "Setting up Python and the packages (a few minutes the first time)..."; Flags: waituntilterminated; Tasks: elevated

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/Delete /TN Nimbus /F"; Flags: runhidden; RunOnceId: "DropTask"
; Stop Nimbus's own Python processes (the ones running from the app folder) so its files can be removed.
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -like '*{app}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"""; Flags: runhidden; RunOnceId: "StopNimbus"

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\nimbus\venv"
Type: filesandordirs; Name: "{localappdata}\nimbus\uv"
Type: filesandordirs; Name: "{localappdata}\nimbus\python"
Type: files; Name: "{userstartup}\Nimbus.lnk"
Type: files; Name: "{userprograms}\Nimbus.lnk"
Type: filesandordirs; Name: "{app}"

[Code]
// Write the files the updater needs: which commit this is, and which files the setup put down.
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\.version'), '{#NimbusVersion}', False);
end;
