$ErrorActionPreference = "Stop"

Write-Host "Using Python:" (python --version)
python scripts/check_repository.py
python -m compileall -q .
python -m pytest

Write-Host "mock demo smoke checks passed"
Write-Host "Start the backend with: `$env:SIM_ADAPTER='mock'; python backend/run_server.py"
