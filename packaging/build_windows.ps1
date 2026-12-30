param(
    [Parameter(Mandatory=$true)][string]$Python,
    [ValidateSet('core','cpu','cuda126')][string]$Profile = 'core'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $PSScriptRoot '.build-venv'
$Out = Join-Path $PSScriptRoot "out\$Profile"
$env:NUITKA_CACHE_DIR = Join-Path $PSScriptRoot 'out\nuitka-cache'

$version = & $Python -c "import sys; assert sys.version_info[:2] == (3,11), sys.version; print(sys.version)"
if ($LASTEXITCODE -ne 0) { throw 'Release builds require CPython 3.11 x64.' }
if ((& $Python -c "import sys; print(sys.executable)") -like '*WindowsApps*') {
    throw 'Microsoft Store Python is not supported for release builds.'
}

if (Test-Path $Venv) { Remove-Item -LiteralPath $Venv -Recurse -Force }
& $Python -m venv $Venv
$Py = Join-Path $Venv 'Scripts\python.exe'
& $Py -m pip install --upgrade pip
& $Py -m pip install -r (Join-Path $Root 'requirements\core-win-py311.txt')
& $Py -m pip install -e "$Root[dev]" nuitka
if ($Profile -eq 'cpu') {
    & $Py -m pip install -r (Join-Path $Root 'requirements\ocr-cpu-win-py311.txt')
} elseif ($Profile -eq 'cuda126') {
    & $Py -m pip install -r (Join-Path $Root 'requirements\ocr-cuda126-win-py311.txt')
}

Push-Location $Root
try {
    & $Py -m pytest -q
    & $Py -m pip_audit
    & $Py -m build
    New-Item -ItemType Directory -Path $Out -Force | Out-Null
    if ($Profile -eq 'core') {
        $Prereqs = Join-Path $PSScriptRoot 'out\prereqs'
        New-Item -ItemType Directory -Path $Prereqs -Force | Out-Null
        $VcRedist = Join-Path $Prereqs 'vc_redist.x64.exe'
        if (-not (Test-Path $VcRedist)) {
            Invoke-WebRequest -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile $VcRedist -UseBasicParsing
        }
        $signature = Get-AuthenticodeSignature -FilePath $VcRedist
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Microsoft') {
            throw 'VC++ Redistributable signature verification failed.'
        }
        & (Join-Path $Venv 'Scripts\pyside6-deploy.exe') -c pysidedeploy.spec --force
        $GuiDir = Join-Path $Out 'ShiliaoKB.dist'
        if (-not (Test-Path $GuiDir)) { throw "pyside6-deploy output missing: $GuiDir" }
        $GuiExe = Join-Path $GuiDir 'app.exe'
        if (Test-Path $GuiExe) { Rename-Item -LiteralPath $GuiExe -NewName 'ShiliaoKB.exe' }
        & $Py -m nuitka --onefile --assume-yes-for-downloads --output-dir=$GuiDir --output-filename=sk.exe shiliao_kb\cli.py
    } else {
        & $Py -m nuitka --onefile --assume-yes-for-downloads --output-dir=$Out --output-filename=ocr-worker.exe shiliao_kb\ocr_worker.py
    }
    & (Join-Path $Venv 'Scripts\cyclonedx-py.exe') environment --output-file (Join-Path $Out 'sbom.cdx.json')
    Get-ChildItem $Out -Recurse -File | Get-FileHash -Algorithm SHA256 |
        ForEach-Object { "$($_.Hash)  $($_.Path.Substring($Out.Length + 1))" } |
        Set-Content -Encoding ascii (Join-Path $Out 'SHA256SUMS.txt')
} finally {
    Pop-Location
}

Write-Host "Build complete: $Out (Python $version)"

