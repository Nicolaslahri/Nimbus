<#
.SYNOPSIS
  Nimbus installer for Windows 10/11. Safe to run again: it skips what is already done.
.DESCRIPTION
  Everything goes under your own profile, nothing system-wide:
    %LOCALAPPDATA%\nimbus\venv      a Python virtual environment with the packages below
    windows\fonts\                  the Material Symbols icon font the result cards use (private to Nimbus)
    shell:startup                   a shortcut that starts the bar when you sign in
  Packages (uv pip, into the venv only): everything in windows\requirements.txt (Qt, Pillow, mss, psutil, pycaw, comtypes, winrt, ...), and for voice
  windows\requirements-voice.txt (sounddevice, faster-whisper; plus NVIDIA's CUDA libraries with -Cuda).
.PARAMETER NoVoice    Skip the speech packages (typed commands only).
.PARAMETER NoCamera     Skip the camera packages (MediaPipe and OpenCV, windows\requirements-camera.txt). Camera features then say what is missing.
.PARAMETER Cuda       Also install NVIDIA's cuBLAS/cuDNN wheels (about 1 GB) so voice can use an NVIDIA GPU.
.PARAMETER NoCuda     Do not install NVIDIA's CUDA libraries even when an NVIDIA GPU is found (voice then runs on the CPU).
.PARAMETER NoExtensionHost
                      Do not register the native-messaging host the Nimbus browser extension uses (wallet fill).
.PARAMETER NoNaturalVoice
                      Skip the natural talk-back voices (Kokoro, Pocket TTS, Edge voices and PyTorch, windows\requirements-natural-voice.txt).
.PARAMETER NoWakeWord Skip the wake word (openwakeword, windows\requirements-wakeword.txt). Also skipped by -NoVoice.
.PARAMETER NoTranslate
                      Skip offline translation (argostranslate, windows\requirements-translate.txt). Its language pair downloads on first use anyway.
.PARAMETER NoOcr      Skip screen text reading (pytesseract, windows\requirements-ocr.txt, and the Tesseract program from winget).
.PARAMETER NoExtras   Skip the extra integrations (ytmusicapi, telethon, fastembed, windows\requirements-extras.txt).
.PARAMETER NoFont     Do not download the icon font.
.PARAMETER NoStartup  Do not create the Start-up shortcut.
.PARAMETER Elevated   Start Nimbus with administrator rights at sign-in (a scheduled task; asks for admin once), so it
                      can also click and type into apps that run as administrator. Windows blocks that otherwise.
.PARAMETER NoClaude   Do not install Claude Code (use another model, or install it yourself).
.PARAMETER Launch     Start Nimbus when done (the one-click installers pass this).
.PARAMETER DryRun     Print what would be done and change nothing (the transcript goes to install-dry.log, so install.log is kept).
.PARAMETER NoPause    On failure, exit at once instead of waiting for Enter (the setup shows its own message).
.PARAMETER OpenClaudeSignin
                      Open Claude Code in its own window to sign in, when it was just installed. Off by default: the
                      first-run wizard inside Nimbus now handles sign-in. Only for scripted installs that want the old window.
.PARAMETER NoSignIn   Never open the Claude Code sign-in window (unattended installs), even with -OpenClaudeSignin.
.PARAMETER Uninstall  Remove what this script made: shortcuts, the sign-in task, the Python environment, uv and its Python.
                      Your settings and bar position (%LOCALAPPDATA%\nimbus\settings.json, position.json) and memory (%APPDATA%\nimbus) stay unless you also pass -Purge.
.PARAMETER Purge      With -Uninstall: also delete your settings, memory and logs.
.NOTES
  First run: this script writes %LOCALAPPDATA%\nimbus\first-run.json and starts the bar with --first-run, so the setup
  wizard opens by itself. Everything it prints is also in %LOCALAPPDATA%\nimbus\install.log.
#>
[CmdletBinding()]
param([switch]$NoVoice, [switch]$NoCamera, [switch]$Cuda, [switch]$NoCuda, [switch]$NoExtensionHost, [switch]$NoFont, [switch]$NoStartup, [switch]$NoClaude, [switch]$Launch,
      [switch]$Elevated, [switch]$DryRun, [switch]$NoPause, [switch]$OpenClaudeSignin, [switch]$NoSignIn, [switch]$Uninstall, [switch]$Purge,
      [switch]$NoNaturalVoice, [switch]$NoWakeWord, [switch]$NoTranslate, [switch]$NoOcr, [switch]$NoExtras)
# Switches can also come from the environment: NIMBUS_NO_VOICE, NIMBUS_NO_CAMERA, NIMBUS_NO_CLAUDE, NIMBUS_NO_LAUNCH, NIMBUS_NO_CUDA, NIMBUS_NO_EXTENSION_HOST.
# NIMBUS_WHISPER picks the speech model (small, large-v3-turbo, ...). The setup wizard and get.ps1 also set two variables that
# only report progress: NIMBUS_PROGRESS (a file that gets one machine-readable line per step) and NIMBUS_MARKERS=1 (the same
# lines on the console, for get.ps1).
if ($env:NIMBUS_NO_VOICE) { $NoVoice = $true }
if ($env:NIMBUS_NO_CLAUDE) { $NoClaude = $true }
if ($env:NIMBUS_NO_LAUNCH) { $Launch = $false }
if ($env:NIMBUS_NO_CUDA) { $NoCuda = $true }
if ($env:NIMBUS_NO_CAMERA) { $NoCamera = $true }
if ($env:NIMBUS_NO_EXTENSION_HOST) { $NoExtensionHost = $true }
# Optional parts: NIMBUS_NO_NATURAL_VOICE, NIMBUS_NO_WAKE_WORD, NIMBUS_NO_TRANSLATE, NIMBUS_NO_OCR, NIMBUS_NO_EXTRAS.
if ($env:NIMBUS_NO_NATURAL_VOICE) { $NoNaturalVoice = $true }
if ($env:NIMBUS_NO_WAKE_WORD) { $NoWakeWord = $true }
if ($env:NIMBUS_NO_TRANSLATE) { $NoTranslate = $true }
if ($env:NIMBUS_NO_OCR) { $NoOcr = $true }
if ($env:NIMBUS_NO_EXTRAS) { $NoExtras = $true }
if ($NoCuda) { $Cuda = $false }
# TLS 1.2 is the floor (Windows PowerShell 5.1 defaults to older); take 1.3 too where this build knows it.
$tls = [Net.SecurityProtocolType]::Tls12
if ([Enum]::GetNames([Net.SecurityProtocolType]) -contains 'Tls13') { $tls = $tls -bor [Net.SecurityProtocolType]::Tls13 }
[Net.ServicePointManager]::SecurityProtocol = $tls
$env:PYTHONUTF8 = '1'                         # uv and Python print UTF-8 into install.log whatever the code page is
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'    # the model cache cannot make symlinks without Developer Mode: copies are fine
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is many times slower with its progress bar
$ErrorActionPreference = 'Stop'

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
. (Join-Path $Here 'install-helpers.ps1')   # winfix-r5: junction / sign-in task helpers
$Data = if ($env:NIMBUS_DATA) { $env:NIMBUS_DATA } else { Join-Path $env:LOCALAPPDATA 'nimbus' }   # NIMBUS_DATA: a separate install (docs\WINDOWS.md)
$Venv = if ($env:NIMBUS_VENV) { $env:NIMBUS_VENV } else { Join-Path $Data 'venv' }
# winfix-r2:bar-install  A NIMBUS_DATA install is a separate one: its sign-in task and shortcuts carry a short hash of
# the data folder so they never replace or delete the real install's. Same value as win_proc.instance_suffix():
# SHA-1 of the lower-case full path (backslashes, no trailing one), first 8 hex digits.
$Sfx = ''
if ($env:NIMBUS_DATA) {
    $sfxPath = [IO.Path]::GetFullPath($env:NIMBUS_DATA.Trim()).Replace('/', '\').TrimEnd('\').ToLower()
    $sha = [Security.Cryptography.SHA1]::Create()
    $Sfx = '-' + ((($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($sfxPath)) | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0, 8))
}
$TaskName = "Nimbus$Sfx"
$LnkName = "Nimbus$Sfx.lnk"
$Interactive = (-not $NoSignIn) -and (-not $env:CI)   # winfix-r5: false for a silent setup: nobody is there to answer a UAC prompt

# Everything this run prints also goes to install.log, and a failure says what went wrong instead of the window
# just closing.
New-Item -ItemType Directory -Force -Path $Data | Out-Null
# A dry run must not overwrite the log of the real install; a real run appends, so an earlier failure stays readable.
$Log = Join-Path $Data $(if ($DryRun) { 'install-dry.log' } else { 'install.log' })
try { Start-Transcript -Path $Log -Append | Out-Null } catch { }
# winfix-r5: install-ok.json is written only when everything below worked. The setup (nimbus.iss) requires it next to a
# zero exit code, so a run that dies without a non-zero exit still shows up as a failed install.
$OkMarker = Join-Path $Data 'install-ok.json'
if (-not $DryRun) { Remove-Item -Force -ErrorAction SilentlyContinue $OkMarker }

# ---------------------------------------------------------------- progress lines for the setup wizard and get.ps1
# One line per event, always in this stable form (fields split on |, never any | inside a field, plain ASCII):
#   @@NIMBUS|STEP|<n>|<of>|<id>|<label>   a step starts           @@NIMBUS|STEPEND|<id>|ok / warn
#   @@NIMBUS|WARN|<id>|<text>             something non-fatal      @@NIMBUS|FAIL|<id>|<text>    the install stopped here
#   @@NIMBUS|LOG|<text>                   a line of output         @@NIMBUS|TODO|<text>         something left for the user
#   @@NIMBUS|INFO|<key>|<value>           a fact (extdir, voice..) (the wizard's own wrapper adds  @@NIMBUS|EXIT|<code>  at the end)
# They go to the file in NIMBUS_PROGRESS when it is set, and (STEP, STEPEND, FAIL, TODO, INFO only) to the console when
# NIMBUS_MARKERS=1. Without either variable nothing here prints and the human "==>" lines are the only output.
$ProgressFile = $env:NIMBUS_PROGRESS
$MarkersOnConsole = [bool]$env:NIMBUS_MARKERS
function Send-Progress([string]$line, [bool]$console) {
    $clean = ($line -replace '[^\x20-\x7E]', '?')
    if ($clean.Length -gt 400) { $clean = $clean.Substring(0, 400) }
    if ($console -and $MarkersOnConsole) { Write-Host $clean }
    if ($ProgressFile) {
        # Open, append, close: the wizard reads this file while we run. If it has the file open right now, try again.
        for ($i = 0; $i -lt 5; $i++) {
            try { [IO.File]::AppendAllText($ProgressFile, $clean + [Environment]::NewLine); break } catch { Start-Sleep -Milliseconds 40 }
        }
    }
}
function Mark([string]$kind, [string[]]$fields, [bool]$console = $false) {
    $parts = @($fields | ForEach-Object { ([string]$_).Replace('|', '/').Replace("`r", ' ').Replace("`n", ' ') })
    Send-Progress ('@@NIMBUS|' + $kind + '|' + ($parts -join '|')) $console
}
$script:StepNo = 0
$script:StepId = 'start'
$script:StepLabel = ''
$script:StepOpen = $false
$script:StepWarned = $false
$script:WarnCount = 0
$StepTotal = 0   # set below, once the switches are known

trap {
    Write-Host ''
    try { Mark 'FAIL' @($script:StepId, $_.Exception.Message) $true } catch { }
    Write-Host "!!  Nimbus could not finish installing: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "    Everything this run printed is saved in $Log" -ForegroundColor Red
    Write-Host '    Run the setup again; if it fails again, open an issue on GitHub and attach that file.' -ForegroundColor Red
    try { Stop-Transcript | Out-Null } catch { }
    if (-not $NoPause -and -not $env:CI) { Read-Host 'Press Enter to close' | Out-Null }
    exit 1
}

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan; Mark 'LOG' @("$m") }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow; $script:StepWarned = $true; $script:WarnCount++; Mark 'WARN' @($script:StepId, "$m") }
# A numbered step: the human line keeps the "==>" text; the machine-readable line is what the wizard and get.ps1 read.
function Step-End {
    if ($script:StepOpen) {
        Mark 'STEPEND' @($script:StepId, $(if ($script:StepWarned) { 'warn' } else { 'ok' })) $true
        $script:StepOpen = $false
    }
}
function Step([string]$id, [string]$label) {
    Step-End
    $script:StepNo++
    $script:StepId = $id; $script:StepLabel = $label; $script:StepOpen = $true; $script:StepWarned = $false
    if (-not $MarkersOnConsole) { Write-Host "==> [$($script:StepNo)/$StepTotal] $label" -ForegroundColor Cyan }
    Mark 'STEP' @($script:StepNo, $StepTotal, $id, $label) $true
}
# Runs a command (native tools too) and shows its output live: on the console, and as LOG lines for the wizard's output box.
# Progress bars that redraw one line (huggingface, uv) are thinned out; only the last redraw of a line counts.
function Live([scriptblock]$block) {
    $oldPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'   # Windows PowerShell 5.1 turns native stderr into errors when redirected, under 'Stop'
    $script:LiveLast = [DateTime]::MinValue
    try {
        & $block 2>&1 | ForEach-Object {
            $t = ("$_" -split "`r|`n" | Where-Object { $_.Trim() } | Select-Object -Last 1)
            if ($t) {
                $t = $t.TrimEnd()
                Write-Host "    $t"
                $now = [DateTime]::UtcNow
                if (($t -notmatch '%') -or (($now - $script:LiveLast).TotalMilliseconds -gt 400)) { Mark 'LOG' @($t); $script:LiveLast = $now }
            }
        }
    } finally { $ErrorActionPreference = $oldPref }
}
function Do-It([string]$what, [scriptblock]$block) {
    if ($DryRun) { Write-Host "    would run: $what" } else { & $block }
}

