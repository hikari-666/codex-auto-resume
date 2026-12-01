<#
  check-last-resume.ps1 - Show what a monitored task recently did.

  Usage:
    powershell -ExecutionPolicy Bypass -File .\scripts\check-last-resume.ps1 -Thread <UUID>
    powershell -ExecutionPolicy Bypass -File .\scripts\check-last-resume.ps1 -All

  Read-only: parses the state directory logs and ledger. It starts no engine,
  sends no message and changes no state.
#>
[CmdletBinding()]
param(
  [string]$Thread,
  [switch]$All,
  [int]$Tail = 12,
  [string]$StateDir = (Join-Path $env:USERPROFILE '.codex-auto-resume')
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $StateDir)) { throw "State directory not found: $StateDir" }

function Show-Log([string]$id) {
  $log = Join-Path $StateDir ($id + '.log')
  Write-Host ''
  Write-Host "=== $id ===" -ForegroundColor Cyan
  if (-not (Test-Path -LiteralPath $log)) { Write-Host '  (no log)'; return }

  $lines = Get-Content -LiteralPath $log -Encoding UTF8
  $events = @()
  for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '"time"\s*:\s*([0-9.]+)') {
      $stamp = [DateTimeOffset]::FromUnixTimeSeconds([int64][double]$Matches[1]).ToLocalTime()
      $status = '?'
      if ($i + 1 -lt $lines.Count -and $lines[$i + 1] -match '"status"\s*:\s*"([a-z_]+)"') { $status = $Matches[1] }
      $reason = ''
      if ($i + 2 -lt $lines.Count -and $lines[$i + 2] -match '"reason"\s*:\s*"(.*?)"\s*$') { $reason = $Matches[1] }
      $events += [pscustomobject]@{ Time = $stamp.ToString('MM-dd HH:mm:ss'); Status = $status; Reason = $reason }
    }
  }

  if ($events.Count -eq 0) { Write-Host '  (no structured events)'; return }
  $events | Select-Object -Last $Tail | Format-Table -AutoSize | Out-String | Write-Host

  $sent = @($events | Where-Object { $_.Status -eq 'resumed' })
  if ($sent.Count -gt 0) {
    Write-Host ("  Last confirmed resume: " + $sent[-1].Time + "  (total " + $sent.Count + ")") -ForegroundColor Green
  } else {
    Write-Host '  No "resumed" event yet: nothing has been sent.' -ForegroundColor Yellow
  }
}

if ($All -or -not $Thread) {
  Get-ChildItem -LiteralPath $StateDir -Filter '*.log' |
    Where-Object { $_.Name -ne 'web-console.log' } |
    ForEach-Object { Show-Log ([IO.Path]::GetFileNameWithoutExtension($_.Name)) }
} else {
  Show-Log $Thread
}

Write-Host ''
Write-Host ("State directory: " + $StateDir)
Write-Host 'Read-only view. To stop monitoring: resume.cmd stop <UUID>'
