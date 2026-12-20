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
;   [/NOLAUNCH] [/NOCUDA] [/NOEXTHOST] [/NOCAMERA]. To drop a default task: /TASKS="!startup".
;   (A silent run asks nothing and shows nothing; install.ps1 picks the speech model and CUDA from the PC itself.)
;   Optional parts, all on by default: /NONATURALVOICE /NOWAKEWORD /NOTRANSLATE /NOOCR /NOEXTRAS drop one (interactive: the "Optional parts" page).
; Interactive: Welcome, "Your PC" (what was detected), "What to install" (voice and model size, NVIDIA CUDA, browser
;   extension host, start with Windows, Claude Code, the administrator task), Ready (the choices to confirm), then Install
;   with a live step counter and the script's own output, and a summary page: what worked, what failed, what is left for you.
;   The choices are remembered for the next run. install.ps1 reports its steps as @@NIMBUS| lines in install-progress.log.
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
; Pages: welcome, "Your PC", "What to install" (it replaces the stock task list; the [Tasks] below still answer /TASKS in a
; silent run), Ready (the confirmation), Install (live), a summary, then a short finish page.
; Nimbus starts itself at the end and opens its own setup wizard (sign-in, microphone), so there is no terminal step here.
; A little more room than the default, for the options and for the live output of the install script.
WizardSizePercent=115,120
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
Source: "..\*"; DestDir: "{app}"; Excludes: ".git\*,.github\*,dist\*,extension\node_modules\*,design\*,docs\*,bloom-shots\*,.ptest\*,*\__pycache__\*,__pycache__\*,*.pyc,*.log,*.new,.version,.branch,.files,.venv\*"; Flags: recursesubdirs ignoreversion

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
Type: files; Name: "{localappdata}\nimbus\install-progress.log"
Type: filesandordirs; Name: "{localappdata}\nimbus\apps"
Type: filesandordirs; Name: "{localappdata}\nimbus\timeline"
Type: dirifempty; Name: "{localappdata}\nimbus"

[Code]
// Inno's Pascal Script has no Application.ProcessMessages: pump the window messages through user32 instead.
type
  TPumpMsg = record
    hwnd: HWND;
    message: UINT;
    wParam: Longint;
    lParam: Longint;
    time: DWORD;
    ptX: Longint;
    ptY: Longint;
    lPrivate: DWORD;
  end;

function PeekMessage(var lpMsg: TPumpMsg; hWnd: HWND; wMsgFilterMin, wMsgFilterMax, wRemoveMsg: UINT): BOOL;
  external 'PeekMessageW@user32.dll stdcall';
function TranslateMessage(const lpMsg: TPumpMsg): BOOL;
  external 'TranslateMessage@user32.dll stdcall';
function DispatchMessage(const lpMsg: TPumpMsg): Longint;
  external 'DispatchMessageW@user32.dll stdcall';

procedure PumpMessages;
var
  Msg: TPumpMsg;
begin
  while PeekMessage(Msg, 0, 0, 0, 1) do   // 1 = PM_REMOVE
  begin
    TranslateMessage(Msg);
    DispatchMessage(Msg);
  end;
end;

var
  SetupFailed: Boolean;
  // what Setup found on this PC
  HasNvidia, ClaudeFound: Boolean;
  NvidiaName: String;
  // pages and controls
  SysPage, OptPage, SumPage: TWizardPage;
  ChkVoice, ChkCuda, ChkCamera, ChkExt, ChkStartup, ChkClaude, ChkElevated: TNewCheckBox;
  RadSmall, RadLarge: TNewRadioButton;
  LiveMemo, SumMemo: TNewMemo;
  // what the install script reported while it ran
  ProgressFile: String;
  LinesSeen, RunStepNo, RunStepTotal, RunExit: Integer;
  RunDone: Boolean;
  RunLabel, RunSteps, RunWarns, RunFails, RunTodos: String;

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

// ---------------------------------------------------------------- what is on this PC

function PadKey(I: Integer): String;
var
  S: String;
begin
  S := IntToStr(I);
  while Length(S) < 4 do
    S := '0' + S;
  Result := S;
end;

// The display adapters are the numbered keys 0000, 0001, ... under the display class; DriverDesc is the card's name.
function FindNvidia: String;
var
  I: Integer;
  Desc: String;
begin
  Result := '';
  for I := 0 to 15 do
    if Result = '' then
      if RegQueryStringValue(HKLM, 'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\' + PadKey(I),
                             'DriverDesc', Desc) then
        if Pos('NVIDIA', Uppercase(Desc)) > 0 then
          Result := Desc;
