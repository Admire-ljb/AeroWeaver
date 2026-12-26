<#
.SYNOPSIS
    一键串行执行「上游自动跑批采集 (PR #2) → 下游离线评测汇总 (PR #3)」。

.DESCRIPTION
    自动加载仓库根目录的本机私有环境配置 .env.local.ps1（已在 .gitignore 中忽略，
    不提交至 Git），依次调用：
      1) scripts/experiments/batch_runner.py   —— 多轮自动跑批采集
      2) scripts/eval/task_evaluator.py        —— 批次级汇总 (JSON + CSV) 与逐轮成绩单

    评测结果统一落盘到本次新产出批次目录的 eval/ 子目录内，避免串批或覆盖历史文件。

.EXAMPLE
    # 默认跑 2 轮并自动评测汇总
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\experiments\run_batch_and_eval.ps1

.EXAMPLE
    # 跑 10 轮并自定义条件标签，跑完直接打开 CSV
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\experiments\run_batch_and_eval.ps1 -Rounds 10 -Condition "baseline-10r" -OpenCsv

.EXAMPLE
    # 仅对已有批次目录重跑下游离线评测（不启动仿真）
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\experiments\run_batch_and_eval.ps1 -BatchDir .\results\batch_runs\batch_20261226T022139Z_f531a7
#>

[CmdletBinding()]
param(
    [int]$Rounds = 2,
    [string]$Condition = '',
    [double]$ClockRate = 4.0,
    [int]$SimMinutes = 30,
    [string]$BatchDir = '',
    [switch]$SkipPerRoundReports,
    [switch]$OpenCsv
)

