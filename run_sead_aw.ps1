# ============================================================================
#  一键启动：AeroWeaver × AFSIM —— DEAD（摧毁敌方防空）多机协同指挥版
#
#  启动顺序（先规划层、后仿真层，保证“先下达命令、后开演”）：
#    1. AeroWeaver（AI智能参谋/参谋LLM + 每机技能选择 + 行为树）   http://127.0.0.1:5001（后端 API；交互界面在 5002）
#    2. Warlock + AFSIM 仿真（场景带 pause_for_connection，等桥连上才放开时钟）
#    3. AEI 桥（AeroWeaver <-> AFSIM 的 UDP/JSON 指令与状态通道）
#    4. 打开浏览器，由指挥官在“全局任务输入”里向 AI智能参谋下达自然语言命令
#
#  用法：
#    powershell -ExecutionPolicy Bypass -File run_sead_aw.ps1              # Warlock 可视化
#    powershell -ExecutionPolicy Bypass -File run_sead_aw.ps1 -Headless    # 无界面（自动验证）
#    ... -NoBrowser                                                     # 不自动开浏览器
# ============================================================================
[CmdletBinding()]
param(
    [switch]$Headless,
    [switch]$NoBrowser,
    [switch]$FastDebug,
    [int]$SimMinutes = 45,
    [int]$Port = 5001,
    [int]$BridgeStatePort = 19001,
    [int]$BridgeCommandPort = 19002,
    [int]$XioSendPort = 1234,
    [int]$XioReceivePort = 1235
)
$ErrorActionPreference = 'Stop'

$AeroWeaverDir = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_DIR)) {
    $env:AEROWEAVER_DIR
} else {
    $PSScriptRoot
}
$ScenarioDir = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_SCENARIO_DIR)) {
    $env:AEROWEAVER_SCENARIO_DIR
} elseif (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'bridge_sead_config.txt')) {
    $PSScriptRoot
} else {
    Join-Path $AeroWeaverDir 'afsim\xio\data\cluster_sead_aw'
}
$AfsimBin = if (-not [string]::IsNullOrWhiteSpace($env:AFSIM_BIN)) {
    $env:AFSIM_BIN
} else {
    $warlockCmd = Get-Command warlock.exe -ErrorAction SilentlyContinue
    if ($warlockCmd) { Split-Path -Parent $warlockCmd.Source } else { '' }
}
if ([string]::IsNullOrWhiteSpace($AfsimBin)) {
    throw '未找到 AFSIM 可执行目录：请设置环境变量 AFSIM_BIN（指向包含 warlock.exe / mission.exe 的 bin 目录）或将其加入 PATH。'
}
$Runtime = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_RUNTIME_DIR)) {
    $env:AEROWEAVER_RUNTIME_DIR
} else {
    Join-Path $AeroWeaverDir 'runtime\xio_sead'
}
$BridgeExe     = Join-Path $Runtime 'bridge\aei_state_bridge_dead.exe'
$BridgeConfig  = Join-Path $ScenarioDir 'bridge_sead_config.txt'
$Python = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_PYTHON)) {
    $env:AEROWEAVER_PYTHON
} else {
    (Get-Command python.exe -ErrorAction Stop).Source
}
$LogDir        = Join-Path $ScenarioDir 'logs'
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD_DIR)) {
    $env:AEROWEAVER_AFSIM_RECORD_DIR = Join-Path $AeroWeaverDir 'results\afsim_runs'
}
$RecordRoot = $env:AEROWEAVER_AFSIM_RECORD_DIR
$ScenarioName = if ($FastDebug) { 'cluster_sead_aw_debug.txt' } else { 'cluster_sead_aw_scenario.txt' }
$ScenarioFile = Join-Path $ScenarioDir $ScenarioName
if ($FastDebug) {
    $env:AEROWEAVER_DEBUG_CLOCK_RATE = '4.0'
} else {
    Remove-Item Env:AEROWEAVER_DEBUG_CLOCK_RATE -ErrorAction SilentlyContinue
}