end;

function AppPathExists(const Exe: String): Boolean;
var
  Key: String;
begin
  Key := 'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\' + Exe;
  Result := RegKeyExists(HKCU, Key);
  if not Result then
    Result := RegKeyExists(HKLM, Key);
end;

function BrowserList: String;
begin
  Result := '';
  if AppPathExists('chrome.exe') or FileExists(ExpandConstant('{localappdata}\Google\Chrome\Application\chrome.exe')) then
    Result := Result + 'Chrome, ';
  if AppPathExists('msedge.exe') then
    Result := Result + 'Edge, ';
  if AppPathExists('brave.exe') or FileExists(ExpandConstant('{localappdata}\BraveSoftware\Brave-Browser\Application\brave.exe')) then
    Result := Result + 'Brave, ';
  if Result <> '' then
    Delete(Result, Length(Result) - 1, 2);
end;

function FindClaude: Boolean;
begin
  Result := FileExists(GetEnv('USERPROFILE') + '\.local\bin\claude.exe');
  if not Result then
    Result := FileSearch('claude.exe', GetEnv('PATH')) <> '';
end;

function WindowsName: String;
var
  WV: TWindowsVersion;
begin
  GetWindowsVersionEx(WV);
  if WV.Build >= 22000 then
    Result := 'Windows 11'
  else
    Result := 'Windows 10';
  Result := Result + ' (build ' + IntToStr(WV.Build) + ')';
  if Is64BitInstallMode then
    Result := Result + ', 64-bit';
end;

// The commit of a Nimbus already installed here (the first 7 characters), or ''.
function InstalledVersion: String;
var
  S: AnsiString;
begin
  Result := '';
  if LoadStringFromFile(ExpandConstant('{localappdata}\Nimbus\app\.version'), S) then
    Result := Trim(String(S));
  if Length(Result) = 40 then
    Result := Copy(Result, 1, 7);
end;

// ---------------------------------------------------------------- the choices
// A silent run (/SILENT, /VERYSILENT) reads the switches and /TASKS exactly as before; an interactive run reads the page.

function OptVoice: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOVOICE')
  else
    Result := ChkVoice.Checked;
end;

function OptModel: String;
begin
  if RadLarge.Checked then
    Result := 'large-v3-turbo'
  else
    Result := 'small';
end;

function OptCuda: Boolean;
begin
  Result := ChkCuda.Checked and HasNvidia;
end;

function OptCamera: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOCAMERA')
  else
    Result := ChkCamera.Checked;
end;

function OptExt: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOEXTHOST')
  else
    Result := ChkExt.Checked;
end;

function OptStartup: Boolean;
begin
  if WizardSilent then
    Result := WizardIsTaskSelected('startup')
  else
    Result := ChkStartup.Checked;
end;

function OptClaude: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOCLAUDE')
  else
    Result := ChkClaude.Checked;
end;

function OptElevated: Boolean;
begin
  if WizardSilent then
    Result := WizardIsTaskSelected('elevated')
  else
    Result := ChkElevated.Checked;
end;

// The optional parts: Natural voice, Wake word, Offline translation, Screen text reading, Extra integrations. All on by
// default; a silent run drops one with /NONATURALVOICE /NOWAKEWORD /NOTRANSLATE /NOOCR /NOEXTRAS. install.ps1 installs each from
// its own windows\requirements-*.txt, and Nimbus itself (Settings, System, Install missing parts) can add any later.
var
  PartsPage: TWizardPage;
  ChkNatural, ChkWake, ChkTranslate, ChkOcr, ChkExtras: TNewCheckBox;

function OptNatural: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NONATURALVOICE')
  else
    Result := ChkNatural.Checked;
end;

function OptWake: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOWAKEWORD')
  else
    Result := ChkWake.Checked;
end;

function OptTranslate: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOTRANSLATE')
  else
    Result := ChkTranslate.Checked;
end;

function OptOcr: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOOCR')
  else
    Result := ChkOcr.Checked;
end;

function OptExtras: Boolean;
begin
  if WizardSilent then
    Result := not HasSwitch('NOEXTRAS')
  else
    Result := ChkExtras.Checked;
end;

function PartsFlags: String;
begin
  Result := '';
  if not OptNatural then
    Result := Result + ' -NoNaturalVoice';
  if not OptWake then
    Result := Result + ' -NoWakeWord';
  if not OptTranslate then
    Result := Result + ' -NoTranslate';
  if not OptOcr then
    Result := Result + ' -NoOcr';
  if not OptExtras then
    Result := Result + ' -NoExtras';
