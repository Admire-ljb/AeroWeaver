# 停止 AeroWeaver-ui-v2 启动的整套 SEAD-AW 组件。
# 只按本场景命令行、桥可执行文件路径、端口所有者和本目录 Vite 进程识别。
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$ScenarioName = 'cluster_sead_aw'
$Runtime = if (-not [string]::IsNullOrWhiteSpace($env:AEROWEAVER_RUNTIME_DIR)) {
    $env:AEROWEAVER_RUNTIME_DIR
} else {
    Join-Path $PSScriptRoot 'runtime\xio_sead'
}
$Vite = Join-Path (Join-Path $PSScriptRoot 'frontend') 'node_modules\vite\bin\vite.js'
$BridgeExes = @(
    (Join-Path $Runtime 'bridge\aei_state_bridge.exe'),
    (Join-Path $Runtime 'bridge\aei_state_bridge_dead.exe')
)
$targets = @{}
function Add-Target([int]$Id, [string]$Reason) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$Id" -ErrorAction SilentlyContinue
    if ($process) { $targets[$Id] = @{ Process = $process; Reason = $Reason } }
}

Get-CimInstance Win32_Process -Filter "Name='warlock.exe' OR Name='mission.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$ScenarioName*" } |
    ForEach-Object { Add-Target $_.ProcessId 'SEAD-AW simulation' }

Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge.exe' OR Name='aei_state_bridge_dead.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $BridgeExes -contains $_.ExecutablePath } |
    ForEach-Object { Add-Target $_.ProcessId 'SEAD-AW bridge' }

Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$Vite*" } |
    ForEach-Object { Add-Target $_.ProcessId 'UI v2 Vite preview' }

foreach ($port in 5001, 5002) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object {
            $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" -ErrorAction SilentlyContinue
            if (-not $process) { return }
            if ($port -eq 5002 -and $process.CommandLine -like "*$Vite*") {
                Add-Target $_.OwningProcess 'UI v2 listener'
            }
        }
}

# 后端按命令行直接识别（端口找进程依赖 Get-NetTCPConnection，在部分环境下不可靠）。
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { ($_.CommandLine -like '*backend/run_server.py*' -or $_.CommandLine -like '*backend/server.py*') -and
                   ($_.CommandLine -like '*AeroWeaver*' -or $_.ExecutablePath -like '*Miniconda*') } |
    ForEach-Object { Add-Target $_.ProcessId 'AeroWeaver backend' }

Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
    Where-Object { ($_.CommandLine -like '*backend/run_server.py*' -or $_.CommandLine -like '*backend/server.py*') -and $_.CommandLine -like '*AeroWeaver*' } |
    ForEach-Object { Add-Target $_.ProcessId 'AeroWeaver PowerShell console' }

if (-not $targets.Count) {
    Write-Host '没有发现本套 AeroWeaver / SEAD-AW 残留进程。'
    return
}
Write-Host '将结束以下本套进程：'
$targets.Values | ForEach-Object {
    Write-Host ("  PID {0}  {1}  [{2}]" -f $_.Process.ProcessId, $_.Process.Name, $_.Reason)
}
if (-not $Force -and -not $PSCmdlet.ShouldProcess('上述 AeroWeaver / SEAD-AW 进程', '结束')) {
    Write-Host '未执行停止。若要跳过确认，使用 -Force。'
    return
}
foreach ($entry in $targets.Values) {
    Stop-Process -Id $entry.Process.ProcessId -Force -ErrorAction Stop
    Write-Host "已停止 PID $($entry.Process.ProcessId)"
}
