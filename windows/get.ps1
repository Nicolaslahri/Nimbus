<#
  One-line install of Nimbus on Windows 10/11, no admin rights needed. Paste into PowerShell:

      irm https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/windows/get.ps1 | iex

  It downloads the newest Nimbus into %LOCALAPPDATA%\Nimbus\app, runs windows\install.ps1 (Python through uv,
  packages, shortcuts, Claude Code) and starts Nimbus. Run it again any time to repair an install. Nimbus keeps
  itself up to date after that (updater.py).
#>
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = 'SilentlyContinue'
$Repo = if ($env:NIMBUS_REPO) { $env:NIMBUS_REPO } else { 'Nicolaslahri/Nimbus' }
$Branch = if ($env:NIMBUS_BRANCH) { $env:NIMBUS_BRANCH } else { 'main' }
$App = Join-Path $env:LOCALAPPDATA 'Nimbus\app'

try {
    Write-Host "==> Finding the newest Nimbus on github.com/$Repo" -ForegroundColor Cyan
    $sha = (Invoke-WebRequest -UseBasicParsing -Headers @{ Accept = 'application/vnd.github.sha'; 'User-Agent' = 'nimbus-get' } `
            -Uri "https://api.github.com/repos/$Repo/commits/$Branch").Content.Trim()

    # A running Nimbus holds its files open: stop it first (its own pythonw processes only).
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$App*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    Write-Host "==> Downloading Nimbus $($sha.Substring(0, 7))" -ForegroundColor Cyan
    $zip = Join-Path $env:TEMP "nimbus-$sha.zip"
    $tmp = Join-Path $env:TEMP "nimbus-$sha"
    Invoke-WebRequest -UseBasicParsing -OutFile $zip -Uri "https://codeload.github.com/$Repo/zip/$sha"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive -Force $zip $tmp
    $top = Get-ChildItem $tmp | Select-Object -First 1
    New-Item -ItemType Directory -Force -Path $App | Out-Null
    Copy-Item -Recurse -Force (Join-Path $top.FullName '*') $App
    # What the updater needs: the commit this copy is, and which files it wrote.
    Set-Content -NoNewline -Path (Join-Path $App '.version') -Value $sha
    (Get-ChildItem -Recurse -File $top.FullName | ForEach-Object { $_.FullName.Substring($top.FullName.Length + 1).Replace('\', '/') }) -join "`n" |
        Set-Content -NoNewline -Path (Join-Path $App '.files')
    Remove-Item -Recurse -Force $tmp, $zip

    & (Join-Path $App 'windows\install.ps1') -Launch -NoPause
    if ($LASTEXITCODE -ne 0) { throw "the setup script stopped (code $LASTEXITCODE)" }

} catch {
    Write-Host ''
    Write-Host "!!  Nimbus could not be installed: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host '    Check your internet connection and run the same command again. It is safe to repeat.' -ForegroundColor Red
    Write-Host "    If the setup script got as far as starting, its log is in $env:LOCALAPPDATA\nimbus\install.log" -ForegroundColor Red
    exit 1
}