end;

// The switches for install.ps1.
function InstallFlags: String;
begin
  Result := '';
  if not HasSwitch('NOLAUNCH') then
    Result := '-Launch ';
  Result := Result + '-NoPause';
  if OptElevated then
    Result := Result + ' -Elevated';
  if not OptStartup then
    Result := Result + ' -NoStartup';
  if not OptVoice then
    Result := Result + ' -NoVoice'
  else if not WizardSilent then
  begin
    if OptCuda then
      Result := Result + ' -Cuda'
    else
      Result := Result + ' -NoCuda';
  end
  else if HasSwitch('NOCUDA') then
    Result := Result + ' -NoCuda';
  if not OptClaude then
    Result := Result + ' -NoClaude';
  if not OptCamera then
    Result := Result + ' -NoCamera';
  if not OptExt then
    Result := Result + ' -NoExtensionHost';
  Result := Result + PartsFlags;
  // No sign-in window in an unattended install: nobody is there to use it.
  if WizardSilent then
    Result := Result + ' -NoSignIn';
end;

function PrevBool(const Name: String; Fallback: Boolean): Boolean;
var
  S: String;
begin
  S := GetPreviousData(Name, '');
  if S = '1' then
    Result := True
  else if S = '0' then
    Result := False
  else
    Result := Fallback;
end;

function BoolData(B: Boolean): String;
begin
  if B then
    Result := '1'
  else
    Result := '0';
end;

function YesNo(B: Boolean; const IfYes, IfNo: String): String;
begin
  if B then
    Result := IfYes
  else
    Result := IfNo;
end;

procedure VoiceClick(Sender: TObject);
begin
  RadSmall.Enabled := ChkVoice.Checked;
  RadLarge.Enabled := ChkVoice.Checked;
  ChkCuda.Enabled := ChkVoice.Checked and HasNvidia;
end;

function MakeCheck(Page: TWizardPage; const Cap: String; ATop, ALeft: Integer): TNewCheckBox;
begin
  Result := TNewCheckBox.Create(Page);
  Result.Parent := Page.Surface;
  Result.Left := ALeft;
  Result.Top := ATop;
  Result.Width := Page.SurfaceWidth - ALeft;
  Result.Height := ScaleY(17);
  Result.Caption := Cap;
end;

function MakeRadio(Page: TWizardPage; const Cap: String; ATop, ALeft: Integer): TNewRadioButton;
begin
  Result := TNewRadioButton.Create(Page);
  Result.Parent := Page.Surface;
  Result.Left := ALeft;
  Result.Top := ATop;
  Result.Width := Page.SurfaceWidth - ALeft;
  Result.Height := ScaleY(17);
  Result.Caption := Cap;
end;

procedure BuildSystemPage;
var
  L: TNewStaticText;
  T, Nl, Inst, Br: String;
begin
  Nl := #13#10;
  SysPage := CreateCustomPage(wpWelcome, 'Your PC', 'This is what Setup found. Nothing has been changed yet.');
  T := 'Operating system:   ' + WindowsName + Nl + Nl;
  if HasNvidia then
    T := T + 'Graphics card:   ' + NvidiaName + Nl + '   NVIDIA: voice recognition can run on it, much faster.' + Nl + Nl
  else
    T := T + 'Graphics card:   no NVIDIA GPU found' + Nl + '   Voice recognition will run on the processor.' + Nl + Nl;
  Br := BrowserList;
  if Br = '' then
    Br := 'none of Chrome, Edge or Brave found';
  T := T + 'Browsers:   ' + Br + Nl + Nl;
  if ClaudeFound then
    T := T + 'Claude Code:   already installed' + Nl + Nl
  else
    T := T + 'Claude Code:   not installed (Setup can install it)' + Nl + Nl;
  Inst := InstalledVersion;
  if Inst <> '' then
    T := T + 'Nimbus:   version ' + Inst + ' is installed; this updates it and keeps your settings' + Nl + Nl
  else
    T := T + 'Nimbus:   not installed yet' + Nl + Nl;
  T := T + 'Install folder:   ' + ExpandConstant('{localappdata}\Nimbus\app') + Nl +
       '   Only your own account is changed; no administrator rights are needed.' + Nl +
       '   About 2 GB of disk space, 5 GB with voice.';
  L := TNewStaticText.Create(SysPage);
  L.Parent := SysPage.Surface;
  L.Left := 0;
  L.Top := 0;
  L.AutoSize := False;
  L.WordWrap := True;
  L.Width := SysPage.SurfaceWidth;
  L.Height := SysPage.SurfaceHeight;
  L.Caption := T;
