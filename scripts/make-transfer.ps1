<#
.SYNOPSIS
    Build a clean ShowWatch transfer zip excluding secrets, user config, data, caches, and dumps.
.DESCRIPTION
    Packages source code, tests, scripts, and safe launcher/project files into a zip archive
    while strictly excluding .env, config.yaml, data/, .venv/, caches, logs, dumps, and QR images.
#>
[CmdletBinding()]
param(
    [string]$OutZip = (Join-Path (Split-Path -Parent $PSScriptRoot) "showwatch-clean.zip"),
    [string]$SourceRoot = (Split-Path -Parent $PSScriptRoot)
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$rootPath = (Resolve-Path -LiteralPath $SourceRoot).Path.TrimEnd('\', '/')
$outDir = Split-Path -Parent $OutZip
if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}
if (Test-Path -LiteralPath $OutZip) {
    Remove-Item -LiteralPath $OutZip -Force
}

$excludedTopFiles = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
@(
    ".env",
    "config.yaml",
    "showwatch_transfer.zip",
    "showwatch-clean.zip"
) | ForEach-Object { [void]$excludedTopFiles.Add($_) }

$excludedDirs = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
@(
    ".git",
    ".venv",
    "venv",
    "data",
    "logs",
    "dumps",
    "scratch",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache"
) | ForEach-Object { [void]$excludedDirs.Add($_) }

$excludedExts = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
@(".pyc", ".pyo", ".zip", ".log", ".jsonl", ".db", ".sqlite", ".sqlite3") | ForEach-Object { [void]$excludedExts.Add($_) }

function Test-ShouldInclude {
    param([string]$FullPath, [string]$RelPath)

    $parts = $RelPath -split '[\\/]'
    if ($parts.Length -eq 1 -and $excludedTopFiles.Contains($parts[0])) {
        return $false
    }
    if ($parts[0] -like ".env*") {
        return $false
    }
    foreach ($seg in $parts[0..($parts.Length - 2)]) {
        if ($excludedDirs.Contains($seg) -or $seg -like "*.egg-info") {
            return $false
        }
    }
    $leaf = $parts[-1]
    if ($leaf -like "*upi_qr*.png" -or $leaf -like "*-summary_*.png") {
        return $false
    }
    $ext = [System.IO.Path]::GetExtension($leaf)
    if ($ext -and $excludedExts.Contains($ext)) {
        return $false
    }
    return $true
}

$filesToPack = [System.Collections.Generic.List[hashtable]]::new()
Get-ChildItem -LiteralPath $rootPath -Recurse -File -Force | ForEach-Object {
    $rel = $_.FullName.Substring($rootPath.Length + 1)
    if (Test-ShouldInclude -FullPath $_.FullName -RelPath $rel) {
        $filesToPack.Add(@{
            FullPath = $_.FullName
            RelPath  = ($rel -replace '\\', '/')
        })
    }
}

$filesToPack = [System.Collections.Generic.List[hashtable]]($filesToPack | Sort-Object { $_["RelPath"] })

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$zip = [System.IO.Compression.ZipFile]::Open($OutZip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($entry in $filesToPack) {
        $arcName = "showwatch/" + $entry.RelPath
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $entry.FullPath, $arcName, [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
    }
} finally {
    $zip.Dispose()
}

Write-Output "Created clean transfer archive: $OutZip ($($filesToPack.Count) files)"
Write-Output "--- Manifest ---"
foreach ($entry in $filesToPack) {
    Write-Output ("showwatch/" + $entry.RelPath)
}