function Get-File([string]$uri, [string]$out) {
    # Three tries: a flaky network or a proxy hiccup should not fail the whole install.
    for ($i = 1; $i -le 3; $i++) {
        try { Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $out; return }
        catch { if ($i -eq 3) { throw }; Warn "Download failed ($($_.Exception.Message)); trying again"; Start-Sleep -Seconds (3 * $i) }
    }
}

# Windows 10 1809 (build 17763) is the oldest the pieces here support.
if ([Environment]::OSVersion.Version.Build -lt 17763) { Warn 'This Windows is older than 10 version 1809: Nimbus may not work.' }

# A running Nimbus keeps its Python files open, and Windows then refuses to replace them: stop it first.
$running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ProcessId -ne $PID -and (
        ($_.ExecutablePath -and $_.ExecutablePath -like "$Data\*") -or
        ($_.CommandLine -and $_.CommandLine -like "*$Repo*" -and $_.Name -like 'python*')) }
if ($running -and -not $DryRun) {
    Say "Stopping the running Nimbus so its files can be updated"
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

# ---------------------------------------------------------------- uninstall (for installs made by get.ps1 or from a checkout)
if ($Uninstall) {
    Say 'Removing Nimbus'
    foreach ($lnk in @((Join-Path ([Environment]::GetFolderPath('Programs')) $LnkName), (Join-Path ([Environment]::GetFolderPath('Startup')) $LnkName))) {
        Do-It "delete $lnk" { Remove-Item -Force -ErrorAction SilentlyContinue $lnk }
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Do-It 'unregister the Nimbus sign-in task' {
            if (-not (Remove-OldTask $TaskName $Interactive)) {
                Warn "The administrator sign-in task needs an administrator to remove it: run  schtasks /Delete /TN $TaskName /F  in an elevated terminal."
            }
        }
    }
    # winfix-r5: Remove-TreeSafe takes uv's python\cpython-3.12-... junctions out as links first, so a stale one cannot make the delete walk elsewhere or fail.
    foreach ($d in @($Venv, "$Venv.new", "$Venv.old", (Join-Path $Data 'uv'), (Join-Path $Data 'python'))) {  # winfix-r3:updater
        Do-It "delete $d" { Remove-TreeSafe $d }
    }
    # Files Nimbus itself generates (not the user's): the QML build, its cache, state, error logs. position.json stays with settings.json.
    # winfix-r2:bar-install  also what the daemon and voice write beside the logs, so the folder can go when empty.
    foreach ($d in @('qml', 'qml-phone', 'qmlcache', 'state', 'elevated-task-error.txt', 'cache', 'nimbus-agent',
                     'nimbus-last-version', 'nimbus-places.json', 'transcripts', 'media-tools',
                     'first-run.json', 'listening.hb', 'nimbus-daemon.json', 'nimbus-listen-starts.json', 'nimbus-voice-status.json',
                     'weather.json', 'apps', 'timeline', 'install-ok.json', 'install-progress.log')) {   # winfix-r5: what a real Windows 11 run left behind
        Do-It "delete $d" { Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $Data $d) }
    }
    Do-It "delete $Venv.pending" { Remove-Item -Force -ErrorAction SilentlyContinue "$Venv.pending" }  # winfix-r3:updater
    # install.log / install-dry.log are the open transcript: they go with -Purge below.
    Do-It 'delete the logs' {
        foreach ($pat in @('*-errors.log*', 'nimbus.log*', 'nimbus-voice.log*')) { Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $Data $pat) }
    }
    if ($Purge) {
        Do-It 'delete settings, memory and logs' {
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $(if ($env:NIMBUS_CONFIG) { $env:NIMBUS_CONFIG } elseif ($env:NIMBUS_DATA) { Join-Path $env:NIMBUS_DATA 'config' } else { Join-Path $env:APPDATA 'nimbus' })
        }
    }
    try { Stop-Transcript | Out-Null } catch { }
    if ($Purge) { Do-It "delete $Data" { Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $Data } }
    # winfix-r2:bar-install  The transcript is closed now: drop it too, and the folder itself when nothing of the user's is left.
    if (-not $Purge -and -not $DryRun) {
        Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $Data 'install.log'), (Join-Path $Data 'install-dry.log')
        if (-not (Get-ChildItem -Force -ErrorAction SilentlyContinue $Data)) { Remove-Item -Force -ErrorAction SilentlyContinue $Data }
    }
    # The folder this script runs from cannot delete itself: a detached command does it a moment after we exit.
    if (-not $DryRun -and ($Repo -like "$Data\*")) {
        Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c', "ping -n 4 127.0.0.1 >nul & rmdir /s /q `"$Repo`" & rmdir `"$Data`""   # winfix-r2:bar-install  (rmdir without /s: only an empty folder goes)
    }
    Say ('Nimbus removed.' + $(if ($Purge) { '' } else { ' Your settings and bar position (%LOCALAPPDATA%\nimbus\settings.json, position.json) and memory (%APPDATA%\nimbus) were kept; pass -Purge to delete them too.' }))
    exit 0
}