end;

procedure BuildPartsPage;
var
  Y, Step: Integer;
begin
  PartsPage := CreateCustomPage(OptPage.ID, 'Optional parts', 'These add features and download extra packages. All are on by default; Nimbus can install any of them later (Settings, System).');
  Step := ScaleY(23);
  Y := 0;

  ChkNatural := MakeCheck(PartsPage, 'Natural voice: Kokoro and Pocket TTS voices (a few hundred MB)', Y, 0);
  ChkNatural.Checked := PrevBool('natural', True);
  if HasSwitch('NONATURALVOICE') then
    ChkNatural.Checked := False;
  Y := Y + Step;

  ChkWake := MakeCheck(PartsPage, 'Wake word: say the wake word instead of pressing a key (needs voice)', Y, 0);
  ChkWake.Checked := PrevBool('wake', True);
  if HasSwitch('NOWAKEWORD') then
    ChkWake.Checked := False;
  Y := Y + Step;

  ChkTranslate := MakeCheck(PartsPage, 'Offline translation (the language pair downloads on first use)', Y, 0);
  ChkTranslate.Checked := PrevBool('translate', True);
  if HasSwitch('NOTRANSLATE') then
    ChkTranslate.Checked := False;
  Y := Y + Step;

  ChkOcr := MakeCheck(PartsPage, 'Screen text reading (installs the Tesseract program with winget)', Y, 0);
  ChkOcr.Checked := PrevBool('ocr', True);
  if HasSwitch('NOOCR') then
    ChkOcr.Checked := False;
  Y := Y + Step;

  ChkExtras := MakeCheck(PartsPage, 'Extra integrations: YouTube Music, Telegram account, meeting search', Y, 0);
  ChkExtras.Checked := PrevBool('extras', True);
  if HasSwitch('NOEXTRAS') then
    ChkExtras.Checked := False;
end;

procedure BuildOptionsPage;
var
  Y, Step: Integer;
  PrevModel: String;
  UseLarge: Boolean;
begin
  OptPage := CreateCustomPage(SysPage.ID, 'What to install', 'Pick what Nimbus should set up. You can change all of this later in Nimbus.');
  Step := ScaleY(23);
  Y := 0;

  ChkVoice := MakeCheck(OptPage, 'Voice control: talk to Nimbus (downloads a speech model)', Y, 0);
  ChkVoice.Checked := PrevBool('voice', True);
  if HasSwitch('NOVOICE') then
    ChkVoice.Checked := False;
  Y := Y + Step;

  PrevModel := GetPreviousData('model', '');
  if PrevModel = 'large' then
    UseLarge := True
  else if PrevModel = 'small' then
    UseLarge := False
  else
    UseLarge := HasNvidia;
  RadSmall := MakeRadio(OptPage, 'Small model: about 0.5 GB, fast, fine on any PC', Y, ScaleX(20));
  Y := Y + Step;
  RadLarge := MakeRadio(OptPage, 'large-v3-turbo: about 1.6 GB, more accurate, best with an NVIDIA GPU', Y, ScaleX(20));
  RadSmall.Checked := not UseLarge;
  RadLarge.Checked := UseLarge;
  Y := Y + Step;

  if HasNvidia then
    ChkCuda := MakeCheck(OptPage, 'Use my NVIDIA GPU for voice (adds about 1 GB of CUDA libraries)', Y, ScaleX(20))
  else
    ChkCuda := MakeCheck(OptPage, 'Use an NVIDIA GPU for voice (none found on this PC)', Y, ScaleX(20));
  ChkCuda.Checked := PrevBool('cuda', HasNvidia) and HasNvidia;
  Y := Y + Step + ScaleY(6);

  ChkCamera := MakeCheck(OptPage, 'Camera features: gestures, posture coach and more (the camera stays off until you switch a feature on)', Y, 0);
  ChkCamera.Checked := PrevBool('camera', True);
  if HasSwitch('NOCAMERA') then
    ChkCamera.Checked := False;
  Y := Y + Step;

  ChkExt := MakeCheck(OptPage, 'Browser extension host: lets Nimbus work with web pages and the wallet', Y, 0);
  ChkExt.Checked := PrevBool('exthost', True);
  if HasSwitch('NOEXTHOST') then
    ChkExt.Checked := False;
  Y := Y + Step;

  ChkStartup := MakeCheck(OptPage, 'Start Nimbus when I sign in to Windows', Y, 0);
  ChkStartup.Checked := PrevBool('startup', True);
  Y := Y + Step;

  if ClaudeFound then
    ChkClaude := MakeCheck(OptPage, 'Install Claude Code, the default brain (already installed, nothing to do)', Y, 0)
  else
    ChkClaude := MakeCheck(OptPage, 'Install Claude Code, the default brain (you sign in to Claude later)', Y, 0);
  ChkClaude.Checked := PrevBool('claude', True);
  if HasSwitch('NOCLAUDE') then
    ChkClaude.Checked := False;
  Y := Y + Step;

  ChkElevated := MakeCheck(OptPage, 'Let Nimbus control apps that run as administrator (Windows asks once)', Y, 0);
  ChkElevated.Checked := PrevBool('elevated', False);

  ChkVoice.OnClick := @VoiceClick;
  VoiceClick(ChkVoice);
