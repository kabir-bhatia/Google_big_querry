# =============================================================================
# deploy_views.ps1 — deploy and validate the analytical views in BigQuery
# =============================================================================
# Usage:
#   powershell -File deploy_views.ps1              # deploy + validate
#   powershell -File deploy_views.ps1 -DryRun      # syntax + cost check only
#   powershell -File deploy_views.ps1 -SkipValidate
#
# THREE WINDOWS-SPECIFIC LANDMINES THIS SCRIPT EXISTS TO AVOID
#   1. The bq CLI must run from PowerShell/cmd. Under Git Bash the bundled
#      launcher fails with "python3.12: command not found".
#   2. Passing SQL as a command-line ARGUMENT is broken twice over: bq.cmd
#      strips double quotes (so "purchase" silently becomes an identifier and
#      the query fails with 'Unrecognized name: purchase'), and any file over
#      ~8 KB trips "The command line is too long." SQL therefore goes in via
#      stdin redirection.
#   3. BigQuery rejects a UTF-8 BOM with
#      'Syntax error: Illegal input character "\357" at [1:1]'.
#      Files are normalised to BOM-less UTF-8 before being sent.
# =============================================================================

param(
    [switch]$DryRun,
    [switch]$SkipValidate
)

$ErrorActionPreference = "Stop"
$sqlDir  = Join-Path $PSScriptRoot "sql"
$dataset = "claude-code-kabir-6035:thelook_analytics"

$views = @(
    "01_vw_session_funnel.sql",
    "02_vw_supply_chain_ops.sql",
    "03_vw_customer_rfm_ltv.sql"
)

function Invoke-BqFile {
    param([string]$Path, [string]$Format = "none")

    # Normalise to BOM-less UTF-8 in place (see landmine 3).
    $text = [System.IO.File]::ReadAllText($Path)
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding($false)))

    $extra = ""
    if ($DryRun) { $extra = "--dry_run " }
    cmd /c "bq query --use_legacy_sql=false $extra--format=$Format < `"$Path`""
    return $LASTEXITCODE
}

Write-Host "=== Deploying views to $dataset ==="
foreach ($v in $views) {
    $path = Join-Path $sqlDir $v
    if (-not (Test-Path $path)) { Write-Host "  SKIP (missing): $v"; continue }

    Write-Host "  -> $v"
    $code = Invoke-BqFile -Path $path
    if ($code -ne 0) {
        Write-Host "  FAILED: $v (exit $code)"
        exit 1
    }
}

if ($DryRun) { Write-Host "Dry run complete — nothing was deployed."; exit 0 }

if (-not $SkipValidate) {
    Write-Host ""
    Write-Host "=== Validation suite ==="
    $vPath = Join-Path $sqlDir "04_validation_queries.sql"
    Invoke-BqFile -Path $vPath -Format "csv" | Out-Null
    $out = cmd /c "bq query --use_legacy_sql=false --format=csv --max_rows=50 < `"$vPath`""
    $out | Write-Host
    if ($out -match '\*\*\* FAIL \*\*\*') {
        Write-Host ""
        Write-Host "VALIDATION FAILED — see rows marked *** FAIL *** above."
        exit 1
    }
    Write-Host ""
    Write-Host "All validation checks passed."
}

Write-Host ""
& bq ls --format=pretty $dataset