# ---------------------------------------------------------------- the steps of this run (for the "step 3 of 9" counters)
$StepPlan = @('check', 'uv', 'python', 'packages')
if (-not $NoVoice) { $StepPlan += 'voice', 'model' }
$WakeOn = (-not $NoWakeWord) -and (-not $NoVoice)      # the wake word listens through the voice stack
$PartsOn = (-not $NoNaturalVoice) -or $WakeOn -or (-not $NoTranslate) -or (-not $NoOcr) -or (-not $NoExtras)
if ($PartsOn) { $StepPlan += 'parts' }
if (-not $NoFont) { $StepPlan += 'font' }
$StepPlan += 'shortcuts'
if (-not $NoClaude) { $StepPlan += 'claude' }
$StepPlan += 'verify'
if (-not $NoExtensionHost) { $StepPlan += 'exthost' }
$StepPlan += 'finish'
$StepTotal = $StepPlan.Count

# ---------------------------------------------------------------- room to work in
# Python and the packages take about 1.5 GB, the speech model up to 1.6 GB, the CUDA libraries 1 GB more.
Step 'check' 'Checking this PC (Windows version, free disk space)'
try {
    $free = (Get-PSDrive -Name (Split-Path -Qualifier $Data).TrimEnd(':') -ErrorAction Stop).Free
    $need = if ($NoVoice) { 2GB } else { 5GB }
    if ($free -lt $need) { Warn ("Only {0:N1} GB free on that drive; Nimbus needs about {1} GB. Continuing, but it may run out of space." -f ($free / 1GB), ($need / 1GB)) }
} catch { }

