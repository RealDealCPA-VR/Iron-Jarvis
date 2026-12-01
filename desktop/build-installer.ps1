<#
.SYNOPSIS
    Build the SELF-CONTAINED Iron Jarvis Windows installer (NSIS .exe).

.DESCRIPTION
    End-to-end pipeline (the installed app needs NO Python / uv / Node / pnpm):
      1. Freeze the daemon (PyInstaller)        -> packaging/dist/ironjarvis/
      2. Build the dashboard (Next standalone)  -> dashboard/.next/standalone/
      3. Stage .next/static (+ public) INTO the standalone bundle (Next won't)
      3c. Build the browser add-on              -> extensions/chrome/dist/
      4. electron-builder                       -> desktop/release/*.exe

    Stage 3c is NOT a CI-only convenience. extensions/chrome/dist is gitignored,
    extraResources bundles that folder as resources/browser-addon, and the Browser
    page tells the user to load it unpacked -- so a build that skipped 3c would
    produce a LOCAL installer whose add-on folder has no service worker in it.
    afterPack.js refuses such a bundle rather than shipping it.

    Run from anywhere:
        pnpm run dist:full       (from desktop/)
        powershell -ExecutionPolicy Bypass -File desktop\build-installer.ps1

.PARAMETER SkipDaemon
    Reuse an existing packaging/dist/ironjarvis build (skip PyInstaller).
.PARAMETER SkipDashboard
    Reuse an existing dashboard/.next/standalone build (skip pnpm build).
.PARAMETER Publish
    Publish the installer to GitHub Releases (CI only; needs GH_TOKEN). Off by
    default -- a local build never publishes anything.
#>
[CmdletBinding()]
param([switch]$SkipDaemon, [switch]$SkipDashboard, [switch]$Publish)

$ErrorActionPreference = "Stop"

# Run a native command (pnpm/electron-builder) WITHOUT letting its stderr abort
# the script -- Windows PowerShell wraps native stderr in a terminating
# NativeCommandError under EAP=Stop. We relax EAP for the call and check the
# real exit code.
function Invoke-Native {
    param([Parameter(Mandatory)][string]$What, [Parameter(Mandatory)][scriptblock]$Cmd)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Cmd 2>&1 | ForEach-Object { Write-Host $_ } }
    finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit $LASTEXITCODE)" }
}

$Desktop   = $PSScriptRoot
$Root      = Split-Path -Parent $Desktop
$Dashboard = Join-Path $Root "dashboard"
$Packaging = Join-Path $Root "packaging"

# 0) Single-source version -------------------------------------------------
# electron-updater compares the app version from desktop/package.json against
# the GitHub release; if it drifts from pyproject/the daemon, the update channel
# silently no-ops. Stamp package.json from the pushed tag (CI) or pyproject, and
# on a publish REFUSE a tag that doesn't match pyproject.
Write-Host "==> [0/4] Syncing version..." -ForegroundColor Cyan
$PyProject = Join-Path $Root "pyproject.toml"
$pyVer = (Select-String -Path $PyProject -Pattern '^version\s*=\s*"([^"]+)"' |
    Select-Object -First 1).Matches.Groups[1].Value
# Only a TAG ref names a version -- on a branch push GITHUB_REF_NAME is the
# branch itself ("master"), which must never be mistaken for a version.
$tag = if ($env:GITHUB_REF_TYPE -eq "tag") { $env:GITHUB_REF_NAME } else { $null }
if ($tag -and $tag -match '^v?(.+)$') { $ver = $Matches[1] } else { $ver = $pyVer }
if ($Publish -and $ver -ne $pyVer) {
    throw "version mismatch: release tag '$ver' != pyproject '$pyVer' -- tag must match pyproject.toml."
}
$PkgJson = Join-Path $Desktop "package.json"
$pkgText = Get-Content $PkgJson -Raw
$pkgText = $pkgText -replace '("version":\s*")[^"]+(")', "`${1}$ver`${2}"
# Write WITHOUT a BOM: Windows PowerShell 5.1 Set-Content -Encoding utf8
# prepends EF BB BF, which corrupts package.json for strict JSON parsers (and the
# version-drift test). UTF8Encoding($false) = no BOM.
[IO.File]::WriteAllText($PkgJson, $pkgText, (New-Object Text.UTF8Encoding($false)))
Write-Host "    desktop/package.json version = $ver (pyproject $pyVer)" -ForegroundColor Green

# 1) Freeze the daemon -----------------------------------------------------
if (-not $SkipDaemon) {
    Write-Host "==> [1/4] Freezing the daemon (PyInstaller)..." -ForegroundColor Cyan
    & (Join-Path $Packaging "build_daemon.ps1")
}
$DaemonExe = Join-Path $Packaging "dist\ironjarvis\ironjarvis.exe"
if (-not (Test-Path $DaemonExe)) { throw "daemon exe missing: $DaemonExe (run without -SkipDaemon)" }

# 2) Build the dashboard (standalone) --------------------------------------
if (-not $SkipDashboard) {
    Write-Host "==> [2/4] Building the dashboard (Next standalone)..." -ForegroundColor Cyan
    Push-Location $Dashboard
    try {
        Invoke-Native "pnpm install (dashboard)" { pnpm install }
        Invoke-Native "pnpm build (dashboard)" { pnpm build }
    } finally { Pop-Location }
}
$Standalone = Join-Path $Dashboard ".next\standalone"
if (-not (Test-Path (Join-Path $Standalone "server.js"))) {
    throw "standalone server.js missing (run without -SkipDashboard)"
}

# 3) Stage static + public into the standalone bundle ----------------------
Write-Host "==> [3/4] Staging static assets into the standalone bundle..." -ForegroundColor Cyan
$StaticSrc = Join-Path $Dashboard ".next\static"
$StaticDst = Join-Path $Standalone ".next\static"
if (Test-Path $StaticDst) { Remove-Item -Recurse -Force $StaticDst }
New-Item -ItemType Directory -Force -Path (Split-Path $StaticDst) | Out-Null
Copy-Item -Recurse -Force $StaticSrc $StaticDst
$PublicSrc = Join-Path $Dashboard "public"
if (Test-Path $PublicSrc) { Copy-Item -Recurse -Force $PublicSrc (Join-Path $Standalone "public") }

# 3b) Fetch the OFFLINE voice model (Vosk) so extraResources can bundle it. It's
# ~40MB (too large for git), downloaded once and cached under desktop/resources.
$VoskDir = Join-Path $Desktop "resources\vosk-model"
if (Test-Path (Join-Path $VoskDir "am")) {
    Write-Host "==> [3b] Offline voice model already present ($VoskDir)" -ForegroundColor Green
} else {
    Write-Host "==> [3b] Downloading the offline voice model (Vosk, ~40MB)..." -ForegroundColor Cyan
    $VoskUrl = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
    $ResDir = Join-Path $Desktop "resources"
    New-Item -ItemType Directory -Force -Path $ResDir | Out-Null
    $Zip = Join-Path $ResDir "vosk-model.zip"
    Invoke-WebRequest -Uri $VoskUrl -OutFile $Zip
    $Tmp = Join-Path $ResDir "_vosk_unzip"
    if (Test-Path $Tmp) { Remove-Item -Recurse -Force $Tmp }
    Expand-Archive -Path $Zip -DestinationPath $Tmp -Force
    $Extracted = Get-ChildItem -Directory $Tmp | Select-Object -First 1
    if (Test-Path $VoskDir) { Remove-Item -Recurse -Force $VoskDir }
    Move-Item $Extracted.FullName $VoskDir
    Remove-Item -Recurse -Force $Tmp
    Remove-Item -Force $Zip
    if (-not (Test-Path (Join-Path $VoskDir "am"))) { throw "vosk model download failed: $VoskDir" }
    Write-Host "    voice model ready at $VoskDir" -ForegroundColor Green
}

# 3b2) Next leaps 16-b: the search model that comes with Iron Jarvis (~23 MB),
# from its publisher's release at one pinned revision, every file's SHA-256
# checked before it is kept (scripts/fetch_meaning_model.py; a folder that
# already matches is checked and kept, nothing downloaded). Unconditional: a
# build without it would ship an app with no offline search model.
Write-Host "==> [3b2] The search model that comes with Iron Jarvis..." -ForegroundColor Cyan
$MeaningPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $MeaningPython)) { $MeaningPython = "python" }
$MeaningDir = Join-Path $Desktop "resources\meaning-model"
$MeaningScript = Join-Path $Root "scripts\fetch_meaning_model.py"
Invoke-Native "the search model's fetch" { & $MeaningPython $MeaningScript $MeaningDir }
if (-not (Test-Path (Join-Path $MeaningDir "model.onnx"))) { throw "the search model is missing: $MeaningDir" }

# 3c) Build the browser add-on --------------------------------------------
# One entry point (scripts/build.mjs) verifies the pinned extension id,
# typechecks, bundles, and then re-reads manifest.json to confirm every file it
# names actually landed in dist/. Unconditional and un-skippable on purpose: a
# stale dist/ is indistinguishable from a fresh one to electron-builder, and the
# only symptom of a missing bundle is a Chrome error that names no file.
Write-Host "==> [3c] Building the browser add-on (extensions/chrome)..." -ForegroundColor Cyan
$Addon = Join-Path $Root "extensions\chrome"
Push-Location $Addon
try {
    Invoke-Native "pnpm install (browser add-on)" { pnpm install }
    Invoke-Native "browser add-on build" { node scripts/build.mjs }
} finally { Pop-Location }
$AddonWorker = Join-Path $Addon "dist\background.js"
if (-not (Test-Path $AddonWorker)) { throw "browser add-on bundle missing: $AddonWorker" }
Write-Host "    add-on ready at $Addon (bundled as resources\browser-addon)" -ForegroundColor Green

# 4) Package the installer -------------------------------------------------
Write-Host "==> [4/4] Packaging the installer (electron-builder)..." -ForegroundColor Cyan
Push-Location $Desktop
try {
    Invoke-Native "pnpm install (desktop)" { pnpm install }
    # SIGNING (docs/SIGNING.md). All six values present -> a signed build
    # through builder-signed.js. None present -> the unsigned build, as before.
    # Only SOME present is a mistake and stops here: it must never quietly ship
    # an unsigned installer from a setup that was meant to sign.
    $SignNames = @("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET",
                   "IJ_SIGN_ENDPOINT", "IJ_SIGN_ACCOUNT", "IJ_SIGN_PROFILE")
    $SignMissing = @($SignNames | Where-Object { -not "$([Environment]::GetEnvironmentVariable($_))".Trim() })
    $ConfigArgs = @()
    if ($SignMissing.Count -eq 0) {
        Write-Host "    signing: ON (Microsoft Artifact Signing)" -ForegroundColor Green
        $ConfigArgs = @("--config", "builder-signed.js")
    } elseif ($SignMissing.Count -lt $SignNames.Count) {
        throw "signing is half set up; missing: $($SignMissing -join ', '). Add them, or remove all six for an unsigned build."
    } else {
        Write-Host "    signing: off (no signing values set) - the installer will be unsigned" -ForegroundColor Yellow
    }
    try {
        if ($Publish) {
            Invoke-Native "electron-builder (publish)" { pnpm exec electron-builder --win --publish always @ConfigArgs }
        } else {
            # NEVER publish without -Publish (v1.370.3): electron-builder's own
            # default publishes on CI when a tag is pushed and GH_TOKEN is set,
            # and the release workflow now builds the installer WHILE the tests
            # run — only its publish job, after every test passed, may upload.
            Invoke-Native "electron-builder" { pnpm exec electron-builder --win --publish never @ConfigArgs }
        }
    } catch {
        if ("$_" -match "symbolic link" -or "$_" -match "winCodeSign") {
            Write-Host ""
            Write-Host "electron-builder could not unpack its winCodeSign cache because this" -ForegroundColor Yellow
            Write-Host "Windows session lacks the symlink-creation privilege (the cache contains" -ForegroundColor Yellow
            Write-Host "macOS symlinks). Fix it ONE of these ways, then re-run:" -ForegroundColor Yellow
            Write-Host "  1. Settings > Privacy & security > For developers > Developer Mode = On" -ForegroundColor Yellow
            Write-Host "  2. Run this script from an ELEVATED (Administrator) PowerShell" -ForegroundColor Yellow
            Write-Host "  3. Let CI build it: 'git tag vX.Y.Z; git push --tags' -> .github/workflows/release.yml" -ForegroundColor Yellow
            Write-Host "(The frozen daemon + standalone dashboard already built fine; only the" -ForegroundColor Yellow
            Write-Host " final installer-packaging step needs this privilege.)" -ForegroundColor Yellow
        }
        throw
    }
} finally { Pop-Location }

Write-Host "`n==> DONE. Installer(s) in desktop\release\:" -ForegroundColor Green
Get-ChildItem (Join-Path $Desktop "release") -Filter *.exe -ErrorAction SilentlyContinue |
    ForEach-Object { Write-Host ("    {0}  ({1:N1} MB)" -f $_.Name, ($_.Length / 1MB)) }
