; Nimbus-Setup.exe: built by .github/workflows/windows.yml with Inno Setup (ISCC windows\nimbus.iss).
; Per-user install, no admin prompt. The setup carries the app files; windows\install.ps1 then fetches Python
; (through uv) and the packages, adds the shortcuts, installs Claude Code if missing and starts Nimbus, which opens
; its own first-run wizard (windows\install.ps1 writes first-run.json for it).
; NimbusVersion (the commit) is passed in by the build: ISCC /DNimbusVersion=<sha> windows\nimbus.iss
;
; Upgrading: running a newer Nimbus-Setup.exe over an install keeps the same AppId, so it installs over the old
; files in place (it first stops a running Nimbus), re-runs install.ps1 (which skips what is already there) and
; leaves settings, memory and the Python environment alone. Task choices from the last run are remembered.
; Unattended: Nimbus-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART [/TASKS="elevated"] [/NOVOICE] [/NOCLAUDE]
;   [/NOLAUNCH]. To drop a default task: /TASKS="!startup".
; Signing is not done yet, so Windows SmartScreen shows "unknown publisher" until the download builds reputation.
; With a code-signing certificate (an OV/EV certificate or Azure Trusted Signing): define a SignTool, e.g.
;   ISCC /Ssigntool="signtool.exe sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f cert.pfx /p $p $f"
; and uncomment SignTool=signtool and SignedUninstaller=yes below.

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
; Windows 10 1809 or newer, 64-bit only (the Python packages have no 32-bit builds).
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
;SignTool=signtool
;SignedUninstaller=yes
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
Source: "..\*"; DestDir: "{app}"; Excludes: ".git\*,.github\*,dist\*,extension\node_modules\*,design\*,docs\*,*\__pycache__\*,__pycache__\*,*.pyc,*.log,*.new,.version,.files,.venv\*"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: "startup"; Description: "Start Nimbus when I sign in to Windows"
Name: "elevated"; Description: "Let Nimbus control apps that run as administrator (asks for admin permission once)"; Flags: unchecked

; There is no [Run] section: CurStepChanged in the code section starts install.ps1, so a failure can be reported.

[UninstallRun]
; The sign-in task made by the "administrator" option. Deleting a highest-privilege task can need admin rights; if
; it is refused the task stays (harmless: it points at files that are gone), and "schtasks /Delete /TN Nimbus /F"
; from an elevated terminal removes it. Stopping Nimbus itself happens in InitializeUninstall below.
Filename: "schtasks.exe"; Parameters: "/Delete /TN Nimbus /F"; Flags: runhidden; RunOnceId: "DropTask"

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\nimbus\venv"
Type: filesandordirs; Name: "{localappdata}\nimbus\uv"
Type: filesandordirs; Name: "{localappdata}\nimbus\python"
Type: files; Name: "{userstartup}\Nimbus.lnk"
Type: files; Name: "{userprograms}\Nimbus.lnk"
Type: filesandordirs; Name: "{app}"
Type: files; Name: "{localappdata}\nimbus\install.log"
Type: files; Name: "{localappdata}\nimbus\elevated-task-error.txt"
Type: files; Name: "{localappdata}\nimbus\nimbus.log*"
Type: dirifempty; Name: "{localappdata}\nimbus"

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

function HasSwitch(Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/' + Name) = 0 then
      Result := True;
end;

// Stops Nimbus's Python processes (those running from under ...\nimbus\ or from the app folder). The PowerShell
// doing it is left out of the match, because its own command line contains the same path.
procedure StopNimbus;
var
  Code: Integer;
begin
  Exec('powershell.exe', '-NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -like ''python*'' -and ($_.ExecutablePath -like ''*\nimbus\*'' -or $_.CommandLine -like ''*\Nimbus\app\*'') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

// Before any file is replaced: stop a running Nimbus (its Python keeps the packages' files open).
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopNimbus;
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
    if not WizardIsTaskSelected('startup') then
      Params := Params + ' -NoStartup';
    if HasSwitch('NOVOICE') then
      Params := Params + ' -NoVoice';
    if HasSwitch('NOCLAUDE') then
      Params := Params + ' -NoClaude';
    if HasSwitch('NOLAUNCH') then
      StringChangeEx(Params, ' -Launch', '', True);
    // No sign-in window in an unattended install: nobody is there to use it.
    if WizardSilent then
      Params := Params + ' -NoSignIn';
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

function InitializeUninstall: Boolean;
begin
  StopNimbus;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  // Settings, memory and saved connections are the user's: keep them unless the user says otherwise (never when silent).
  if CurUninstallStep = usPostUninstall then
    if not UninstallSilent then  // nested, not "and": Pascal Script may evaluate both sides, and a silent run must never show the box
      if MsgBox('Also delete your Nimbus settings and memory (the %APPDATA%\nimbus folder)?' + #13#10#13#10 +
                'Choose No to keep them, for example to reinstall later.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(ExpandConstant('{userappdata}\nimbus'), True, True, True);
end;
