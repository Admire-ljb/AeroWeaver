# Stop only this repository's UI v2, backend, scenario and bridge processes.
# Review the exact PID list and confirm before anything is terminated.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param(
    [switch]$Force,
    [string]$AfsimBin = 'E:\pastar\AFSIM\afsim2.9_src\bin'
)
$ErrorActionPreference = 'Stop'
$Repo = $PSScriptRoot
$Runtime = Join-Path $Repo 'runtime\xio_sead'
$Vite = Join-Path $Repo 'frontend-v2\node_modules\vite\bin\vite.js'
$targets = @{}
function Add-Target([int]$Id, [string]$Reason) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$Id" -ErrorAction SilentlyContinue
    if ($process) { $targets[$Id] = @{ Process = $process; Reason = $Reason } }
}
Get-CimInstance Win32_Process -Filter "Name='warlock.exe' OR Name='mission.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*cluster_sead_aw*' -and $_.ExecutablePath -eq (Join-Path $AfsimBin $_.Name) } |
    Where-Object { $_.CommandLine -like "*cluster_sead_aw_scenario.txt*" -or $_.CommandLine -like "*cluster_sead_aw_headless.txt*" } |
    ForEach-Object { Add-Target $_.ProcessId 'SEAD-AW scenario process' }
Get-CimInstance Win32_Process -Filter "Name='aei_state_bridge.exe' OR Name='aei_state_bridge_dead.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -like "$Runtime*" } |
    ForEach-Object { Add-Target $_.ProcessId 'SEAD-AW repository bridge' }
Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$Vite*" } |
    ForEach-Object { Add-Target $_.ProcessId 'UI v2 Vite preview' }
Get-NetTCPConnection -LocalPort 5001 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" -ErrorAction SilentlyContinue
    if ($process -and $process.CommandLine -like '*backend/server.py*' -and $process.CommandLine -like "*$Repo*") {
        Add-Target $_.OwningProcess 'AeroWeaver backend listener'
    }
}
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*Set-Location -LiteralPath '$Repo'*" -and $_.CommandLine -like '*backend/server.py*' } |
    ForEach-Object { Add-Target $_.ProcessId 'AeroWeaver PowerShell console' }
if (-not $targets.Count) { Write-Host '没有发现本仓库的 UI v2 / SEAD-AW 残留进程。'; return }
Write-Host '将结束以下本仓库进程：'
$targets.Values | ForEach-Object { Write-Host ("  PID {0}  {1}  [{2}]" -f $_.Process.ProcessId, $_.Process.Name, $_.Reason) }
if (-not $Force -and -not $PSCmdlet.ShouldProcess('上述本仓库 AeroWeaver / SEAD-AW 进程', '结束')) { return }
foreach ($entry in $targets.Values) {
    Stop-Process -Id $entry.Process.ProcessId -Force -ErrorAction Stop
    Write-Host "已停止 PID $($entry.Process.ProcessId)"
}