$ErrorActionPreference = 'Stop'

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Push-Location $RepoRoot
try {
    # 1. 自动加载本机私有环境配置（如存在）
    $LocalEnvFile = Join-Path $RepoRoot '.env.local.ps1'
    if (Test-Path -LiteralPath $LocalEnvFile) {
        . $LocalEnvFile
        Write-Host "[pipeline] 已加载本机环境配置：.env.local.ps1" -ForegroundColor Cyan
    }

    # 解析 Python 可执行路径
    $PythonExe = if ($env:AEROWEAVER_PYTHON) { $env:AEROWEAVER_PYTHON } else { 'python' }

    $TargetBatch = ''

    if ([string]::IsNullOrWhiteSpace($BatchDir)) {
        # 全流程模式：校验必须的环境变量（不硬编码任何个人路径）
        $RequiredVars = @(
            'AFSIM_BIN',
            'AEROWEAVER_PYTHON',
            'AEROWEAVER_RUNTIME_DIR',
            'AEROWEAVER_SCENARIO_DIR'
        )
        $MissingVars = @()
        foreach ($varName in $RequiredVars) {
            $val = [Environment]::GetEnvironmentVariable($varName)
            if ([string]::IsNullOrWhiteSpace($val)) {
                $MissingVars += $varName
            }
        }
        if ($MissingVars.Count -gt 0) {
            Write-Host "[pipeline] 缺少必要的本机环境变量：$($MissingVars -join ', ')" -ForegroundColor Red
            Write-Host "[pipeline] 请在仓库根目录创建 .env.local.ps1（已加入 .gitignore）或在当前终端设置上述变量后重试。" -ForegroundColor Yellow
            exit 2
        }

        if ($Rounds -lt 1) {
            throw "参数 -Rounds 必须 >= 1，当前值：$Rounds"
        }

        $env:AEROWEAVER_AFSIM_RECORD = '1'
        if ([string]::IsNullOrWhiteSpace($Condition)) {
            $Condition = "pipeline-$Rounds-rounds"
        }

        # 跑批前记录已有批次目录，避免误评旧批次
        $BatchRunsRoot = Join-Path $RepoRoot 'results\batch_runs'
        $ExistingNames = @{}
        if (Test-Path -LiteralPath $BatchRunsRoot) {
            Get-ChildItem -LiteralPath $BatchRunsRoot -Directory | ForEach-Object {
                $ExistingNames[$_.Name] = $true
            }
        }

        $RestartCmd = "powershell -ExecutionPolicy Bypass -File scripts/experiments/sim_ctl.ps1 -Action restart-sim -ClockRate $ClockRate -SimMinutes $SimMinutes -Record"
        Write-Host "[pipeline] 第 1/2 步：启动上游自动跑批（轮数=$Rounds，条件=$Condition，倍速=$ClockRate，上限=${SimMinutes}min）" -ForegroundColor Green

        & $PythonExe .\scripts\experiments\batch_runner.py `
            --rounds $Rounds `
            --condition $Condition `
            --sim-restart-cmd $RestartCmd

        if ($LASTEXITCODE -ne 0) {
            throw "上游跑批脚本 batch_runner.py 异常退出（exit=$LASTEXITCODE），已中止后续评测。"
        }

        if (-not (Test-Path -LiteralPath $BatchRunsRoot)) {
            throw "未找到批次输出根目录：$BatchRunsRoot"
        }

        $NewBatches = Get-ChildItem -LiteralPath $BatchRunsRoot -Directory |
            Where-Object { -not $ExistingNames.ContainsKey($_.Name) } |
            Sort-Object LastWriteTime -Descending

        if (-not $NewBatches -or $NewBatches.Count -eq 0) {
            throw "跑批结束但未检测到新生成的 batch_* 目录，已中止评测以避免误评旧批次。"
        }
        $TargetBatch = $NewBatches[0].FullName
        Write-Host "[pipeline] 已锁定本次新产出批次：$TargetBatch" -ForegroundColor Cyan
    }
    else {
        if (-not (Test-Path -LiteralPath $BatchDir)) {
            throw "指定的批次目录不存在：$BatchDir"
        }
        $TargetBatch = (Resolve-Path -LiteralPath $BatchDir).Path
        Write-Host "[pipeline] 仅评测模式：目标批次 $TargetBatch" -ForegroundColor Cyan
    }

    # 2. 下游离线评测与批次汇总
    $EvalDir = Join-Path $TargetBatch 'eval'
    New-Item -ItemType Directory -Force -Path $EvalDir | Out-Null

    $SummaryJson = Join-Path $EvalDir 'batch_eval_summary.json'
    $SummaryCsv  = Join-Path $EvalDir 'batch_eval_summary.csv'

    Write-Host "[pipeline] 第 2/2 步：运行下游离线评测汇总（task_evaluator.py --batch）" -ForegroundColor Green
    & $PythonExe .\scripts\eval\task_evaluator.py --batch $TargetBatch --out $SummaryJson --csv $SummaryCsv
    if ($LASTEXITCODE -ne 0) {
        throw "下游批次汇总 task_evaluator.py --batch 执行失败（exit=$LASTEXITCODE）。"
    }

    $RoundCount = 0
    if (-not $SkipPerRoundReports) {
        $RoundDirs = Get-ChildItem -LiteralPath $TargetBatch -Directory -Filter 'round_*' | Sort-Object Name
        foreach ($rd in $RoundDirs) {
            $RoundOut = Join-Path $EvalDir "$($rd.Name)_eval_report.json"
            & $PythonExe .\scripts\eval\task_evaluator.py $rd.FullName --out $RoundOut
            if ($LASTEXITCODE -ne 0) {
                throw "单轮评测失败：$($rd.Name)（exit=$LASTEXITCODE）。"
            }
            $RoundCount++
        }
    }

    # 3. 终端打印核心成绩总览
    $Summary = Get-Content -LiteralPath $SummaryJson -Raw -Encoding UTF8 | ConvertFrom-Json
    $Ms = $Summary.metrics_summary
    Write-Host ""
    Write-Host "================ 批次离线评测总览 ================" -ForegroundColor Cyan
    Write-Host ("批次编号         : {0}" -f $Summary.batch_id)
    Write-Host ("总轮数 / 通过率  : {0} 轮 / {1:P1}" -f $Summary.total_rounds, $Summary.pass_rate)
    Write-Host ("红方平均摧毁率   : {0:P1} (min={1}, max={2})" -f $Ms.red_nodes_destroyed_ratio.mean, $Ms.red_nodes_destroyed_ratio.min, $Ms.red_nodes_destroyed_ratio.max)
    Write-Host ("蓝方平均存活数   : {0} / 8 (平均战损率 {1:P1})" -f $Ms.blue_survivors.mean, $Ms.blue_loss_rate.mean)
    Write-Host ("武器平均命中率   : {0:P1}" -f $Ms.weapon_hit_rate.mean)
    Write-Host ("单目标平均耗弹   : {0} (min={1}, max={2})" -f $Ms.single_target_ammo.mean, $Ms.single_target_ammo.min, $Ms.single_target_ammo.max)
    Write-Host ("ROE 违规总数     : {0}" -f $Ms.roe_violations_total)
    Write-Host ("异常轮次数量     : {0}" -f @($Summary.failed_rounds).Count)
    Write-Host ("批次汇总 JSON    : {0}" -f $SummaryJson)
    Write-Host ("批次汇总 CSV     : {0}" -f $SummaryCsv)
    if (-not $SkipPerRoundReports) {
        Write-Host ("单轮成绩单数量   : {0} 份（{1}）" -f $RoundCount, $EvalDir)
    }
    Write-Host "==================================================" -ForegroundColor Cyan

    if ($OpenCsv -and (Test-Path -LiteralPath $SummaryCsv)) {
        Start-Process -FilePath $SummaryCsv
    }
}
finally {
    Pop-Location
}
