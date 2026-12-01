# Start the portable AeroWeaver / AFSIM DEAD integration from this repository.
# AFSIM itself and its source code are intentionally not included in this branch.
[CmdletBinding()]
param(
    [switch]$Headless,
    [switch]$NoBrowser,
    [int]$Port = 5001,
    [string]$AfsimBin = 'E:\pastar\AFSIM\afsim2.9_src\bin',
    [string]$Python = 'D:\software\Miniconda\envs\cc\python.exe'
)
$ErrorActionPreference = 'Stop'

$Repo = $PSScriptRoot
$ScenarioDir = Join-Path $Repo 'afsim\xio\data\cluster_sead_aw'
$Runtime = Join-Path $Repo 'runtime\xio_sead'
$BridgeExe = Join-Path $Runtime 'bridge\aei_state_bridge_dead.exe'
$BridgeConfig = Join-Path $ScenarioDir 'bridge_sead_config.txt'
$LogDir = Join-Path $ScenarioDir 'logs'
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD_DIR)) {
    $env:AEROWEAVER_AFSIM_RECORD_DIR = Join-Path $Repo 'results\afsim_runs'
}
if ([string]::IsNullOrWhiteSpace($env:AEROWEAVER_AFSIM_RECORD)) {
    $env:AEROWEAVER_AFSIM_RECORD = '1'
}

foreach ($path in @($BridgeExe, $BridgeConfig, $Python,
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

# Only clean up processes belonging to this repository, scenario and selected port.
Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge.exe' OR Name='aei_state_bridge_dead.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -like "$Runtime*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='warlock.exe' OR Name='mission.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*cluster_sead_aw*' -and $_.ExecutablePath -eq (Join-Path $AfsimBin $_.Name) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
foreach ($ownerPid in (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique)) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerPid" -ErrorAction SilentlyContinue
    if ($process -and $process.CommandLine -like '*backend/server.py*' -and
            $process.CommandLine -like "*$Repo*") {
        Stop-Process -Id $ownerPid -Force -ErrorAction Stop
    }
}
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "端口 $Port 已被其它程序占用，请先释放后重试。"
}

$env:SIM_ADAPTER = 'afsim'
$env:AEROWEAVER_ZEROSHOT = '1'
$env:AEROWEAVER_PORT = "$Port"
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$pythonDir = Split-Path $Python
$env:PATH = $pythonDir + ';' + (Join-Path $pythonDir 'Library\bin') + ';' + $env:PATH

if ($Headless) {
    $aw = Start-Process -FilePath $Python -ArgumentList '-u', 'backend/server.py' `
        -WorkingDirectory $Repo -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'aeroweaver.stdout.log') `
        -RedirectStandardError (Join-Path $LogDir 'aeroweaver.stderr.log')
} else {
    $awCmd = "Set-Location -LiteralPath '$Repo'; & '$Python' -u backend/server.py"
    $aw = Start-Process -FilePath 'powershell.exe' `
        -ArgumentList '-NoExit', '-NoProfile', '-Command', "$awCmd; Read-Host 'AeroWeaver 已退出'" -PassThru
}
for ($i = 0; $i -lt 90; $i++) {
    if ($aw.HasExited) { throw 'AeroWeaver 启动即退出，请检查场景 logs 目录。' }
    if (Test-AeroWeaverReady) { break }
    Start-Sleep -Seconds 1
}
if (-not (Test-AeroWeaverReady)) { throw 'AeroWeaver 90 秒内未就绪。' }
Write-Host "[1/4] AeroWeaver 就绪: http://127.0.0.1:$Port"

$env:WSF_PLUGIN_PATH = Join-Path $Runtime 'wsf_plugins'
if ($Headless) {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'mission.exe') `
        -ArgumentList 'cluster_sead_aw_headless.txt' -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'afsim.stdout.log') `
        -RedirectStandardError (Join-Path $LogDir 'afsim.stderr.log')
} else {
    $sim = Start-Process -FilePath (Join-Path $AfsimBin 'warlock.exe') `
        -ArgumentList '-fio', 'cluster_sead_aw_scenario.txt' -WorkingDirectory $ScenarioDir -PassThru
}
Write-Host '[2/4] AFSIM 已启动。'
Start-Sleep -Seconds 4

$bridge = $null
for ($i = 0; $i -lt 30; $i++) {
    $bridge = Start-Process -FilePath $BridgeExe -ArgumentList "`"$BridgeConfig`"" `
        -WorkingDirectory $ScenarioDir -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $LogDir 'bridge.stdout.log') `
        -RedirectStandardError (Join-Path $LogDir 'bridge.stderr.log')
    Start-Sleep -Seconds 3
    if (-not $bridge.HasExited) { break }
    $bridge = $null
}
if ($null -eq $bridge) { throw 'AEI 桥 90 秒内未能连接 AFSIM，请检查场景 logs 目录。' }
Write-Host '[3/4] AEI 桥已连接 AFSIM。'
if (-not $NoBrowser -and -not $Headless) { Start-Process "http://127.0.0.1:$Port" }
Write-Host '[4/4] 全部就绪。指挥官可在全局任务输入中向 AI智能参谋下达任务。'
Write-Host '清场、暂停、汇报战况和返航走确定性指令通道。'
if ($env:AEROWEAVER_AFSIM_RECORD.ToLowerInvariant() -notin @('0', 'false', 'off', 'no')) {
    Write-Host "AFSIM 离线录制目录: $env:AEROWEAVER_AFSIM_RECORD_DIR"
}
