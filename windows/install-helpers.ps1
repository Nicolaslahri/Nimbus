# Helpers for install.ps1, kept in their own file so tests can dot-source them without running an install.
# Nothing here runs by itself.

# True when $Path is a junction or a symbolic link (a reparse point). Works on a dangling one too: Test-Path says "no"
# for a junction whose target is gone, Get-Item -Force still sees the link itself.
function Test-IsLink([string]$Path) {
    $i = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    return [bool]($i -and ($i.Attributes -band [IO.FileAttributes]::ReparsePoint))
}

# Remove ONE junction or symlink without touching what it points at. Remove-Item -Recurse on a junction can walk into
# the target on Windows PowerShell 5.1; Directory.Delete(path, $false) only ever removes the link.
function Remove-LinkOnly([string]$Path) {
    if (-not (Test-IsLink $Path)) { return $false }
    try { [IO.Directory]::Delete($Path, $false) } catch { }
    if (Test-IsLink $Path) { try { [IO.File]::Delete($Path) } catch { } }                    # a file symlink
    if (Test-IsLink $Path) { & cmd.exe /c rmdir "`"$Path`"" 2>&1 | Out-Null }               # last resort, links only
    return -not (Test-IsLink $Path)
}

# uv keeps minor-version links (python\cpython-3.12-windows-x86_64-none -> the real 3.12.x folder) directly inside its
# install dir. When one is stale uv cannot create the venv ("os error 448": the target is untrusted, or it is gone) and
# every later run fails the same way. Dead links (target missing) always go; -All also removes the ones that still
# resolve (after a failure with 448), uv makes them again on the next install. Returns the names it removed.
function Clear-PythonLinks([string]$Dir, [switch]$All) {
    $removed = @()
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return $removed }
    foreach ($c in @(Get-ChildItem -LiteralPath $Dir -Force -ErrorAction SilentlyContinue)) {
        if (-not ($c.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $dead = -not ([IO.Directory]::Exists($c.FullName) -or [IO.File]::Exists($c.FullName))
        if (($dead -or $All) -and (Remove-LinkOnly $c.FullName)) { $removed += $c.Name }
    }
    return $removed
}

# Delete a folder tree for uninstall: links directly inside it go first (as links), then the rest.
function Remove-TreeSafe([string]$Path) {
    if (Test-IsLink $Path) { [void](Remove-LinkOnly $Path); return }
    if (-not (Test-Path -LiteralPath $Path)) { return }
    [void](Clear-PythonLinks $Path -All)
    Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
}

# The old administrator sign-in task ("Nimbus", made by an -Elevated install). Removing it needs admin rights:
# try as the user, and only when it is still there and the run is interactive ask Windows for permission once.
# Returns $true when no such task is left.
function Remove-OldTask([string]$TaskName, [bool]$Interactive) {
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { return $true }
    try { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop } catch { }
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { return $true }
    if ($Interactive) {
        try {
            $qn = $TaskName.Replace("'", "''")
            Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', "schtasks /Delete /TN '$qn' /F" | Out-Null
        } catch { }
    }
    return -not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)
}
