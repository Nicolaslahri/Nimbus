<#
.SYNOPSIS
  Nimbus installer for Windows 10/11. Safe to run again: it skips what is already done.
.DESCRIPTION
  Everything goes under your own profile, nothing system-wide:
    %LOCALAPPDATA%\nimbus\venv      a Python virtual environment with the packages below
    windows\fonts\                  the Material Symbols icon font the result cards use (private to Nimbus)
    shell:startup                   a shortcut that starts the bar when you sign in
  Packages (pip, into the venv only): pillow numpy PySide6 websockets, and for voice sounddevice faster-whisper.
.PARAMETER NoVoice    Skip the speech packages (typed commands only).
.PARAMETER Cuda       Also install NVIDIA's cuBLAS/cuDNN wheels (about 1 GB) so voice can use an NVIDIA GPU.
.PARAMETER NoFont     Do not download the icon font.
.PARAMETER NoStartup  Do not create the Start-up shortcut.
.PARAMETER Elevated   Start Nimbus with administrator rights at sign-in (a scheduled task; asks for admin once), so it
                      can also click and type into apps that run as administrator. Windows blocks that otherwise.
.PARAMETER NoClaude   Do not install Claude Code (use another model, or install it yourself).
.PARAMETER Launch     Start Nimbus when done (the one-click installers pass this).
.PARAMETER DryRun     Print what would be done and change nothing.
.PARAMETER NoPause    On failure, exit at once instead of waiting for Enter (the setup shows its own message).
.PARAMETER OpenClaudeSignin
                      Open Claude Code in its own window to sign in, when it was just installed. Off by default: the
                      first-run wizard inside Nimbus now handles sign-in. Only for scripted installs that want the old window.
.NOTES
  First run: this script writes %LOCALAPPDATA%\nimbus\first-run.json and starts the bar with --first-run, so the setup
  wizard opens by itself. Everything it prints is also in %LOCALAPPDATA%\nimbus\install.log.
#>
[CmdletBinding()]
param([switch]$NoVoice, [switch]$Cuda, [switch]$NoFont, [switch]$NoStartup, [switch]$NoClaude, [switch]$Launch,
      [switch]$Elevated, [switch]$DryRun, [switch]$NoPause, [switch]$OpenClaudeSignin)
# Switches can also come from the environment (the setup passes none): NIMBUS_NO_VOICE, NIMBUS_NO_CLAUDE, NIMBUS_NO_LAUNCH.
if ($env:NIMBUS_NO_VOICE) { $NoVoice = $true }
if ($env:NIMBUS_NO_CLAUDE) { $NoClaude = $true }
if ($env:NIMBUS_NO_LAUNCH) { $Launch = $false }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is many times slower with its progress bar
$ErrorActionPreference = 'Stop'

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Data = Join-Path $env:LOCALAPPDATA 'nimbus'
$Venv = if ($env:NIMBUS_VENV) { $env:NIMBUS_VENV } else { Join-Path $Data 'venv' }

# Everything this run prints also goes to install.log, and a failure says what went wrong instead of the window
# just closing.
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$Log = Join-Path $Data 'install.log'
try { Start-Transcript -Path $Log -Force | Out-Null } catch { }
trap {
    Write-Host ''
    Write-Host "!!  Nimbus could not finish installing: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "    Everything this run printed is saved in $Log" -ForegroundColor Red
    Write-Host '    Run the setup again; if it fails again, open an issue on GitHub and attach that file.' -ForegroundColor Red
    try { Stop-Transcript | Out-Null } catch { }
    if (-not $NoPause -and -not $env:CI) { Read-Host 'Press Enter to close' | Out-Null }
    exit 1
}

