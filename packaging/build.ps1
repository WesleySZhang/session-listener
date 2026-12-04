<#
.SYNOPSIS
  Builds Session Listener: the self-contained capture helper, the app (PyInstaller, one folder),
  a self-test of the built app, and the installer (Inno Setup).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -NoInstaller -GpuTestHome <data folder>

  Output: packaging\build\installer\SessionListener-Setup-<version>.exe
  One app for every PC: NVIDIA's CUDA libraries aren't bundled; the app downloads them when GPU
  support is requested in Settings. -GpuTestHome also self-tests the built app on the GPU, with
  a data folder where GPU support was downloaded.
  Needs: Python 3.11 (py launcher), .NET 8 SDK, Inno Setup 6 (ISCC.exe) for the installer.
  Uses its own virtual environment (.venv-build), never the development .venv.
#>
param(
    [switch]$NoInstaller,
    [string]$GpuTestHome = "",
    [string]$Python = ""       # a Python 3.11 to build with (default: py -3.11, or python in CI)
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root "packaging\build"
New-Item -ItemType Directory -Force $build | Out-Null

function Invoke-Checked([string]$what, [scriptblock]$cmd) {
    Write-Host "== $what"
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

function Invoke-SelfTest([string]$app, [string]$dataHome, [string]$what) {
    $env:SESSION_LISTENER_HOME = $dataHome
    Write-Host "== $what"
    $p = Start-Process -FilePath (Join-Path $app "SessionListener.exe") -ArgumentList "--selftest" -Wait -PassThru
    Remove-Item Env:SESSION_LISTENER_HOME
    Get-Content (Join-Path $dataHome "selftest.txt") -ErrorAction SilentlyContinue | Write-Host
    if ($p.ExitCode -ne 0) { throw "$what failed (exit $($p.ExitCode))" }
}

# ---- version
$init = Get-Content (Join-Path $root "session_listener\__init__.py") -Raw
if ($init -notmatch '__version__\s*=\s*"([^"]+)"') { throw "No __version__ in session_listener/__init__.py" }
$version = $Matches[1]
Write-Host "Session Listener $version"

# ---- build environment
$venv = Join-Path $root ".venv-build"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    if ($Python) { Invoke-Checked "create build venv" { & $Python -m venv $venv } }
    elseif (Get-Command py -ErrorAction SilentlyContinue) { Invoke-Checked "create build venv" { py -3.11 -m venv $venv } }
    else { Invoke-Checked "create build venv" { python -m venv $venv } }
}
Invoke-Checked "install requirements" {
    & $py -m pip install --disable-pip-version-check -q -r (Join-Path $root "requirements-app.txt") "pyinstaller>=6.6"
}

# ---- capture helper, self-contained (no .NET needed on the user's PC)
$helper = Join-Path $build "helper"
Invoke-Checked "publish capture helper" {
    dotnet publish (Join-Path $root "helper\DiscordAudioCapture") -c Release -r win-x64 --self-contained true `
        -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -o $helper --nologo
}

# ---- icon
Invoke-Checked "app icon" { & $py (Join-Path $root "packaging\make_icon.py") }

# ---- the app
$dist = Join-Path $build "dist"
$env:SL_HELPER = $helper
Invoke-Checked "PyInstaller" {
    & $py -m PyInstaller (Join-Path $root "packaging\session_listener.spec") --noconfirm --clean `
        --distpath $dist --workpath (Join-Path $build "work")
}
$app = Join-Path $dist "SessionListener"

# ---- self-test of the built app (temporary data folder: no real settings or sessions)
$home_ = Join-Path $build "selftest-home"
Remove-Item -Recurse -Force $home_ -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $home_ | Out-Null
Invoke-SelfTest $app $home_ "self-test"
if ($GpuTestHome) { Invoke-SelfTest $app $GpuTestHome "self-test with downloaded GPU support" }

if ($NoInstaller) { Write-Host "Built $app"; return }

# ---- installer
$iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    foreach ($c in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                     "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $c) { $iscc = $c; break }
    }
}
if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) not found - install it, or use -NoInstaller." }
$out = Join-Path $build "installer"
Invoke-Checked "installer" {
    & $iscc /Q "/DMyAppVersion=$version" "/DSourceDir=$app" "/DOutputDir=$out" (Join-Path $root "packaging\installer.iss")
}
Get-ChildItem $out "SessionListener-Setup-$version.exe" | ForEach-Object {
    Write-Host ("Built {0} ({1:N0} MB)" -f $_.FullName, ($_.Length / 1MB))
}