end;

// ---------------------------------------------------------------- reading what install.ps1 reports

// The N-th (0-based) field of a '|' separated line; '' when there is none.
function Field(const S: String; N: Integer): String;
var
  Rest: String;
  P, I: Integer;
begin
  Rest := S;
  for I := 1 to N do
  begin
    P := Pos('|', Rest);
    if P = 0 then
    begin
      Result := '';
      Exit;
    end;
    Rest := Copy(Rest, P + 1, Length(Rest));
  end;
  P := Pos('|', Rest);
  if P = 0 then
    Result := Rest
  else
    Result := Copy(Rest, 1, P - 1);
end;

procedure AddLive(const S: String);
begin
  if LiveMemo.Lines.Count > 400 then
    LiveMemo.Lines.Delete(0);
  LiveMemo.Lines.Add(S);
end;

procedure HandleMark(const Line: String);
var
  Kind, Status: String;
begin
  Kind := Field(Line, 1);
  if Kind = 'STEP' then
  begin
    RunStepNo := StrToIntDef(Field(Line, 2), 0);
    RunStepTotal := StrToIntDef(Field(Line, 3), 0);
    RunLabel := Field(Line, 5);
    WizardForm.StatusLabel.Caption := 'Step ' + IntToStr(RunStepNo) + ' of ' + IntToStr(RunStepTotal) + ': ' + RunLabel;
    if RunStepTotal > 0 then
    begin
      WizardForm.ProgressGauge.Max := RunStepTotal;
      WizardForm.ProgressGauge.Position := RunStepNo - 1;
    end;
    AddLive('== [' + IntToStr(RunStepNo) + '/' + IntToStr(RunStepTotal) + '] ' + RunLabel);
  end
  else if Kind = 'STEPEND' then
  begin
    Status := Field(Line, 3);
    if Status = 'warn' then
      RunSteps := RunSteps + '  [!]  ' + RunLabel + ' (finished, with a warning)' + #13#10
    else
      RunSteps := RunSteps + '  [ok]  ' + RunLabel + #13#10;
    if RunStepNo > 0 then
      WizardForm.ProgressGauge.Position := RunStepNo;
  end
  else if Kind = 'WARN' then
  begin
    RunWarns := RunWarns + '  - ' + Field(Line, 3) + #13#10;
    AddLive('!! ' + Field(Line, 3));
  end
  else if Kind = 'FAIL' then
  begin
    RunFails := RunFails + '  [FAILED]  ' + RunLabel + ': ' + Field(Line, 3) + #13#10;
    AddLive('XX ' + Field(Line, 3));
  end
  else if Kind = 'TODO' then
    RunTodos := RunTodos + '  - ' + Field(Line, 2) + #13#10
  else if Kind = 'LOG' then
    AddLive('   ' + Field(Line, 2))
  else if Kind = 'EXIT' then
  begin
    RunExit := StrToIntDef(Field(Line, 2), 1);
    RunDone := True;
  end;
end;

// Reads the lines that were added to the progress file since the last look. install.ps1 opens and closes the file for
// every line, so it is nearly always free; when it is not, the next poll gets it.
procedure PollProgress;
var
  Lines: TArrayOfString;
  I, N: Integer;
begin
  if not LoadStringsFromFile(ProgressFile, Lines) then
    Exit;
  N := GetArrayLength(Lines);
  for I := LinesSeen to N - 1 do
    if Copy(Lines[I], 1, 9) = '@@NIMBUS|' then
      HandleMark(Lines[I]);
  if N > LinesSeen then
    LinesSeen := N;
end;

