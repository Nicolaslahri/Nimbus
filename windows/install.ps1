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
.PARAMETER DryRun     Print what would be done and change nothing.
#>
[CmdletBinding()]
param([switch]$NoVoice, [switch]$Cuda, [switch]$NoFont, [switch]$NoStartup, [switch]$DryRun)
$ErrorActionPreference = 'Stop'

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Data = Join-Path $env:LOCALAPPDATA 'nimbus'
$Venv = if ($env:NIMBUS_VENV) { $env:NIMBUS_VENV } else { Join-Path $Data 'venv' }

function Say($m)  { Write-Host "==> $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "!!  $m" -ForegroundColor Yellow }
function Do-It([string]$what, [scriptblock]$block) {
    if ($DryRun) { Write-Host "    would run: $what" } else { & $block }
}

# ---------------------------------------------------------------- Python
$py = $null
foreach ($cand in @(@('py', '-3.12'), @('py', '-3.11'), @('py', '-3.13'), @('py', '-3.10'), @('python'))) {
    $exe = $cand[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    try {
        $v = & $exe @($cand[1..($cand.Length)] | Where-Object { $_ }) -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]'3.10' -and [version]$v -lt [version]'3.14') { $py = $cand; break }
    } catch { }
}
if (-not $py) {
    Warn 'Python 3.10 to 3.13 was not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"), then run this again.'
    exit 1
}
Say "Using Python: $($py -join ' ')"

# ---------------------------------------------------------------- venv
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $VenvPy)) {
    Say "Creating the virtual environment in $Venv"
    Do-It "$($py -join ' ') -m venv $Venv" {
        New-Item -ItemType Directory -Force -Path (Split-Path $Venv) | Out-Null
        & $py[0] @($py[1..($py.Length)] | Where-Object { $_ }) -m venv $Venv
    }
} else { Say "Virtual environment already there: $Venv" }

function Pip([string[]]$pkgs) {
    Say "pip install $($pkgs -join ' ')"
    Do-It "pip install $($pkgs -join ' ')" {
        & $VenvPy -m pip install --upgrade pip --quiet
        & $VenvPy -m pip install --upgrade @pkgs
        if ($LASTEXITCODE -ne 0) { throw "pip failed for: $($pkgs -join ' ')" }
    }
}
Pip @('pillow', 'numpy', 'PySide6', 'websockets')
if (-not $NoVoice) {
    Pip @('sounddevice', 'faster-whisper')
    if ($Cuda) { Pip @('nvidia-cublas-cu12', 'nvidia-cudnn-cu12') }
} else { Say 'Skipping voice packages (-NoVoice). The bar then runs with typing only.' }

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

# ---------------------------------------------------------------- Start-up shortcut
if (-not $NoStartup) {
    $lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Nimbus.lnk'
    Say "Writing the Start-up shortcut $lnk"
    Do-It "create shortcut $lnk" {
        $ws = New-Object -ComObject WScript.Shell
        $s = $ws.CreateShortcut($lnk)
        $s.TargetPath = Join-Path $Venv 'Scripts\pythonw.exe'
        $s.Arguments = '"' + (Join-Path $Here 'bar.py') + '"' + $(if ($NoVoice) { ' --no-voice' } else { '' })
        $s.WorkingDirectory = $Repo
        $s.Description = 'Nimbus desktop assistant'
        $s.Save()
    }
}

# ---------------------------------------------------------------- what is left to do by hand
Write-Host ''
Say 'Done. Left to do yourself:'
Write-Host @"
  1. Claude Code is what Nimbus asks for answers. Install it (https://claude.com/claude-code) and sign in once
     by running: claude   in a terminal. Nimbus does not install it for you.
  2. Browser extension (Chrome or Edge), so Nimbus can read and click inside web pages:
       open chrome://extensions, switch on "Developer mode", press "Load unpacked",
       and pick this folder: $Repo\extension
  3. Start it now without signing out:
       & "$VenvPy" "$Here\bar.py"          (add --no-voice to skip the microphone)
     then press Ctrl+Space to open the bar (Ctrl+Alt+Space taps to talk). The tray icon quits it.
  4. Windows may ask for microphone access the first time: Settings > Privacy > Microphone > allow desktop apps.
  Nimbus can only click in windows of the same or lower privilege: an "Run as administrator" window ignores it.
"@
