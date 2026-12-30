param(
    [string]$Python = '',
    [string]$VcRuntimeDir = '',
    [switch]$AllowOlderPythonPatch,
    [switch]$SkipDesignVerify,
    [switch]$IncludeTarXz,
    [switch]$ForceRebuildSidecar
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Python) {
    $Python = Join-Path $Root '.venv\Scripts\python.exe'
}
$Python = (Resolve-Path -LiteralPath $Python).Path

$PyInfo = & $Python -c "import json, ssl, sys, sysconfig; print(json.dumps({'ver': list(sys.version_info[:3]), 'str': '.'.join(map(str, sys.version_info[:3])), 'ssl': ssl.OPENSSL_VERSION, 'platform': sysconfig.get_platform()}))" | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Failed to query Python runtime: $Python" }
if ($PyInfo.ver[0] -ne 3 -or $PyInfo.ver[1] -ne 11 -or $PyInfo.platform -ne 'win-amd64') {
    throw "Release builds require CPython 3.11 x64, got $($PyInfo.str)"
}
$PatchOk = ($PyInfo.ver[2] -ge 11)
if (-not $PatchOk -and -not $AllowOlderPythonPatch) {
    throw "CPython $($PyInfo.str) is below maintenance target 3.11.11+. Upgrade Python or pass -AllowOlderPythonPatch for an internal dev-trial build."
}

function Assert-PortableSource([string]$ExpectedCommit) {
    $current = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $current -ne $ExpectedCommit) { throw 'Build commit changed.' }
    $tracked = git status --porcelain --untracked-files=no
    if ($LASTEXITCODE -ne 0 -or $tracked) { throw 'Commit tracked changes before packaging.' }
    $newInputs = git ls-files --others --exclude-standard -- README.md assets/redstart/redstart-01-perch-orange.png assets/redstart/search-0.6.1.png src gui shiliao_kb migrations web packaging requirements integrations/codex integrations/agent-skill integrations/zotero-bridge/src integrations/zotero-bridge/manifest.json integrations/zotero-bridge/bootstrap.js integrations/zotero-bridge/build_xpi.py
    if ($LASTEXITCODE -ne 0 -or $newInputs) { throw "Untracked build inputs: $newInputs" }
}

