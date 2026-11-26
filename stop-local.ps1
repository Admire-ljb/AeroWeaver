$ErrorActionPreference = 'Stop'
$pidFile = Join-Path $PSScriptRoot 'logs\server.pid'
if (!(Test-Path -LiteralPath $pidFile)) { Write-Host 'No saved AeroWeaver process.'; exit 0 }
$serverProcessId = [int](Get-Content -LiteralPath $pidFile)
$process = Get-CimInstance Win32_Process -Filter "ProcessId = $serverProcessId"
if (!$process) { Write-Host 'AeroWeaver is already stopped.'; exit 0 }
if ($process.ExecutablePath -ne 'D:\software\Miniconda\envs\cc\python.exe' -or $process.CommandLine -notmatch 'backend[/\\]server\.py') { throw 'Process identity changed; refusing to stop it.' }
Stop-Process -Id $serverProcessId
Remove-Item -LiteralPath $pidFile
Write-Host 'AeroWeaver stopped.'
