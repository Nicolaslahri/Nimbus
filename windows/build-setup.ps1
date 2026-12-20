<#
.SYNOPSIS
  Builds dist\Nimbus-Setup.exe with Inno Setup and stamps the version into it.
.DESCRIPTION
  The version is the full commit (the updater compares it with GitHub's, so .version must be the 40-character sha).
  Where it comes from, first match wins: -Version, $env:NIMBUS_VERSION, `git rev-parse HEAD`, the first line of the
  VERSION file at the repo root. If none of them gives one the build stops, unless -AllowDev (then it says "dev").
  CI (.github/workflows/windows.yml) passes github.sha through -Version.
.PARAMETER Version   The commit or version to stamp.
.PARAMETER Branch    The branch to stamp (winfix-r6: the updater only moves to newer commits of this branch). Default: $env:NIMBUS_BRANCH,
              then `git rev-parse --abbrev-ref HEAD`, then main.
.PARAMETER Iscc      Path of ISCC.exe (default: Inno Setup 6 under Program Files, then PATH).
.PARAMETER AllowDev  Build with the version "dev" when none can be found.
#>
[CmdletBinding()]
param([string]$Version = '', [string]$Branch = '', [string]$Iscc = '', [switch]$AllowDev)
$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here

function Get-NimbusVersion([string]$Explicit, [string]$RepoRoot) {
    if ($Explicit.Trim()) { return $Explicit.Trim() }
    if ($env:NIMBUS_VERSION -and $env:NIMBUS_VERSION.Trim()) { return $env:NIMBUS_VERSION.Trim() }
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $sha = (& git -C $RepoRoot rev-parse HEAD 2>$null)
        if ($LASTEXITCODE -eq 0 -and $sha -and ([string]$sha).Trim() -match '^[0-9a-f]{40}$') { return ([string]$sha).Trim() }
    }
    $vf = Join-Path $RepoRoot 'VERSION'
    if (Test-Path $vf) {
        $v = (Get-Content -LiteralPath $vf -TotalCount 1)
        if ($v -and ([string]$v).Trim()) { return ([string]$v).Trim() }
    }
    return ''
}

$ver = Get-NimbusVersion $Version $Repo
if (-not $ver) {
    if ($AllowDev) { $ver = 'dev' }
    else { throw 'No version to stamp: pass -Version <sha>, set NIMBUS_VERSION, build from a git checkout, or add a VERSION file. (-AllowDev builds "dev".)' }
}
# winfix-r6: the branch this build belongs to. A test build from integ/final must never "update" to main.
if (-not $Branch.Trim() -and $env:NIMBUS_BRANCH) { $Branch = $env:NIMBUS_BRANCH }
if (-not $Branch.Trim() -and (Get-Command git -ErrorAction SilentlyContinue)) {
    # The branch on GitHub this checkout tracks (a local "final" tracking origin/integ/final is integ/final): the
    # updater asks GitHub for that name, and a local-only name makes it fail with 422.
    $u = (& git -C $Repo rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null)
    if ($LASTEXITCODE -eq 0 -and $u -and ([string]$u).Trim() -match '^[^/]+/(.+)$') { $Branch = $Matches[1] }
    else {
        $b = (& git -C $Repo rev-parse --abbrev-ref HEAD 2>$null)
        if ($LASTEXITCODE -eq 0 -and $b -and ([string]$b).Trim() -ne 'HEAD') {
            $b = ([string]$b).Trim()
            & git -C $Repo ls-remote --exit-code --heads origin $b *> $null
            if ($LASTEXITCODE -eq 0) { $Branch = $b }
            else { Write-Warning "Branch '$b' is not on origin; stamping 'main'. Pass -Branch to choose." }
        }
    }
}
if (-not $Branch.Trim()) { $Branch = 'main' }
$Branch = $Branch.Trim() -replace '^refs/heads/', ''
if ($Branch -notmatch '^[A-Za-z0-9_./-]{1,100}$' -or $Branch.Contains('..') -or $Branch.StartsWith('-')) { throw "Refusing a branch name with odd characters: $Branch" }
if ($ver -notmatch '^[0-9A-Za-z._+-]{1,64}$') { throw "Refusing a version with odd characters: $ver" }

if (-not $Iscc) {
    $cands = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")
    $Iscc = $cands | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $Iscc) { $c = Get-Command ISCC.exe -ErrorAction SilentlyContinue; if ($c) { $Iscc = $c.Source } }
}
if (-not $Iscc -or -not (Test-Path $Iscc)) { throw 'ISCC.exe (Inno Setup 6) not found: install it, or pass -Iscc <path>.' }

Write-Host "==> Building Nimbus-Setup.exe, version $ver, branch $Branch"
& $Iscc "/DNimbusVersion=$ver" "/DNimbusBranch=$Branch" (Join-Path $Here 'nimbus.iss')
if ($LASTEXITCODE -ne 0) { throw "ISCC failed (exit code $LASTEXITCODE)" }
$out = Join-Path $Repo 'dist\Nimbus-Setup.exe'
if (-not (Test-Path $out)) { throw "ISCC finished but $out is missing" }
Get-Item $out
exit 0
