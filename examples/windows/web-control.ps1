param(
    [switch]$Serve,
    [switch]$Open
)

$ErrorActionPreference = 'Stop'
# Source reference inside this repository; no installation or task registration.
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$stateDir = Join-Path $env:USERPROFILE '.codex-auto-resume'
$log = Join-Path $stateDir 'web-console.log'
$url = 'http://127.0.0.1:8765/'

if ($Serve) {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $OutputEncoding = [Console]::OutputEncoding
    Set-Location -LiteralPath $repo
    & (Join-Path $repo 'resume.cmd') web 2>&1 | Out-File -LiteralPath $log -Encoding utf8
    exit $LASTEXITCODE
}

if (-not $Open) { throw 'Use -Serve or -Open.' }

try {
    try {
        $null = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3
    } catch {
        Start-ScheduledTask -TaskName 'Codex-Auto-Resume-Web'
    }

    $deadline = (Get-Date).AddSeconds(90)
    $lastError = '尚未取得当前服务的连接凭据。'
    $browserUrl = $null
    do {
        try {
            $line = Select-String -LiteralPath $log -Pattern '^连接凭据：([A-Za-z0-9_-]+)$' -ErrorAction Stop | Select-Object -Last 1
            if ($line) {
                $token = $line.Matches[0].Groups[1].Value
                $response = Invoke-WebRequest -Uri ($url + 'api/watches') -Headers @{'X-Resume-Token' = $token} -UseBasicParsing -TimeoutSec 5
                if ($response.StatusCode -eq 200) {
                    $browserUrl = $url + '#token=' + $token
                    break
                }
            }
        } catch {
            $lastError = $_.Exception.Message
            if ($token) { $lastError = $lastError.Replace($token, '[已隐藏]') }
        }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    if (-not $browserUrl) { throw "90 秒内未能验证当前服务的连接凭据。最后错误：$lastError" }
    Start-Process -FilePath $browserUrl -ErrorAction Stop
    exit 0
} catch {
    $message = "续跑控制台未能打开。`n$($_.Exception.Message)`n请确认 Codex 桌面 App 已打开，再重试。"
    (New-Object -ComObject WScript.Shell).Popup($message, 0, 'Codex 续跑控制台', 16) | Out-Null
    exit 1
}