# A running Nimbus keeps its Python files open, and Windows then refuses to replace them: stop it first.
$running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ExecutablePath -and ($_.ExecutablePath -like "$Data\*") -or ($_.CommandLine -and $_.CommandLine -like "*$Repo*" -and $_.ProcessId -ne $PID -and $_.Name -like 'python*') }
if ($running -and -not $DryRun) {
    Write-Host "==> Stopping the running Nimbus so its files can be updated" -ForegroundColor Cyan
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
function Do-It([string]$what, [scriptblock]$block) {
    if ($DryRun) { Write-Host "    would run: $what" } else { & $block }
}

# ---------------------------------------------------------------- Python, through uv
# uv (astral.sh, one small exe) fetches its own Python 3.12, so nothing has to be installed first and no admin
# rights are needed; it also installs packages several times faster than pip.
$UvDir = Join-Path $Data 'uv'
$Uv = Join-Path $UvDir 'uv.exe'
if (-not (Test-Path $Uv)) {
    Say 'Downloading uv (the Python manager Nimbus uses)'
    Do-It "download uv to $Uv" {
        New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
        $zip = Join-Path $env:TEMP 'nimbus-uv.zip'
        $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'aarch64' } else { 'x86_64' }
        Invoke-WebRequest -UseBasicParsing -OutFile $zip `
            -Uri "https://github.com/astral-sh/uv/releases/latest/download/uv-$arch-pc-windows-msvc.zip"
        Expand-Archive -Force $zip $UvDir
        Remove-Item $zip
        $found = Get-ChildItem -Recurse $UvDir -Filter uv.exe | Select-Object -First 1
        if ($found -and $found.FullName -ne $Uv) { Move-Item -Force $found.FullName $Uv }
    }
}
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Data 'python'

# ---------------------------------------------------------------- venv
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    Say "Creating the Python environment in $Venv (uv downloads Python 3.12 if needed)"
    Do-It "uv venv --python 3.12 $Venv" {
        & $Uv venv --python 3.12 --seed $Venv
        if ($LASTEXITCODE -ne 0) { throw 'uv could not create the Python environment' }
    }
} else { Say "Python environment already there: $Venv" }

function Pip([string[]]$pkgs) {
    Say "pip install $($pkgs -join ' ')"
    Do-It "pip install $($pkgs -join ' ')" {
        & $Uv pip install --python $VenvPy --upgrade @pkgs
        if ($LASTEXITCODE -ne 0) { throw "installing failed for: $($pkgs -join ' ')" }
    }
}
Pip @('-r', (Join-Path $Here 'requirements.txt'))           # the updater installs from the same lists
# An NVIDIA card makes speech recognition several times faster: take the CUDA libraries when one is there.
if (-not $NoVoice -and -not $Cuda) {
    $nv = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*NVIDIA*' }
    if ($nv) { Say "Found $($nv[0].Name): voice will run on the GPU"; $Cuda = $true }
}
if (-not $NoVoice) {
    Pip @('-r', (Join-Path $Here 'requirements-voice.txt'))
    if ($Cuda) { Pip @('nvidia-cublas-cu12', 'nvidia-cudnn-cu12') }
    # The speech model itself (not a package): fetch it now, so voice works the moment Nimbus starts.
    $wm = if ($env:NIMBUS_WHISPER) { $env:NIMBUS_WHISPER } elseif ($Cuda) { 'large-v3-turbo' } else { 'small' }
    Say "Downloading the speech model ($wm; about $(if ($wm -eq 'small') { '0.5' } else { '1.6' }) GB, once)"
    Do-It "download whisper model $wm" {
        & $VenvPy -c "from faster_whisper import download_model; download_model('$wm')"
        if ($LASTEXITCODE -ne 0) { Warn 'The speech model did not download; Nimbus fetches it on first start instead.' }
    }
} else { Say 'Skipping voice packages (-NoVoice). The bar then runs with typing only.' }

# ---------------------------------------------------------------- ffmpeg (video editing)
# Nimbus uses an existing FFmpeg or the bundled copy and fetches missing filters per user.

# ---------------------------------------------------------------- icon font (optional)
$FontDir = Join-Path $Here 'fonts'
$FontFile = Join-Path $FontDir 'MaterialSymbolsRounded.ttf'
if (-not $NoFont -and -not (Test-Path $FontFile)) {
    Say 'Downloading the Material Symbols Rounded icon font (Apache 2.0, from github.com/google/material-design-icons) into windows\fonts'
    Do-It "download font to $FontFile" {
        try {
            New-Item -ItemType Directory -Force -Path $FontDir | Out-Null
            $url = 'https://github.com/google/material-design-icons/raw/master/variablefont/MaterialSymbolsRounded%5BFILL%2CGRAD%2Copsz%2Cwght%5D.ttf'
            Invoke-WebRequest -Uri $url -OutFile $FontFile -UseBasicParsing
        } catch {
            Warn "Could not download the font ($($_.Exception.Message)). Cards will show icon names as text; everything else works."
            Remove-Item -ErrorAction SilentlyContinue $FontFile
        }
    }
}

# ---------------------------------------------------------------- shortcuts: Start menu, and Start-up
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
Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'Nimbus.lnk')
$StartupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Nimbus.lnk'
if ($Elevated) {
    # A scheduled task with the highest run level starts elevated at sign-in without a UAC prompt each time.
    # Creating it needs admin once: run that one command elevated.
    Say 'Registering Nimbus to start with administrator rights at sign-in (Windows asks for permission once)'
    if ($DryRun) { Write-Host '    would run: register elevated scheduled task' } else {
        $taskScript = @"
`$ErrorActionPreference = 'Stop'
try {
    Register-ScheduledTask -TaskName 'Nimbus' -Force ``
        -Action (New-ScheduledTaskAction -Execute '$Pyw' -Argument '$($BarArgs.Replace("'", "''"))' -WorkingDirectory '$Repo') ``
        -Trigger (New-ScheduledTaskTrigger -AtLogOn -User '$env:USERDOMAIN\$env:USERNAME') ``
        -Principal (New-ScheduledTaskPrincipal -UserId '$env:USERDOMAIN\$env:USERNAME' -RunLevel Highest -LogonType Interactive) ``
        -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries) | Out-Null
    exit 0
} catch {
    `$_ | Out-String | Set-Content -Path '$(Join-Path $Data 'elevated-task-error.txt')'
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
        if (Get-ScheduledTask -TaskName 'Nimbus' -ErrorAction SilentlyContinue) {
            Remove-Item -ErrorAction SilentlyContinue $StartupLnk   # the task replaces the shortcut
        } else {
            Warn 'Could not set up the administrator start; Nimbus starts normally instead (it cannot reach apps running as administrator).'
            $script:Elevated = $false
        }
    }
}
if (-not $NoStartup -and -not $Elevated) { Shortcut $StartupLnk }

# ---------------------------------------------------------------- Claude Code (the default brain)
$ClaudeNew = $false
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
if ($ClaudeNew -and $OpenClaudeSignin -and -not $DryRun) {
    # Opt-in only (scripted installs). Normally the first-run wizard inside Nimbus does the sign-in.
    Say 'Opening Claude Code so you can sign in with your Claude account (Pro or Max). Close that window when done.'
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/k', 'title Sign in to Claude for Nimbus && claude'
}

# ---------------------------------------------------------------- hand-off to the first-run wizard
# bar.py reads this file on start and opens the setup wizard by itself; the wizard's Settings > Setup page links to
# the log. Written only while onboarding is not finished, so repairing an install never replays the wizard.
$FirstRun = Join-Path $Data 'first-run.json'
$ObState = Join-Path (Join-Path $env:APPDATA 'nimbus') 'onboarding.json'
if (-not $DryRun -and -not (Test-Path $ObState)) {
    $marker = [ordered]@{
        fromInstaller = $true
        os            = 'windows'
        claudeNew     = [bool]$ClaudeNew
        voice         = (-not $NoVoice)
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
    if ($Elevated) {
        try { Start-ScheduledTask -TaskName 'Nimbus'; $started = $true }
        catch { Warn "Could not start the administrator task ($($_.Exception.Message)); starting normally." }
    }
    if (-not $started) { Start-Process -FilePath $Pyw -ArgumentList ($BarArgs + ' --first-run') -WorkingDirectory $Repo }
}

# ---------------------------------------------------------------- done
Write-Host ''
if ($Launch -and -not $DryRun) { Say 'Nimbus is open. Press Ctrl+Alt+Space to talk.' }
else { Say 'Nimbus is installed. Start it from the Start menu, then press Ctrl+Alt+Space to talk.' }
try { Stop-Transcript | Out-Null } catch { }
exit 0