# ---------------------------------------------------------------- Python, through uv
# uv (astral.sh, one small exe) fetches its own Python 3.12, so nothing has to be installed first and no admin
# rights are needed; it also installs packages several times faster than pip.
$UvDir = Join-Path $Data 'uv'
$Uv = Join-Path $UvDir 'uv.exe'
Step 'uv' 'Getting uv, the Python manager Nimbus uses'
if (-not (Test-Path $Uv)) {
    Say 'Downloading uv (the Python manager Nimbus uses)'
    Do-It "download uv to $Uv" {
        New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
        $zip = Join-Path $env:TEMP 'nimbus-uv.zip'
        # A 32-bit PowerShell on 64-bit Windows reports x86 here; PROCESSOR_ARCHITEW6432 holds the real one.
        $cpu = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
        $arch = if ($cpu -eq 'ARM64') { 'aarch64' } else { 'x86_64' }
        $uvUrl = "https://github.com/astral-sh/uv/releases/latest/download/uv-$arch-pc-windows-msvc.zip"
        Get-File $uvUrl $zip
        # astral publishes a SHA-256 next to each build: check it when it can be fetched (a mismatch is fatal).
        try {
            $raw = (Invoke-WebRequest -UseBasicParsing -Uri "$uvUrl.sha256").Content
            if ($raw -is [byte[]]) { $raw = [Text.Encoding]::UTF8.GetString($raw) }   # served as octet-stream: bytes, not text
            $want = ([string]$raw).Trim().Split(' ')[0].ToLower()
        } catch { $want = ''; Warn 'Could not fetch the uv checksum; continuing without checking it.' }
        if ($want) {
            $got = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
            if ($got -ne $want) { Remove-Item -Force $zip; throw "The uv download is corrupt (checksum $got, expected $want)" }
        }
        Expand-Archive -Force $zip $UvDir
        Remove-Item $zip
        $found = Get-ChildItem -Recurse $UvDir -Filter uv.exe | Select-Object -First 1
        if ($found -and $found.FullName -ne $Uv) { Move-Item -Force $found.FullName $Uv }
    }
} else { Say 'uv is already there' }
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Data 'python'