Push-Location $Root
try {
    $GitCommit = (git rev-parse HEAD).Trim()
    Assert-PortableSource $GitCommit
    $GitShort = $GitCommit.Substring(0, 8)
    $AppVersion = (& $Python -c "from src.version import __version__; print(__version__)").Trim()
    if ($AllowOlderPythonPatch -and $AppVersion -notmatch 'a[0-9]+$') { throw 'Older Python is only allowed for internal Alpha trials.' }
    $DbSchema = [int](& $Python -c "from pathlib import Path; print(max(int(p.name.split('_',1)[0]) for p in Path('migrations').glob('[0-9][0-9][0-9]_*.sql')))").Trim()
    $ElectronVersion = (Get-Content (Join-Path $Root 'web\package.json') -Raw | ConvertFrom-Json).devDependencies.electron
    $CodexPlugin = Get-Content -LiteralPath (Join-Path $Root 'integrations\codex\plugin.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($CodexPlugin.name -cne 'redstart' -or $CodexPlugin.version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') {
        throw 'Invalid Redstart Codex plugin manifest.'
    }
    $NuitkaVersion = (& $Python -c "import importlib.metadata as m; print(m.version('nuitka'))").Trim()
    $NodeVersion = (node --version).Trim()
    $NpmVersion = (npm --version).Trim()
    $Stamp = Get-Date -Format 'yyyyMMddHHmmss'

    Remove-Item Env:SK_ELECTRON_CHECKPOINT_OUT -ErrorAction SilentlyContinue
    $env:SK_PYTHON = $Python
    $env:ELECTRON_CACHE = Join-Path $Root 'web\.electron-cache'

    # 1. Build reproducible Zotero bridge XPI into staging.
    $ArtifactName = "Redstart-$AppVersion-win32-x64-g$GitShort-$Stamp"
    $ArtifactsRoot = Join-Path $Root 'packaging\out\artifacts'
    $ArtifactDir = Join-Path $ArtifactsRoot $ArtifactName
    New-Item -ItemType Directory -Path $ArtifactsRoot -Force | Out-Null

    # 2. Configure sidecar build (let electron-forge prePackage invoke it once & stamp source.sha256).
    if ($VcRuntimeDir) { $env:SK_VC_RUNTIME_DIR = $VcRuntimeDir }
    $SidecarStamp = Join-Path $Root 'web\.sidecar\source.sha256'
    if ($ForceRebuildSidecar) {
        if (Test-Path -LiteralPath $SidecarStamp) { Remove-Item -LiteralPath $SidecarStamp -Force }
    }

    # 3. Package Electron app (runs design:verify unless caller already ran it on identical source).
    Push-Location (Join-Path $Root 'web')
    try {
        if (-not $SkipDesignVerify) {
            npm run design:verify
            if ($LASTEXITCODE -ne 0) { throw 'design:verify failed.' }
        } else {
            npm run design:strict
            if ($LASTEXITCODE -ne 0) { throw 'design:strict failed.' }
            npm run build
            if ($LASTEXITCODE -ne 0) { throw 'web build failed.' }
        }
        npx electron-forge package
        if ($LASTEXITCODE -ne 0) { throw 'electron-forge package failed.' }
    } finally {
        Pop-Location
    }

    $ForgeOut = Join-Path $Root 'web\out\Redstart-win32-x64'
    $ExeName = 'Redstart.exe'
    $Product = (Get-Item -LiteralPath (Join-Path $ForgeOut $ExeName)).VersionInfo
    if ($Product.OriginalFilename -cne $ExeName -or $Product.ProductName -cnotlike '*Redstart*' -or $Product.FileDescription -cne $Product.ProductName) {
        throw "Unexpected Redstart executable metadata in $ForgeOut"
    }
    Assert-PortableSource $GitCommit
    $SourceHash = (Get-Content -LiteralPath $SidecarStamp -Raw).Trim()
    if ($SourceHash -notmatch '^[0-9a-f]{64}$') { throw 'Missing sidecar source digest.' }
    if ((Test-Path -LiteralPath $ArtifactDir) -or (Test-Path -LiteralPath "$ArtifactDir.zip") -or (Test-Path -LiteralPath "$ArtifactDir.zip.sha256")) { throw "Artifact already exists: $ArtifactName" }
    if ($IncludeTarXz -and ((Test-Path -LiteralPath "$ArtifactDir.tar.xz") -or (Test-Path -LiteralPath "$ArtifactDir.tar.xz.sha256"))) { throw "XZ artifact already exists: $ArtifactName" }
    Copy-Item -LiteralPath $ForgeOut -Destination $ArtifactDir -Recurse

    # 4. Build Zotero bridge XPI directly into artifact directory.
    $ZoteroOut = & $Python (Join-Path $Root 'integrations\zotero-bridge\build_xpi.py') (Join-Path $ArtifactDir 'shiliao-zotero-bridge-tmp.xpi') | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw 'Zotero XPI build failed.' }
    $XpiName = "shiliao-zotero-bridge-$($ZoteroOut.version).xpi"
    Move-Item -LiteralPath (Join-Path $ArtifactDir 'shiliao-zotero-bridge-tmp.xpi') -Destination (Join-Path $ArtifactDir $XpiName) -Force

    # 5. Prepare licenses, SBOM, locales, Codex templates and installer, README and trial notes.
    & $Python (Join-Path $Root 'packaging\verify_distribution.py') prepare $ArtifactDir `
        --app-version $AppVersion --git-commit $GitCommit --electron-version $ElectronVersion --zotero-xpi $XpiName
    if ($LASTEXITCODE -ne 0) { throw 'verify_distribution prepare failed.' }

    # 6. Write build-info.json before running final gate & checksums.
    $SidecarHash = (Get-FileHash -LiteralPath (Join-Path $ArtifactDir 'resources\sidecar\shiliao-sidecar.exe') -Algorithm SHA256).Hash.ToLower()
    $ExeHash = (Get-FileHash -LiteralPath (Join-Path $ArtifactDir $ExeName) -Algorithm SHA256).Hash.ToLower()
    $AsarHash = (Get-FileHash -LiteralPath (Join-Path $ArtifactDir 'resources\app.asar') -Algorithm SHA256).Hash.ToLower()
    $BuildInfo = [ordered]@{
        software_version = $AppVersion
        git_commit = $GitCommit
        git_dirty = $false
        platform = 'win32'
        arch = 'x64'
        built_at = (Get-Date).ToString('o')
        database_schema = $DbSchema
        model_schema = 3
        python_version = $PyInfo.str
        openssl_version = $PyInfo.ssl
        python_patch_gate_passed = $PatchOk
        nuitka_version = $NuitkaVersion
        node_version = $NodeVersion
        npm_version = $NpmVersion
        electron_version = $ElectronVersion
        jieba_data_profile = 'search-v1'
        readme_profile = 'illustrated-v1'
        codex_plugin_profile = 'local-v1'
        codex_plugin_version = $CodexPlugin.version
        sidecar_source_sha256 = $SourceHash
        sidecar_binary_sha256 = $SidecarHash
        renderer_asar_sha256 = $AsarHash
        exe_name = $ExeName
        exe_sha256 = $ExeHash
        zotero_plugin = [ordered]@{
            version = $ZoteroOut.version
            commit = $GitCommit
            sha256 = $ZoteroOut.sha256
            file = $XpiName
        }
    }
    $BuildInfo | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 (Join-Path $ArtifactDir 'build-info.json')

    # 7. Run fail-closed distribution gate & write SHA256SUMS.txt.
    $VerifyArgs = @((Join-Path $Root 'packaging\verify_distribution.py'), 'verify', $ArtifactDir, '--write-checksums')
    if (-not $AllowOlderPythonPatch) { $VerifyArgs += '--require-python-patch' }
    $GateOut = & $Python @VerifyArgs
    Write-Host $GateOut
    if ($LASTEXITCODE -ne 0) { throw 'Distribution release gate FAILED.' }

    # 8. Create portable ZIP + SHA-256 + read-back verification.
    $ZipPath = "$ArtifactDir.zip"
    Assert-PortableSource $GitCommit
    Compress-Archive -Path $ArtifactDir -DestinationPath $ZipPath -CompressionLevel Optimal
    $ZipHash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLower()
    "$ZipHash  $(Split-Path -Leaf $ZipPath)" | Set-Content -Encoding ascii "$ZipPath.sha256"
    $ZipCount = & $Python (Join-Path $Root 'packaging\verify_distribution.py') verify-zip $ArtifactDir
    if ($LASTEXITCODE -ne 0) { throw 'ZIP integrity read-back verification failed.' }
    Write-Host "PORTABLE ZIP READY: $ZipPath ($ZipCount files, SHA-256 $ZipHash)"
    if ($IncludeTarXz) {
        Assert-PortableSource $GitCommit
        & $Python (Join-Path $Root 'packaging\pack_portable_xz.py') $ArtifactDir
        if ($LASTEXITCODE -ne 0) { throw 'Portable tar.xz packing or verification failed.' }
    }
} finally {
    Pop-Location
}
