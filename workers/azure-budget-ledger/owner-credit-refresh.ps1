# Investedia Azure ledger: refresh the credit snapshot (owner, every 48 hours while no billing feed exists).
# Run from this folder:  powershell -ExecutionPolicy Bypass -File .\owner-credit-refresh.ps1
# Asks for the ledger ADMIN token (hidden) and the current Azure credit balance in EUR from the portal.
# Sends nothing else. The Worker keeps the EUR 5 reserve, the USD 5.50 cap and every per-batch ceiling.
$ErrorActionPreference = 'Stop'
$Ledger = 'https://investedia-azure-budget-ledger.adonaykabeya10.workers.dev'

$version = Invoke-RestMethod -Uri "$Ledger/version"
if (-not $version.upper_bound_settlement) { Write-Host 'STOP: the new ledger is not deployed yet (run wrangler deploy first).' -ForegroundColor Red; exit 1 }

$secure = Read-Host 'Ledger admin token' -AsSecureString
$token  = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
$H = @{ Authorization = "Bearer $token" }
$balance = Read-Host 'Azure credit balance in EUR, as shown in the portal (e.g. 53.87)'
$eur = [decimal]::Parse($balance.Replace(',', '.'), [Globalization.CultureInfo]::InvariantCulture)
if ($eur -lt 5 -or $eur -gt 1000) { Write-Host 'STOP: balance must be between 5 and 1000 EUR.' -ForegroundColor Red; exit 1 }

$expires = (Get-Date).ToUniversalTime().AddHours(47).ToString('yyyy-MM-ddTHH:mm:ssZ')
$body = @{ balance_microeur = [int64][math]::Floor($eur * 1000000); max_eur_per_usd_micros = 1000000; expires_at = $expires;
           evidence = "Owner $(Get-Date -Format yyyy-MM-dd): Azure credit EUR $eur (portal)" } | ConvertTo-Json -Compress
# A batch in flight blocks the refresh for about 90 seconds; retry for up to 10 minutes.
for ($i = 1; $i -le 20; $i++) {
  try {
    Invoke-RestMethod -Method Post -Uri "$Ledger/admin/credit" -Headers $H -ContentType 'application/json' -Body $body | Out-Null
    Write-Host "Credit snapshot set: EUR $eur, valid until $expires" -ForegroundColor Green
    break
  } catch {
    $msg = $_.ErrorDetails.Message
    if ($msg -match 'another_run_is_unreconciled' -and $i -lt 20) { Write-Host "A batch is running; retrying in 30 s ($i/20)"; Start-Sleep 30; continue }
    Write-Host "STOP: $msg" -ForegroundColor Red; exit 1
  }
}
$s = Invoke-RestMethod -Uri "$Ledger/admin/status" -Headers $H
Write-Host ("Available above the EUR 5 reserve: EUR {0:N2}; settled at upper bound: {1}; paused: {2}" -f ($s.available_above_reserve_microeur / 1e6), $s.upper_bound_settled, $s.automation_paused)
