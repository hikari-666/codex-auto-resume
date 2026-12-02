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

function Test-ConsoleListener {
    return !!([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq 8765 -and $_.Address.ToString() -in @('127.0.0.1', '0.0.0.0', '::1', '::') })
}

function Get-ConsoleUrl {
    $line = Select-String -LiteralPath $log -Pattern '^连接凭据：([A-Za-z0-9_-]+)$' -Encoding UTF8 -ErrorAction SilentlyContinue | Select-Object -Last 1
    if (-not $line) { throw '8765 端口已监听，但本机日志缺少连接凭据。请检查服务来源和日志；不会覆盖现有日志或启动第二个服务。' }
    $token = $line.Matches[0].Groups[1].Value
    try {
        $response = Invoke-WebRequest -Uri ($url + 'api/watches') -Headers @{'X-Resume-Token' = $token} -UseBasicParsing -TimeoutSec 5
        if ($response.StatusCode -ne 200) { throw '服务没有返回成功状态。' }
        $content = ([string]$response.Content).Trim()
        if (-not $content.StartsWith('[')) { throw '本机接口返回的不是监控记录 JSON 数组。' }
        $rows = ConvertFrom-Json -InputObject $content -ErrorAction Stop
        if ($content -notmatch '^\[\s*\]$') {
            foreach ($row in $rows) {
                $validEnabled = $row.enabled -is [bool] -or (($row.enabled -is [int] -or $row.enabled -is [long]) -and $row.enabled -in @(0, 1))
                if ($row -isnot [pscustomobject] -or $row.thread_id -isnot [string] -or $row.thread_id -notmatch '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' -or -not $validEnabled -or $row.status -isnot [string]) {
                    throw '本机接口返回的监控记录缺少有效的 thread_id、enabled 或 status。'
                }
            }
        }
    } catch {
        $detail = $_.Exception.Message.Replace($token, '[已隐藏]')
        throw "8765 端口已监听，但本机服务凭据验证失败。请检查是否被其他程序占用，或日志是否属于本次服务。错误：$detail"
    }
    return $url + '#token=' + $token
}

if ($Serve) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $mutex = [Threading.Mutex]::new($false, ('Local\Codex-Auto-Resume-Web-' + $sid))
    $acquired = $false
    try {
        try { $acquired = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $acquired = $true }
        if (-not $acquired) { exit 0 }
        # Check before opening Out-File: a failed duplicate must not erase a live credential.
        if (Test-ConsoleListener) { $null = Get-ConsoleUrl; exit 0 }
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $OutputEncoding = [Console]::OutputEncoding
        Set-Location -LiteralPath $repo
        & (Join-Path $repo 'resume.cmd') web 2>&1 | Out-File -LiteralPath $log -Encoding utf8
        exit $LASTEXITCODE
    } finally {
        if ($acquired) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

if (-not $Open) { throw 'Use -Serve or -Open.' }

try {
    $starting = -not (Test-ConsoleListener)
    if ($starting) {
        # COM starts the same registered task without loading the CIM task module.
        $scheduler = New-Object -ComObject Schedule.Service
        $scheduler.Connect()
        $null = $scheduler.GetFolder('\').GetTask('Codex-Auto-Resume-Web').Run($null)
    }

    $deadline = (Get-Date).AddSeconds(90)
    $lastError = '本机服务尚未开始监听 127.0.0.1:8765。'
    $browserUrl = $null
    do {
        if (-not $starting -or (Test-ConsoleListener)) {
            try { $browserUrl = Get-ConsoleUrl; break } catch {
                if (-not $starting) { throw }
                $lastError = $_.Exception.Message
            }
        }
        Start-Sleep -Milliseconds 100
    } while ((Get-Date) -lt $deadline)
    if (-not $browserUrl) { throw "90 秒内未能连接本机服务。最后错误：$lastError" }
    Start-Process -FilePath $browserUrl -ErrorAction Stop
    exit 0
} catch {
    $message = "续跑控制台未能打开。`n$($_.Exception.Message)"
    (New-Object -ComObject WScript.Shell).Popup($message, 0, 'Codex 续跑控制台', 16) | Out-Null
    exit 1
}
