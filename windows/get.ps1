<#
  One-line install of Nimbus on Windows 10/11, no admin rights needed. Paste into PowerShell:

      irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex

  It asks a few questions (voice and the speech model, NVIDIA GPU, browser extension host, start with Windows, Claude
  Code), shows what it will do and waits for a yes, then downloads the newest Nimbus into %LOCALAPPDATA%\Nimbus\app, runs
  windows\install.ps1 (Python through uv, packages, shortcuts, Claude Code) with every step shown live, starts Nimbus and
  ends with a summary of what worked and what is left for you. Run it again any time to repair or upgrade an install: your
  settings and memory (%APPDATA%\nimbus) are not touched. Nimbus keeps itself up to date after that (updater.py).
  To remove it:  & "$env:LOCALAPPDATA\Nimbus\app\windows\install.ps1" -Uninstall     (add -Purge to drop your settings too)

  No questions are asked (the defaults below are used) when NIMBUS_YES=1, when CI is set, or when this is not an
  interactive console (input or output redirected).

  Environment: NIMBUS_REPO (owner/name), NIMBUS_BRANCH, NIMBUS_YES=1 (never ask), plus the ones install.ps1 reads and this
  script uses as its defaults: NIMBUS_NO_VOICE, NIMBUS_WHISPER (small, large-v3-turbo, ...), NIMBUS_NO_CUDA,
  NIMBUS_NO_EXTENSION_HOST, NIMBUS_NO_STARTUP, NIMBUS_NO_CLAUDE, NIMBUS_NO_LAUNCH, NIMBUS_ELEVATED=1.
#>
$ErrorActionPreference = 'Stop'
$tls = [Net.SecurityProtocolType]::Tls12
if ([Enum]::GetNames([Net.SecurityProtocolType]) -contains 'Tls13') { $tls = $tls -bor [Net.SecurityProtocolType]::Tls13 }
[Net.ServicePointManager]::SecurityProtocol = $tls
$ProgressPreference = 'SilentlyContinue'
$Repo = if ($env:NIMBUS_REPO) { $env:NIMBUS_REPO } else { 'Nicolaslahri/Nimbus' }
$Branch = if ($env:NIMBUS_BRANCH) { $env:NIMBUS_BRANCH } else { 'main' }
$NimbusRoot = if ($env:NIMBUS_DATA) { $env:NIMBUS_DATA } else { Join-Path $env:LOCALAPPDATA 'nimbus' }   # NIMBUS_DATA: a separate install
$App = Join-Path $NimbusRoot 'app'

# ---------------------------------------------------------------- how to talk to the user
# Questions only in a real console; NIMBUS_YES=1 or CI turns them off.
$IsConsole = $true
try { if ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) { $IsConsole = $false } } catch { }
if (-not [Environment]::UserInteractive) { $IsConsole = $false }
$Ask = $IsConsole -and ($env:NIMBUS_YES -ne '1') -and (-not $env:CI)
# Tick and cross where the font has them (Windows Terminal, VS Code, PowerShell 7); plain letters elsewhere.
$Fancy = [bool]($env:WT_SESSION -or $env:TERM_PROGRAM -or ($PSVersionTable.PSVersion.Major -ge 6))
$GOk = if ($Fancy) { [string][char]0x2713 } else { 'ok' }
$GBad = if ($Fancy) { [string][char]0x2717 } else { 'XX' }
$GWarn = '!'

$script:Results = New-Object System.Collections.ArrayList   # one entry per step: Label, Status (ok, warn, fail), Seconds
$script:Todos = New-Object System.Collections.ArrayList
$script:Warnings = New-Object System.Collections.ArrayList
$script:Open = $null          # the step in progress: @{ Label; Watch }
$script:Failure = ''
$PreSteps = 3                 # the steps this script does before install.ps1 takes over (find, download, unpack)
$script:TotalSteps = $PreSteps

function Write-Rule([string]$title) {
    Write-Host ''
    Write-Host ("  $title") -ForegroundColor White
    Write-Host ('  ' + ('-' * [Math]::Max(8, $title.Length))) -ForegroundColor DarkGray
}

