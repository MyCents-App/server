<#
.SYNOPSIS
    Loads server/db/seed/products.csv into Supabase from your own machine.

.DESCRIPTION
    Posts the 5,184 rows to the project's PostgREST endpoint in batches.
    Run this from YOUR PowerShell — not from any sandbox — because it needs
    real internet access to <project-ref>.supabase.co.

    Uses the service_role key, which bypasses RLS. The key is read from the
    environment or prompted for; it is never written to disk and never
    printed.

.EXAMPLE
    cd C:\Users\OakkarMin\Desktop\MyCents\server\db
    .\load_products.ps1

.EXAMPLE
    # non-interactive
    $env:SUPABASE_SERVICE_ROLE_KEY = "eyJ..."
    .\load_products.ps1 -Truncate
#>

[CmdletBinding()]
param(
    [string] $ProjectRef = "kgbsuqzdgnzeiptvgfwe",
    [string] $CsvPath    = "$PSScriptRoot\seed\products.csv",
    [int]    $BatchSize  = 500,
    [switch] $Truncate
)

$ErrorActionPreference = "Stop"

# --- key ---------------------------------------------------------------
$key = $env:SUPABASE_SERVICE_ROLE_KEY
if (-not $key) {
    Write-Host "Supabase dashboard -> Settings -> API -> service_role key" -ForegroundColor Cyan
    $secure = Read-Host "Paste service_role key" -AsSecureString
    $key = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
if (-not $key) { throw "No service_role key supplied." }

$base    = "https://$ProjectRef.supabase.co/rest/v1"
$headers = @{
    "apikey"        = $key
    "Authorization" = "Bearer $key"
    "Content-Type"  = "application/json; charset=utf-8"
    "Prefer"        = "return=minimal"
}

if (-not (Test-Path $CsvPath)) { throw "CSV not found: $CsvPath" }

# --- read --------------------------------------------------------------
Write-Host "Reading $CsvPath ..." -ForegroundColor Cyan
$rows = Import-Csv -Path $CsvPath -Encoding UTF8
Write-Host ("  {0} rows" -f $rows.Count)
if ($rows.Count -ne 5184) {
    Write-Warning "Expected 5184 rows, found $($rows.Count). Continuing anyway."
}

# --- optional truncate --------------------------------------------------
if ($Truncate) {
    Write-Host "Clearing existing products ..." -ForegroundColor Yellow
    # PostgREST needs a filter on DELETE; this one matches every row.
    Invoke-RestMethod -Method Delete -Uri "$base/products?id=not.is.null" `
        -Headers $headers | Out-Null
}

# --- convert + post -----------------------------------------------------
function ConvertTo-Payload($r) {
    # Empty CSV cells become SQL NULL, not empty strings. price_thb must be a
    # JSON number, not a string, or Postgres rejects the numeric cast.
    $price = $null
    if ($r.price_thb -and $r.price_thb.Trim() -ne "") { $price = [double]$r.price_thb }
    $o = [ordered]@{
        name        = $r.name
        name_alt    = if ($r.name_alt)    { $r.name_alt }    else { $null }
        brand       = if ($r.brand)       { $r.brand }       else { $null }
        category    = $r.category
        subcategory = if ($r.subcategory) { $r.subcategory } else { $null }
        price_thb   = $price
        source      = $r.source
        product_ref = if ($r.product_ref) { $r.product_ref } else { $null }
        url         = if ($r.url)         { $r.url }         else { $null }
    }
    return $o
}

$total = $rows.Count
$sent  = 0
$sw    = [Diagnostics.Stopwatch]::StartNew()

for ($i = 0; $i -lt $total; $i += $BatchSize) {
    $end   = [Math]::Min($i + $BatchSize, $total) - 1
    $batch = @($rows[$i..$end] | ForEach-Object { ConvertTo-Payload $_ })

    $json  = $batch | ConvertTo-Json -Depth 4 -Compress
    # Force UTF-8 bytes: Windows PowerShell 5.1 otherwise mangles Thai text.
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)

    try {
        Invoke-RestMethod -Method Post -Uri "$base/products" `
            -Headers $headers -Body $bytes | Out-Null
    } catch {
        Write-Host ""
        Write-Error ("Batch starting at row {0} failed: {1}" -f ($i + 1), $_.Exception.Message)
        if ($_.ErrorDetails.Message) { Write-Host $_.ErrorDetails.Message -ForegroundColor Red }
        throw
    }

    $sent += $batch.Count
    Write-Progress -Activity "Uploading products" -Status "$sent / $total" `
        -PercentComplete (100.0 * $sent / $total)
}

$sw.Stop()
Write-Progress -Activity "Uploading products" -Completed
Write-Host ("Uploaded {0} rows in {1:N1}s" -f $sent, $sw.Elapsed.TotalSeconds) -ForegroundColor Green

# --- verify -------------------------------------------------------------
$countHeaders = $headers.Clone()
$countHeaders["Prefer"] = "count=exact"
$resp  = Invoke-WebRequest -Method Head -Uri "$base/products?select=id" `
            -Headers $countHeaders -UseBasicParsing
$range = $resp.Headers["Content-Range"]
$count = ($range -split "/")[-1]
Write-Host "Server reports $count rows in products (expected 5184)." -ForegroundColor Cyan
Write-Host ""
Write-Host "Next: run server/db/verify_install.sql in the Supabase SQL Editor." -ForegroundColor Cyan
