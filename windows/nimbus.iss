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

; winfix-r5: without /DNimbusVersion the version comes from a VERSION file at the repo root (first line), and only
; then falls back to "dev". windows\build-setup.ps1 always passes the full commit, which the updater needs in .version.
; winfix-r6: the branch the build came from (.branch next to .version). The updater only moves to newer commits of it.
#ifndef NimbusBranch
  #define NimbusBranch "main"
#endif
#ifndef NimbusVersion
  #if FileExists(SourcePath + "..\VERSION")
    #define VersionFile FileOpen(SourcePath + "..\VERSION")
    #define NimbusVersion Trim(FileRead(VersionFile))
    #expr FileClose(VersionFile)
    #undef VersionFile
  #else
    #define NimbusVersion "dev"
  #endif
#endif
; The wizard, Add/Remove Programs and the registry show a short form of a 40-character commit.
#if Len(NimbusVersion) == 40
  #define NimbusShown Copy(NimbusVersion, 1, 7)
#else
  #define NimbusShown NimbusVersion
#endif

[Setup]
AppId={{6C1F4E2B-9F0A-4C55-9B7B-3E5D8C1A7E1B}
AppName=Nimbus
AppVersion={#NimbusShown}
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
Source: "..\*"; DestDir: "{app}"; Excludes: ".git\*,.github\*,dist\*,extension\node_modules\*,design\*,docs\*,*\__pycache__\*,__pycache__\*,*.pyc,*.log,*.new,.version,.branch,.files,.venv\*"; Flags: recursesubdirs ignoreversion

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
Type: filesandordirs; Name: "{localappdata}\nimbus\venv.new"
Type: filesandordirs; Name: "{localappdata}\nimbus\venv.old"
Type: files; Name: "{localappdata}\nimbus\venv.pending"
Type: filesandordirs; Name: "{localappdata}\nimbus\uv"
Type: filesandordirs; Name: "{localappdata}\nimbus\python"
Type: files; Name: "{userstartup}\Nimbus.lnk"
Type: files; Name: "{userprograms}\Nimbus.lnk"
Type: filesandordirs; Name: "{app}"
Type: files; Name: "{localappdata}\nimbus\install.log"
Type: files; Name: "{localappdata}\nimbus\elevated-task-error.txt"
Type: files; Name: "{localappdata}\nimbus\nimbus.log*"
Type: files; Name: "{localappdata}\nimbus\*-errors.log*"
Type: files; Name: "{localappdata}\nimbus\install-dry.log"
Type: filesandordirs; Name: "{localappdata}\nimbus\qml"
Type: filesandordirs; Name: "{localappdata}\nimbus\qmlcache"
; winfix-r6: the phone QML (NimbusButton, PhoneDevices, PhoneIndicator, PhonePairCard, phone_host) is generated; settings.json stays
Type: filesandordirs; Name: "{localappdata}\nimbus\qml-phone"
Type: filesandordirs; Name: "{localappdata}\nimbus\state"
; winfix-r2:bar-install  what the daemon, voice and the media tools leave beside the logs
Type: filesandordirs; Name: "{localappdata}\nimbus\cache"
Type: filesandordirs; Name: "{localappdata}\nimbus\nimbus-agent"
Type: filesandordirs; Name: "{localappdata}\nimbus\transcripts"
Type: filesandordirs; Name: "{localappdata}\nimbus\media-tools"
Type: files; Name: "{localappdata}\nimbus\nimbus-last-version"
Type: files; Name: "{localappdata}\nimbus\nimbus-places.json"
Type: files; Name: "{localappdata}\nimbus\nimbus-voice.log*"
; position.json (where the bar sits) stays with settings.json
; winfix-r5: left behind by a real Windows 11 run (settings.json and %APPDATA%\nimbus memory are NOT in this list)
Type: files; Name: "{localappdata}\nimbus\first-run.json"
Type: files; Name: "{localappdata}\nimbus\listening.hb"
Type: files; Name: "{localappdata}\nimbus\nimbus-daemon.json"
Type: files; Name: "{localappdata}\nimbus\nimbus-listen-starts.json"
Type: files; Name: "{localappdata}\nimbus\nimbus-voice-status.json"
Type: files; Name: "{localappdata}\nimbus\weather.json"
Type: files; Name: "{localappdata}\nimbus\install-ok.json"
Type: filesandordirs; Name: "{localappdata}\nimbus\apps"
Type: filesandordirs; Name: "{localappdata}\nimbus\timeline"
Type: dirifempty; Name: "{localappdata}\nimbus"

[Code]
var
  SetupFailed: Boolean;

// winfix-r5: lets setup end with a non-zero exit code when the install failed (a silent run has no message box).
procedure ExitProcess(uExitCode: Cardinal);
  external 'ExitProcess@kernel32.dll stdcall';

// Where install.ps1 puts its data: NIMBUS_DATA when that is set, else %LOCALAPPDATA%\nimbus.
function DataDir: String;
begin
  Result := GetEnv('NIMBUS_DATA');
  if Result = '' then
    Result := ExpandConstant('{localappdata}\nimbus');
end;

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

// Stops this install's own Python processes: the venv's python.exe / pythonw.exe and the uv-managed base Python it
// starts, matched by exact path prefix (never any python that merely has "nimbus" somewhere in its path). The
// PowerShell doing it is left out through $PID.
function PsQuote(S: String): String;
begin
  StringChangeEx(S, '''', '''''', True);
  Result := '''' + S + '''';
end;

procedure StopNimbus;
var
  Code: Integer;
  Venv, Base: String;
begin
  Venv := PsQuote(ExpandConstant('{localappdata}\nimbus\venv\Scripts\'));
  Base := PsQuote(ExpandConstant('{localappdata}\nimbus\python\'));
  Exec('powershell.exe', '-NoProfile -Command "$v = ' + Venv + '; $b = ' + Base + '; ' +
       'Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.ExecutablePath -and ' +
       '(($_.Name -in @(''python.exe'', ''pythonw.exe'') -and ($_.ExecutablePath.StartsWith($v, [StringComparison]::OrdinalIgnoreCase) -or ' +
       '$_.ExecutablePath.StartsWith($b, [StringComparison]::OrdinalIgnoreCase)))) } | ' +
       'ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"', '', SW_HIDE, ewWaitUntilTerminated, Code);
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
    SaveStringToFile(ExpandConstant('{app}\.branch'), '{#NimbusBranch}', False);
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
    // install.ps1 writes install-ok.json as its last step: a zero exit without it is still a failure.
    if (Code = 0) and not FileExists(DataDir + '\install-ok.json') then
      Code := -2;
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

// A silent run reports a failed install through the exit code (the default is 0 because the files were copied).
procedure DeinitializeSetup;
begin
  if SetupFailed and WizardSilent then
    ExitProcess(9);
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

// uv keeps junctions (python\cpython-3.12-...) in its install dir. Take them out as links first, so the folder delete
// that follows never has to cope with one (a stale one can make it fail, or walk to somewhere else).
procedure DropPythonLinks;
var
  FR: TFindRec;
  Dir: String;
  Code: Integer;
begin
  Dir := ExpandConstant('{localappdata}\nimbus\python\');
  if FindFirst(Dir + '*', FR) then
  try
    repeat
      if ((FR.Attributes and $400) <> 0) and (FR.Name <> '.') and (FR.Name <> '..') then  // FILE_ATTRIBUTE_REPARSE_POINT
        // Directory.Delete(path, false) removes a junction or symlink itself, never what it points at.
        Exec('powershell.exe', '-NoProfile -Command "try { [IO.Directory]::Delete(' + PsQuote(Dir + FR.Name) + ', $false) } catch { }"',
             '', SW_HIDE, ewWaitUntilTerminated, Code);
    until not FindNext(FR);
  finally
    FindClose(FR);
  end;
end;

function InitializeUninstall: Boolean;
begin
  StopNimbus;
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  // Older installs left "delete position.json" in unins000.dat, and Inno keeps every install's [UninstallDelete]
  // lines for the same AppId. Keep a copy before those run and put it back after, so the bar returns where it was.
  if CurUninstallStep = usUninstall then
  begin
    DropPythonLinks;
    if FileExists(ExpandConstant('{localappdata}\nimbus\position.json')) then
      FileCopy(ExpandConstant('{localappdata}\nimbus\position.json'),
               ExpandConstant('{localappdata}\nimbus\position.json.keep'), False);
  end;
  // The user's own data stays unless they say otherwise (never when silent): settings in %LOCALAPPDATA%\nimbus
  // (settings.json, next to the logs the uninstaller already removed) and memory/connections in %APPDATA%\nimbus.
  if CurUninstallStep = usPostUninstall then
    if not UninstallSilent then  // nested, not "and": Pascal Script may evaluate both sides, and a silent run must never show the box
      if MsgBox('Also delete your Nimbus settings (%LOCALAPPDATA%\nimbus\settings.json) and memory (the %APPDATA%\nimbus folder)?' + #13#10#13#10 +
                'Choose No to keep them, for example to reinstall later.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DeleteFile(ExpandConstant('{localappdata}\nimbus\settings.json'));
        DeleteFile(ExpandConstant('{localappdata}\nimbus\position.json'));
        DeleteFile(ExpandConstant('{localappdata}\nimbus\position.json.keep'));
        DelTree(ExpandConstant('{userappdata}\nimbus'), True, True, True);
        RemoveDir(ExpandConstant('{localappdata}\nimbus'));  // only succeeds when empty
      end;
  if CurUninstallStep = usPostUninstall then
    if FileExists(ExpandConstant('{localappdata}\nimbus\position.json.keep')) then
    begin
      if not FileExists(ExpandConstant('{localappdata}\nimbus\position.json')) then
        RenameFile(ExpandConstant('{localappdata}\nimbus\position.json.keep'),
                   ExpandConstant('{localappdata}\nimbus\position.json'))
      else
        DeleteFile(ExpandConstant('{localappdata}\nimbus\position.json.keep'));
    end;
end;