function Start-Step([int]$n, [int]$total, [string]$label) {
    Stop-Step 'ok'
    $script:TotalSteps = $total
    Write-Host ''
    Write-Host "[$n/$total] $label" -ForegroundColor Cyan
    $script:Open = @{ Label = $label; Watch = [Diagnostics.Stopwatch]::StartNew() }
}
function Stop-Step([string]$status) {
    if (-not $script:Open) { return }
    $secs = [int]$script:Open.Watch.Elapsed.TotalSeconds
    $g = $GOk; $color = 'Green'; $word = 'done'
    if ($status -eq 'warn') { $g = $GWarn; $color = 'Yellow'; $word = 'done, with a warning' }
    if ($status -eq 'fail') { $g = $GBad; $color = 'Red'; $word = 'failed' }
    Write-Host "      $g $word (${secs}s)" -ForegroundColor $color
    [void]$script:Results.Add(@{ Label = $script:Open.Label; Status = $status; Seconds = $secs })
    $script:Open = $null
}
function Write-Sub([string]$text, [string]$color = 'DarkGray') {
    Write-Host "      $text" -ForegroundColor $color
}

# One line of what install.ps1 printed. Its machine-readable lines (@@NIMBUS|KIND|fields) drive the numbered steps; everything
# else it says is shown dimmed under the step it belongs to.
function Show-ChildLine([string]$line) {
    if ($line -match '^@@NIMBUS\|(\w+)\|?(.*)$') {
        $kind = $Matches[1]
        $f = @($Matches[2] -split '\|')
        if ($kind -eq 'STEP') {
            Start-Step ($PreSteps + [int]$f[0]) ($PreSteps + [int]$f[1]) $f[3]
        } elseif ($kind -eq 'STEPEND') {
            Stop-Step $(if ($f.Count -gt 1 -and $f[1] -eq 'warn') { 'warn' } else { 'ok' })
        } elseif ($kind -eq 'FAIL') {
            $script:Failure = if ($f.Count -gt 1) { ($f[1..($f.Count - 1)] -join ' ') } else { 'the setup script stopped' }
        } elseif ($kind -eq 'TODO') {
            [void]$script:Todos.Add($Matches[2])
        }
        return
    }
    $t = $line.Trim()
    if (-not $t) { return }
    if ($t.StartsWith('!!')) {
        $msg = $t.Substring(2).Trim()
        [void]$script:Warnings.Add($msg)
        Write-Sub "$GWarn $msg" 'Yellow'
    } elseif ($t.StartsWith('==>')) {
        Write-Sub ($t.Substring(3).Trim())
    } else {
        Write-Sub $t
    }
}

