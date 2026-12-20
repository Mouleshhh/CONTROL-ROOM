$ErrorActionPreference = "Stop"

$Root = "C:\GAMES\CONTROL ROOM"
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
$IconPath = Join-Path $Root "assets\control_room.ico"
$HeroPath = Join-Path $Root "assets\hero\hero_game.png"
$WebDir = Join-Path $Root "src\ui\web"
$IssPath = Join-Path $Root "installer\ControlRoomSetup.iss"

# 1. Verify tests before building release
Write-Host "Running pytest suite..." -ForegroundColor Cyan
& $Python -m pytest -v
if ($LASTEXITCODE -ne 0) {
    Write-Error "Tests failed; aborting build."
    exit $LASTEXITCODE
}

if (-not (Test-Path $IconPath)) {
    Write-Host "Generating app icon..." -ForegroundColor Yellow
    & $Python (Join-Path $Root "scripts\generate_icon.py")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if (-not (Test-Path $HeroPath)) {
    Write-Host "Generating placeholder hero artwork..." -ForegroundColor Yellow
    & $Python (Join-Path $Root "scripts\generate_hero_art.py")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

New-Item -ItemType Directory -Force -Path (Join-Path $Root "assets\fonts") | Out-Null

# Stop any non-elevated running instance; fallback to dist_v3 if elevated instance holds a lock
Get-Process ControlRoom -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400

$DistBase = Join-Path $Root "dist"
$AppName = "ControlRoom"
if (Test-Path (Join-Path $DistBase "ControlRoom\_internal")) {
    try {
        Remove-Item (Join-Path $DistBase "ControlRoom") -Recurse -Force -ErrorAction Stop
    } catch {
        Write-Host "Note: existing dist\ControlRoom is locked by a running elevated instance; building into dist_v3\ControlRoom..." -ForegroundColor Yellow
        $DistBase = Join-Path $Root "dist_v3"
    }
}
$DistDir = Join-Path $DistBase $AppName
$ExePath = Join-Path $DistDir "$AppName.exe"

# 2. Build public v1.0.0 EXE (requireAdministrator manifest, NO unsigned kernel drivers bundled)
Write-Host "Building ControlRoom.exe v1.0.0 (--uac-admin, --noconsole, zero kernel drivers)..." -ForegroundColor Cyan
& $PyInstaller `
    --noconsole `
    --onedir `
    --noconfirm `
    --clean `
    --uac-admin `
    --paths "$Root" `
    --distpath "$DistBase" `
    --name "$AppName" `
    --icon "$IconPath" `
    --add-data "$Root\assets;assets" `
    --add-data "$WebDir;src/ui/web" `
    --collect-all webview `
    --collect-all pythonnet `
    --collect-all clr_loader `
    --hidden-import pystray._win32 `
    --hidden-import winotify `
    --hidden-import pynvml `
    --hidden-import webview.platforms.edgechromium `
    (Join-Path $Root "src\main.py")

if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller build failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}

if (-not (Test-Path $ExePath)) {
    Write-Error "Expected executable not found: $ExePath"
    exit 1
}

# 3. Create/refresh Desktop shortcut pointing to the built EXE
$Desktop = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $Desktop "CONTROL ROOM.lnk"

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $ExePath
$Shortcut.WorkingDirectory = $DistDir
$Shortcut.IconLocation = "$IconPath,0"
$Shortcut.Description = "CONTROL ROOM v1.0.0 - Lightweight Multi-Brand Laptop Utility"
$Shortcut.Save()

# 4. Optionally compile Inno Setup installer if ISCC.exe is installed
$Iscc = $null
$IsccCmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
if ($IsccCmd) {
    $Iscc = $IsccCmd.Source
} else {
    foreach ($candidate in @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
        "C:\Program Files\Inno Setup 7\ISCC.exe"
    )) {
        if (Test-Path $candidate) { $Iscc = $candidate; break }
    }
}

if ($Iscc -and (Test-Path $IssPath)) {
    Write-Host "Compiling installer with Inno Setup: $Iscc" -ForegroundColor Cyan
    & $Iscc $IssPath
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Inno Setup compilation failed with exit code $LASTEXITCODE"
    } else {
        Write-Host "Installer: $(Join-Path $Root 'Output\CONTROL-ROOM-Setup-1.0.0.exe')" -ForegroundColor Green
    }
} else {
    Write-Host "Inno Setup (ISCC.exe) not installed; skipping setup compiler. Script ready at: $IssPath" -ForegroundColor DarkGray
}

Write-Host "Build complete!" -ForegroundColor Green
Write-Host "EXE      : $ExePath"
Write-Host "Shortcut : $ShortcutPath"