// Runs install.ps1 hidden and shows what it does as it happens. A small PowerShell wrapper sets two variables, runs the
// script (in its own PowerShell, so the exit code is the script's and not a stale native code), and always writes an EXIT line at the end, so this loop knows when to stop even if the script dies.
function RunInstallLive(const ScriptPath, Flags: String): Integer;
var
  WrapText, Params: String;
  Code, Idle, Before: Integer;
begin
  ProgressFile := DataDir + '\install-progress.log';
  ForceDirectories(DataDir);
  DeleteFile(ProgressFile);
  LinesSeen := 0;
  RunStepNo := 0;
  RunStepTotal := 0;
  RunExit := -1;
  RunDone := False;
  RunLabel := '';
  RunSteps := '';
  RunWarns := '';
  RunFails := '';
  RunTodos := '';

  WrapText := '$env:NIMBUS_PROGRESS=' + PsQuote(ProgressFile) + '; ';
  if OptVoice then
    WrapText := WrapText + '$env:NIMBUS_WHISPER=' + PsQuote(OptModel) + '; ';
  WrapText := WrapText + 'try { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File ' + PsQuote(ScriptPath) + ' ' + Flags + '; $c = $LASTEXITCODE } catch { $c = 1 }; ' +
    'if ($null -eq $c) { $c = 0 }; ' +
    '[IO.File]::AppendAllText(' + PsQuote(ProgressFile) + ', ''@@NIMBUS|EXIT|'' + $c + [Environment]::NewLine)';
  Params := '-NoProfile -ExecutionPolicy Bypass -Command "' + WrapText + '"';

  // The Install page now shows the live output instead of the file list.
  WizardForm.StatusLabel.Caption := 'Starting the install script...';
  WizardForm.FilenameLabel.Visible := False;
  LiveMemo.Top := WizardForm.ProgressGauge.Top + WizardForm.ProgressGauge.Height + ScaleY(12);
  LiveMemo.Left := 0;
  LiveMemo.Width := WizardForm.InstallingPage.Width;
  LiveMemo.Height := WizardForm.InstallingPage.Height - LiveMemo.Top;
  if LiveMemo.Height < ScaleY(60) then
    LiveMemo.Height := ScaleY(100);
  LiveMemo.Lines.Clear;
  LiveMemo.Visible := True;
  WizardForm.ProgressGauge.Min := 0;
  WizardForm.ProgressGauge.Max := 10;
  WizardForm.ProgressGauge.Position := 0;
  WizardForm.CancelButton.Enabled := False;   // a half-finished install is worse than waiting; the log has everything

  if not Exec('powershell.exe', Params, '', SW_HIDE, ewNoWait, Code) then
  begin
    RunFails := '  [FAILED]  Could not start PowerShell (error ' + IntToStr(Code) + ').' + #13#10;
    WizardForm.CancelButton.Enabled := True;
    Result := -1;
    Exit;
  end;

  Idle := 0;
  while not RunDone do
  begin
    Sleep(300);
    PumpMessages;   // keeps the wizard painting and responsive while the script runs
    Before := LinesSeen;
    PollProgress;
    if LinesSeen <> Before then
      Idle := 0
    else
      Idle := Idle + 1;
    // Nothing at all for two minutes: the script never started. Nothing for 45 minutes: it is stuck.
    if (LinesSeen = 0) and (Idle > 400) then
    begin
      RunFails := '  [FAILED]  The install script did not start.' + #13#10;
      RunExit := -4;
      RunDone := True;
    end;
    if Idle > 9000 then
    begin
      RunFails := RunFails + '  [FAILED]  The install script stopped answering.' + #13#10;
      RunExit := -3;
      RunDone := True;
    end;
  end;
  WizardForm.CancelButton.Enabled := True;
  Result := RunExit;
end;

function BuildSummary: String;
var
  Nl: String;
begin
  Nl := #13#10;
  if SetupFailed then
    Result := 'Nimbus did not finish setting up.' + Nl + Nl
  else
    Result := 'Nimbus is installed.' + Nl + Nl;
  if RunSteps <> '' then
    Result := Result + 'What was done' + Nl + RunSteps + Nl;
  if SetupFailed then
  begin
    Result := Result + 'What went wrong' + Nl;
    if RunFails <> '' then
      Result := Result + RunFails
    else
      Result := Result + '  The install script stopped before it finished (exit code ' + IntToStr(RunExit) + ').' + Nl;
    Result := Result + '  Everything that was done is saved in ' + DataDir + '\install.log.' + Nl +
              '  Run this setup again to retry; it skips what is already done.' + Nl + Nl;
  end;
  if RunWarns <> '' then
    Result := Result + 'Worth a look' + Nl + RunWarns + Nl;
  if RunTodos <> '' then
    Result := Result + 'Still for you to do' + Nl + RunTodos + Nl
  else if not SetupFailed then
    Result := Result + 'Still for you to do' + Nl + '  - Nothing.' + Nl + Nl;
  if not SetupFailed then
    Result := Result + 'Nimbus is running. Press Ctrl+Alt+Space to talk to it.' + Nl;