# ---------------------------------------------------------------- questions (only when Ask is on)
function Ask-YesNo([string]$question, [bool]$default) {
    if (-not $Ask) { return $default }
    $hint = if ($default) { 'Y/n' } else { 'y/N' }
    while ($true) {
        $a = ([string](Read-Host "  $question [$hint]")).Trim().ToLower()
        if (-not $a) { return $default }
        if ($a -eq 'y' -or $a -eq 'yes') { return $true }
        if ($a -eq 'n' -or $a -eq 'no') { return $false }
        Write-Host '  Please answer y or n.' -ForegroundColor Yellow
    }
}
function Ask-Choice([string]$question, [string[]]$labels, [int]$default) {
    if (-not $Ask) { return $default }
    Write-Host "  $question"
    for ($i = 0; $i -lt $labels.Count; $i++) { Write-Host ("    {0}) {1}" -f ($i + 1), $labels[$i]) }
    while ($true) {
        $a = ([string](Read-Host "  Choose 1-$($labels.Count) [$default]")).Trim()
        if (-not $a) { return $default }
        $n = 0
        if ([int]::TryParse($a, [ref]$n) -and $n -ge 1 -and $n -le $labels.Count) { return $n }
        Write-Host "  Please type a number from 1 to $($labels.Count)." -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- 1. detect this PC
function Test-AppPath([string]$exe) {
    foreach ($root in @('HKCU:', 'HKLM:')) {
        if (Test-Path "$root\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$exe") { return $true }
    }
    return $false
}
function Get-Facts {
    $f = @{ Os = 'Windows'; Gpus = @(); Nvidia = ''; Browsers = @(); Claude = $false; Installed = ''; FreeGb = $null }
    try {
        $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
        $arch = if ([Environment]::Is64BitOperatingSystem) { '64-bit' } else { '32-bit' }
        $f.Os = "$($os.Caption.Trim()) (build $($os.BuildNumber), $arch)"
    } catch { }
    try {
        $f.Gpus = @(Get-CimInstance Win32_VideoController -ErrorAction Stop | ForEach-Object { [string]$_.Name } | Where-Object { $_ })
        $nv = @($f.Gpus | Where-Object { $_ -like '*NVIDIA*' })
        if ($nv.Count -gt 0) { $f.Nvidia = $nv[0] }
    } catch { }
    if ((Test-AppPath 'chrome.exe') -or (Test-Path (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe'))) { $f.Browsers += 'Chrome' }
    if (Test-AppPath 'msedge.exe') { $f.Browsers += 'Edge' }
    if (Test-AppPath 'brave.exe') { $f.Browsers += 'Brave' }
    if ((Get-Command claude -ErrorAction SilentlyContinue) -or (Test-Path (Join-Path $HOME '.local\bin\claude.exe'))) { $f.Claude = $true }
    $ver = Join-Path $App '.version'
    if (Test-Path $ver) { try { $f.Installed = (Get-Content -Raw $ver).Trim() } catch { } }
    try {
        $drive = (Split-Path -Qualifier $NimbusRoot).TrimEnd(':')
        $f.FreeGb = [Math]::Round((Get-PSDrive -Name $drive -ErrorAction Stop).Free / 1GB, 1)
    } catch { }
    return $f
}

# ---------------------------------------------------------------- the whole run
try {
    function Get-Retry([string]$uri, [string]$out) {
        for ($i = 1; $i -le 3; $i++) {
            try { Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $out; return }
            catch { if ($i -eq 3) { throw }; Write-Sub "$GWarn Download failed ($($_.Exception.Message)); trying again" 'Yellow'; Start-Sleep -Seconds (3 * $i) }
        }
    }

    Write-Host ''
    Write-Host '  Nimbus setup' -ForegroundColor Cyan
    Write-Host '  A voice-and-keyboard assistant for your PC. This installs it for your account only; no administrator rights.' -ForegroundColor DarkGray

    $facts = Get-Facts
    Write-Rule 'This PC'
    Write-Host "  System          $($facts.Os)"
    Write-Host ("  Graphics        " + $(if ($facts.Gpus.Count -gt 0) { $facts.Gpus -join ', ' } else { 'not detected' }))
    Write-Host ("  NVIDIA GPU      " + $(if ($facts.Nvidia) { "yes ($($facts.Nvidia)): voice can run on it" } else { 'none found: voice will run on the processor' }))
    Write-Host ("  Browsers        " + $(if ($facts.Browsers.Count -gt 0) { $facts.Browsers -join ', ' } else { 'Chrome, Edge or Brave not found' }))
    Write-Host ("  Claude Code     " + $(if ($facts.Claude) { 'already installed' } else { 'not installed' }))
    Write-Host ("  Nimbus          " + $(if ($facts.Installed) { "installed ($($facts.Installed.Substring(0, [Math]::Min(7, $facts.Installed.Length)))): this updates it, your settings stay" } else { 'not installed yet' }))
    if ($null -ne $facts.FreeGb) { Write-Host "  Free disk       $($facts.FreeGb) GB (Nimbus needs about 2 GB, 5 GB with voice)" }
    Write-Host "  Install folder  $App"

    # ---- 2. choose what to install (the defaults are what a plain "just do it" run uses)
    $o = @{}
    $o.Voice = -not $env:NIMBUS_NO_VOICE
    $o.Model = ''                       # '' = let install.ps1 pick (large-v3-turbo with CUDA, else small)
    $o.Cuda = $null                     # $null = let install.ps1 detect; $true / $false = forced
    $o.Ext = -not $env:NIMBUS_NO_EXTENSION_HOST
    $o.Camera = -not $env:NIMBUS_NO_CAMERA
    $o.Startup = -not $env:NIMBUS_NO_STARTUP
    $o.Claude = -not $env:NIMBUS_NO_CLAUDE
    $o.Natural = -not $env:NIMBUS_NO_NATURAL_VOICE      # the optional parts: all on by default
    $o.Wake = -not $env:NIMBUS_NO_WAKE_WORD
    $o.Translate = -not $env:NIMBUS_NO_TRANSLATE
    $o.Ocr = -not $env:NIMBUS_NO_OCR
    $o.Extras = -not $env:NIMBUS_NO_EXTRAS
    $o.Elevated = ($env:NIMBUS_ELEVATED -eq '1')
    if ($Ask) { Write-Rule 'Choose what to install (press Enter to keep the answer in brackets)' }
    $o.Voice = Ask-YesNo 'Voice control (talk to Nimbus; downloads a speech model)?' $o.Voice
    if ($o.Voice) {
        if ($env:NIMBUS_WHISPER) {
            $o.Model = $env:NIMBUS_WHISPER
        } else {
            $def = if ($facts.Nvidia) { 2 } else { 1 }
            $pick = Ask-Choice 'Speech model size:' @('small: about 0.5 GB, fast, fine on any PC', 'large-v3-turbo: about 1.6 GB, more accurate, best with an NVIDIA GPU') $def
            $o.Model = if ($pick -eq 2) { 'large-v3-turbo' } else { 'small' }
        }
        if ($facts.Nvidia) {
            $o.Cuda = Ask-YesNo 'Use your NVIDIA GPU for voice (adds about 1 GB of CUDA libraries)?' (-not $env:NIMBUS_NO_CUDA)
        }
    }
    $o.Camera = Ask-YesNo 'Camera features (OpenCV and MediaPipe for gestures, posture and more; the camera stays off until you switch a feature on)?' $o.Camera
    $o.Ext = Ask-YesNo 'Register the browser extension host (wallet fill in Chrome, Edge, Brave)?' $o.Ext
    $o.Startup = Ask-YesNo 'Start Nimbus when you sign in to Windows?' $o.Startup
    $o.Natural = Ask-YesNo 'Natural voice (Kokoro and Pocket TTS talk-back voices; adds PyTorch, a few hundred MB)?' $o.Natural
    if ($o.Voice) { $o.Wake = Ask-YesNo 'Wake word (say the wake word instead of pressing a key)?' $o.Wake } else { $o.Wake = $false }
    $o.Translate = Ask-YesNo 'Offline translation (the language pair downloads the first time you translate)?' $o.Translate
    $o.Ocr = Ask-YesNo 'Screen text reading (installs the Tesseract program with winget)?' $o.Ocr
    $o.Extras = Ask-YesNo 'Extra integrations (YouTube Music, your Telegram account, meeting search)?' $o.Extras
    if ($facts.Claude) {
        Write-Host '  Claude Code is already installed: nothing to do there.'
        $o.Claude = $false
    } else {
        $o.Claude = Ask-YesNo 'Install Claude Code, the default brain (you sign in to Claude later)?' $o.Claude
    }
    $o.Elevated = Ask-YesNo 'Let Nimbus control apps that run as administrator (Windows asks for permission once)?' $o.Elevated

    # ---- 3. confirm
    Write-Rule 'Ready to install'
    Write-Host ("  Voice             " + $(if ($o.Voice) { 'on' + $(if ($o.Model) { ", speech model $($o.Model)" } else { ', speech model chosen for your PC' }) + $(if ($o.Cuda -eq $true) { ', NVIDIA CUDA' } elseif ($o.Cuda -eq $false) { ', no CUDA' } else { '' }) } else { 'off (typing only)' }))
    Write-Host ("  Camera features   " + $(if ($o.Camera) { 'install (camera stays off by default)' } else { 'skip' }))
    Write-Host ("  Browser ext. host " + $(if ($o.Ext) { 'register' } else { 'skip' }))
    Write-Host ("  Start with Windows " + $(if ($o.Startup) { 'yes' } else { 'no' }))
    Write-Host ("  Natural voice     " + $(if ($o.Natural) { 'install' } else { 'skip' }))
    Write-Host ("  Wake word         " + $(if ($o.Wake) { 'install' } else { 'skip' }))
    Write-Host ("  Offline translation " + $(if ($o.Translate) { 'install' } else { 'skip' }))
    Write-Host ("  Screen text reading " + $(if ($o.Ocr) { 'install' } else { 'skip' }))
    Write-Host ("  Extra integrations " + $(if ($o.Extras) { 'install' } else { 'skip' }))
    Write-Host ("  Claude Code       " + $(if ($facts.Claude) { 'already installed' } elseif ($o.Claude) { 'install' } else { 'skip' }))
    Write-Host ("  Run as admin task " + $(if ($o.Elevated) { 'yes (one Windows permission prompt)' } else { 'no' }))
    if (-not $Ask) { Write-Host '  (not asking: NIMBUS_YES=1, CI, or no interactive console; using the defaults above)' -ForegroundColor DarkGray }
    if (-not (Ask-YesNo 'Install now?' $true)) {
        Write-Host ''
        Write-Host '  Nothing was changed. Run the same command again when you are ready.' -ForegroundColor Yellow
        return
    }

    # ---- 4. do it, every step live
    Start-Step 1 $PreSteps "Finding the newest Nimbus on github.com/$Repo"
    $sha = ''
    try {
        $sha = (Invoke-WebRequest -UseBasicParsing -Headers @{ Accept = 'application/vnd.github.sha'; 'User-Agent' = 'nimbus-get' } `
                -Uri "https://api.github.com/repos/$Repo/commits/$Branch").Content
        if ($sha -is [byte[]]) { $sha = [Text.Encoding]::ASCII.GetString($sha) }
        $sha = ([string]$sha).Trim()
        if ($sha -notmatch '^[0-9a-f]{40}$') { $sha = '' }
    } catch {
        # The anonymous GitHub API allows 60 requests an hour per address (offices, shared Wi-Fi): fall back to the branch.
        Write-Sub "$GWarn Could not ask GitHub for the newest commit ($($_.Exception.Message)); using the $Branch branch." 'Yellow'
        [void]$script:Warnings.Add("Could not ask GitHub for the newest commit; used the $Branch branch")
    }
    $ref = if ($sha) { $sha } else { "refs/heads/$Branch" }
    $label = if ($sha) { $sha.Substring(0, 7) } else { $Branch }
    Write-Sub "Nimbus $label"

    # A running Nimbus holds its files open: stop it first (its own python processes only).
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$App*" -or ($_.ExecutablePath -like "$NimbusRoot\*") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 800

    Start-Step 2 $PreSteps "Downloading Nimbus $label"
    $zip = Join-Path $env:TEMP "nimbus-get-$PID.zip"
    $tmp = Join-Path $env:TEMP "nimbus-get-$PID"
    try {
        Get-Retry "https://codeload.github.com/$Repo/zip/$ref" $zip
        Start-Step 3 $PreSteps "Unpacking Nimbus into $App"
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
        $global:ProgressPreference = 'SilentlyContinue'   # Expand-Archive's own progress banner drew over the prompts
        Expand-Archive -Force $zip $tmp
        $top = Get-ChildItem $tmp | Select-Object -First 1
        if (-not $top -or -not (Test-Path (Join-Path $top.FullName 'windows\install.ps1'))) { throw 'The download is not a Nimbus copy (no windows\install.ps1 inside).' }

        # Files the previous copy wrote that this one no longer has (deleted upstream) go away; the icon font that
        # install.ps1 downloaded is not in that list, so it stays.
        $manifest = Join-Path $App '.files'
        $new = @(Get-ChildItem -Recurse -File -Force $top.FullName | ForEach-Object { $_.FullName.Substring($top.FullName.Length + 1).Replace('\', '/') })
        if (Test-Path $manifest) {
            $newSet = @{}; $new | ForEach-Object { $newSet[$_] = $true }
            Get-Content $manifest -Encoding UTF8 | Where-Object { $_ -and -not $newSet.ContainsKey($_) -and -not $_.StartsWith('windows/fonts/') } |
                ForEach-Object { Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $App $_.Replace('/', '\')) }
        }
        New-Item -ItemType Directory -Force -Path $App | Out-Null
        Copy-Item -Recurse -Force (Join-Path $top.FullName '*') $App
        # What the updater needs: the commit this copy is, and which files it wrote. Without a known commit, a
        # placeholder still switches updating on, and the first hourly check then brings the real one in.
        Set-Content -NoNewline -Encoding ASCII -Path (Join-Path $App '.version') -Value $(if ($sha) { $sha } else { 'branch-' + $Branch })
        Set-Content -NoNewline -Encoding ASCII -Path (Join-Path $App '.branch') -Value $Branch   # winfix-r6: the updater only follows this branch
        [IO.File]::WriteAllText($manifest, ($new -join "`n"), (New-Object Text.UTF8Encoding $false))   # UTF-8 without a BOM: Python reads it
        Write-Sub "$($new.Count) files"
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp, $zip
    }
    Stop-Step 'ok'

    # What the user chose goes to install.ps1 as switches (and the speech model as NIMBUS_WHISPER).
    $psArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $App 'windows\install.ps1'), '-Launch', '-NoPause')
    if (-not $o.Voice) { $psArgs += '-NoVoice' }
    elseif ($o.Cuda -eq $true) { $psArgs += '-Cuda' }
    elseif ($o.Cuda -eq $false) { $psArgs += '-NoCuda' }
    if (-not $o.Camera) { $psArgs += '-NoCamera' }
    if (-not $o.Ext) { $psArgs += '-NoExtensionHost' }
    if (-not $o.Startup) { $psArgs += '-NoStartup' }
    if (-not $o.Claude) { $psArgs += '-NoClaude' }
    if (-not $o.Natural) { $psArgs += '-NoNaturalVoice' }
    if (-not $o.Wake) { $psArgs += '-NoWakeWord' }
    if (-not $o.Translate) { $psArgs += '-NoTranslate' }
    if (-not $o.Ocr) { $psArgs += '-NoOcr' }
    if (-not $o.Extras) { $psArgs += '-NoExtras' }
    if ($o.Elevated) { $psArgs += '-Elevated' }
    if (-not $IsConsole -or $env:CI) { $psArgs += '-NoSignIn' }   # nobody there to answer a Windows permission prompt
    if ($o.Voice -and $o.Model) { $env:NIMBUS_WHISPER = $o.Model }
    $env:NIMBUS_MARKERS = '1'   # install.ps1 then prints its step lines in the stable @@NIMBUS| form this script reads

    # A child powershell with the policy bypassed for this one script (powershell.exe -NoProfile -ExecutionPolicy Bypass -File ...):
    # the default policy on Windows 10/11 client (Restricted) refuses to run any .ps1 file, and "irm | iex" did not need one
    # until here. -Launch starts Nimbus. Its output comes back through the pipe, line by line, as it is printed.
    $ps = (Get-Command powershell.exe -ErrorAction SilentlyContinue).Source
    if (-not $ps) { $ps = 'powershell.exe' }
    $code = 1
    $prefBefore = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'   # stderr lines of the child are text here, not errors
    try {
        & $ps @psArgs 2>&1 | ForEach-Object { Show-ChildLine ([string]$_) }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prefBefore
        Remove-Item Env:NIMBUS_MARKERS -ErrorAction SilentlyContinue
    }
    if ($code -ne 0 -or $script:Failure) {
        Stop-Step 'fail'
        if (-not $script:Failure) { $script:Failure = "the setup script stopped (code $code)" }
        throw $script:Failure
    }
    Stop-Step 'ok'

    # ---- 5. summary
    Write-Rule 'Summary'
    foreach ($r in $script:Results) {
        if ($r.Status -eq 'ok') { Write-Host "  $GOk $($r.Label)" -ForegroundColor Green }
        elseif ($r.Status -eq 'warn') { Write-Host "  $GWarn $($r.Label) (finished, with a warning)" -ForegroundColor Yellow }
        else { Write-Host "  $GBad $($r.Label)" -ForegroundColor Red }
    }
    if ($script:Warnings.Count -gt 0) {
        Write-Host ''
        Write-Host '  Worth a look:' -ForegroundColor Yellow
        foreach ($w in $script:Warnings) { Write-Host "    $GWarn $w" -ForegroundColor Yellow }
    }
    Write-Host ''
    Write-Host '  Still for you to do:' -ForegroundColor White
    if ($script:Todos.Count -eq 0) { Write-Host '    Nothing.' }
    foreach ($t in $script:Todos) { Write-Host "    - $t" }
    Write-Host ''
    Write-Host "  Installed in $App" -ForegroundColor DarkGray
    Write-Host "  Everything that was done is saved in $NimbusRoot\install.log" -ForegroundColor DarkGray
    Write-Host '  Nimbus is open. Press Ctrl+Alt+Space to talk.' -ForegroundColor Cyan
} catch {
    Stop-Step 'fail'
    Write-Host ''
    Write-Host "!!  Nimbus could not be installed: $($_.Exception.Message)" -ForegroundColor Red
    foreach ($r in $script:Results) {
        $g = if ($r.Status -eq 'fail') { $GBad } elseif ($r.Status -eq 'warn') { $GWarn } else { $GOk }
        Write-Host "    $g $($r.Label)" -ForegroundColor $(if ($r.Status -eq 'fail') { 'Red' } else { 'DarkGray' })
    }
    Write-Host '    Check your internet connection and run the same command again. It is safe to repeat.' -ForegroundColor Red
    Write-Host "    If the setup script got as far as starting, its log is in $NimbusRoot\install.log" -ForegroundColor Red
    # A person in a console keeps their window (exit would close it); a script gets the exit code.
    if ($Ask) { $global:LASTEXITCODE = 1; return }
    exit 1
}
