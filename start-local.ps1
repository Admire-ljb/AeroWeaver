$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = 'D:\software\Miniconda\envs\cc\python.exe'
$existing = Get-NetTCPConnection -LocalPort 5001 -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    $status = Invoke-RestMethod 'http://127.0.0.1:5001/api/status' -TimeoutSec 5
    if ($null -eq $status.initialized) { throw 'Port 5001 is already in use by another service.' }
    Write-Host 'AeroWeaver is already running: http://127.0.0.1:5001'
    exit 0
}
$env:SIM_ADAPTER = 'mock'
$env:AEROWEAVER_UAV_COUNT = '3'
$env:AEROWEAVER_PORT = '5001'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PATH = 'D:\software\Miniconda\envs\cc;D:\software\Miniconda\envs\cc\Scripts;D:\software\Miniconda\envs\cc\Library\bin;' + $env:PATH
New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'logs') -Force | Out-Null
$process = Start-Process -FilePath $python -ArgumentList '-u','backend/run_server.py' -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'logs\server.stdout.log') -RedirectStandardError (Join-Path $PSScriptRoot 'logs\server.stderr.log') -PassThru
$process.Id | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'logs\server.pid')
for ($i = 0; $i -lt 45; $i++) {
    if ($process.HasExited) { throw 'Server exited. See logs\server.stderr.log.' }
    try {
        $status = Invoke-RestMethod 'http://127.0.0.1:5001/api/status' -TimeoutSec 2
        if ($status.initialized) {
            Write-Host ('AeroWeaver ready: http://127.0.0.1:5001 (PID ' + $process.Id + ')')
            exit 0
        }
    } catch {}
    Start-Sleep -Seconds 1
}
throw 'Startup timed out. See logs\server.stderr.log.'