# ---------------------------------------------------------------- venv
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
Step 'python' 'Setting up Python 3.12 and its environment'
# A venv whose Python is gone (uv's Python folder cleaned, a half-finished earlier run) has the file but cannot run: rebuild it.
if ((Test-Path $VenvPy) -and -not $DryRun) {
    $ok = $false
    try { & $VenvPy -c 'import sys' 2>&1 | Out-Null; $ok = ($LASTEXITCODE -eq 0) } catch { }
    if (-not $ok) { Warn 'The existing Python environment is broken; making a new one.'; Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $Venv }
}
if (-not (Test-Path $VenvPy)) {
    Say "Creating the Python environment in $Venv (uv downloads Python 3.12 if needed)"
    Do-It "uv venv --python 3.12 $Venv" {
        # winfix-r5: a stale minor-version junction in uv's python folder makes uv fail with "os error 448" on every
        # run (and the old script then went on without a venv). Dead links go first; if uv still fails, every link there
        # goes (uv makes them again) and uv gets one more try.
        $gone = Clear-PythonLinks $env:UV_PYTHON_INSTALL_DIR
        if ($gone) { Say "Removed stale Python links: $($gone -join ', ')" }
        Live { & $Uv venv --python 3.12 --seed $Venv }
        if ($LASTEXITCODE -ne 0) {
            Warn 'uv could not create the Python environment; clearing its Python links and trying once more.'
            $gone = Clear-PythonLinks $env:UV_PYTHON_INSTALL_DIR -All
            if ($gone) { Say "Removed Python links: $($gone -join ', ')" }
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $Venv
            Live { & $Uv venv --python 3.12 --seed $Venv }
            if ($LASTEXITCODE -ne 0) { throw "uv could not create the Python environment (exit code $LASTEXITCODE)" }
        }
        if (-not (Test-Path $VenvPy)) { throw "uv reported success but there is no Python in $Venv" }
    }
} else { Say "Python environment already there: $Venv" }

function Pip([string[]]$pkgs) {
    Say "pip install $($pkgs -join ' ')"
    Do-It "pip install $($pkgs -join ' ')" {
        Live { & $Uv pip install --python $VenvPy --upgrade @pkgs }
        if ($LASTEXITCODE -ne 0) {
            Warn 'The package install failed; trying once more.'
            Start-Sleep -Seconds 3
            Live { & $Uv pip install --python $VenvPy --upgrade @pkgs }
            if ($LASTEXITCODE -ne 0) { throw "installing failed for: $($pkgs -join ' ')" }
        }
    }
}
Step 'packages' 'Installing the Python packages (Qt, Pillow, psutil, the wallet libraries, ...)'
Pip @('-r', (Join-Path $Here 'requirements.txt'))           # the updater installs from the same lists
# The wallet's own list too (argon2, pynacl, keyring ...), so a dependency added there never needs a second edit here.
$WalletReq = Join-Path $Repo 'wallet\requirements.txt'
if (Test-Path $WalletReq) { Pip @('-r', $WalletReq) }
# Camera features (gestures, posture coach, presence pause ...): OpenCV reads the camera, MediaPipe finds hands and faces.
# Installing them opens nothing: each feature still needs its own switch in Settings, Camera. A failure here is not fatal.
if (-not $NoCamera) {
    $CamReq = Join-Path $Here 'requirements-camera.txt'
    if (Test-Path $CamReq) {
        try { Pip @('-r', $CamReq) }
        catch { Warn "The camera packages did not install ($($_.Exception.Message)); Settings, Camera can retry with Install." }
        # The MediaPipe model files (gestures, hands, face, pose; about 26 MB) from Google's official storage, size and
        # SHA-256 checked, into %APPDATA%\nimbus\models. Offline or failing is only a warning: Settings, Camera has a Download model button.
        Do-It 'download the camera models' {
            Push-Location $Repo
            try { Live { & $VenvPy -m camera.models }; $camCode = $LASTEXITCODE } finally { Pop-Location }
            if ($camCode -ne 0) { Warn 'The camera models did not download; Settings, Camera, Download model can retry.' }
        }
    }
} else { Say 'Skipping camera packages (-NoCamera). Settings, Camera can install them later.' }
# An NVIDIA card makes speech recognition several times faster: take the CUDA libraries when one is there.
if (-not $NoVoice -and -not $Cuda -and -not $NoCuda) {
    $nv = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*NVIDIA*' }
    if ($nv) { Say "Found $($nv[0].Name): voice will run on the GPU"; $Cuda = $true }
}
if (-not $NoVoice) {
    Step 'voice' $(if ($Cuda) { 'Installing the voice packages and the NVIDIA CUDA libraries' } else { 'Installing the voice packages' })
    Pip @('-r', (Join-Path $Here 'requirements-voice.txt'))
    if ($Cuda) { Pip @('nvidia-cublas-cu12', 'nvidia-cudnn-cu12') }
    # The speech model itself (not a package): fetch it now, so voice works the moment Nimbus starts.
    $wm = if ($env:NIMBUS_WHISPER) { $env:NIMBUS_WHISPER } elseif ($Cuda) { 'large-v3-turbo' } else { 'small' }
    Step 'model' "Downloading the speech model ($wm, about $(if ($wm -eq 'small') { '0.5' } else { '1.6' }) GB, once)"
    Mark 'INFO' @('voice', $wm)
    Do-It "download whisper model $wm" {
        Live { & $VenvPy -c "from faster_whisper import download_model; download_model('$wm')" }
        if ($LASTEXITCODE -ne 0) { Warn 'The speech model did not download; Nimbus fetches it on first start instead.' }
    }
} else { Say 'Skipping voice packages (-NoVoice). The bar then runs with typing only.' }

