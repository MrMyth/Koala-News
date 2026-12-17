$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$OutputDirectory = Join-Path $Root "dist\KoalaNewsShared"
$OutputExe = Join-Path $OutputDirectory "Koala News.exe"
$Source = Join-Path $PSScriptRoot "SharedLauncher.cs"

if (-not (Test-Path -LiteralPath (Join-Path $Root ".venv\Scripts\python.exe"))) {
    Write-Warning "No .venv was found. Run setup.bat first, or set KOALA_VENV at runtime."
}

if (Test-Path -LiteralPath $OutputDirectory) {
    Get-ChildItem -LiteralPath $OutputDirectory -File -Filter "Koala News.exe" -ErrorAction SilentlyContinue |
        Remove-Item -Force
}
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

Add-Type -TypeDefinition (Get-Content -Raw -Encoding UTF8 -LiteralPath $Source) `
    -OutputAssembly $OutputExe `
    -OutputType WindowsApplication

foreach ($Notice in @("LICENSE", "THIRD_PARTY_NOTICES.md")) {
    $NoticeSource = Join-Path $Root $Notice
    if (Test-Path -LiteralPath $NoticeSource) {
        Copy-Item -LiteralPath $NoticeSource -Destination (Join-Path $OutputDirectory $Notice) -Force
    }
}
$LicensesSource = Join-Path $Root "licenses"
if (Test-Path -LiteralPath $LicensesSource) {
    $LicensesOutput = Join-Path $OutputDirectory "licenses"
    New-Item -ItemType Directory -Force -Path $LicensesOutput | Out-Null
    Copy-Item -Path (Join-Path $LicensesSource "*") -Destination $LicensesOutput -Recurse -Force
}

$Size = (Get-Item -LiteralPath $OutputExe).Length
Write-Host "Built small shared-library launcher: $OutputExe"
Write-Host "Launcher size: $Size bytes"
Write-Host "Set KOALA_HOME if the EXE is moved away from the source folder."
Write-Host "Set KOALA_VENV to use a shared virtual environment, or KOALA_PYTHON for an explicit pythonw.exe."
