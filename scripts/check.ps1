# Full verification for AlphaScout: lint, types, unit + integration tests, build, stack, e2e.
# Usage (from repo root):  powershell -ExecutionPolicy Bypass -File scripts\check.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Step($name, [scriptblock]$block) {
    Write-Host "`n=== $name ===" -ForegroundColor Cyan
    & $block
    if ($LASTEXITCODE -ne 0) { Write-Host "FAILED: $name" -ForegroundColor Red; exit $LASTEXITCODE }
}

Push-Location $root
try {
    Step "postgres up" { docker compose up -d --wait postgres }

    Push-Location backend
    Step "ruff lint" { python -m uv run ruff check . }
    Step "ruff format" { python -m uv run ruff format --check . }
    Step "mypy --strict" { python -m uv run mypy }
    Step "pytest (unit + integration)" { python -m uv run pytest -q }
    Pop-Location

    Push-Location frontend
    Step "frontend typecheck + build" { npm run build }
    Pop-Location

    Step "compose stack up" { docker compose up -d --build --wait }
    Step "api health" {
        $r = Invoke-RestMethod http://127.0.0.1:8000/health
        if ($r.status -ne "ok") { throw "health not ok: $($r | ConvertTo-Json)" }
        $global:LASTEXITCODE = 0
    }

    Step "proxy survives api container recreation" {
        docker compose up -d --force-recreate --wait api
        $r = Invoke-RestMethod http://127.0.0.1:8080/api/status -TimeoutSec 10
        if ($r.mode -ne "PAPER") { throw "frontend proxy did not reach the recreated api" }
        $global:LASTEXITCODE = 0
    }

    Push-Location frontend
    Step "playwright e2e" { npx playwright test }
    Pop-Location

    Write-Host "`nALL CHECKS PASSED" -ForegroundColor Green
}
finally {
    Set-Location $root
}