# ---------------------------------------------------------------- optional parts
# Natural voice, Wake word, Offline translation, Screen text reading, Extra integrations: one requirements file each
# (windows\requirements-*.txt), all on by default. None of them may stop the install: a failure is a warning, and
# Settings, System, "Install missing parts" can retry any of them. The offline translation language pair is not
# downloaded here (it is fetched the first time it is needed).
function Find-Tesseract {
    $c = Get-Command tesseract -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($b in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
        if ($b) { $p = Join-Path $b 'Tesseract-OCR\tesseract.exe'; if (Test-Path $p) { return $p } }
    }
    return $null
}
if ($PartsOn) {
    Step 'parts' 'Installing the optional parts (natural voice, wake word, translation, text reading, integrations)'
    $parts = @(
        @{ on = (-not $NoNaturalVoice); name = 'Natural voice';        file = 'requirements-natural-voice.txt' },
        @{ on = $WakeOn;                name = 'Wake word';            file = 'requirements-wakeword.txt' },
        @{ on = (-not $NoTranslate);    name = 'Offline translation';  file = 'requirements-translate.txt' },
        @{ on = (-not $NoOcr);          name = 'Screen text reading';  file = 'requirements-ocr.txt' },
        @{ on = (-not $NoExtras);       name = 'Extra integrations';   file = 'requirements-extras.txt' })
    foreach ($pt in $parts) {
        if (-not $pt.on) { Say "Skipping $($pt.name)."; continue }
        $req = Join-Path $Here $pt.file
        if (-not (Test-Path $req)) { continue }
        try { Pip @('-r', $req) }
        catch { Warn "$($pt.name) did not install ($($_.Exception.Message)); Settings, System, Install missing parts can retry." }
        if ($pt.file -eq 'requirements-ocr.txt') {   # GPU screen reading: DirectML must be the onnxruntime that is left
            try { Pip @('--reinstall', '--no-deps', 'onnxruntime-directml') }
            catch { Warn "The GPU screen reader (DirectML) did not install; tesseract reads the screen instead." }
        }
    }
    if (-not $NoOcr -and -not (Find-Tesseract)) {
        $wg = Get-Command winget -ErrorAction SilentlyContinue
        if ($wg) {
            Say 'Installing the Tesseract program (winget, UB-Mannheim.TesseractOCR) for screen text reading'
            Do-It 'winget install UB-Mannheim.TesseractOCR' {
                Live { & winget install -e --id UB-Mannheim.TesseractOCR --silent --accept-package-agreements --accept-source-agreements }
                if ($LASTEXITCODE -ne 0 -and -not (Find-Tesseract)) { Warn 'The Tesseract program did not install; Settings, System, Install missing parts can retry.' }
            }
        } else {
            Warn 'winget is not available, so the Tesseract program was not installed. Download its installer from https://github.com/UB-Mannheim/tesseract/wiki and run it.'
        }
    }
}

# ---------------------------------------------------------------- ffmpeg (video editing)
# Nimbus uses an existing FFmpeg or the bundled copy and fetches missing filters per user.

# ---------------------------------------------------------------- icon font (optional)
$FontDir = Join-Path $Here 'fonts'
$FontFile = Join-Path $FontDir 'MaterialSymbolsRounded.ttf'
if (-not $NoFont) { Step 'font' 'Getting the icon font' }
if (-not $NoFont -and -not (Test-Path $FontFile)) {
    Say 'Downloading the Material Symbols Rounded icon font (Apache 2.0, from github.com/google/material-design-icons) into windows\fonts'
    Do-It "download font to $FontFile" {
        try {
            New-Item -ItemType Directory -Force -Path $FontDir | Out-Null
            $url = 'https://github.com/google/material-design-icons/raw/master/variablefont/MaterialSymbolsRounded%5BFILL%2CGRAD%2Copsz%2Cwght%5D.ttf'
            Get-File $url $FontFile
        } catch {
            Warn "Could not download the font ($($_.Exception.Message)). Cards will show icon names as text; everything else works."
            Remove-Item -ErrorAction SilentlyContinue $FontFile
        }
    }
}