end;

// ---------------------------------------------------------------- the wizard's own events

procedure InitializeWizard;
begin
  // Windows SmartScreen may warn about an app it has not seen before before this page even appears. Say so up front.
  WizardForm.WelcomeLabel2.Caption :=
    'This sets up Nimbus for your account only. It does not need administrator rights.' + #13#10#13#10 +
    'Windows may say it does not know this app. Choose More info, then Run anyway.' + #13#10#13#10 +
    'Setup shows what it found on this PC, asks what you want, and then shows every step as it happens.' + #13#10#13#10 +
    'Click Next to continue.';

  NvidiaName := FindNvidia;
  HasNvidia := NvidiaName <> '';
  ClaudeFound := FindClaude;
  BuildSystemPage;
  BuildOptionsPage;
  BuildPartsPage;
  SumPage := CreateCustomPage(wpInstalling, 'Setup finished', 'This is what worked, what did not, and what is left for you.');
  SumMemo := TNewMemo.Create(SumPage);
  SumMemo.Parent := SumPage.Surface;
  SumMemo.Left := 0;
  SumMemo.Top := 0;
  SumMemo.Width := SumPage.SurfaceWidth;
  SumMemo.Height := SumPage.SurfaceHeight;
  SumMemo.ReadOnly := True;
  SumMemo.ScrollBars := ssVertical;
  // The live output of the install script, on the Install page.
  LiveMemo := TNewMemo.Create(WizardForm);
  LiveMemo.Parent := WizardForm.InstallingPage;
  LiveMemo.ReadOnly := True;
  LiveMemo.ScrollBars := ssVertical;
  LiveMemo.Font.Name := 'Consolas';
  LiveMemo.Font.Size := 8;
  LiveMemo.Visible := False;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  // The "What to install" page replaces the stock task list (the tasks still answer /TASKS for a silent run).
  if PageID = wpSelectTasks then
    Result := True;
end;

function ModelWords: String;
begin
  if RadLarge.Checked then
    Result := 'large-v3-turbo (about 1.6 GB)'
  else
    Result := 'small (about 0.5 GB)';
end;

// The "Ready to Install" page is the confirmation: it lists the choices.
function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := 'Nimbus will be installed for your account only (no administrator rights).' + NewLine + NewLine +
            'Folder:' + NewLine + Space + ExpandConstant('{localappdata}\Nimbus\app') + NewLine + NewLine +
            'What will be set up:' + NewLine +
            Space + 'Voice control: ' + YesNo(ChkVoice.Checked, 'on, speech model ' + ModelWords, 'off (typing only)') + NewLine;
  if ChkVoice.Checked then
    Result := Result + Space + 'NVIDIA GPU for voice: ' + YesNo(OptCuda, 'yes (adds about 1 GB of CUDA libraries)', 'no') + NewLine;
  Result := Result +
            Space + 'Camera features: ' + YesNo(ChkCamera.Checked, 'install (the camera stays off until you switch a feature on)', 'skip') + NewLine +
            Space + 'Browser extension host: ' + YesNo(ChkExt.Checked, 'register it', 'skip') + NewLine +
            Space + 'Start with Windows: ' + YesNo(ChkStartup.Checked, 'yes', 'no') + NewLine +
            Space + 'Natural voice: ' + YesNo(ChkNatural.Checked, 'install', 'skip') + NewLine +
            Space + 'Wake word: ' + YesNo(ChkWake.Checked and ChkVoice.Checked, 'install', 'skip') + NewLine +
            Space + 'Offline translation: ' + YesNo(ChkTranslate.Checked, 'install', 'skip') + NewLine +
            Space + 'Screen text reading: ' + YesNo(ChkOcr.Checked, 'install (with the Tesseract program)', 'skip') + NewLine +
            Space + 'Extra integrations: ' + YesNo(ChkExtras.Checked, 'install', 'skip') + NewLine +
            Space + 'Claude Code: ' + YesNo(ClaudeFound, 'already installed', YesNo(ChkClaude.Checked, 'install it', 'skip')) + NewLine +
            Space + 'Controls apps that run as administrator: ' + YesNo(ChkElevated.Checked, 'yes (Windows asks for permission once)', 'no') + NewLine + NewLine +
            'Click Install to start. Every step is shown as it happens.';
