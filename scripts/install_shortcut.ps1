<#
.SYNOPSIS
  Creates a "Session Listener" shortcut in the Start Menu (and optionally on the Desktop).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1 -Desktop
  powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1 -Icon C:\path\icon.ico
#>
param(
    [switch]$Desktop,
    [string]$Icon = ""
)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$launcher = Join-Path $root "SessionListener.pyw"
if (-not (Test-Path $pythonw)) { throw "Not found: $pythonw - run scripts\setup.ps1 first." }
if (-not (Test-Path $launcher)) { throw "Not found: $launcher" }

$targets = @(Join-Path ([Environment]::GetFolderPath("Programs")) "Session Listener.lnk")
if ($Desktop) { $targets += Join-Path ([Environment]::GetFolderPath("Desktop")) "Session Listener.lnk" }

$shell = New-Object -ComObject WScript.Shell
foreach ($path in $targets) {
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = "`"$launcher`""
    $lnk.WorkingDirectory = $root
    $lnk.Description = "Record and transcribe Discord voice sessions"
    if ($Icon -and (Test-Path $Icon)) { $lnk.IconLocation = (Resolve-Path $Icon).Path }
    $lnk.Save()
    Write-Host "Created $path"
}
