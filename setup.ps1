Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  ShowWatch Portable Setup" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

# 1. Locate Python 3.11+
$pyCmd = $null
$pyArgsPrefix = @()

$candidates = @(
    @{ Cmd = "py"; Prefix = @("-3.12") },
    @{ Cmd = "py"; Prefix = @("-3.11") },
    @{ Cmd = "py"; Prefix = @("-3") },
    @{ Cmd = "python"; Prefix = @() }
)

foreach ($c in $candidates) {
    if (Get-Command $c.Cmd -ErrorAction SilentlyContinue) {
        try {
            & $c.Cmd @($c.Prefix) -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" *> $null
            if ($LASTEXITCODE -eq 0) {
                $pyCmd = $c.Cmd
                $pyArgsPrefix = $c.Prefix
                break
            }
        } catch {
            # Try next candidate
        }
    }
}

if (-not $pyCmd) {
    Write-Host "[ERROR] Python 3.11 or newer was not found on PATH." -ForegroundColor Red
    Write-Host "Please install Python 3.11+ from https://www.python.org/downloads/ (check 'Add python.exe to PATH') and re-run setup."
    exit 1
}

$pyVersion = & $pyCmd @($pyArgsPrefix) --version
Write-Host "[1/5] Found $pyVersion" -ForegroundColor Green

# 2. Create .venv if needed
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "[2/5] Creating virtual environment (.venv)..." -ForegroundColor Yellow
    & $pyCmd @($pyArgsPrefix) -m venv (Join-Path $PSScriptRoot ".venv")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        Write-Host "[ERROR] Failed to create .venv." -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[2/5] Virtual environment (.venv) already exists." -ForegroundColor Green
}

# 3. Install dependencies via python.exe -m pip (avoids .venv\Scripts\pip.exe App Control blocks)
Write-Host "[3/5] Upgrading pip and installing ShowWatch..." -ForegroundColor Yellow
& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $venvPython -m pip install -e .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 4. Install Playwright Chromium
Write-Host "[4/5] Installing Playwright Chromium browser..." -ForegroundColor Yellow
& $venvPython -m playwright install chromium
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 5. Verify configuration and directories (never reads or prints .env secrets)
Write-Host "[5/5] Verifying ShowWatch setup and configuration..." -ForegroundColor Yellow
& $venvPython -c "from showwatch import paths; from showwatch.config import load_config; paths.ensure_dirs(); cfg = load_config(paths.ROOT / 'config.yaml'); print(f'OK: {cfg.movie.name} | {cfg.dates} | {cfg.seats.count} seats')"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$envStatus = if (Test-Path -LiteralPath (Join-Path $PSScriptRoot ".env")) { "Present" } else { "Missing" }
Write-Host ".env status: $envStatus"

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Setup complete!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "Next steps:"
Write-Host "  1. Stop ShowWatch on your old laptop before starting here (run one laptop at a time)."
Write-Host "  2. Double-click dashboard.bat and open http://127.0.0.1:8080"
Write-Host "  3. Optional: run login.bat once to sign in to BookMyShow in the browser profile."
Write-Host "  4. For 24/7 laptop operation: Windows Power Options -> 'Choose what closing the lid does' -> 'When plugged in: Do nothing'."
Write-Host ""
