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
# UTF-8 without a byte-order mark, whatever the Windows PowerShell version: the updater (Python) reads these files.
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $App '.version'), $sha, $utf8)
$files = (Get-ChildItem -Recurse -File $top.FullName | ForEach-Object { $_.FullName.Substring($top.FullName.Length + 1).Replace('\', '/') }) -join "`n"
[IO.File]::WriteAllText((Join-Path $App '.files'), $files, $utf8)
Remove-Item -Recurse -Force $tmp, $zip

# Run the installer in its own PowerShell with the policy bypassed: a default Windows 10/11 account has the policy
# "Restricted", which refuses to run any .ps1 file (`irm | iex` is not a file, so this script itself got through).
$self = (Get-Process -Id $PID).Path
& $self -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'windows\install.ps1') -Launch
# No `exit` here: under `irm | iex` it would close the user's own PowerShell window.
if ($LASTEXITCODE -ne 0) { throw "Setting up Nimbus failed (code $LASTEXITCODE); see $env:LOCALAPPDATA\nimbus\install.log" }
