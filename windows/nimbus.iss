; Nimbus-Setup.exe: built by .github/workflows/windows.yml with Inno Setup (ISCC windows\nimbus.iss).
; Per-user install, no admin prompt. The setup carries the app files; windows\install.ps1 then fetches Python
; (through uv) and the packages, adds the shortcuts, installs Claude Code if missing and starts Nimbus, which opens
; its own first-run wizard (windows\install.ps1 writes first-run.json for it).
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
; Pages: a welcome note, the optional "control apps that run as administrator" box, then Install, then a short finish page.
; Nimbus starts itself at the end and opens its own setup wizard (sign-in, microphone), so there is no terminal step here.
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Nimbus-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=nimbus.ico
UninstallDisplayIcon={app}\windows\nimbus.ico
CloseApplications=force
DisableWelcomePage=no
DisableFinishedPage=no
; No [Run] section, so the finish page has no checkbox (nothing opens a terminal).

[Files]
Source: "..\*"; DestDir: "{app}"; Excludes: ".git\*,.github\*,dist\*,__pycache__\*,*.pyc,design\*,docs\*"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: "elevated"; Description: "Let Nimbus control apps that run as administrator (asks for admin permission once)"; Flags: unchecked

; There is no [Run] section: CurStepChanged in the code section starts install.ps1, so a failure can be reported.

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
var
  SetupFailed: Boolean;

procedure InitializeWizard;
begin
  // Windows SmartScreen may warn about an app it has not seen before before this page even appears. Say so up front.
  WizardForm.WelcomeLabel2.Caption :=
    'This sets up Nimbus for your account only. It does not need administrator rights.' + #13#10#13#10 +
    'Windows may say it does not know this app. Choose More info, then Run anyway.' + #13#10#13#10 +
    'Click Next to continue.';
end;

// Before any file is replaced: stop a running Nimbus (its Python keeps the packages' files open).
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec('powershell.exe', '-NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like ''*\nimbus\*'' -and $_.Name -like ''python*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Params: String;
begin
  if CurStep = ssPostInstall then
  begin
    // Which commit this is, for the updater.
    SaveStringToFile(ExpandConstant('{app}\.version'), '{#NimbusVersion}', False);
    // Python, the packages, the speech model, shortcuts, Claude Code; then start Nimbus. Visible, because the first
    // run downloads a few hundred MB and the user should see it working.
    WizardForm.StatusLabel.Caption := 'Setting up Python, the packages and the speech model (a few minutes the first time)...';
    Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\windows\install.ps1') + '" -Launch -NoPause';
    if WizardIsTaskSelected('elevated') then
      Params := Params + ' -Elevated';
    if not Exec('powershell.exe', Params, '', SW_SHOW, ewWaitUntilTerminated, Code) then
      Code := -1;
    if Code <> 0 then
    begin
      SetupFailed := True;
      if not WizardSilent then
        MsgBox('Nimbus could not finish setting up (code ' + IntToStr(Code) + ').' + #13#10#13#10 +
               'Everything the setup did is saved in ' + ExpandConstant('{localappdata}\nimbus\install.log') + '.' + #13#10 +
               'Run Nimbus-Setup again. If it fails again, open an issue on GitHub and attach that file.', mbError, MB_OK);
    end;
  end;
end;

// The last page is short and has no options: Nimbus is already open and shows its own setup.
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
  begin
    if SetupFailed then
    begin
      WizardForm.FinishedHeadingLabel.Caption := 'Nimbus did not finish setting up';
      WizardForm.FinishedLabel.Caption := 'The details are in ' + ExpandConstant('{localappdata}\nimbus\install.log') + '. Run this setup again to retry.';
    end
    else
    begin
      WizardForm.FinishedHeadingLabel.Caption := 'Nimbus is ready';
      WizardForm.FinishedLabel.Caption := 'Nimbus is running. Press Ctrl+Alt+Space.';
    end;
  end;
end;
