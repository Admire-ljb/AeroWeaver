# Changelog

本文件按时间倒序记录 `afsim_aei` 分支每次迭代与 PR 合入的核心变更，供快速回溯、代码评审与验收复盘；`README.md` 仅保持当前能力概览与快速启动说明，不再堆砌历史流水。

---

## [2026-12-28] A03/A04 联调收口 + 外部重型机 MCP 自主清场闭环

### 新增（Added）
- **独立外部重型机 MCP 智能体演示脚本**（`scripts/demos/external_strike_agent.py`）：作为独立 MCP 客户端连入 `:5001/mcp/`，完整跑通 5 阶段闭环（无效 Token `UNAUTHORIZED` 门禁验真 → 每 2s 轮询 `sim_get_status` / `commander_get_situation` → 窗口成熟自主调用 `commander_issue_order("CLEARANCE")` → 战后走 `query_entity_state` / `query_request_receipt` 溯源核验）。
- **清场审批卡片自动同步**（`frontend/src/App.jsx`、`ExternalAgentDecisionCard.jsx`）：当外部 MCP 智能体自主下发清场（或指挥官通过输入框/快捷按钮清场）后，`:5002` 清场请示卡片自动切为绿色「已由外部智能体（MCP）自主清场 · 已生效」，顶部请示提醒条同步收起。
- **变更日志存档规范**（`CHANGELOG.md`）：沉淀敏捷迭代记录，保持 `README.md` 精简。

### 改进与修复（Changed & Fixed）
- **A03 显控对接 A04 只读查询内核**（`backend/app/routers/a03_console.py`）：配置 `AEROWEAVER_A04_TOKENS` + `AEROWEAVER_A04_RAW_ROOT` 时，`/api/a03/entity-state` 与 `/api/a03/receipt` 直连 `a04_query_service`；修复真实运行包回执筛选（仅取 `aei.afsim.control_result.v1` 并按 `telemetry.csv` 映射 `UAV_1~8`），区分实时与归档 `run_id` 显示。
- **「接入」页签减噪优化**（`AgentAccessPanel.jsx`、`EntityTraceCard.jsx`、`a03Panels.css`）：将 `run_id / 数据来源 / 请求号 / 去重统计` 收入悬浮气泡（Hover Popover），移除实时副标题与空列表占位提示。
- **反辐射终端撞击触发距离收紧**（`backend/sead/doctrine.py`）：`ARM_IMPACT_RANGE_KM` 由 `3.0 km` 调整为 `1.0 km`，提升 AFSIM 画面撞击观感（SEAD 单测 41/41 通过）。

---

## [2026-12-28] PR #4 · A04 只读查询内核与 MCP 服务（`e88a321`）

### 新增（Added）
- **A04 只读查询服务内核**（`backend/app/a04_query_service.py`）：支持离线夹具 / 历史 `raw` 运行包 / 在线内存态三模式查询，提供 `Token` 白名单鉴权与四态显式返回（`OK / MISSING_FRAME / UNKNOWN_ENTITY / UNAUTHORIZED`）。
- **MCP 只读工具扩充至 11 个**（`backend/app/mcp_server.py`）：在原有 8 个 `commander_*` 工具基础上补齐 `query_entity_state`、`query_request_receipt`、`sim_get_status`（共 69 项 A04+MCP 回归测试全绿）。
- **接口契约与环境模板**：新增 `docs/a04-mcp-query-api.md`、`tests/fixtures/a04_offline_sample.json`、`.env.example`，更新 `batch_runner_mcp.py` 透传 A04 Token。

---

## [2026-12-26] 一键采集评测流水线与 `docs/` 瘦身（`dfa2e03` ~ `d901e97`）

- 新增 `scripts/experiments/run_batch_and_eval.ps1`，一键贯通「上游跑批采集 → 下游离线评测汇总」，支持本机 `.env.local.ps1`（已入 `.gitignore`）零硬编码运行；新增 `results/README.md`。
- 清理 `docs/` 下 12 个历史冗余/原论文附录文件（-3.3 MB），修复死链并保持仓库轻量化。

---

## [2026-12-25] PR #3 · I09 裁决溯源与 R04 离线评测（`c0dd8de`）

- 合入 `scripts/eval/task_evaluator.py`（支持单轮离线评测 + `--batch` 多轮批次汇总 JSON/CSV）、`scripts/eval/verify_engagement_samples.py`、`docs/i09/model_capability_registry.json`、`docs/r04-dead-eval-metrics.md`。
- 测试夹具 `tests/fixtures/r04_cases/` 瘦身至 895 KB（26 项 pytest 回归通过，重复运行 SHA-256 逐字节一致）。

---

## [2026-12-24] A03 综合显控 `:5002` 四大核心改造（`3df8671` / `db857da`）

- **态势/接入**：新增 `EntityTraceCard`（`● 实时运行` / `⏪ 历史回放` 时间轴 + 缺帧显式告警）与 `AgentAccessPanel`（全中文 MCP 服务清单 + 两步式查询回执对账台 + 防逆序串位与去重）。
- **指挥通信**：新增 `UAV-7` 外部智能体 4 步决策卡与基于真实战况（雷达全灭或反辐射耗尽）的跨页签清场审批条；同伴链路随战损实时断链。
- **日志与界面清理**：默认折叠连续正常 `ACCEPTED` 航路日志，移除遗留 AirSim 切换与冗余英文按钮。

---

## [2026-12-21] PR #2 · 自动化批量采集与多轮稳定（`187ccb4` ~ `d2f8aa2`）

- 合入批量采集脚本、主键去重录制（`telemetry.csv / events.jsonl / manifest.json`）、4 大类行为指标与 `/api/adapter/reconnect` 多轮重启修复。
- 根治多轮重启竞态（`ac0d599`）与显控日志分级修正（`d2f8aa2`）。
