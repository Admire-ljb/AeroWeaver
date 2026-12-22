# ============================================================================
#  AeroWeaver 仿真启停 + 实时监控（实验脚本；放在 scripts/experiments/ 下）
#
#  Action:
#    start        启动后端（若未就绪）+ AFSIM + AEI 桥
#    restart-sim  只重启 AFSIM + 桥，保留后端（batch_runner 每轮调用）
#    stop         停止 AFSIM + 桥（-WithBackend 连后端一起停）
#    watch        新开一个窗口跑实时看板（只读）
#    all          start + watch
#
#  用法：
#    powershell -ExecutionPolicy Bypass -File .\scripts\experiments\sim_ctl.ps1 -Action start -ClockRate 4.0 -SimMinutes 30 -Record
#    powershell -ExecutionPolicy Bypass -File .\scripts\experiments\sim_ctl.ps1 -Action restart-sim -ClockRate 4.0 -SimMinutes 30
#    powershell -ExecutionPolicy Bypass -File .\scripts\experiments\sim_ctl.ps1 -Action watch
#    powershell -ExecutionPolicy Bypass -File .\scripts\experiments\sim_ctl.ps1 -Action all -ClockRate 4.0 -SimMinutes 30
#    powershell -ExecutionPolicy Bypass -File .\scripts\experiments\sim_ctl.ps1 -Action stop
#
#  说明：本脚本只在场景目录生成
#        cluster_sead_aw_run.txt 作为本次运行的场景副本。
# ============================================================================
[CmdletBinding()]
param(
    [ValidateSet('start', 'restart-sim', 'stop', 'watch', 'all')]
    [string]$Action = 'start',
    [double]$ClockRate = 4.0,
    [int]$SimMinutes = 30,
    [switch]$Record,
    [switch]$WithBackend,
    [int]$Port = 5001,
    [double]$Interval = 2.0
)
$ErrorActionPreference = 'Stop'

$AeroWeaverDir = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_DIR)) {
    $env:AEROWEAVER_DIR
} else {
    Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
}
$Repo         = $AeroWeaverDir
$ScenarioDir  = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_SCENARIO_DIR)) {
    $env:AEROWEAVER_SCENARIO_DIR
} elseif (Test-Path -LiteralPath (Join-Path $AeroWeaverDir 'bridge_sead_config.txt')) {
    $AeroWeaverDir
} elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'bridge_sead_config.txt')) {
    $PSScriptRoot
} else {
    Join-Path $AeroWeaverDir 'afsim\xio\data\cluster_sead_aw'
}
$AfsimBin     = if (-not [string]::IsNullOrWhiteSpace($env:AFSIM_BIN)) {
    $env:AFSIM_BIN
} else {
    $warlockCmd = Get-Command warlock.exe -ErrorAction SilentlyContinue
    if ($warlockCmd) { Split-Path -Parent $warlockCmd.Source } else { '' }
}
if ([string]::IsNullOrWhiteSpace($AfsimBin)) {
    throw '未找到 AFSIM 可执行目录：请设置环境变量 AFSIM_BIN（指向包含 warlock.exe / mission.exe 的 bin 目录）或将其加入 PATH。'
}
$Runtime      = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_RUNTIME_DIR)) {
    $env:AEROWEAVER_RUNTIME_DIR
} else {
    Join-Path $Repo 'runtime\xio_sead'
}
$BridgeExe    = Join-Path $Runtime 'bridge\aei_state_bridge_dead.exe'
$BridgeConfig = Join-Path $ScenarioDir 'bridge_sead_config.txt'
$ScenarioFile = Join-Path $ScenarioDir 'cluster_sead_aw_scenario.txt'
$RunScenario  = 'cluster_sead_aw_run.txt'
$RunScenarioFile = Join-Path $ScenarioDir $RunScenario
$Python       = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_PYTHON)) {
    $env:AEROWEAVER_PYTHON
} else {
    (Get-Command python.exe -ErrorAction Stop).Source
}
$LogDir       = Join-Path $ScenarioDir 'logs'
$Monitor      = Join-Path $PSScriptRoot 'live_monitor.py'

if ($Action -in @('start', 'restart-sim', 'all')) {
    foreach ($path in @($BridgeExe, $BridgeConfig, $ScenarioFile, $Python,
                        (Join-Path $Runtime 'wsf_plugins\aei_p6dof_control.dll'))) {
        if (-not (Test-Path -LiteralPath $path)) { throw "缺少文件: $path" }
    }
}
if ($Action -in @('watch', 'all') -and -not (Test-Path -LiteralPath $Monitor)) {
    throw "缺少实时看板脚本: $Monitor"
}
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