# ---------------------------------------------------------------- shortcuts: Start menu, and Start-up
Step 'shortcuts' $(if ($NoStartup) { 'Adding the Start menu shortcut' } elseif ($Elevated) { 'Adding the shortcuts and the administrator sign-in task' } else { 'Adding the Start menu and start-up shortcuts' })
$Pyw = Join-Path $Venv 'Scripts\pythonw.exe'
$BarArgs = '"' + (Join-Path $Here 'bar.py') + '"' + $(if ($NoVoice) { ' --no-voice' } else { '' })
function Shortcut([string]$lnk) {
    Say "Writing the shortcut $lnk"
    Do-It "create shortcut $lnk" {
        $ws = New-Object -ComObject WScript.Shell
        $s = $ws.CreateShortcut($lnk)
        $s.TargetPath = $Pyw
        $s.Arguments = $BarArgs
        $s.WorkingDirectory = $Repo
        $s.Description = 'Nimbus desktop assistant'
        $ico = Join-Path $Here 'nimbus.ico'
        if (Test-Path $ico) { $s.IconLocation = $ico }
        $s.Save()
    }
}
Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) $LnkName)
$StartupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) $LnkName
if ($Elevated -and -not $NoStartup) {   # winfix-r2:bar-install  -NoStartup means no sign-in task either
    # A scheduled task with the highest run level starts elevated at sign-in without a UAC prompt each time.
    # Creating it needs admin once: run that one command elevated.
    # Values go inside single-quoted strings of the generated script: double any apostrophe (O'Brien as a user name).
    $qPyw = $Pyw.Replace("'", "''"); $qRepo = $Repo.Replace("'", "''"); $qErr = (Join-Path $Data 'elevated-task-error.txt').Replace("'", "''")
    $qUser = "$env:USERDOMAIN\$env:USERNAME".Replace("'", "''")
    Say 'Registering Nimbus to start with administrator rights at sign-in (Windows asks for permission once)'
    if ($DryRun) { Write-Host '    would run: register elevated scheduled task' } else {
        $taskScript = @"
`$ErrorActionPreference = 'Stop'
try {
    Register-ScheduledTask -TaskName '$TaskName' -Force ``
        -Action (New-ScheduledTaskAction -Execute '$qPyw' -Argument '$($BarArgs.Replace("'", "''"))' -WorkingDirectory '$qRepo') ``
        -Trigger (New-ScheduledTaskTrigger -AtLogOn -User '$qUser') ``
        -Principal (New-ScheduledTaskPrincipal -UserId '$qUser' -RunLevel Highest -LogonType Interactive) ``
        -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries) | Out-Null
    exit 0
} catch {
    `$_ | Out-String | Set-Content -Path '$qErr'
    exit 1
}
"@
        # Through a script file: Start-Process does not escape quotes inside -Command arguments.
        $tmpPs = Join-Path $env:TEMP 'nimbus-elevated-task.ps1'
        Set-Content -Path $tmpPs -Value $taskScript -Encoding UTF8
        try {
            $p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$tmpPs`""
        } catch { Warn "Administrator permission was not given ($($_.Exception.Message))." }
        Remove-Item -ErrorAction SilentlyContinue $tmpPs
        # Trust only what is really there: the task, not an exit code (not always readable across elevation).
        if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
            Remove-Item -ErrorAction SilentlyContinue $StartupLnk   # the task replaces the shortcut
        } else {
            Warn 'Could not set up the administrator start; Nimbus starts normally instead (it cannot reach apps running as administrator).'
            $script:Elevated = $false
        }
    }
}
if (-not $NoStartup -and -not $Elevated) {
    # One autostart only: a sign-in task left by an earlier -Elevated install would start a second Nimbus beside the shortcut.
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Do-It 'unregister the old Nimbus sign-in task (the shortcut replaces it)' {
            try { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop }
            catch {   # winfix-r5: needs admin; an interactive run asks Windows once (Remove-OldTask)
                if (-not (Remove-OldTask $TaskName $Interactive)) { Warn "An old administrator sign-in task is still there (it is harmless if Disabled): run  schtasks /Delete /TN $TaskName /F  in an elevated terminal." }
            }
        }
    }
    Shortcut $StartupLnk
}

# ---------------------------------------------------------------- Claude Code (the default brain)
$ClaudeNew = $false
if (-not $NoClaude) { Step 'claude' 'Checking Claude Code, the default brain' }
if (-not $NoClaude -and -not (Get-Command claude -ErrorAction SilentlyContinue) `
        -and -not (Test-Path (Join-Path $HOME '.local\bin\claude.exe'))) {
    Say "Installing Claude Code with Anthropic's own installer (https://claude.ai/install.ps1)"
    Do-It 'install Claude Code' {
        try {
            Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression
            $script:ClaudeNew = $true   # script scope: the block runs in a child scope
        } catch { Warn "Claude Code did not install ($($_.Exception.Message)). Install it from https://claude.com/claude-code" }
    }
}
$env:Path = (Join-Path $HOME '.local\bin') + ';' + $env:Path
if (-not $NoClaude -and -not $ClaudeNew -and -not $DryRun) { Say 'Claude Code is already installed (or could not be installed; see above)' }
if ($ClaudeNew -and $OpenClaudeSignin -and -not $DryRun -and -not $NoSignIn) {
    # Opt-in only (scripted installs). Normally the first-run wizard inside Nimbus does the sign-in.
    Say 'Opening Claude Code so you can sign in with your Claude account (Pro or Max). Close that window when done.'
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/k', 'title Sign in to Claude for Nimbus && claude'
}

# ---------------------------------------------------------------- did it really work?
# winfix-r5: never report success without a working venv. A failed step above throws (exit code 1); this is the net for
# whatever slipped through.
Step 'verify' 'Checking that the Python environment works'
if (-not $DryRun) {
    $verified = $false
    try { & $VenvPy -c 'import PySide6, psutil, cryptography, argon2, nacl' 2>&1 | Out-Null; $verified = ($LASTEXITCODE -eq 0) } catch { }
    if (-not $verified) { throw "The Python environment in $Venv is missing or incomplete (cannot import PySide6, cryptography or the wallet packages); the install did not finish." }
}

# ---------------------------------------------------------------- wallet: native-messaging host for the browser extension
# Registers (HKCU, no admin) the host that hands wallet secrets to the Nimbus Hands extension, for every Chromium browser
# found. The extension id is derived from the "key" in extension\manifest.json, so it is the same on every machine.
# Not fatal: without it only the browser wallet fill is off, and the command can be re-run by hand.
if (-not $NoExtensionHost) { Step 'exthost' 'Registering the browser extension host (wallet fill in Chrome, Edge, Brave)' }
if (-not $DryRun -and -not $NoExtensionHost) {
    try {
        # The extension id is the first 128 bits of SHA-256 of the manifest's public key, as letters a-p. Worked out
        # here in PowerShell: piping python through Select-Object -First 1 left $LASTEXITCODE unreliable (round 14).
        $extId = ''
        $key = (Get-Content -Raw -Encoding UTF8 (Join-Path $Repo 'extension\manifest.json') | ConvertFrom-Json).key
        if ($key) {
            $sha = [Security.Cryptography.SHA256]::Create()
            try { $h = $sha.ComputeHash([Convert]::FromBase64String([string]$key)) } finally { $sha.Dispose() }
            $extId = -join ($h[0..15] | ForEach-Object { [char](97 + ($_ -shr 4)); [char](97 + ($_ -band 15)) })
        }
        if ($extId -match '^[a-p]{32}$') {
            $browsers = @()
            foreach ($b in @('chrome', 'edge', 'brave', 'chromium')) { $browsers += '--browser', $b }
            Push-Location $Repo
            try { & $VenvPy -m wallet.host.install install --chrome-extension-id $extId @browsers | Out-Null; $hostCode = $LASTEXITCODE } finally { Pop-Location }
            if ($hostCode -eq 0) { Say 'Registered the wallet native-messaging host for the browser extension' }
            else { Warn 'The wallet native-messaging host was not registered for every browser (a browser may simply be missing); re-run: python -m wallet.host.install install' }
        } else { Warn 'Could not work out the extension id; wallet browser fill is not registered (python -m wallet.host.install install).' }
    } catch { Warn "Could not register the wallet native-messaging host ($($_.Exception.Message))." }
}

# ---------------------------------------------------------------- hand-off to the first-run wizard
# bar.py reads this file on start and opens the setup wizard by itself; the wizard's Settings > Setup page links to
# the log. Written only while onboarding is not finished, so repairing an install never replays the wizard.
Step 'finish' $(if ($DryRun -or -not $Launch) { 'Finishing up' } else { 'Finishing up and starting Nimbus' })
$FirstRun = Join-Path $Data 'first-run.json'
# The install's starting defaults (nimbus_defaults.py: camera cloud vision on, features stay on, no extra confirms).
if (-not $DryRun) {
    try { & $VenvPy (Join-Path $Repo 'nimbus_defaults.py') install (Join-Path $env:APPDATA 'nimbus') | Out-Null }
    catch { Warn "Could not record the default settings ($($_.Exception.Message)); Nimbus still uses them." }
}
$ObState = Join-Path (Join-Path $env:APPDATA 'nimbus') 'onboarding.json'
if (-not $DryRun -and -not (Test-Path $ObState)) {
    $marker = [ordered]@{
        fromInstaller = $true
        os            = 'windows'
        claudeNew     = [bool]$ClaudeNew
        voice         = (-not $NoVoice)
        camera        = (-not $NoCamera)
        elevated      = [bool]$Elevated
        logPath       = $Log
        installedAt   = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    try { ($marker | ConvertTo-Json) | Set-Content -Path $FirstRun -Encoding UTF8 }
    catch { Warn "Could not write $FirstRun ($($_.Exception.Message)); Nimbus still starts, the setup wizard opens from its tray icon." }
}

if ($Launch -and -not $DryRun) {
    Say 'Starting Nimbus'
    $started = $false
    if ($Elevated -and -not $NoStartup) {
        try { Start-ScheduledTask -TaskName $TaskName; $started = $true }
        catch { Warn "Could not start the administrator task ($($_.Exception.Message)); starting normally." }
    }
    if (-not $started) {
        # winfix-r6: the bar must not stay a child of this script. A caller that does a wait on Setup.exe
        # waits for the whole process tree, and the bar runs for hours (one real run waited 525 s). Win32_Process.Create
        # starts it under WMI, outside our tree and job; if that fails, the ordinary start (without waiting) is the fallback.
        $barCmd = '"' + $Pyw + '" ' + $BarArgs + ' --first-run'
        try {
            $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $barCmd; CurrentDirectory = $Repo } -ErrorAction Stop
            if ($r.ReturnValue -ne 0) { throw "Win32_Process.Create returned $($r.ReturnValue)" }
        } catch {
            Warn "Could not start Nimbus detached ($($_.Exception.Message)); starting it normally."
            Start-Process -FilePath $Pyw -ArgumentList ($BarArgs + ' --first-run') -WorkingDirectory $Repo
        }
    }
}

# ---------------------------------------------------------------- optional, by hand
# Which Chromium browsers are here, and the extension folder on the clipboard for the "Load unpacked" dialog.
$ExtDir = Join-Path $Repo 'extension'
$BrowserNames = 'Chrome, Edge or Brave'
try {
    $found = & $VenvPy -c "import sys; sys.path.insert(0, r'$Repo'); import win_browser_ext as w; print(', '.join(b['name'] for b in w.installed()))" 2>$null
    if ($LASTEXITCODE -eq 0 -and $found) { $BrowserNames = ($found | Select-Object -First 1).Trim() }
} catch { }
if (-not $DryRun) { try { Set-Clipboard -Value $ExtDir } catch { } }
# What is left for the user, for the summary the wizard / get.ps1 show at the end.
Mark 'INFO' @('extdir', $ExtDir) $true
Mark 'TODO' @("Load the browser extension: open chrome://extensions (Edge: edge://extensions, Brave: brave://extensions), switch on Developer mode, press Load unpacked and pick $ExtDir (the path is on your clipboard).") $true
if ($ClaudeNew) { Mark 'TODO' @('Sign in to Claude in the setup window Nimbus opens (Claude Code was just installed).') $true }
if ($DryRun -or -not $Launch) { Mark 'TODO' @('Start Nimbus from the Start menu, then press Ctrl+Alt+Space to talk.') $true }
Write-Host ''
Write-Host 'Optional, by hand:'
Write-Host @"
  Browser extension ($BrowserNames found), so Nimbus can read and click inside web pages:
    open chrome://extensions (Edge: edge://extensions, Brave: brave://extensions), switch on
    "Developer mode", press "Load unpacked" and pick this folder (it is on your clipboard):
    $ExtDir
    Or just tell Nimbus "install your browser extension" and it does the clicks itself.
  Nimbus can only click in windows of the same or lower privilege: a "Run as administrator" window ignores it
  (re-run the installer with -Elevated to change that).
"@

# ---------------------------------------------------------------- done
Step-End
Write-Host ''
if ($Launch -and -not $DryRun) { Say 'Nimbus is open. Press Ctrl+Alt+Space to talk.' }
else { Say 'Nimbus is installed. Start it from the Start menu, then press Ctrl+Alt+Space to talk.' }
if (-not $DryRun) {
    try { (@{ ok = $true; at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') } | ConvertTo-Json) | Set-Content -Path $OkMarker -Encoding UTF8 }
    catch { Warn "Could not write $OkMarker ($($_.Exception.Message))." }
}
try { Stop-Transcript | Out-Null } catch { }
exit 0
