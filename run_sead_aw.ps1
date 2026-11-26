# ============================================================================
#  一键启动：AeroWeaver × AFSIM —— SEAD（踹门 / 压制敌方防空）多机协同指挥版
#  （afsim_aei 分支版：本脚本随仓库走，除 AFSIM 本体外不依赖其它磁盘位置）
#
#  启动顺序（先规划层、后仿真层，保证“先下达命令、后开演”）：
#    1. AeroWeaver（指挥官 LLM + 每机技能选择 + 行为树）   http://127.0.0.1:5001
#    2. Warlock + AFSIM 仿真（场景带 pause_for_connection，等桥连上才放开时钟）
#    3. AEI 桥（AeroWeaver <-> AFSIM 的 UDP/JSON 指令与状态通道）
#    4. 打开浏览器，在“全局任务输入”里对指挥官下达自然语言命令
#
#  用法：
#    powershell -ExecutionPolicy Bypass -File run_sead_aw.ps1              # Warlock 可视化
#    powershell -ExecutionPolicy Bypass -File run_sead_aw.ps1 -Headless    # 无界面（自动验证）
#    ... -NoBrowser                                                     # 不自动开浏览器
#
#  可调参数（其它开发者的机器按需覆盖）：
#    -AfsimBin  AFSIM 可执行目录（含 mission.exe / warlock.exe）
#    -Python    后端解释器（需要 backend/requirements 里的依赖）
# ============================================================================
[CmdletBinding()]
param(
    [switch]$Headless,
    [switch]$NoBrowser,
    [int]$Port = 5001,
    [string]$AfsimBin = 'E:\pastar\AFSIM\afsim2.9_src\bin',
    [string]$Python = 'D:\software\Miniconda\envs\cc\python.exe'
)
$ErrorActionPreference = 'Stop'

$Repo          = $PSScriptRoot
$ScenarioDir   = Join-Path $Repo 'afsim\xio\data\cluster_sead_aw'
$Runtime       = Join-Path $Repo 'runtime\xio_sead'
$BridgeExe     = Join-Path $Runtime 'bridge\aei_state_bridge.exe'
$BridgeConfig  = Join-Path $ScenarioDir 'bridge_sead_config.txt'
$AeroWeaverDir = $Repo
$LogDir        = Join-Path $ScenarioDir 'logs'

foreach ($path in @($BridgeExe, $BridgeConfig, $AeroWeaverDir,
                    (Join-Path $Runtime 'wsf_plugins\aei_p6dof_control.dll'),
                    (Join-Path $AfsimBin 'mission.exe'),
                    (Join-Path $AfsimBin 'warlock.exe'))) {
    if (-not (Test-Path -LiteralPath $path)) { throw "缺少文件: $path" }
}
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

function Test-AeroWeaverReady {
    try {
        $status = Invoke-RestMethod "http://127.0.0.1:$Port/api/status" -TimeoutSec 2
        return [bool]$status.initialized
    } catch { return $false }
}

# --- 0. 清理上一轮残留（只动本套件自己的进程，不碰其它场景）--------------------
Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -like "$Runtime*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='warlock.exe' OR Name='mission.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*cluster_sead_aw*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
if (Test-AeroWeaverReady) {
    # 端口上已有一个 AeroWeaver（例如上一轮或 mock 模式）：只结束监听本端口的那个进程。
    # 不使用 stop-local.ps1 —— 它按 server.pid 结束进程，可能不是本端口上的实例。
    $owners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($ownerPid in $owners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerPid" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -like '*backend/server.py*') {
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
$env:SIM_ADAPTER        = 'afsim'       # AFSIM SEAD 后端
$env:AEROWEAVER_ZEROSHOT = '1'          # 零样本：关闭经验/反思/技能进化
$env:AEROWEAVER_PORT    = "$Port"
$env:PYTHONUTF8         = '1'
$env:PYTHONIOENCODING   = 'utf-8'
$pythonDir = Split-Path $Python
if (Test-Path -LiteralPath $pythonDir) {
    $env:PATH = $pythonDir + ';' + (Join-Path $pythonDir 'Library\bin') + ';' + $env:PATH
}

if ($Headless) {
    $aw = Start-Process -FilePath $Python -ArgumentList '-u', 'backend/server.py' `
        -WorkingDirectory $AeroWeaverDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'aeroweaver.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'aeroweaver.stderr.log')
} else {
    $awCmd = "cd '$AeroWeaverDir'; & '$Python' -u backend/server.py"
    $aw = Start-Process -FilePath 'powershell.exe' `
        -ArgumentList '-NoExit', '-NoProfile', '-Command', "$awCmd; Read-Host 'AeroWeaver 已退出'" `
        -PassThru
}
for ($i = 0; $i -lt 90; $i++) {
    if ($aw.HasExited) { throw "AeroWeaver 启动即退出，见 afsim\xio\data\cluster_sead_aw\logs\aeroweaver.stderr.log" }
    if (Test-AeroWeaverReady) { break }
    Start-Sleep -Seconds 1
}
if (-not (Test-AeroWeaverReady)) { throw 'AeroWeaver 90s 内未就绪' }
Write-Host "[1/4] AeroWeaver 就绪: http://127.0.0.1:$Port"

# --- 2. AFSIM 仿真（Warlock 可视化 / mission 无界面）------------------------------
$env:WSF_PLUGIN_PATH = Join-Path $Runtime 'wsf_plugins'
if ($Headless) {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'mission.exe') `
        -ArgumentList 'cluster_sead_aw_headless.txt' -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'afsim.stdout.log') `
        -RedirectStandardError  (Join-Path $LogDir 'afsim.stderr.log')
} else {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'warlock.exe') `
        -ArgumentList '-fio', 'cluster_sead_aw_scenario.txt' -WorkingDirectory $ScenarioDir -PassThru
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
if ($null -eq $bridge) { throw 'AEI 桥 90 秒内未能连接 AFSIM，见 afsim\xio\data\cluster_sead_aw\logs\bridge.stderr.log' }
Write-Host "[3/4] AEI 桥已连接 AFSIM（日志: afsim\xio\data\cluster_sead_aw\logs\bridge.stdout.log）"

# --- 4. 浏览器 + 操作提示 --------------------------------------------------------
if (-not $NoBrowser -and -not $Headless) { Start-Process "http://127.0.0.1:$Port" }
Write-Host "[4/4] 全部就绪。"
Write-Host ''
Write-Host '──────────────── 操作流程 ────────────────'
Write-Host ' 1. 浏览器 http://127.0.0.1:5001 → “全局任务输入” → 选“智能/执行” → 粘贴作战命令并发送，例如：'
Write-Host '    启动 SEAD 作战计划。目标是彻底瘫痪敌方防空网络。侦察机前出建立全域态势感知。'
Write-Host '    自杀式无人机群负责诱饵与消耗，炸弹卡车在防区外待机，等待我下达清场指令。所有单位保持数据链畅通'
Write-Host ' 2. 指挥官 LLM 分解任务 → 8 架无人机各自用 LLM 选技能 → 行为树驱动 AFSIM（Warlock 中可见）。'
Write-Host ' 3. 卡车到达待机位后会“请求清场”。在同一个输入框对指挥官发送： 清场'
Write-Host '    （其它可用命令：汇报战况 / 暂停 / 返航）'
Write-Host ' 4. 全部红方节点确认摧毁后，指挥官在对话框发布战报。'
Write-Host ' 5. 结束：关闭 Warlock 窗口；AeroWeaver 窗口直接关掉即可。'
Write-Host '──────────────────────────────────────────'