foreach ($path in @($BridgeExe, $BridgeConfig, $AeroWeaverDir, $Python,
                    (Join-Path $Runtime 'wsf_plugins\aei_p6dof_control.dll'), $ScenarioFile)) {
    if (-not (Test-Path -LiteralPath $path)) { throw "缺少文件: $path" }
}
$bridgeText = [System.IO.File]::ReadAllText($BridgeConfig)
$bridgeText = [regex]::Replace($bridgeText, '(?m)^udp_port\s+\d+', "udp_port $BridgeStatePort")
$bridgeText = [regex]::Replace($bridgeText, '(?m)^command_port\s+\d+', "command_port $BridgeCommandPort")
$bridgeText = [regex]::Replace($bridgeText, '(?m)^(\s*unicast\s+\S+\s+send_port\s+)\d+(\s+receive_port\s+)\d+', ('${1}' + $XioSendPort + '${2}' + $XioReceivePort))
[System.IO.File]::WriteAllText($BridgeConfig, $bridgeText, [System.Text.UTF8Encoding]::new($false))
# Bridge and the selected simulation scene must use the same XIO endpoints.
$scenarioText = [System.IO.File]::ReadAllText($ScenarioFile)
$scenarioText = [regex]::Replace($scenarioText, '(?m)^(\s*unicast\s+\S+\s+send_port\s+)\d+(\s+receive_port\s+)\d+', ('${1}' + $XioReceivePort + '${2}' + $XioSendPort))
$scenarioText = [regex]::Replace($scenarioText, '(?m)^(\s*send_port\s+)\d+(\s+receive_port\s+)\d+', ('${1}' + $XioSendPort + '${2}' + $XioReceivePort))
# FastDebug 仿真上限可由 -SimMinutes 调整（4x 倍率下墙钟 = SimMinutes/4 分钟）；冻结基线不受影响。
if ($FastDebug) {
    $SimMinutes = [Math]::Max(5, [Math]::Min(240, $SimMinutes))
    $scenarioText = [regex]::Replace($scenarioText, '(?m)^end_time\s+\S+\s*\S*\s*$', "end_time $SimMinutes min")
}
[System.IO.File]::WriteAllText($ScenarioFile, $scenarioText, [System.Text.UTF8Encoding]::new($false))
$env:AEI_BRIDGE_STATE_PORT = "$BridgeStatePort"
$env:AEI_BRIDGE_COMMAND_PORT = "$BridgeCommandPort"
$env:AEI_BRIDGE_HOST = '127.0.0.1'
foreach ($udpPort in @($BridgeStatePort, $BridgeCommandPort, $XioSendPort, $XioReceivePort)) {
    $endpoint = Get-NetUDPEndpoint -LocalPort $udpPort -ErrorAction SilentlyContinue
    if ($endpoint) {
        $ownerPid = $endpoint[0].OwningProcess
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerPid" -ErrorAction SilentlyContinue
        throw "UDP $udpPort 已被 PID $ownerPid ($($owner.Name)) 占用。请先运行停止脚本，或使用隔离桥/XIO端口。"
    }
}
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
function Test-AeroWeaverReady {
    try {
        $status = Invoke-RestMethod "http://127.0.0.1:$Port/api/status" -TimeoutSec 2
        $adapter = Invoke-RestMethod "http://127.0.0.1:$Port/api/adapter/status" -TimeoutSec 2
        return [bool]$status.initialized -and [bool]$adapter.connected
    } catch { return $false }
}

# --- 0. 清理上一轮残留（只动本套件自己的进程，不碰其它场景）--------------------
Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge.exe' OR Name='aei_state_bridge_dead.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -like "$Runtime*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='warlock.exe' OR Name='mission.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*cluster_sead_aw*' -and $_.ExecutablePath -eq (Join-Path $AfsimBin $_.Name) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if (Test-AeroWeaverReady) {
    # 端口上已有一个 AeroWeaver（例如上一轮或 mock 模式）：只结束监听本端口的那个进程。
    # 不使用 stop-local.ps1 —— 它按 server.pid 结束进程，可能不是本端口上的实例。
    $owners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($ownerPid in $owners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerPid" -ErrorAction SilentlyContinue
        if ($proc -and ($proc.CommandLine -like '*backend/server.py*' -or $proc.CommandLine -like '*backend/run_server.py*')) {
            Stop-Process -Id $ownerPid -Force -ErrorAction SilentlyContinue
            Write-Host "已结束端口 $Port 上原有的 AeroWeaver 进程 (PID $ownerPid)"
        }
    }
    for ($i = 0; $i -lt 20 -and (Test-AeroWeaverReady); $i++) { Start-Sleep -Milliseconds 500 }
}
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "端口 $Port 已被其它程序占用，请先释放后重试。"
}

# --- 1. AeroWeaver（指挥中枢）----------------------------------------------------
$env:SIM_ADAPTER        = 'afsim'       # AFSIM DEAD 后端（sead 为内部兼容路径）
$env:AEROWEAVER_ZEROSHOT = '1'          # 零样本：关闭经验/反思/技能进化
$env:AEROWEAVER_PORT    = "$Port"
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD)) {
    $env:AEROWEAVER_AFSIM_RECORD = '1'  # 默认录制原始状态/事件；设为 0 可关闭
}
$env:PYTHONUTF8         = '1'
$env:PYTHONIOENCODING   = 'utf-8'
$env:PATH               = (Split-Path $Python) + ';' + (Join-Path (Split-Path $Python) 'Library\bin') + ';' + $env:PATH

