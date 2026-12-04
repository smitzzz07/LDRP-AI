$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host "=== LDRP RAG Automatic Setup ===" -ForegroundColor Cyan

# Python
if (Get-Command python -ErrorAction SilentlyContinue) {
    $python = "python"
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $python = "py"
} else {
    Write-Host "Python not found. Install Python 3.10-3.12 first." -ForegroundColor Red
    exit 1
}

Write-Host "Python:" -ForegroundColor Yellow
& $python --version

# Virtual environment
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating .venv..." -ForegroundColor Yellow
    & $python -m venv .venv
}

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host "Upgrading pip..." -ForegroundColor Yellow
& $venvPython -m pip install --upgrade pip

# Python dependencies
if (Test-Path "requirements.txt") {
    Write-Host "Installing root Python dependencies..." -ForegroundColor Yellow
    & $venvPython -m pip install -r requirements.txt
}

if (Test-Path "rag\requirements.txt") {
    Write-Host "Installing RAG Python dependencies..." -ForegroundColor Yellow
    & $venvPython -m pip install -r rag\requirements.txt
}

# Node / npm
$nodeDir = Join-Path $PSScriptRoot "node\node-v24.21.0-win-x64"

if (-not (Get-Command node -ErrorAction SilentlyContinue) -and (Test-Path "$nodeDir\node.exe")) {
    $env:Path = "$nodeDir;$env:Path"
}

if (Get-Command node -ErrorAction SilentlyContinue) {
    Write-Host "Node:" -ForegroundColor Yellow
    node --version

    $npm = $null
    if (Get-Command npm.cmd -ErrorAction SilentlyContinue) {
        $npm = "npm.cmd"
    } elseif (Get-Command npm -ErrorAction SilentlyContinue) {
        $npm = "npm"
    }

    if ($npm -and (Test-Path "frontend\package.json")) {
        Write-Host "Installing frontend dependencies..." -ForegroundColor Yellow
        Push-Location frontend
        & $npm install
        Pop-Location
    }
} else {
    Write-Host "Node.js not found. Python setup is complete, but frontend npm packages were not installed." -ForegroundColor Yellow
}

# .env template
if (-not (Test-Path ".env")) {
@"
GEMINI_API_KEY=

# Future LLM fallback keys
# GROQ_API_KEY=
# OPENROUTER_API_KEY=
"@ | Set-Content ".env" -Encoding UTF8
    Write-Host ".env template created. Add your API key." -ForegroundColor Green
} else {
    Write-Host ".env already exists; leaving it unchanged." -ForegroundColor Green
}

Write-Host ""
Write-Host "=== SETUP COMPLETE ===" -ForegroundColor Green
Write-Host ""
Write-Host "Backend:"
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  python -m uvicorn rag.api:app --reload"
Write-Host ""
Write-Host "Frontend (new terminal):"
Write-Host "  cd frontend"
Write-Host "  npm run dev"
Write-Host ""
