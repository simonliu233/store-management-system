param(
    [switch]$SkipCompose,
    [string]$Python = 'python',
    [int]$Port = 8010
)
$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    if (-not $SkipCompose) {
        & $Python -m scripts.init_demo
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        docker compose up -d --build --wait
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        docker compose run --rm migrate python -m scripts.seed_demo
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    & $Python -m scripts.demo_verify --port $Port
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
