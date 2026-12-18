[CmdletBinding()]
param([switch]$UiOnly, [switch]$NoBrowser, [switch]$FastDebug, [switch]$Record,
      [int]$SimMinutes = 45,
      [string]$BackendLauncher = '')
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($BackendLauncher)) {
    if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_BACKEND_LAUNCHER)) {
        $BackendLauncher = $env:AEROWEAVER_BACKEND_LAUNCHER
    } else {
        $BackendLauncher = Join-Path $PSScriptRoot 'run_sead_aw.ps1'
    }
}
$OriginalLauncher = $BackendLauncher
$Frontend = Join-Path $PSScriptRoot 'frontend'
$Node = (Get-Command node.exe -ErrorAction Stop).Source
$Vite = Join-Path $Frontend 'node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath (Join-Path $Frontend 'dist\index.html'))) {
    throw 'UI build missing. Run npm run build in the frontend directory.'
}
$Listener = Get-NetTCPConnection -LocalPort 5002 -State Listen -ErrorAction SilentlyContinue
if ($Listener) {
    $ProcessInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$($Listener[0].OwningProcess)"
    if (-not $ProcessInfo.CommandLine.Contains($Vite)) { throw 'Port 5002 is used by another process.' }
}
if (-not $UiOnly) {
    # 任务数据录制开关：-Record 记录到 results\afsim_runs；默认不记录（迭代省盘）。
    $env:AEROWEAVER_AFSIM_RECORD = if ($Record) { '1' } else { '0' }
    & $OriginalLauncher -NoBrowser -FastDebug:$FastDebug -SimMinutes:$SimMinutes
    # PowerShell scripts propagate failures through $ErrorActionPreference; they do not
    # necessarily set the native-process $LASTEXITCODE variable.
    if ($FastDebug) {
        $SimMinutes = [Math]::Max(5, [Math]::Min(240, $SimMinutes))
        $WallMinutes = [Math]::Round($SimMinutes / 4.0, 1)
        Write-Host "调试模式：AFSIM 4 倍速，仿真上限 $SimMinutes 分钟（4x 约等于 $WallMinutes 分钟墙钟）；集结/撞击技能墙钟上限 210 秒。"
        Write-Host '上限只是保护值：下发命令、清场、返航的完整交互窗口充足，提前结束可直接运行关闭脚本。'
    }
}
$Status = Invoke-RestMethod 'http://127.0.0.1:5001/api/status' -TimeoutSec 10
if (-not $Status.initialized) { throw 'Backend on port 5001 is not ready.' }
if (-not $Listener) {
    $Logs = Join-Path $PSScriptRoot 'logs'
    New-Item -ItemType Directory -Path $Logs -Force | Out-Null
    $UiProcess = Start-Process -FilePath $Node -ArgumentList @(('"' + $Vite + '"'), 'preview') -WorkingDirectory $Frontend -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $Logs 'ui.stdout.log') -RedirectStandardError (Join-Path $Logs 'ui.stderr.log')
    $UiProcess.Id | Set-Content -LiteralPath (Join-Path $Logs 'ui.pid')
    $Ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        if ($UiProcess.HasExited) { throw 'UI server exited. Check logs\ui.stderr.log.' }
        try {
            $Page = Invoke-WebRequest 'http://127.0.0.1:5002/' -UseBasicParsing -TimeoutSec 2
            if ($Page.StatusCode -eq 200) { $Ready = $true; break }
        } catch {}
        Start-Sleep -Milliseconds 400
    }
    if (-not $Ready) { throw 'UI server startup timed out.' }
}
Write-Host '交互界面: http://127.0.0.1:5002/'
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:5002/' }
