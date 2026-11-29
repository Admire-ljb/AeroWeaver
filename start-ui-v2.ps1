[CmdletBinding()]
param(
    [switch]$UiOnly,
    [switch]$NoBrowser,
    [string]$BackendLauncher = (Join-Path $PSScriptRoot 'run_sead_aw.ps1')
)
$ErrorActionPreference = 'Stop'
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
    if (-not (Test-Path -LiteralPath $OriginalLauncher)) {
        throw 'Backend launcher not found. Use -BackendLauncher to select it, or -UiOnly with an existing backend.'
    }
    & $OriginalLauncher -NoBrowser
}
try {
    $Status = Invoke-RestMethod 'http://127.0.0.1:5001/api/status' -TimeoutSec 10
} catch {
    throw 'Backend at 127.0.0.1:5001 is not reachable. -UiOnly starts only the frontend; start the backend first or rerun without -UiOnly.'
}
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
Write-Host 'New UI: http://127.0.0.1:5002/'
Write-Host 'Backend and bundled UI: http://127.0.0.1:5001/'
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:5002/' }
