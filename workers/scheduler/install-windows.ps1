<#
  Investedia news scheduler: Windows fallback installer (observe-only).

  USE THIS ONLY IF the GitHub workflow "Deploy news scheduler" (.github/workflows/scheduler-deploy.yml)
  fails with a Cloudflare permission error (for example "Authentication error [code: 10000]") because the
  CLOUDFLARE_API_TOKEN saved in GitHub cannot create a new Worker or its Durable Object.
  This script does the same thing from your own PC, signed in to Cloudflare in your browser.

  What it does:
    1. git pull of main in this repository checkout
    2. npx wrangler@4.159.0 login              (opens your browser; sign in to the Cloudflare account that owns investedia.com)
    3. deploy switched OFF                      (creates the Worker "investedia-scheduler" and its Durable Object)
    4. asks you for each secret and stores it   (typed/pasted at a hidden prompt; never shown, never saved to disk or history)
    5. deploy in OBSERVE mode                   (SCHEDULER_ENABLED=true, DISPATCH_ENABLED=false: it decides and alerts, it starts nothing)
  It never turns on DISPATCH_ENABLED ("live"), and it never changes GitHub repository variables.
  The committed wrangler.toml is not edited: the mode is passed with --var at deploy time.

  Needs: Git and Node.js 20 or newer (https://nodejs.org, LTS). Run in PowerShell from anywhere inside the
  investedia-backend checkout:
      powershell -ExecutionPolicy Bypass -File workers\scheduler\install-windows.ps1
  To switch it off again later (rollback):
      powershell -ExecutionPolicy Bypass -File workers\scheduler\install-windows.ps1 -Off
#>
param([switch]$Off)

$ErrorActionPreference = 'Stop'
$Wrangler = 'wrangler@4.159.0'
$env:WRANGLER_SEND_METRICS = 'false'

function Step($text) { Write-Host ''; Write-Host "==> $text" -ForegroundColor Cyan }
function Run-Wrangler([string[]]$WranglerArgs) {
  & npx --yes $Wrangler @WranglerArgs
  if ($LASTEXITCODE -ne 0) { throw "wrangler $($WranglerArgs -join ' ') failed (exit $LASTEXITCODE)." }
}

# Stores one Worker secret. The value is read with a hidden prompt and piped to wrangler's stdin;
# it is never printed, never put on a command line and never written to a file.
function Put-Secret([string]$Name, [string]$Explain, [bool]$Required) {
  Write-Host ''
  Write-Host "$Name - $Explain"
  if (-not $Required) { Write-Host '(optional: press Enter to skip and leave it unchanged)' -ForegroundColor DarkGray }
  $secure = Read-Host -AsSecureString -Prompt "Paste $Name"
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    if ([string]::IsNullOrWhiteSpace($plain)) {
      if ($Required) { throw "$Name is required." }
      Write-Host "$Name skipped."; return
    }
    $plain.Trim() | & npx --yes $Wrangler secret put $Name | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Storing $Name failed (exit $LASTEXITCODE)." }
    Write-Host "$Name stored." -ForegroundColor Green
  } finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    Remove-Variable plain -ErrorAction SilentlyContinue
  }
}

foreach ($tool in 'git', 'node', 'npx') {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed. Install Git and Node.js LTS, then run again." }
}

# Work from workers\scheduler no matter where the script was started.
$repo = (& git -C $PSScriptRoot rev-parse --show-toplevel).Trim()
Set-Location $repo

Step 'Updating the checkout to the latest main'
& git checkout main; if ($LASTEXITCODE -ne 0) { throw 'git checkout main failed (commit or stash local changes first).' }
& git pull --ff-only origin main; if ($LASTEXITCODE -ne 0) { throw 'git pull failed.' }
Set-Location (Join-Path $repo 'workers\scheduler')

Step 'Signing in to Cloudflare (a browser window opens; approve it, then come back here)'
Run-Wrangler @('login')
Run-Wrangler @('whoami')

Step 'Deploying switched off (creates the Worker and its Durable Object on the first run)'
Run-Wrangler @('deploy', '--var', 'SCHEDULER_ENABLED:false', '--var', 'DISPATCH_ENABLED:false')

if ($Off) {
  Write-Host ''
  Write-Host 'Done: the scheduler is switched OFF. GitHub''s own news timers were never changed.' -ForegroundColor Green
  exit 0
}

Step 'Storing secrets (nothing you paste is shown)'
Put-Secret 'GITHUB_DISPATCH_TOKEN' 'the fine-grained GitHub token (investedia-backend only, Actions: Read and write).' $true
Put-Secret 'STATUS_TOKEN' 'a long random string of your choice; enables the protected /status page.' $false
Put-Secret 'BREVO_API_KEY' 'the Brevo API key the live Worker already uses (needed for alert e-mails).' $false
Put-Secret 'BREVO_SENDER_EMAIL' 'a sender address already verified in Brevo.' $false
Put-Secret 'ALERT_EMAIL_TO' 'where alert e-mails go. Leave empty for no e-mail (alerts stay in the Worker log).' $false

Step 'Deploying in OBSERVE mode (reads and alerts, starts nothing)'
Run-Wrangler @('deploy', '--var', 'SCHEDULER_ENABLED:true', '--var', 'DISPATCH_ENABLED:false')

Write-Host ''
Write-Host 'Done: observe-only. Within 5 minutes Cloudflare > Workers > investedia-scheduler > Logs shows "would-dispatch" decisions.' -ForegroundColor Green
Write-Host 'Going live (DISPATCH_ENABLED=true) is a separate owner decision after about 24 h of observe: run the GitHub workflow'
Write-Host '"Deploy news scheduler" with mode live, or (if that workflow cannot deploy) from this folder:'
Write-Host '    npx wrangler@4.159.0 deploy --var SCHEDULER_ENABLED:true --var DISPATCH_ENABLED:true'
Write-Host 'Close the GitHub token page now. Rollback at any time: run this script again with -Off.'
