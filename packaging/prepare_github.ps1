$ErrorActionPreference = "Stop"

# $PSScriptRoot is `<project>/packaging`; the .bat entry point lives at project root.
$Root = [System.IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd(
    [System.IO.Path]::DirectorySeparatorChar,
    [System.IO.Path]::AltDirectorySeparatorChar)
$FolderName = Split-Path -Leaf $Root
$ExportRoot = Join-Path $Root "export"
$Output = Join-Path $ExportRoot $FolderName

if (Test-Path -LiteralPath $Output) {
    throw "Output already exists; choose/remove it explicitly: $Output"
}

Write-Host "Preparing GitHub copy..."
Write-Host "Source: $Root"
Write-Host "Output: $Output"

New-Item -ItemType Directory -Force -Path $Output | Out-Null

$Directories = @("app", "assets", "tests", "packaging", "licenses")
foreach ($Directory in $Directories) {
    $Source = Join-Path $Root $Directory
    if (-not (Test-Path -LiteralPath $Source)) { continue }
    $Destination = Join-Path $Output $Directory
    Copy-Item -LiteralPath $Source -Destination $Destination -Recurse -Force

    # Do not export bytecode caches, temporary files, or generated sounds.
    Get-ChildItem -LiteralPath $Destination -Recurse -Directory -Filter "__pycache__" -Force -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem -LiteralPath $Destination -Recurse -File -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in @(".pyc", ".pyo", ".tmp", ".temp") } |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

$Files = @(
    ".gitignore",
    ".env.example",
    "README.md",
    "LICENSE",
    "LICENSE.md",
    "THIRD_PARTY_NOTICES.md",
    "pyproject.toml",
    "requirements.txt",
    "requirements.lock.txt",
    "main.py",
    "setup.bat",
    "start.bat",
    "build.bat",
    "build_shared.bat",
    "prepare_github.bat"
)
foreach ($File in $Files) {
    $Source = Join-Path $Root $File
    if (Test-Path -LiteralPath $Source) {
        Copy-Item -LiteralPath $Source -Destination (Join-Path $Output $File) -Force
    }
}

Write-Host "Ready: $Output"
Write-Host "Next:"
Write-Host "  cd `"$Output`""
Write-Host "  git init"
Write-Host "  git add ."
Write-Host "  git commit -m `"Koala News`""