if ($Record) { $env:AEROWEAVER_AFSIM_RECORD = '1' }
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD)) { $env:AEROWEAVER_AFSIM_RECORD = '1' }
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD_DIR)) {
    $env:AEROWEAVER_AFSIM_RECORD_DIR = Join-Path $Repo 'results\afsim_runs'
}

function Test-BackendReady {
    try { return [bool](Invoke-RestMethod "http://127.0.0.1:$Port/api/status" -TimeoutSec 2).initialized }
    catch { return $false }
}
function Test-AdapterConnected {
    try { return [bool](Invoke-RestMethod "http://127.0.0.1:$Port/api/adapter/status" -TimeoutSec 2).connected }
    catch { return $false }
}
function Close-AdaptersGracefully {
    param([switch]$Restarting)
    $uri = if ($Restarting) {
        "http://127.0.0.1:$Port/api/adapter/disconnect?restarting=true"
    } else {
        "http://127.0.0.1:$Port/api/adapter/disconnect"
    }
    try {
        Invoke-RestMethod -Method Post -Uri $uri -TimeoutSec 15 | Out-Null
    } catch {
        Write-Host "[sim_ctl] 优雅断开适配器失败（继续停链）：$($_.Exception.Message)"
    }
}

function Stop-OldMission {
    try {
        Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/mission/stop-old" -TimeoutSec 10 | Out-Null
    } catch {
        Write-Host "[sim_ctl] 停止旧任务线程失败（继续重启）：$($_.Exception.Message)"
    }
}

function Stop-OwnSim {
    Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge_dead.exe' OR Name='aei_state_bridge.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -like "$Runtime*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='mission.exe' OR Name='warlock.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -like '*cluster_sead_aw*' -and
            $_.ExecutablePath -eq (Join-Path $AfsimBin $_.Name)
        } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

function New-RunScenario {
    $rate = [Math]::Max(1.0, [Math]::Min(16.0, [double]$ClockRate))
    $rateText = $rate.ToString([System.Globalization.CultureInfo]::InvariantCulture)
    $minutes = [Math]::Max(5, [Math]::Min(240, [int]$SimMinutes))
    $text = [System.IO.File]::ReadAllText($ScenarioFile)
    $text = [regex]::Replace($text, '(?m)^end_time\s+\S+\s*\S*\s*$', "end_time $minutes min")
    $text = [regex]::Replace($text, '(?m)^clock_rate\s+\S+\s*$', "clock_rate $rateText")
    # mission.exe 没有 UI 解暂停：运行副本直接关掉 pause_for_connection。
    $text = [regex]::Replace($text, '(?m)^(\s*pause_for_connection\s+)\S+', '${1}no')
    [System.IO.File]::WriteAllText($RunScenarioFile, $text, [System.Text.UTF8Encoding]::new($false))
    return $rateText
}

