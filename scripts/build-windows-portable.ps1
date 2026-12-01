param(
    [string]$Version = "0.1.0",
    [switch]$SkipDownload,
    [switch]$SkipBrowserInstall,
    [switch]$NoZip
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$AppSource = Join-Path $RepoRoot "social-auto-upload-main"
$Frontend = Join-Path $AppSource "sau_frontend"
$CacheDir = Join-Path $RepoRoot "release-cache"
$WorkRoot = Join-Path $RepoRoot "release-work"
$ReleaseRoot = Join-Path $RepoRoot "release"
$PackageName = "YunCe-Windows-Portable-$Version"
$Stage = Join-Path $WorkRoot $PackageName
$AppStage = Join-Path $Stage "app"
$RuntimeStage = Join-Path $Stage "runtime"
$PythonStage = Join-Path $RuntimeStage "python"
$BrowserStage = Join-Path $RuntimeStage "browsers"
$PythonZip = Join-Path $CacheDir "python-3.12.8-embed-amd64.zip"
$GetPip = Join-Path $CacheDir "get-pip.py"

New-Item -ItemType Directory -Force -Path $CacheDir, $WorkRoot, $ReleaseRoot | Out-Null
if (Test-Path $Stage) {
    $resolvedWork = (Resolve-Path $WorkRoot).Path
    $resolvedStage = (Resolve-Path $Stage).Path
    if (-not $resolvedStage.StartsWith($resolvedWork, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove staging directory outside release-work: $resolvedStage"
    }
    Remove-Item -LiteralPath $resolvedStage -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $AppStage, $PythonStage, $BrowserStage | Out-Null

Write-Host "[1/7] Building the current Vue frontend"
Push-Location $Frontend
try {
    if (-not (Test-Path "node_modules")) {
        npm ci
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
    }
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
}
finally {
    Pop-Location
}

Write-Host "[2/7] Copying application sources"
$excludeDirs = @(
    "db", "cookies", "cookiesFile", "videoFile", "logs", "tests", "__pycache__",
    ".pytest_cache", ".ruff_cache", "node_modules", "dist", "tools\out",
    ".github", "docs", "media", "skills", "static", "sau_frontend", "dm_media", "videos"
)
$robocopyArgs = @($AppSource, $AppStage, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
foreach ($dir in $excludeDirs) { $robocopyArgs += @("/XD", $dir) }
$robocopyArgs += @("/XF", ".env", "conf.py", "*.db", "*.db-wal", "*.db-shm", "*.log")
robocopy @robocopyArgs | Out-Host
if ($LASTEXITCODE -ge 8) { throw "Copy application failed with exit code $LASTEXITCODE" }

Copy-Item -Path (Join-Path $Frontend "dist\*") -Destination $AppStage -Recurse -Force
Copy-Item -LiteralPath (Join-Path $AppSource "conf.example.py") -Destination (Join-Path $AppStage "conf.py") -Force
foreach ($name in @("demo_seed.py", "sau_backend.py", "requirements-portable.txt")) {
    if (-not (Test-Path (Join-Path $AppStage $name))) { throw "Missing packaged file: $name" }
}
foreach ($dir in @("db", "cookiesFile", "videoFile", "logs")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $AppStage $dir) | Out-Null
}

Write-Host "[3/7] Preparing embedded Python 3.12.8"
if (-not $SkipDownload) {
    if (-not (Test-Path $PythonZip)) {
        Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip" -OutFile $PythonZip
    }
    if (-not (Test-Path $GetPip)) {
        Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $GetPip
    }
}
if (-not (Test-Path $PythonZip)) { throw "Embedded Python archive is missing: $PythonZip" }
if (-not (Test-Path $GetPip)) { throw "get-pip.py is missing: $GetPip" }
Expand-Archive -LiteralPath $PythonZip -DestinationPath $PythonStage -Force
$pth = Get-ChildItem -LiteralPath $PythonStage -Filter "python*._pth" | Select-Object -First 1
if (-not $pth) { throw "python*._pth not found in embedded Python" }
$pthLines = Get-Content -LiteralPath $pth.FullName
$pthLines = $pthLines | ForEach-Object {
    if ($_ -match '^#\s*import site\s*$') { 'import site' } else { $_ }
}
$pthLines += "..\..\app"
Set-Content -LiteralPath $pth.FullName -Value $pthLines -Encoding ascii

Write-Host "[4/7] Installing pinned runtime dependencies"
& (Join-Path $PythonStage "python.exe") $GetPip --no-warn-script-location
if ($LASTEXITCODE -ne 0) { throw "get-pip failed" }
& (Join-Path $PythonStage "python.exe") -m pip install --no-warn-script-location -r (Join-Path $AppStage "requirements-portable.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "[5/7] Installing bundled browser engines"
if (-not $SkipBrowserInstall) {
    $localBrowserCache = Join-Path $env:LOCALAPPDATA "ms-playwright"
    foreach ($browserDir in @(
        "chromium-1248", "chromium_headless_shell-1248", "ffmpeg-1013", "winldd-1007"
    )) {
        $sourceDir = Join-Path $localBrowserCache $browserDir
        if (Test-Path $sourceDir) {
            Copy-Item -LiteralPath $sourceDir -Destination $BrowserStage -Recurse -Force
        }
    }
    $oldBrowserPath = $env:PLAYWRIGHT_BROWSERS_PATH
    $env:PLAYWRIGHT_BROWSERS_PATH = $BrowserStage
    try {
        & (Join-Path $PythonStage "python.exe") -m patchright install chromium
        if ($LASTEXITCODE -ne 0) { throw "patchright browser install failed" }
        & (Join-Path $PythonStage "python.exe") -m playwright install chromium
        if ($LASTEXITCODE -ne 0) { throw "playwright browser verification failed" }
    }
    finally {
        $env:PLAYWRIGHT_BROWSERS_PATH = $oldBrowserPath
    }
}

Write-Host "[6/7] Seeding and smoke-testing the demo"
$env:YUNCE_DEMO_MODE = "1"
$env:PLAYWRIGHT_BROWSERS_PATH = $BrowserStage
Push-Location $AppStage
try {
    & (Join-Path $PythonStage "python.exe") demo_seed.py --reset
    if ($LASTEXITCODE -ne 0) { throw "Demo seed failed" }
    & (Join-Path $PythonStage "python.exe") -c "import flask, waitress, patchright, playwright, cv2, cryptography; print('runtime imports ok')"
    if ($LASTEXITCODE -ne 0) { throw "Runtime import check failed" }
}
finally {
    Pop-Location
}

$launcher = @'
@echo off
setlocal
cd /d "%~dp0"
set "YUNCE_DEMO_MODE=1"
set "YUNCE_HOST=127.0.0.1"
set "YUNCE_PORT=5409"
set "PLAYWRIGHT_BROWSERS_PATH=%CD%\runtime\browsers"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
title YunCe 0.1.0 - local workbench
echo Starting YunCe. The browser will open when the backend is ready.
runtime\python\python.exe app\demo_seed.py
if errorlevel 1 goto :error
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:5409'"
runtime\python\python.exe app\sau_backend.py
goto :eof
:error
echo.
echo YunCe failed to initialize. See the message above and the app\logs directory.
pause
'@
Set-Content -LiteralPath (Join-Path $Stage "start.bat") -Value ($launcher.Trim() + "`r`n") -Encoding ascii

$readme = @'
YunCe Windows Portable

1. Double-click start.bat
2. Wait for http://127.0.0.1:5409 to open
3. The bundled inbox and lead examples are already available

No Python, Node.js or npm installation is required.
The package contains Python 3.12 and Chromium browser engines.
Double-click start.bat again after closing the console to restart.

Demo data is stored locally. When a real platform account is connected, the
real account takes precedence over the sample conversations.

Known boundary: real publishing, QR login and DM sending must be checked with
your own platform account. Platform pages and risk-control rules can change.
'@
Set-Content -LiteralPath (Join-Path $Stage "README-Windows.txt") -Value $readme -Encoding utf8
Set-Content -LiteralPath (Join-Path $Stage "VERSION.txt") -Value "YunCe $Version" -Encoding ascii

Write-Host "[7/7] Creating release archive"
if (-not $NoZip) {
    $zipPath = Join-Path $ReleaseRoot "$PackageName.zip"
    if (Test-Path $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -LiteralPath $Stage -DestinationPath $zipPath -CompressionLevel Optimal
    $hash = Get-FileHash -LiteralPath $zipPath -Algorithm SHA256
    $hashLine = "$($hash.Hash.ToLowerInvariant())  $(Split-Path $zipPath -Leaf)"
    Set-Content -LiteralPath "$zipPath.sha256" -Value $hashLine -Encoding ascii
    Get-Item $zipPath, "$zipPath.sha256" | Select-Object FullName, Length, LastWriteTime
}
Write-Host "Package staging complete: $Stage"
