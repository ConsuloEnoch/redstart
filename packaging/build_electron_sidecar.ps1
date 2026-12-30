param(
    [Parameter(Mandatory=$true)][string]$Python,
    [string]$VcRuntimeDir = ''
)
$ErrorActionPreference='Stop'
# Forge may run from PowerShell 7 and start Windows PowerShell with an
# inherited module search path. Resolve Authenticode in this host's module.
Import-Module -Name (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -ErrorAction Stop
$Root=Split-Path -Parent $PSScriptRoot
$Out=Join-Path $Root 'web\.sidecar'
$env:NUITKA_CACHE_DIR=Join-Path $PSScriptRoot 'out\nuitka-cache'
$Expected=[IO.Path]::GetFullPath((Join-Path $Root 'web\.sidecar'))
if([IO.Path]::GetFullPath($Out) -ne $Expected -or -not $Expected.StartsWith([IO.Path]::GetFullPath($Root)+[IO.Path]::DirectorySeparatorChar)){throw 'Unsafe sidecar output directory.'}

function Resolve-MicrosoftVcDll([string]$DllName) {
    $candidates = @()
    if ($VcRuntimeDir) {
        $candidates += (Join-Path $VcRuntimeDir $DllName)
    } elseif ($env:SK_VC_RUNTIME_DIR) {
        $candidates += (Join-Path $env:SK_VC_RUNTIME_DIR $DllName)
    }
    foreach ($vsRoot in @('C:\Program Files\Microsoft Visual Studio', 'C:\Program Files (x86)\Microsoft Visual Studio')) {
        if (Test-Path -LiteralPath $vsRoot) {
            $crt = Get-ChildItem -LiteralPath $vsRoot -Filter $DllName -Recurse -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -match '\\x64\\Microsoft\.VC\d+\.CRT\\' } |
                Sort-Object { $_.VersionInfo.FileVersion } -Descending |
                Select-Object -First 1
            if ($crt) { $candidates += $crt.FullName }
        }
    }
    $sysDll = Join-Path $env:SystemRoot "System32\$DllName"
    if (Test-Path -LiteralPath $sysDll) { $candidates += $sysDll }
    foreach ($candidate in $candidates) {
        if (-not (Test-Path -LiteralPath $candidate)) { continue }
        $sig = Get-AuthenticodeSignature -FilePath $candidate
        if ($sig.Status -eq 'Valid' -and $sig.SignerCertificate.Subject -match 'Microsoft Corporation') {
            return $candidate
        }
    }
    throw "Unable to locate a valid Microsoft-signed $DllName. Pass -VcRuntimeDir pointing to official VC++ x64 redistributable DLLs."
}

# Keep incremental SCons output; replace only the two named artifact directories.
foreach($Artifact in @('sidecar','electron_sidecar.dist','model-worker')){
  $Target=[IO.Path]::GetFullPath((Join-Path $Expected $Artifact))
  if(-not $Target.StartsWith($Expected+[IO.Path]::DirectorySeparatorChar)){throw 'Unsafe build artifact path.'}
  if(Test-Path $Target){Remove-Item -LiteralPath $Target -Recurse -Force}
}
New-Item -ItemType Directory -Path $Out -Force | Out-Null
Push-Location $Root
try {
  $Excluded = @(
    'pymupdf.mupdf', 'src.ocr.ppocr',
    'paddle', 'paddleocr', 'paddlex', 'fastembed', 'onnxruntime',
    'PySide6', 'webview', 'pystray', 'clr',
    'pandas', 'scipy', 'matplotlib', 'sympy', 'sklearn',
    'torch', 'tensorflow', 'numba', 'llvmlite', 'tkinter',
    # Exclude dev/optional venv packages not imported by the Electron sidecar.
    'cryptography', 'PIL', 'chardet', 'cffi', '_cffi_backend',
    'pytest', 'coverage', 'build', 'pip_audit', 'cyclonedx_bom',
    'setuptools', 'wheel', 'pip'
  ) -join ','
  & $Python -m nuitka --mode=standalone --lto=no --low-memory --jobs=2 --assume-yes-for-downloads --no-deployment-flag=excluded-module-usage --include-package=migrations --include-data-dir=migrations=migrations --include-package-data=jieba --include-package-data=opencc --include-module=pymupdf._mupdf --nofollow-import-to=$Excluded --output-dir=$Out --output-filename=shiliao-sidecar.exe gui\electron_sidecar.py
  if($LASTEXITCODE -ne 0){throw 'Electron sidecar build failed.'}
  # Keep the huge official SWIG Python wrapper as source to avoid GCC memory exhaustion.
  # Nuitka collects its native extension and DLLs; third-party code is not modified.
  $MuPdfWrapper=& $Python -c "import importlib.util,pathlib; print(pathlib.Path(importlib.util.find_spec('pymupdf').origin).parent/'mupdf.py')"
  $DistDir = Join-Path $Out 'electron_sidecar.dist'
  Copy-Item -LiteralPath $MuPdfWrapper -Destination (Join-Path $DistDir 'pymupdf\mupdf.py')
  # PyMuPDF's abi3 extensions require the stable ABI shim as well as python311.dll.
  # Nuitka can omit the shim. Always source it from the selected base interpreter.
  & $Python -c "import pathlib,shutil,sys; shutil.copyfile(pathlib.Path(sys.base_prefix) / 'python3.dll', sys.argv[1])" (Join-Path $DistDir 'python3.dll')
  if ($LASTEXITCODE -ne 0) { throw 'Failed to bundle python3.dll from the build interpreter.' }
  # Bundle Microsoft-signed VC++ runtime DLLs required by PyMuPDF on clean Windows hosts.
  foreach ($vcDll in @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')) {
    $dest = Join-Path $DistDir $vcDll
    if (-not (Test-Path -LiteralPath $dest)) {
      $srcDll = Resolve-MicrosoftVcDll $vcDll
      Write-Host "Bundling Microsoft-signed $vcDll from $srcDll"
      Copy-Item -LiteralPath $srcDll -Destination $dest -Force
    }
    $runtimeSignature = Get-AuthenticodeSignature -LiteralPath $dest
    if ($runtimeSignature.Status -ne 'Valid' -or $runtimeSignature.SignerCertificate.Subject -notmatch 'Microsoft Corporation') {
      throw "Invalid VC++ runtime signature: $vcDll"
    }
  }
  Move-Item -LiteralPath $DistDir -Destination (Join-Path $Out 'sidecar')
  # Fixed trusted worker source is run by the user's model Python environment.
  # Keep it outside asar; an installed application needs no development checkout.
  $WorkerRoot=Join-Path $Out 'model-worker'
  $SourceRoot=[IO.Path]::GetFullPath((Join-Path $Root 'src'))
  foreach($SourceFile in Get-ChildItem -LiteralPath $SourceRoot -Recurse -File -Filter '*.py'){
    $Relative=$SourceFile.FullName.Substring($SourceRoot.Length+1)
    $WorkerFile=Join-Path (Join-Path $WorkerRoot 'src') $Relative
    New-Item -ItemType Directory -Path (Split-Path -Parent $WorkerFile) -Force | Out-Null
    Copy-Item -LiteralPath $SourceFile.FullName -Destination $WorkerFile
  }
} finally { Pop-Location }