if ($Headless) {
    $aw = Start-Process -FilePath $Python -ArgumentList '-u', 'backend/run_server.py' `
        -WorkingDirectory $AeroWeaverDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'aeroweaver.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'aeroweaver.stderr.log')
} else {
    $awCmd = "cd '$AeroWeaverDir'; & '$Python' -u backend/run_server.py"
    $aw = Start-Process -FilePath 'powershell.exe' `
        -ArgumentList '-NoExit', '-NoProfile', '-Command', "$awCmd; Read-Host 'AeroWeaver 已退出'" `
        -PassThru
}
for ($i = 0; $i -lt 90; $i++) {
    if ($aw.HasExited) { throw "AeroWeaver 启动即退出，见 logs\aeroweaver.stderr.log" }
    if (Test-AeroWeaverReady) { break }
    Start-Sleep -Seconds 1
}
if (-not (Test-AeroWeaverReady)) { throw 'AeroWeaver 90s 内未就绪' }
Write-Host "[1/4] AeroWeaver 就绪: http://127.0.0.1:$Port"

# --- 2. AFSIM 仿真（Warlock 可视化 / mission 无界面）------------------------------
$env:WSF_PLUGIN_PATH = Join-Path $Runtime 'wsf_plugins'
if ($Headless) {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'mission.exe') `
        -ArgumentList $ScenarioName -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'afsim.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'afsim.stderr.log')
} else {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'warlock.exe') `
        -ArgumentList '-fio', $ScenarioName -WorkingDirectory $ScenarioDir -PassThru
}
Write-Host "[2/4] AFSIM 已启动（等桥连接后放开仿真时钟）"
Start-Sleep -Seconds 4

# --- 3. AEI 桥（Warlock 的 XIO 端口就绪后再连，失败自动重试）----------------------
$bridge = $null
for ($i = 0; $i -lt 30; $i++) {   # Warlock 冷启动时 XIO 端口可能要 20 s 以上才就绪
    $bridge = Start-Process -FilePath $BridgeExe -ArgumentList "`"$BridgeConfig`"" `
        -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'bridge.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'bridge.stderr.log')
    Start-Sleep -Seconds 3
    if (-not $bridge.HasExited) { break }
    $bridge = $null
}
if ($null -eq $bridge) { throw 'AEI 桥 90 秒内未能连接 AFSIM，见 logs\bridge.stderr.log' }
Write-Host "[3/4] AEI 桥已连接 AFSIM（日志: logs\bridge.stdout.log）"

# --- 4. 浏览器 + 操作提示 --------------------------------------------------------
if (-not $NoBrowser -and -not $Headless) { Start-Process "http://127.0.0.1:$Port" }
Write-Host "[4/4] 全部就绪。"
if ($env:AEROWEAVER_AFSIM_RECORD.ToLowerInvariant() -notin @('0', 'false', 'off', 'no')) {
    Write-Host "AFSIM 离线数据自动录制到: $RecordRoot\<运行时间_ID>\"
    Write-Host '  telemetry.csv = 全平台轨迹；events.jsonl = 武器/雷达/控制事件；manifest.json = 完整性统计'
}
Write-Host ''
Write-Host '──────────────── 操作流程 ────────────────'
Write-Host ' 1. 浏览器 http://127.0.0.1:5002 → “全局任务输入” → 选“智能/执行” → 粘贴作战命令并发送，例如：'
Write-Host '    启动 DEAD（摧毁敌方防空）作战计划。目标是彻底瘫痪敌方防空网络。'
Write-Host '    侦察机前出至防区外高空盘旋，以真实几何航迹发现并标记敌方地面防空节点。'
Write-Host '    两波反辐射无人机（AR-UAV）进入待命空域；ISR 标记已分配雷达目标后才实施反辐射撞击。'
Write-Host '    第一波未摧毁目标由第二波接续；无有效目标者保持待命，不得改打指挥所。'
Write-Host '    炸弹卡车在防区外高空待机，未收到我的清场指令前禁止攻击残余 SAM 发射车和指挥所。'
Write-Host '    所有单位保持数据链畅通，感知、发射和毁伤结果必须如实上报。'
Write-Host ' 2. 参谋LLM分解任务 → 8 架无人机各自用 LLM 选技能 → 行为树驱动 AFSIM（Warlock 中可见）。'
Write-Host ' 3. 卡车到达待机位后会“请求清场”。在同一个输入框发送： 清场'
Write-Host '    （其它可用命令：汇报战况 / 暂停 / 返航）'
Write-Host ' 4. 全部红方节点确认摧毁后，AI智能参谋在对话框发布战报。'
Write-Host ' 5. 结束：关闭 Warlock 窗口；AeroWeaver 窗口直接关掉即可。'
Write-Host '──────────────────────────────────────────'