end;

// The choices are offered again, as defaults, the next time Setup runs over this install.
procedure KeepChoice(PreviousDataKey: Integer; const Name, Value: String);
begin
  if Value <> '' then
    SetPreviousData(PreviousDataKey, Name, Value);
end;

procedure RegisterPreviousData(PreviousDataKey: Integer);
begin
  if WizardSilent then
  begin
    // an unattended run must not forget what an interactive one chose
    KeepChoice(PreviousDataKey, 'voice', GetPreviousData('voice', ''));
    KeepChoice(PreviousDataKey, 'model', GetPreviousData('model', ''));
    KeepChoice(PreviousDataKey, 'cuda', GetPreviousData('cuda', ''));
    KeepChoice(PreviousDataKey, 'camera', GetPreviousData('camera', ''));
    KeepChoice(PreviousDataKey, 'exthost', GetPreviousData('exthost', ''));
    KeepChoice(PreviousDataKey, 'startup', GetPreviousData('startup', ''));
    KeepChoice(PreviousDataKey, 'claude', GetPreviousData('claude', ''));
    KeepChoice(PreviousDataKey, 'elevated', GetPreviousData('elevated', ''));
    KeepChoice(PreviousDataKey, 'natural', GetPreviousData('natural', ''));
    KeepChoice(PreviousDataKey, 'wake', GetPreviousData('wake', ''));
    KeepChoice(PreviousDataKey, 'translate', GetPreviousData('translate', ''));
    KeepChoice(PreviousDataKey, 'ocr', GetPreviousData('ocr', ''));
    KeepChoice(PreviousDataKey, 'extras', GetPreviousData('extras', ''));
  end
  else
  begin
    KeepChoice(PreviousDataKey, 'voice', BoolData(ChkVoice.Checked));
    KeepChoice(PreviousDataKey, 'model', YesNo(RadLarge.Checked, 'large', 'small'));
    KeepChoice(PreviousDataKey, 'cuda', BoolData(ChkCuda.Checked));
    KeepChoice(PreviousDataKey, 'camera', BoolData(ChkCamera.Checked));
    KeepChoice(PreviousDataKey, 'exthost', BoolData(ChkExt.Checked));
    KeepChoice(PreviousDataKey, 'startup', BoolData(ChkStartup.Checked));
    KeepChoice(PreviousDataKey, 'claude', BoolData(ChkClaude.Checked));
    KeepChoice(PreviousDataKey, 'elevated', BoolData(ChkElevated.Checked));
    KeepChoice(PreviousDataKey, 'natural', BoolData(ChkNatural.Checked));
    KeepChoice(PreviousDataKey, 'wake', BoolData(ChkWake.Checked));
    KeepChoice(PreviousDataKey, 'translate', BoolData(ChkTranslate.Checked));
    KeepChoice(PreviousDataKey, 'ocr', BoolData(ChkOcr.Checked));
    KeepChoice(PreviousDataKey, 'extras', BoolData(ChkExtras.Checked));
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Params, ScriptPath: String;
begin
  if CurStep = ssPostInstall then
  begin
    // Which commit this is, for the updater.
    SaveStringToFile(ExpandConstant('{app}\.version'), '{#NimbusVersion}', False);
    SaveStringToFile(ExpandConstant('{app}\.branch'), '{#NimbusBranch}', False);
    // Python, the packages, the speech model, shortcuts, Claude Code; then start Nimbus. The first run downloads a few
    // hundred MB, so an interactive run shows every step and the script's own output while it works.
    ScriptPath := ExpandConstant('{app}\windows\install.ps1');
    if WizardSilent then
    begin
      Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '" ' + InstallFlags;
      if not Exec('powershell.exe', Params, '', SW_SHOW, ewWaitUntilTerminated, Code) then
        Code := -1;
    end
    else
      Code := RunInstallLive(ScriptPath, InstallFlags);
    // install.ps1 writes install-ok.json as its last step: a zero exit without it is still a failure.
    if (Code = 0) and not FileExists(DataDir + '\install-ok.json') then
      Code := -2;
    if Code <> 0 then
      SetupFailed := True;
  end;
end;

// A silent run reports a failed install through the exit code (the default is 0 because the files were copied).
procedure DeinitializeSetup;
begin
  if SetupFailed and WizardSilent then
    ExitProcess(9);
end;

// The summary page lists what worked; the last page is short and has no options: Nimbus is already open and shows its own setup.
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = SumPage.ID then
    SumMemo.Text := BuildSummary;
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
