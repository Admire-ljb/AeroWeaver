# Start the UI v2 frontend from this repository.
# The backend and UI v2 are separate views of the same running mission.
[CmdletBinding()]
param(
    [switch]$UiOnly,
    [switch]$NoBrowser,
    [string]$BackendLauncher = (Join-Path $PSScriptRoot 'run_sead_aw.ps1'),
    [string]$AfsimBin = 'E:\pastar\AFSIM\afsim2.9_src\bin',
    [string]$Python = 'D:\software\Miniconda\envs\cc\python.exe'
)
$ErrorActionPreference = 'Stop'
$Frontend = Join-Path $PSScriptRoot 'frontend-v2'
$Vite = Join-Path $Frontend 'node_modules\vite\bin\vite.js'
$BackendPort = if ($env:AEROWEAVER_PORT) { [int]$env:AEROWEAVER_PORT } else { 5001 }
$BackendProxy = if ($env:AEROWEAVER_UI_PROXY_TARGET) { $env:AEROWEAVER_UI_PROXY_TARGET } else { "http://127.0.0.1:$BackendPort" }
$env:AEROWEAVER_UI_BACKEND = $BackendProxy

if (-not (Test-Path -LiteralPath (Join-Path $Frontend 'dist\index.html'))) {
    throw '缺少 UI v2 构建文件：frontend-v2\dist\index.html。'
}
$listener = Get-NetTCPConnection -LocalPort 5002 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener[0].OwningProcess)"
    if (-not $process.CommandLine.Contains($Vite)) { throw '端口 5002 已被其它程序占用。' }
}
if (-not $UiOnly) {
    if (-not (Test-Path -LiteralPath $BackendLauncher)) { throw "后台启动脚本不存在: $BackendLauncher" }
    & $BackendLauncher -NoBrowser -Port $BackendPort -AfsimBin $AfsimBin -Python $Python
    if ($LASTEXITCODE -ne 0) { throw "后台启动脚本返回错误: $LASTEXITCODE" }
}
$status = Invoke-RestMethod "http://127.0.0.1:$BackendPort/api/status" -TimeoutSec 10
if (-not $status.initialized) { throw 'AeroWeaver 后端尚未初始化。' }
if (-not $listener) {
    if (-not (Test-Path -LiteralPath $Vite)) {
        throw '首次启动 UI v2 请执行: Set-Location frontend-v2; npm ci。'
    }
    $logs = Join-Path $PSScriptRoot 'logs'
    New-Item -ItemType Directory -Path $logs -Force | Out-Null
    $ui = Start-Process -FilePath (Get-Command node.exe -ErrorAction Stop).Source `
        -ArgumentList @('"' + $Vite + '"', 'preview') -WorkingDirectory $Frontend `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs 'ui.stdout.log') `
        -RedirectStandardError (Join-Path $logs 'ui.stderr.log')
    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        if ($ui.HasExited) { throw 'UI v2 服务启动失败，请查看 logs\ui.stderr.log。' }
        try {
            $page = Invoke-WebRequest 'http://127.0.0.1:5002/' -UseBasicParsing -TimeoutSec 2
            if ($page.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
        Start-Sleep -Milliseconds 400
    }
    if (-not $ready) { throw 'UI v2 服务启动超时。' }
}
Write-Host 'UI v2: http://127.0.0.1:5002/'
Write-Host "原始界面: http://127.0.0.1:$BackendPort/"
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:5002/' }