function Start-Sim {
    param(
        [switch]$SkipStop,
        [switch]$SkipAdapterWait
    )
    $rate = New-RunScenario
    $env:SIM_ADAPTER = 'afsim'
    $env:AEROWEAVER_ZEROSHOT = '1'
    $env:AEROWEAVER_PORT = "$Port"
    $env:AEROWEAVER_DEBUG_CLOCK_RATE = $rate
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PATH = (Split-Path $Python) + ';' + (Join-Path (Split-Path $Python) 'Library\bin') + ';' + $env:PATH
    $env:AEI_BRIDGE_HOST = '127.0.0.1'
    $env:AEI_BRIDGE_STATE_PORT = '19001'
    $env:AEI_BRIDGE_COMMAND_PORT = '19002'
    $env:WSF_PLUGIN_PATH = Join-Path $Runtime 'wsf_plugins'

    if (-not $SkipStop) {
        Stop-OwnSim
    }
    Start-Process -FilePath (Join-Path $AfsimBin 'mission.exe') `
        -ArgumentList $RunScenario -WorkingDirectory $ScenarioDir -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogDir 'afsim.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'afsim.stderr.log') | Out-Null
    Start-Sleep -Seconds 4
    $bridge = $null
    for ($i = 0; $i -lt 30; $i++) {
        $bridge = Start-Process -FilePath $BridgeExe -ArgumentList "`"$BridgeConfig`"" `
            -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $LogDir 'bridge.stdout.log') `
            -RedirectStandardError  (Join-Path $LogDir 'bridge.stderr.log')
        Start-Sleep -Seconds 3
        if (-not $bridge.HasExited) { break }
        $bridge = $null
    }
    if ($null -eq $bridge) { throw 'AEI 桥未能连接 AFSIM，见 logs\bridge.stderr.log' }
    if (-not $SkipAdapterWait) {
        for ($i = 0; $i -lt 60 -and -not (Test-AdapterConnected); $i++) { Start-Sleep -Seconds 1 }
        if (-not (Test-AdapterConnected)) { throw "后端 60s 内未连上桥（端口 $Port）" }
    }
}

function Start-BackendIfNeeded {
    if (Test-BackendReady) { Write-Host "[sim_ctl] 后端已就绪，复用"; return }
    $env:SIM_ADAPTER = 'afsim'
    $env:AEROWEAVER_ZEROSHOT = '1'
    $env:AEROWEAVER_PORT = "$Port"
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PATH = (Split-Path $Python) + ';' + (Join-Path (Split-Path $Python) 'Library\bin') + ';' + $env:PATH
    $ghost = Start-Process -FilePath $Python -ArgumentList '-u', 'backend/run_server.py' `
        -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'aeroweaver.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'aeroweaver.stderr.log')
    for ($i = 0; $i -lt 90; $i++) {
        if ($ghost.HasExited) { throw '后端启动即退出，见 logs\aeroweaver.stderr.log' }
        if (Test-BackendReady) { return }
        Start-Sleep -Seconds 1
    }
    throw "后端 90s 内未就绪（端口 $Port）"
}

function Start-Watch {
    $url = "http://127.0.0.1:$Port/mcp/"
    $inner = "chcp 65001 > `$null; `$env:PYTHONUTF8='1'; `$env:PYTHONIOENCODING='utf-8';" +
             " & '$Python' '$Monitor' --url '$url' --interval $Interval"
    Start-Process -FilePath 'powershell.exe' `
        -ArgumentList @('-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $inner) | Out-Null
    Write-Host "[sim_ctl] 已打开实时看板窗口：$url（$Interval 秒刷新）"
}

function Stop-Backend {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        ForEach-Object {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$_" -ErrorAction SilentlyContinue
            if ($proc -and ($proc.CommandLine -like '*backend/server.py*' -or $proc.CommandLine -like '*backend/run_server.py*')) {
                Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue
            }
        }
}

switch ($Action) {
    'stop' {
        if ($WithBackend) { Close-AdaptersGracefully }
        Stop-OwnSim
        if ($WithBackend) { Stop-Backend }
        Write-Host '[sim_ctl] 已停止'
    }
    'start' {
        Start-BackendIfNeeded
        Start-Sim
        Write-Host "[sim_ctl] 全部就绪：后端 :$Port，倍速 $ClockRate，仿真上限 $SimMinutes min"
    }
    'restart-sim' {
        if (-not (Test-BackendReady)) { throw "restart-sim 需要后端已就绪（端口 $Port）；请先 -Action start" }
        # 方案 C 顺序：停旧任务线程 → 静音遥测并优雅断开旧适配器(缓存序号) → 杀旧桥/AFSIM → 起新 AFSIM/桥 → 重建新适配器(恢复序号兜底)
        Stop-OldMission
        Close-AdaptersGracefully -Restarting
        Stop-OwnSim
        Start-Sim -SkipStop -SkipAdapterWait
        $reconnect = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/adapter/reconnect" -TimeoutSec 30
        if (-not $reconnect.ok) { throw "[sim_ctl] 重启仿真后 AFSIM 适配器重连失败" }
        for ($i = 0; $i -lt 30 -and -not (Test-AdapterConnected); $i++) { Start-Sleep -Seconds 1 }
        if (-not (Test-AdapterConnected)) { throw "重启仿真后后端 30s 内未连上新桥（端口 $Port）" }
        Write-Host "[sim_ctl] 仿真已重启并重建 AFSIM 适配器（保留后端），倍速 $ClockRate，仿真上限 $SimMinutes min"
    }
    'watch' {
        if (-not (Test-BackendReady)) { throw "watch 需要后端已就绪（端口 $Port）；请先 -Action start" }
        Start-Watch
    }
    'all' {
        Start-BackendIfNeeded
        Start-Sim
        Start-Watch
        Write-Host "[sim_ctl] 全部就绪并已打开看板：后端 :$Port，倍速 $ClockRate"
    }
}


