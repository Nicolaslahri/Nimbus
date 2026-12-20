<#
  One-line install of Nimbus on Windows 10/11, no admin rights needed. Paste into PowerShell:

      irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex

  It downloads the newest Nimbus into %LOCALAPPDATA%\Nimbus\app, runs windows\install.ps1 (Python through uv,
  packages, shortcuts, Claude Code) and starts Nimbus. Run it again any time to repair or upgrade an install: your
  settings and memory (%APPDATA%\nimbus) are not touched. Nimbus keeps itself up to date after that (updater.py).
  To remove it:  & "$env:LOCALAPPDATA\Nimbus\app\windows\install.ps1" -Uninstall     (add -Purge to drop your settings too)

  Environment: NIMBUS_REPO (owner/name), NIMBUS_BRANCH, plus the ones install.ps1 reads (NIMBUS_NO_VOICE, ...).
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

try {
    function Get-Retry([string]$uri, [string]$out) {
        for ($i = 1; $i -le 3; $i++) {
            try { Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $out; return }
            catch { if ($i -eq 3) { throw }; Write-Host "!!  Download failed ($($_.Exception.Message)); trying again" -ForegroundColor Yellow; Start-Sleep -Seconds (3 * $i) }
        }
    }

    Write-Host "==> Finding the newest Nimbus on github.com/$Repo" -ForegroundColor Cyan
    $sha = ''
    try {
        $sha = (Invoke-WebRequest -UseBasicParsing -Headers @{ Accept = 'application/vnd.github.sha'; 'User-Agent' = 'nimbus-get' } `
                -Uri "https://api.github.com/repos/$Repo/commits/$Branch").Content
        if ($sha -is [byte[]]) { $sha = [Text.Encoding]::ASCII.GetString($sha) }
        $sha = ([string]$sha).Trim()
        if ($sha -notmatch '^[0-9a-f]{40}$') { $sha = '' }
    } catch {
        # The anonymous GitHub API allows 60 requests an hour per address (offices, shared Wi-Fi): fall back to the branch.
        Write-Host "!!  Could not ask GitHub for the newest commit ($($_.Exception.Message)); using the $Branch branch." -ForegroundColor Yellow
    }
    $ref = if ($sha) { $sha } else { "refs/heads/$Branch" }
    $label = if ($sha) { $sha.Substring(0, 7) } else { $Branch }

    # A running Nimbus holds its files open: stop it first (its own python processes only).
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$App*" -or ($_.ExecutablePath -like "$NimbusRoot\*") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 800

    Write-Host "==> Downloading Nimbus $label" -ForegroundColor Cyan
    $zip = Join-Path $env:TEMP "nimbus-get-$PID.zip"
    $tmp = Join-Path $env:TEMP "nimbus-get-$PID"
    try {
        Get-Retry "https://codeload.github.com/$Repo/zip/$ref" $zip
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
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
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp, $zip
    }

    # A child powershell with the policy bypassed for this one script: the default policy on Windows 10/11 client
    # (Restricted) refuses to run any .ps1 file, and "irm | iex" did not need one until here. -Launch starts Nimbus.
    $ps = (Get-Command powershell.exe -ErrorAction SilentlyContinue).Source
    if (-not $ps) { $ps = 'powershell.exe' }
    & $ps -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'windows\install.ps1') -Launch -NoPause
    if ($LASTEXITCODE -ne 0) { throw "the setup script stopped (code $LASTEXITCODE)" }
} catch {
    Write-Host ''
    Write-Host "!!  Nimbus could not be installed: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host '    Check your internet connection and run the same command again. It is safe to repeat.' -ForegroundColor Red
    Write-Host "    If the setup script got as far as starting, its log is in $NimbusRoot\install.log" -ForegroundColor Red
    exit 1
}
