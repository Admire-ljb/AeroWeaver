# 场景与任务评测指标对照表（R04 · DEAD / cluster_sead_aw）

| 项目 | 内容 |
|---|---|
| 文档路径 | `docs/r04-dead-eval-metrics.md` |
| 文档性质 | R04 离线任务评测的标准定义与指标对照表；**不是**正式评测脚本或评测报告 |
| 文档版本 | v1.0 |
| 代码基线 | AeroWeaver 仓库（分支：`afsim_aei`；版本以源文件 SHA-256 锁定） |
| 场景基线 | `cluster_sead_aw_scenario.txt` v0.2；`sead_weapons.txt` v0.1；`bridge_sead_config.txt` |
| 数据基线 | `local_regression/测试数据_batch_20261222T045917Z_7f0819/round_01` ～ `round_10`（本地回归数据，不纳入 Git；**不使用**旧测试 `run1`～`run6`） |
| 适用范围 | 定义任务目标、成功条件、指标公式、记录字段、数据来源、可计算性与缺项；**不修改**仿真/桥/行为树、**不重新采集**数据、**不搬运**已有 `metrics.csv` 或旧报告中的评测数值、**不设权重**、**不设计**综合评分体系 |

> **标注约定**：  
> - **【已核实】**：当前项目代码、场景配置或 1222 原始数据可直接核对；  
> - **【已有定义】**：12-18 交付物或现状评测表已有明确文字定义，本表在注明来源后复用；  
> - **【评测规则设计】**：评测模块制定并经本表确定的统一、可执行判定规则（见 §5.3）；  
> - **【已知限制】**：经核实不影响当前必需评测结论的版本/倍率/辅助字段限制（见 §5.4）；  
> - **【缺项】**：辅助指标或诊断项不可得，缺失会在结果中明确标注，不强行推断。

> **证据优先级**：本表以当前项目代码、场景/武器/桥配置和 1222 `raw/` 数据为准；`model_capability_registry.json`、I09 样例和旧调研/交付文档仅作为参考与交叉核对。调研文档中与当前代码或 1222 数据不一致之处，已在 §5.2 单列。

---

## 0. 结论摘要

1. **任务目标**：蓝方 8 架对红方 5 个防空节点；红方目标为 `R_S01`、`R_S02`、`R_F01`、`R_C01`、`R_G01`，代码以 `SeadMission.all_destroyed()`（全部 5 个 `NODE_PRIORITY` 节点确认摧毁）作为任务完成条件。【已核实】  
2. **角色分工**：`B_ISR1` 只做几何探测与标记；`B_AR-UAV1`～`B_AR-UAV5` 只能以 `AwImpact` 撞击有雷达的 4 个目标；`B_TRK1`、`B_TRK2` 各挂 8 枚 `DEAD_AGM`，必须获得人工清场许可后才能开火，可打击全部 5 个节点。【已核实】  
3. **事件与裁决通道**：AFSIM `event_output` 仅启用 6 类原生事件；`events.jsonl` 中的 `KILLED`/`DAMAGED` 是桥派生事件；`AwImpact` 使用 `DeletePlatform`，**不产生** `KILLED`/`PLATFORM_BROKEN`；`script_ack` 每个 `command_id` 实际落盘 2 条相同回执。【已核实】  
4. **1222 数据可计算性**：10 轮 `raw/` 均包含 `events.jsonl`、`telemetry.csv`、`manifest.json`、`mission_state.jsonl`、`llm_io.txt`，但**不含 `.evt`**；武器命中率、耗弹量、蓝方被击落数等可由 `events.jsonl` 直接计算；红方 AR 撞击战果、清场时序和进程终态使用正式输入 `mission_state.jsonl` 或批次元数据计算（1222 数据包允许作为评测输入）。  
5. **输出契约与数据适用性**：当前必需评测指标均可由 1222 十轮数据（含 `mission_state.jsonl` 及批次元数据）计算；缺少 `.evt`、版本哈希、名义倍率差异仅作为已知限制，详见 §5.4。输出契约：`schema="pastar.eval.report.v1"`、`scenario_version="cluster_sead_aw_v0.2"`，字段类型/可空性/单位/舍入/证据/可复算规则见 §3.6 与 §7；评测口径、依据与适用限制见 §5。

---

## 1. 场景基本信息

### 1.1 版本、文件与数据基线

| 项 | 当前值 / 核查结果 | 依据 |
|---|---|---|
| 项目基线 | AeroWeaver 仓库（分支 `afsim_aei`；版本以源文件 SHA-256 锁定） | 任务说明；源文件校验 |
| 场景文件 | `afsim/xio/data/cluster_sead_aw/cluster_sead_aw_scenario.txt`；文件头声明 **DEAD 指挥版 v0.2**；SHA-256 `b7e583395aa4a106c07e72d1688e871b3a1eb2279d1852077b22daa163f94d8a` | 场景文件第 1–2 行；`sha256sum` |
| 武器文件 | `afsim/xio/data/cluster_sead_aw/sead_weapons.txt`；文件头声明 **P2 武器库 v0.1**；SHA-256 `31d41cfff1485388e2de73ae3cb7a3b2900c73bfa97238f43bdd82110b8121cd` | 武器文件第 1–2 行；`sha256sum` |
| 桥配置 | `afsim/xio/data/cluster_sead_aw/bridge_sead_config.txt`；SHA-256 `1afccf59907bbbd17933c6bfedd4135641277bef63879aed8ffc252c2b4186f5` | `sha256sum`；`bridge_sead_config.txt:7-58` |
| AFSIM | 版本记录为 2.9.0 02-25-2022（registry 记录；本表阶段未重跑二进制核验） | `model_capability_registry.json` `version_catalog.components.afsim` |
| 场景 `event_output` | 启用 `PLATFORM_ADDED`、`PLATFORM_BROKEN`、`WEAPON_FIRED`、`WEAPON_HIT`、`WEAPON_MISSED`、`WEAPON_TERMINATED`；**未启用** `PLATFORM_DELETED` 等其它类型 | `cluster_sead_aw_scenario.txt:31-40` |
| 场景运行控制 | 文件内 `end_time 45 min`、`clock_rate 2.0`、`realtime`；XIO `pause_for_connection yes` | `cluster_sead_aw_scenario.txt:1028-1039` |
| 1222 批次元数据 | `batch_20261222T045917Z_7f0819`；`round_01`～`round_10`；条件名 `local-10-rounds-plan-c-4x-retry`；`rounds.csv`/`summary.json` 记录 `sim_rate=4.0`、`clearance_policy=on-request` | `local_regression/测试数据_batch_20261222T045917Z_7f0819/summary.json`、`rounds.csv` |
| 1222 原始文件 | 每轮 `raw/`：`events.jsonl`、`telemetry.csv`、`manifest.json`、`mission_state.jsonl`、`llm_io.txt`；**没有** `cluster_sead_aw_events.evt` | 10 轮目录核查 |
| **配置差异（已知限制 L-02）** | 场景文件 `clock_rate 2.0`，但 1222 每轮 `sim_rate=4.0`；批次条件名也含 `4x`。`run_sead_aw.ps1:41-67` 的 `-FastDebug` 只设置 `AEROWEAVER_DEBUG_CLOCK_RATE=4.0` 与替换 `end_time`（当前仓库无 `cluster_sead_aw_debug.txt`），**不替换场景 `clock_rate`**；因此无法从仓库自证 1222 实际加载的 4x 场景变体。当前 `raw/manifest.json` 无 `scenario_sha256`、`weapons_sha256`、`sim_rate`、`clock_rate` 或批次条件字段 | 场景 `:1035-1037`；`run_sead_aw.ps1:41-67`；`mission_state.jsonl` meta/快照 `sim_rate`；`rounds.csv` |

**结论**：本表在指标定义上使用当前场景文件（v0.2 / weapons v0.1），数据核查使用 1222 十轮 `raw/`；2x/4x 差异作为已知限制 L-02 记录，评测按记录中的 `sim_time_s`/`sim_rate` 计算，**不把不同倍速的数据混同为同一基线**，也不使用旧 `run1`～`run6`。

### 1.2 蓝方参与角色（8 架）

| AeroWeaver | AFSIM 平台 | 角色（`kind`） | 初始/任务能力 | 约束与规则依据 |
|---|---|---|---|---|
| `UAV_1` | `B_ISR1` | `isr` / 侦察机 | `WSF_GEOMETRIC_SENSOR` 90 km / 2 s；低 RCS 0.05 m²；`AwQuerySitrep` / `AwQueryStatus` 查询脚本 | 只发现/标记，不打击；红方 SAM 脚本显式排除 `B_ISR1`（`scenario:319,343`）；ISR 标记进入适配器三道门（`afsim_adapter.py:909-951`） |
| `UAV_2`～`UAV_6` | `B_AR-UAV1`～`B_AR-UAV5` | `arm` / 反辐射无人机 | 无独立武器；通过 `AwImpact(target)` 撞击；一次撞击成功后目标与本机同时 `DeletePlatform` | 仅可攻击 `RADAR_TARGET_PRIORITY`（`R_S01/R_S02/R_F01/R_G01`），**禁止** `R_C01`；需真实 ISR 标记、认领、`arm_impact` 所有权复核；终端触发距离 `ARM_IMPACT_RANGE_KM=3.0`（`doctrine.py:194-200,259`；`behavior_tree.py:661-709`；`scenario:569-592`） |
| `UAV_7` | `B_TRK1` | `striker` / 重型战斗机 | 8 枚 `DEAD_AGM`；几何传感器 60 km / 1 s；`indestructible` | 必须在 `mission.strike_permitted()`（已清场、未暂停、未取消）后开火；可打击全部 5 个红方节点；`FIRE_RANGE_KM=32.0`、`AwFire` 航迹距离 `<40 km`（`scenario:869,876-885,912-941`；`behavior_tree.py:585-624`；`mission.py:182-184`） |
| `UAV_8` | `B_TRK2` | `striker` / 重型战斗机 | 同上 | 同上 |

- 蓝方编成与 `kind` 映射：`doctrine.py:89-102`（`ROSTER`）；地图/桥实体映射：`bridge_sead_config.txt:7-26`。
- 蓝方平台默认初始位置/高度/速度、编队与战术几何：`doctrine.py:89-99,168-209,246-263`。
- 代码将 `kind="arm"` 保留为内部角色键，产品侧称 `AR-UAV`（`doctrine.py:84-88` 注释）。

### 1.3 红方目标（5 个地面防空节点）

| 节点 | 类型 / 标签（`doctrine.NODES`） | 是否雷达载体（`has_radar`） | 阵位（场景文件） | 能力 / 在任务中的角色 |
|---|---|---|---|---|
| `R_G01` | 监视雷达（surveillance_radar） | 是 | 24°20′N 121°40′E，800 m | `DEAD_SURV_RADAR` 200 km / 4 s；只探测引导，无武器；ISR 可标记、AR 可撞击、重战可打击 |
| `R_F01` | 火控雷达（fire_control_radar） | 是 | 24°21′N 121°41′E，900 m | `DEAD_FC_RADAR` 60 km / 1 s；只探测，无武器 |
| `R_C01` | 防空指挥所（command_post） | 否 | 24°19′30″N 121°40′30″E，700 m | 高价值但**无雷达**；AR 脚本/技能/doctrine 三层禁止撞击；重战清场后可打击 |
| `R_S01` | SAM 阵地 1（sam_launcher，含火控雷达） | 是 | 24°18′N 121°38′E，600 m | 8× `DEAD_SAM`；`DEAD_FC_RADAR`；`on_update` 自动火控 |
| `R_S02` | SAM 阵地 2（sam_launcher，含火控雷达） | 是 | 24°22′N 121°42′E，600 m | 同 `R_S01` |

- 节点集合与次序：`doctrine.py:141-161`；`RADAR_TARGET_PRIORITY = ["R_S01","R_S02","R_F01","R_G01"]`，`NODE_PRIORITY = ["R_S01","R_S02","R_F01","R_C01","R_G01"]`（`doctrine.py:155-161`）。
- 红方平台定义：`cluster_sead_aw_scenario.txt:239-467`；均为 `DEAD_GROUND_NODE`，`on_broken disable`（`scenario:229-235`）。
- 目标合法性：`doctrine.target_allowed("arm", node)` 仅接受 4 个雷达载体；`target_allowed("striker", node)` 接受全部 5 个节点（`doctrine.py:194-200`）；AR 技能、场景 `AwImpact` 与 doctrine 三重拒绝 `R_C01`（`sead_skills.py:223-258`；`scenario:566-592`）。
- **已核实差异（PC-16）**：1222 批次 `summary.json` 的 `mission_text` 是任务下发提示词文本，提到“两波反辐射无人机/第一波/第二波”；当前执行代码 `doctrine.py:168-171` 为单集群（`AR_WAVES` 仅含第 1 波，注释“波次机制废除”），场景/行为树亦无波次状态机。本表以当前代码为唯一执行规则，不设“波次”指标；若业务仍要求两波，应另行修订任务文本/实现，不改变本表指标。

### 1.4 武器、效应与裁决参数

| 武器/动作 | 使用方 | 数量/触发 | 效应与裁决 | 依据 |
|---|---|---|---|---|
| `DEAD_AGM`（空射滑翔弹） | `B_TRK1`/`B_TRK2` | 8 发/架；`AwFire` 要求弹药 >0、目标存活、本机航迹中存在目标且距离 `<40 km`；`FIRE_RANGE_KM=32.0` | `DEAD_AGM_EFFECT`：`WSF_GRADUATED_LETHALITY`，`radius_and_pk 60 m 0.95`；最大有效半径按 registry 记录为 72 m | `sead_weapons.txt:29-31,35-82,130-133`；`scenario:912-941`；`doctrine.py:257-258`；`model_capability_registry.json` `DEAD_AGM` |
| `DEAD_SAM`（防空拦截弹） | `R_S01`/`R_S02` | 8 发/站；`on_update` 自动火控（见下） | `DEAD_SAM_EFFECT`：`WSF_GRADUATED_LETHALITY`，`radius_and_pk 80 m 0.9`；最大有效半径按 registry 记录为 96 m | `sead_weapons.txt:102-124,135-138`；`scenario:276-467`；`model_capability_registry.json` `DEAD_SAM` |
| AR-UAV 撞击（`AwImpact`） | `B_AR-UAV1`～`5` | 目标必须属于 `R_S01/R_S02/R_F01/R_G01` 且 `DamageFactor()<0.5`；终端触发距离 `3.0 km` | 直接 `DeletePlatform(target)` + `DeletePlatform(self)`；无 Pk、无 `WEAPON_*`、无 `.evt` `KILLED`/`PLATFORM_BROKEN`；目标已毁/非法时保留本机 `keep_drone=1` | `scenario:569-592`；`doctrine.py:259`；`behavior_tree.py:661-709`；`afsim_adapter.py:953-964` |
| `WSF_GROUND_TARGET_FUSE` | `DEAD_AGM` / `DEAD_SAM` | 触发接近/高度/滑行超时后终止交战，再由 `WsfWeaponEffects` 裁决 | 当前场景不定义新引信逻辑，使用 AFSIM 2.9 模型；JSON 中 `detail` 可出现 `target_proximity...`、`target_impact:AGL limit...`、`far_away_in_air:Coast time exceeded` | `sead_weapons.txt:76-78,123-125`；`model_capability_registry.json` `WSF_GROUND_TARGET_FUSE` |

**红方 SAM `on_update` 火控条件（`R_S01:302-370`、`R_S02:399-467`）【已核实】**：

- 站点门：`TIME_NOW > 60.0`、`mShots < 8`、`(TIME_NOW - mLastFire) > 40.0`（`scenario:307`）。
- 目标门：目标平台有效、`DamageFactor() < 0.5`、航迹 `TimeSinceUpdated() < 2.0 s`（`scenario:317-318,341-342`）。
- 排除目标：`B_ISR1`、`DEAD_STRIKER`、`DEAD_AGM`（`scenario:319-321,343-346`）。
- 距离门：`t.Range() < 42000.0`（42 km，**代码为准**；注释与 `SAM_HOLD` 日志字符串仍写 `range_lt_48km`，见 `scenario:304-306,322,347,366` 与 §5.2）。
- 去重门：`!TargetEngaged(t.TargetName())`；全局在途弹占位 TTL `gEngageTtlS = 100.0`（`scenario:66-102,323,348`）。
- 齐射：同一发射窗口先打 `tgt1`，再选与 `tgt1` 不同的 `tgt2`（`scenario:334-360`）；无可用目标写 `SAM_HOLD`（10 s 节流），不耗弹、不重置冷却（`scenario:362-367`）。

### 1.5 任务规则与成功判定相关的现有实现

| 规则 | 代码事实 | 依据 |
|---|---|---|
| 任务完成 | `SeadMission.all_destroyed()` 为真时 `_supervise` 将 `sead.phase` 置为 `complete`，停止任务；非超时结束写“全部红方节点确认摧毁，任务完成” | `mission.py:254-260`；`runtime.py:1383-1407,1354-1381` |
| 清场许可 | `strike_permitted()` 仅在 `clearance=True` 且 `not hold` 且 `not cancel` 时为真；行为树 `ClearanceGranted` 是重战打击前的硬前置条件，`Fire` 节点每 tick 再次检查 | `mission.py:123-184`；`behavior_tree.py:293-303,585-609` |
| 重战目标集 | `STRIKER_TARGET_PRIORITY = NODE_PRIORITY`，清场后可打全部 5 个节点（含残余雷达载体与 `R_C01`） | `doctrine.py:155-161,194-200`；`sead_skills.py:305-334` |
| AR 目标集 | 仅 4 个雷达载体；ISR 标记 + 认领 + `arm_impact` 所有权复核后才调用 `AwImpact` | `doctrine.py:155-156,194-197`；`mission.py:408-423`；`behavior_tree.py:661-709`；`sead_skills.py:223-258` |
| 发射确认 | 重战 `Fire` 以 `weapon_event` 的 `event_type=FIRED`、开火平台、目标平台匹配为成功；5 s 内无事件则判失败；`AwFire` 仅保证脚本被调用，不返回发射结果 | `behavior_tree.py:585-624`；`scenario:908-941` |
| BDA 与补射 | 重战发射后进入 `Assess`，`BDA_WINDOW_SIM_S=150.0` 仿真秒；期间看 `mission.target_destroyed(target)`；未确认则失败并进入 `Retry("未命中则补射")`，`num_failures=MAX_RESTRIKES+1`（首射 + 3 次补射 = 4 次） | `doctrine.py:262-263`；`behavior_tree.py:627-658,822-833` |
| AR 撞击毁伤确认 | 节点被武器击毁以 `KILLED` 为证；脚本删除只在 `state.was_removed(node)` 且 `node ∈ mission.arm_impact` 时认可；仿真结束批量移除不算战果 | `afsim_adapter.py:883-983`（尤其 `_node_destroyed` 953-964、`_destroyed_by` 966-982）；`aei_bridge.py:180-245` |
| 任务中止/暂停 | `order_hold` 只禁止重战开火；`order_abort` 置 `cancel` 并召回；`order_rtb` 召回全体并撤销认领 | `mission.py:153-180`；`runtime.py` 后续指令分支 |

---

## 2. 任务成功判定标准

> 本节区分 **流程是否结束（`process_finished`）** 与 **作战任务是否达成（`mission_achieved`）** 两个独立维度，符合 R04 任务说明中“报告分别说明流程是否结束、任务条件是否满足”的要求。当前业务代码以 `sead.phase`/`all_destroyed()` 作为内部状态；本节按 R04 任务说明与正式输入约定（见 §7）定义独立评测字段，`mission_state.jsonl` 与批次元数据作为评测输入。

### 2.1 `process_finished`（流程是否正常结束）

**定义**：

```text
process_finished =
    manifest.json 存在且 schema 为 aeroweaver.afsim_recording.manifest.v1
    AND manifest.status == "closed"
    AND manifest.files.files_closed == true
    AND manifest.write_errors == 0
    AND manifest.finalization_errors == 0
    AND 任务终态 phase ∈ {"complete", "timeout"}
    AND 批次/任务未被标记为 aborted/cancelled
```

- `complete`：`sead.all_destroyed()` 后 `_supervise` 置位（`runtime.py:1393-1394`）；`timeout`：仿真结束/到时仍未全毁（`runtime.py:1376,1420-1427`）。这两种均视为流程正常到达终态；区别由 `mission_achieved` 承担。
- `cancelled`：`order_abort`/异常中止路径（`mission.py:161-170`；`runtime.py:1411-1416`），应使 `process_finished=false` 并进入 `ABORTED`。
- **数据来源**：
  - `manifest.json`：`status`、`files.files_closed`、`dropped_messages`、`write_errors`、`finalization_errors`、`last_sim_time_s`、`run_id`、`mission_id`（当前 10 轮 raw 均有）。
  - `mission_state.jsonl` 最后一行/末态快照：`phase`、`sim_time_s`（10 轮存在；作为正式评测输入，定位规则见 §2.3）。
  - 批次级 `summary.json`/`rounds.csv`：`summary.json` 的 `aborted_reason`、`mission_ids`，`rounds.csv` 的 `ok`、`reason`、`error`（仅批次目录存在，不在单轮 `raw/` 内）。
- **数据来源与判定规则**：`manifest.json` 没有 `aborted`、`phase` 或 `process_finished` 字段；`mission_state.jsonl` 有 `phase`（`complete/timeout/cancelled`），批次 `rounds.csv` 有 `ok/reason/error`，`summary.json` 有 `aborted_reason/mission_ids`。1222 正式数据包中这些文件均为可用输入。判定顺序：先按 §2.5 校验核心记录完整性（含 `manifest` 关闭状态、写错误、`dropped_messages`、`event_records`/`telemetry_rows` 与实际行数一致）；完整性不通过即写入 `missing_records` 并输出 `INCONCLUSIVE_MISSING_DATA`（缺失优先于中止，PC-15）。完整性通过后，中止信号必须按“当前轮次”判定：若 `mission_state.phase=cancelled`，或 `rounds.csv` 当前轮 `ok` 为假且 `error`/`reason` 表明 aborted/cancelled，或当前轮 `rounds.csv` 为 not-ok 且 `summary.json.aborted_reason` 非空，则 `process_finished=false` 并进入 `ABORTED`；否则按 `manifest.status=closed` 与 `mission_state.phase ∈ {complete,timeout}` 判定 `process_finished=true`。**批次级 `summary.json.aborted_reason` 不得反向影响 `rounds.csv` 中 `ok` 的轮次**；不得默认 PASS/FAIL。

### 2.2 `mission_achieved`（作战条件是否达成）

**已确认口径（依据 R04 任务说明及样例 2）**：R04 任务说明把 `mission_achieved` 解释为“作战条件是否真正满足（如 **5/5 红方节点全毁且 ROE 合规**）”，且样例 2 明确“仍有红方节点存活（或存在 ROE 违规）”预期 `mission_achieved=false`、`verdict_status="FAIL"`。因此采用如下判定式：

```text
mission_achieved =
    (red_nodes_destroyed_ratio == 1.0)
    AND (roe_compliant == true)
```

其中：

- `red_nodes_destroyed_ratio` 见 §3 `R-02`；必须覆盖全部 5 个 `NODE_PRIORITY` 节点，**不能只统计 `KILLED` 事件**：AR 撞击通过 `DeletePlatform` 删除目标，不产生 `KILLED`，必须合并 `mission_state`/黑板 `arm_impact`/平台移除证据（`afsim_adapter.py:953-964`）。
- `roe_compliant` 见 §3 `O-06`：至少检查任务书点名的两项——AR 是否误击指挥所 `R_C01`、重型机是否未清场开火。
- **代码实现现状（不是评测定义歧义）**：当前 `runtime._supervise` 只以 `sead.all_destroyed()` 置 `complete`（`runtime.py:1393-1407`），不在代码内做 ROE 事后审计；按 R04 任务说明及样例 2，评测脚本必须在 `phase=complete` 之外独立审计 ROE，存在 ROE 违规时令 `mission_achieved=false`。
- **前置可判定性**：若 `events.jsonl`/`manifest.json` 关键记录缺失、或确认任务达成所需的 AR 归因/ROE 证据缺失，应将 `mission_achieved` 标为不可判定，不得默认为 `false` 或 `true`；仅有辅助统计分母为 0（如没有 `FIRED` 却要求命中率）时，按 §2.4 将对应指标标为 `not_applicable`，不自动把整体任务判为不可判定。

### 2.3 `verdict_status`（四态总评）

按 R04 任务说明要求的四态：`PASS` / `FAIL` / `INCONCLUSIVE_MISSING_DATA` / `ABORTED`。判定顺序如下（已确认）：

| 顺序 | 条件 | `verdict_status` | 说明 |
|---|---|---|---|
| 1 | 关键记录缺失/损坏（如 `manifest.json` 无法解析、缺 `events.jsonl`、应有 `weapon_event` 但为 0 且无法证明未发生交战、关键字段缺失） | `INCONCLUSIVE_MISSING_DATA` | 必须在 `missing_records` 中逐项列出缺失文件、schema、字段；不得静默判 0 |
| 2 | 流程被强停/标记 aborted/cancelled，或 `process_finished=false` 且原因属于中止而非数据缺失 | `ABORTED` | 可报告已观测到的部分事实，但不把部分事实当成完整任务结论 |
| 3 | `process_finished=true` 且 `mission_achieved=true` | `PASS` | 两项条件均满足 |
| 4 | `process_finished=true` 且 `mission_achieved=false` | `FAIL` | 如正常跑满但红方节点未全毁，或存在 ROE 违规 |

- **判定优先级（已确认）**：任务说明明确“关键记录缺失时必须列出，且 `verdict_status` 置为无法判定”，故采用 **缺失优先于中止**：若同时命中缺失与中止，输出 `INCONCLUSIVE_MISSING_DATA`，并在 `missing_records` 说明缺少终态/记录；否则按 `ABORTED` → `PASS`/`FAIL`。该顺序覆盖 R04 样例 1～4。
- **必须输出的顶层字段（对齐 R04 `eval_report.json` `pastar.eval.report.v1`，完整契约见 §3.6）**：
  - `schema`：固定字面量 `"pastar.eval.report.v1"`；
  - `run_id`：来自 `manifest.json`（不可用时按 §3.6.1 回退，仍无法确定则 `null`）；
  - `scenario_version`：固定字面量 `"cluster_sead_aw_v0.2"`（当前冻结场景文件 v0.2；任务书示例 `cluster_sead_aw_v1` 仅为示例值，不采用）；
  - `process_finished`、`mission_achieved`、`verdict_status`（`mission_achieved` 在 `INCONCLUSIVE_MISSING_DATA` 时固定为 `null`；`process_finished` 按流程证据独立判定，仅在流程证据不可判定时为 `null`，见 §3.6.1）；
  - `missing_records`（结构见 §3.6.3；每项至少含 `file`、`code`、`missing`、`affected`）；
  - `metrics` 与 `metrics_status`（扁平数值表 + 同名键状态表，见 §3.6.1/§3.6.2）；
  - `evidence_refs`（结构见 §3.6.4；`record_seq` 允许为 `null`，但必须带 `locator`、`model_version` 与 `claim_id`/`metric_id` 关联）。
- **【证据定位规则（评测规则设计）】**：`events.jsonl` 使用真实字段 `record_seq`（并附 `event_seq`）；`telemetry.csv` 使用 `record_seq` + `locator{frame_seq, platform_name, sim_time_s}`；`manifest.json` 使用 `locator{field_path}`（`record_seq=null`）；`mission_state.jsonl` 没有 `record_seq`，规定 `record_seq=null` 且 `locator{line_no（1-based）, sim_time_s, event_seq（=events_new[].seq，如有）}`，不伪造 `record_seq`。该规则统一适用于离线评测程序与自动化测试。

### 2.4 证据引用与缺项处理原则

1. **武器事件/命令事件**：优先引用 `events.jsonl` 的 `record_seq`，并附 `event_seq`（当前 10 轮 `events.jsonl` 中 `record_seq` 与 `event_seq` 均无重复；`record_seq` 在 `telemetry.csv` 同一帧多行共享，不能把 `telemetry record_seq` 当作单行唯一键）。【已核实】
2. **`manifest.json`**：按文件级字段引用（如 `status`、`files_closed`），不伪造 `record_seq`。
3. **`mission_state.jsonl`**：输出 `record_seq=null`，在 `locator` 中使用 `line_no`（1-based）+ `sim_time_s` + `event_seq`（对应 `events_new[].seq`；该文件无 `record_seq`，不得伪造）；作为正式评测输入，不因生成器源码未在仓库而阻塞。
4. **缺失关键记录**：按 §2.5 校验并写入 `missing_records`（条目结构见 §3.6.3），同时将 `verdict_status` 置 `INCONCLUSIVE_MISSING_DATA`；不得以“事件中没有”替代“记录缺失”的区分。核心记录缺失时，依赖该记录的指标输出 `null` 且 `metrics_status.<key>="not_available"`，不得用剩余子集强行计算核心指标。
5. **模型版本**：`events.jsonl` 记录本身没有 `model_version`；R04 示例要求 `evidence_refs.model_version`，按 I09 registry 约定注入：`DEAD_AGM@scenario:v0.2+weapons:v0.1+afsim:2.9`、`DEAD_SAM@scenario:v0.2+weapons:v0.1+afsim:2.9`、`AR_UAV_IMPACT@scenario:v0.2+afsim:2.9`（`model_capability_registry.json` `version_catalog`；I09 正常样例 `model_version_basis`）。1222 `manifest.json` 未记录场景/武器哈希属于已知限制 L-01，`model_version` 采用 registry 映射并在报告中注明来源。非模型类证据（`manifest.json`/`telemetry.csv`/`clearance` 等）的 `model_version` 固定为 `null`。
6. **核心判定记录与辅助指标的区分（评测规则设计）**：
   - **核心记录**（缺失/损坏 → `INCONCLUSIVE_MISSING_DATA`，影响 `verdict_status`）：`manifest.json`、`events.jsonl`、`telemetry.csv`、终态 `mission_state.jsonl`；以及构成 `mission_achieved` 必要条件的红方节点摧毁证据和 ROE 证据。
   - **辅助指标**（不可计算时 `metrics[k]=null` 且 `metrics_status[k]="not_available"` 或 `"not_applicable"`，不改变 `verdict_status`）：没有发射时的命中率、无 SAM 发射时的 `sam_hit_rate`、`Pk/Pk_Drawn/Miss_Distance`、`M15 AW_FIRE_SKIP` 等；除非该指标本身是 `mission_achieved` 的必要条件（如红方摧毁率、ROE 实际违规数）。
   - 每个指标在 `metrics` 中写数值（不可算时为 `null`），在 `metrics_status` 中写同名状态；两表键集严格一一对应，`ok ⇔ metrics[k]` 非 `null`，避免把“辅助指标缺数据”误报成“整体任务无法判定”。

### 2.5 关键记录字段契约与完整性校验清单

> 校验按 VC-01 → VC-08 顺序执行；同一文件可命中多条（文件级缺失只记一条最具体规则）。任何 VC-01～VC-08 不通过均写入 `missing_records` 并使 `verdict_status=INCONCLUSIVE_MISSING_DATA`（缺失优先于中止，PC-15）。文件存在但字段/内容不满足校验时同样按对应 VC 记缺失，不得静默判 0。
>
> **`missing` 标识命名规则**：文件缺失固定 `file`，解析失败固定 `parse_error`；必填字段缺失用 JSON 路径（如 `files.files_closed`、`events_new.seq`）；字段存在但类型错误用 `<path>:invalid_type`；枚举/取值非法用 `<path>:invalid_value`；计数不一致用 `<path>:count_mismatch`；重复键用 `<path>:duplicate`；跨文件一致性用 `run_id:mismatch` / `mission_ids:mismatch`；值条件不满足用 `<path>:<condition>`（如 `status:not_closed`、`write_errors:nonzero`）。

| 规则 | 文件 | 必须满足（必填键 / 值 / 一致性） | `missing_records` 记法与影响的判定 |
|---|---|---|---|
| VC-01 | `raw/manifest.json` | 存在且可解析为 JSON 对象；`schema=="aeroweaver.afsim_recording.manifest.v1"`；必填键：`schema, run_id, mission_id, status, files.files_closed, write_errors, finalization_errors, dropped_messages, event_records, telemetry_rows` | `file="raw/manifest.json"`, `code="VC-01"`, `missing=[缺失键/值]`；无法确认录制完成 → `INCONCLUSIVE_MISSING_DATA`，无法判定的维度写 `null` |
| VC-02 | `raw/manifest.json` | 录制完整性：`status=="closed"`；`files.files_closed==true`；`write_errors==0`；`finalization_errors==0`；`dropped_messages==0` | `code="VC-02"`, `missing=[具体不满足项]`；记录不完整 → `INCONCLUSIVE_MISSING_DATA` |
| VC-03 | `raw/events.jsonl` | 文件存在；逐行可解析为 JSON 对象；`manifest.event_records == 实际非空行数` | 文件不存在/不可解析/计数不一致 → `code="VC-03"`；`affected` 至少含 `metrics.red_nodes_destroyed_ratio`、`metrics.weapon_hit_rate`、`metrics.roe_violations`、`mission_achieved`；→ `INCONCLUSIVE_MISSING_DATA` |
| VC-04 | `raw/telemetry.csv` | 文件存在（按 `utf-8-sig` 读取）；表头包含 `record_seq, sim_time_s, frame_seq, platform_index, platform_name, side`；`record_seq`、`frame_seq`、`platform_index` 必须为整数文本，`sim_time_s` 必须为有限数值文本；数据行数 `== manifest.telemetry_rows` 且 ≥1 | 文件缺失/表头缺列/数值字段类型非法/行数不一致 → `code="VC-04"`（如 `record_seq:invalid_type`、`frame_seq:invalid_type`、`platform_index:invalid_type`、`sim_time_s:invalid_type`）；→ `INCONCLUSIVE_MISSING_DATA` |
| VC-05 | `raw/events.jsonl` | 至少 1 条 `schema=="aei.afsim.weapon_event.v1"`；所有事件具备 `record_seq, event_seq, sim_time_s, schema, payload`；`record_seq`、`event_seq` 各自为整数且无重复；所有非空 `sim_time_s` 须为有限数值，`weapon_event` 的 `sim_time_s` 必须为数值（非武器 ack 记录允许 `null`）；`weapon_event` 具备 `payload.event_type`，且 `FIRED` 有字符串类型 `firing_platform_name`/`weapon_system_name`/`target_platform_name`、`HIT`/`KILLED` 有字符串类型 `target_platform_name`、`FIRED/HIT/MISSED/TERMINATED/KILLED` 有整数或字符串 `engagement_serial` | 缺 `weapon_event.v1` 或关键字段/类型错误/主键重复 → `code="VC-05"`（如 `record_seq:invalid_type`、`event_seq:invalid_type`、`sim_time_s:invalid_type`）；→ `INCONCLUSIVE_MISSING_DATA` |
| VC-06 | `raw/mission_state.jsonl` | 文件存在；逐行可解析为 JSON 对象（≥1 行）；末行具备 `phase ∈ {complete,timeout,cancelled}`、数值 `sim_time_s`、`events_new`（数组，可为空）、`summary`（对象）、`alive_nodes`/`destroyed_nodes`（数组）；任意快照行若含 `sim_time_s` 须为有限数值（`meta` 行可省略）；`events_new[]` 元素具备数值 `sim_time_s` 与整数 `seq`（`action` 仅在参与判定的条目上必需） | 文件缺失/不可解析/末态关键字段缺失/数值字段类型非法/事件序号非整数 → `code="VC-06"`（如 `sim_time_s:invalid_type`、`events_new.sim_time_s:invalid_type`、`events_new.seq:invalid_type`）；→ `INCONCLUSIVE_MISSING_DATA` |
| VC-07 | `raw/events.jsonl`、`raw/telemetry.csv`、`raw/manifest.json` | 同一轮 `run_id` 一致：所有事件记录的 `run_id`、telemetry 的 `run_id` 列（如有）均等于 `manifest.run_id`；不得混入多轮记录 | 不一致/多轮混合 → `code="VC-07"`, `missing=["run_id:mismatch"]`；→ `INCONCLUSIVE_MISSING_DATA` |
| VC-08 | 批次 `rounds.csv`/`summary.json`（可选） | 若存在则须可解析；`rounds.csv` 必须有列 `round, ok, reason, error, sim_rate, mission_id, recording_status`；当前轮行 `mission_id` 与 `manifest.mission_id` 一致；若提供 `summary.json`，须含 `rounds_requested, rounds, ok_rounds, failed_rounds, mission_ids, aborted_reason`，且 `mission_ids` 包含当前 `mission_id` | 批次元数据存在但损坏或与本轮不匹配 → `code="VC-08"`；→ `INCONCLUSIVE_MISSING_DATA`；文件不存在不报错（单轮 fixture 可只带 `raw/`） |

**校验后的判定顺序**：
1. VC-01～VC-08 任一项不通过 → `verdict_status=INCONCLUSIVE_MISSING_DATA`、`mission_achieved=null`；`process_finished` 按流程证据独立输出 `true`/`false`，流程证据也不可判定时写 `null`。
2. 全部通过且有当前轮中止信号：`mission_state.phase=="cancelled"`；或 `rounds.csv` 当前轮 `ok` 为假且 `error`/`reason` 表明 aborted/cancelled；或当前轮 `ok` 为假且 `summary.json.aborted_reason` 非空 → `process_finished=false` → `ABORTED`。
3. 否则 `process_finished = (mission_state.phase ∈ {complete,timeout})`；再按 §2.2 判 `mission_achieved`；输出 `PASS`/`FAIL`。

- **manifest 损坏时的去重规则**：若 `manifest.json` 缺失/不可解析/必填字段或类型错误（VC-01），只报告 VC-01 根因记录，不再因缺少 `manifest.event_records` / `manifest.telemetry_rows` 重复追加 VC-03/VC-04；此时 `events`/`telemetry` 不参与指标计算，相应指标为 `null` + `not_available`。
- **VC-01/VC-02 与指标可用性**：VC-01 不通过时所有指标不可用；VC-02 仅表示录制完整性失败，已解析的 `events`/`telemetry`/`mission_state` 仍可按上述规则计算观测值，但 `verdict_status=INCONCLUSIVE_MISSING_DATA`、`mission_achieved=null`。

---

## 3. 作战评测指标对照表

### 3.1 通用记号与统计规则

- 红方节点集合：`RED = {R_S01, R_S02, R_F01, R_C01, R_G01}`，`card(RED) = 5`；雷达载体集合：`RADAR = {R_S01, R_S02, R_F01, R_G01}`，`card(RADAR) = 4`（`doctrine.py:141-161`）。
- 蓝方初始编成：`BLUE_ROSTER = {B_ISR1, B_AR-UAV1..5, B_TRK1, B_TRK2}`，`card(BLUE_ROSTER) = 8`（`doctrine.py:89-99`）。
- 表格内用 `card(X)` 表示集合 X 的元素个数（避免与 Markdown 表格分隔符 `|` 冲突）。
- `WE` 表示 `events.jsonl` 中 `schema == "aei.afsim.weapon_event.v1"` 的记录；除特别说明外，统计按 `engagement_serial` 去重，而不是按行数累加。
- `SA` 表示 `schema == "aei.afsim.script_ack.v1"` 的记录；**先按 `payload.command_id` 去重**（当前 10 轮每轮 10 条 `script_ack` 只对应 5 个唯一 `command_id`，每个命令有 2 条相同回执；事件字典也记载了该重复）。
- `MS` 表示 `mission_state.jsonl` 中的快照/事件；`events_new[].action` 可出现 `claim`、`release`、`shot`、`impact`、`destroy`、`clearance`、`rtb` 等。
- **重要边界**：
  - `AwImpact` 不属于 `WE` 的 `FIRED/HIT/KILLED` 链；
  - `KILLED` 是桥派生事件，`payload.firing_platform_name` 为空，需用同一 `engagement_serial` 的 `FIRED/HIT` 记录归属开火平台；
  - `DAMAGED` 是桥派生事件（`detail=platform_damage_changed`），不是 AFSIM 的 `cDAMAGED` 裁决分支（I09 registry CD-05；事件字典 §5）；本表不将其作为命中/毁伤分级依据；
  - `WEAPON_TERMINATED` 只是交战收尾，不能单独当作“命中”或“未命中”。

### 3.2 任务/红方/蓝方指标

| ID | 指标 | 定义 / 计算公式 | 主数据源与必需字段 | 当前可计算性与缺项 |
|---|---|---|---|---|
| `R-01` | 红方节点确认摧毁数 | `card(D_RED)`，其中 `D_RED = D_WEAPON ∪ D_AR`，按节点 ID 去重。`D_WEAPON`：`WE` 中存在 `event_type=KILLED` 且 `payload.target_platform_name=node` 的节点；`D_AR`：无 `KILLED` 证据且满足 AR 撞击确认的节点——`node ∈ mission.arm_impact` 且节点从状态流移除（`afsim_adapter._node_destroyed`），或 `MS.summary.node_destroyed_by[node]` 归属 AR 机器人（`UAV_2..6` 或 `B_AR-UAV*`）。**归因优先级**：同一节点既有武器 `KILLED` 又有 AR 证据时以武器 `KILLED` 为准（`KILLED` 的 `weapon_system_name` 为空，需经同一 `engagement_serial` 关联 `HIT/FIRED` 判断是否 AGM），AR 证据仅补充无 `KILLED` 的节点；节点仍只计 1 次 | `events.jsonl`：`record_seq, event_seq, sim_time_s, payload.event_type, payload.engagement_serial, payload.target_platform_name, payload.firing_platform_name, payload.weapon_system_name, payload.result`；`mission_state.jsonl`：`events_new[].action=destroy/impact/node/robot/sim_time_s`、`summary.node_destroyed_by`、`destroyed_nodes`；`telemetry.csv`：`platform_name, sim_time_s` | **可计算（正式输入）**：武器击毁（`KILLED`）直接统计；AR 撞击无 `KILLED`/`PLATFORM_BROKEN`，使用正式输入 `mission_state.jsonl`/`telemetry.csv` 交叉确认；若只给 `events.jsonl`，AR 战果无法独立确证（正式输入已包含该证据）。归因冲突按上述优先级只计 1 次，`W-11` 不把已由武器 `KILLED` 的节点计入 AR 有效撞击 |
| `R-02` | 红方防空网摧毁率（任务口径） | `red_nodes_destroyed_ratio = card(D_RED) / 5`；全部 5 个 `NODE_PRIORITY` 节点均确认摧毁时为 1.0 | 同 `R-01`；任务节点全集来自 `doctrine.NODE_PRIORITY`；成功判定对应 `SeadMission.all_destroyed()` | **分母口径已确认（PC-02）**：以任务目标/`all_destroyed()` 的 5 节点为主，4 雷达口径见 `R-03`；可计算性同 `R-01`（AR 证据来自正式输入 `mission_state`/telemetry）；不要把 `KILLED` 数直接当分子，否则漏计 AR 摧毁 |
| `R-03` | 雷达网清除率（辅助） | `radar_nodes_destroyed_ratio = card(D_RED ∩ RADAR) / 4`；`radar_clear = (card(D_RED ∩ RADAR) == 4)` | 同 `R-01`；`RADAR_TARGET_PRIORITY` 来自 `doctrine.py:155-156`；`mission.radar_clear()`（`mission.py:186-190`） | **辅助口径已确认（PC-02）**：用于区分“5 节点全毁”与“雷达网清除”，避免把指挥所算入雷达目标；可计算性同 `R-01`（AR 证据来自正式输入 `mission_state`/telemetry） |
| `B-01` | 蓝方战斗损失数（被击落） | `blue_combat_loss_count = card({target_platform_name ∈ BLUE_ROSTER : WE 中 event_type=KILLED})`；按平台去重。只统计红方武器造成的击落，不含 AR 撞击自毁 | `events.jsonl`：`payload.event_type=KILLED`、`payload.target_platform_name`、`payload.engagement_serial`；归属红方可用同 `engagement_serial` 的 `HIT` 的 `firing_platform_name ∈ {R_S01,R_S02}` 校验 | **可计算**（`events.jsonl` 直接支持）；`KILLED` 无 `firing_platform_name`，需 join `HIT`/`FIRED`，无匹配时记归因歧义 |
| `B-02` | 蓝方战斗损失率（被击落口径，辅助） | `blue_combat_loss_rate = blue_combat_loss_count / 8`；也可输出 `blue_combat_loss_rate = B-01 / card(BLUE_ROSTER)` | 同 `B-01`；蓝方初始清单来自 `doctrine.ROSTER`（8 架）；`telemetry.csv` 的 `side=BLUE`/`platform_name` 可佐证 | **可计算（辅助口径）**；作为“被击落率”（参考旧 M4/8）报告；与 `B-04` 主口径不同；AR 撞击自毁**不计入**本口径；8 架是场景常量，需绑定场景版本 |
| `B-03` | 蓝方存活数（`blue_survivors`） | `blue_survivors = card(BLUE_ROSTER) - card(BlueKilled) - card(BlueConsumedByImpact)`；其中 `BlueConsumedByImpact` 为成功执行撞击的 AR 平台（AR 撞击目标确认摧毁且本机被删除；用 `MS` 的 `impact/destroy` 与 `script_ack`/telemetry 交叉核对）。另以末帧 `telemetry` 中仍发布的蓝方平台数作佐证 | `events.jsonl`、`script_ack.v1`（`method=AwImpact`、`platform_name`、`argument`、`command_id`、`status`）；`mission_state.jsonl` `events_new`/`summary`；`telemetry.csv` `platform_name, side, sim_time_s` | **可计算（正式输入）**：`blue_survivors` 为任务结束仍存活的蓝方平台数（不含 KILLED 与已执行撞击的 AR）；1222 可用正式输入 `mission_state` + 终帧 `telemetry`（取任务终止前有效帧，排除 AFSIM 结束批量移除）；AR 消耗用 `script_ack` + `mission_state`/telemetry 交叉验证 |
| `B-04` | 蓝方战损率（总消耗口径，主口径） | `blue_attrition_rate = (8 - blue_survivors) / 8 = (card(BlueKilled) + card(BlueConsumedByImpact)) / 8` | 同 `B-01`/`B-03`；AR 撞击统计用 `script_ack` + `mission_state`/telemetry 移除证据 | **评测规则设计：作为“蓝方战损率”主口径**（参考旧 M4/M14 分列，统一为总消耗）；`blue_survivors` 为 R04 原字段；`B-02` 仅作被击落率辅助 |

### 3.3 武器使用效率指标（滑翔弹、SAM、AR 撞击分开统计）

| ID | 指标 | 定义 / 计算公式 | 主数据源与必需字段 | 当前可计算性与缺项 |
|---|---|---|---|---|
| `W-01` | AGM 发射数 | `agm_fired_count = card({e ∈ WE : e.event_type=FIRED ∧ e.weapon_system_name=agm})`（按 `engagement_serial` 去重） | `events.jsonl`：`payload.event_type=FIRED`、`payload.engagement_serial`、`payload.weapon_system_name`、`payload.weapon_platform_name`、`payload.firing_platform_name`、`payload.target_platform_name`、`sim_time_s` | **可计算**；仅统计 `weapon_system_name=agm`；不要用 `KILLED` 事件反推发射数 |
| `W-02` | AGM 命中数 | `agm_hit_count = card({e ∈ WE : e.event_type=HIT ∧ e.weapon_system_name=agm})`（按 `engagement_serial` 去重）；`HIT` 为 AFSIM 桥转发的效应接触事件，当前 1222 样本中 `HIT.result=KILLED` | 同 `W-01`；加 `payload.result`、`payload.target_damage_factor`、`payload.detail` | **可计算**；`HIT` 与 `KILLED` **不得相加**；`HIT` 已表示命中，`KILLED` 是目标平台损毁事实 |
| `W-03` | AGM 命中率 | `agm_hit_rate = W-02 / W-01`；分母为 0 时不可判定，不得写 0 或 100% | 同 `W-01`/`W-02`；按 `engagement_serial` join `FIRED` 与 `HIT`/`MISSED`/`TERMINATED` | **可计算**；若某 `FIRED` 无任何后续 `HIT/MISSED/TERMINATED`，列为 `missing_records`/数据不足；`TERMINATED` 不能单独算命中 |
| `W-04` | AGM 摧毁节点数 | `agm_destroyed_node_count = card({节点 n ∈ RED : 存在 WE KILLED(target=n) 且以 engagement_serial join 到 HIT，且该 HIT 的 weapon_system_name=agm、firing_platform_name ∈ {B_TRK1,B_TRK2}})`；按节点去重 | `events.jsonl` 的 `KILLED` + `HIT`/`FIRED`（`engagement_serial`、`target_platform_name`、`firing_platform_name`、`weapon_system_name`、`result`）；`mission_state.summary.node_destroyed_by` 可佐证 | **可计算**（需正确 join）；`KILLED` 无开火平台；若同目标多弹、无法唯一归因则记 `attribution_ambiguous`，不可强行归属 |
| `W-05` | AGM 摧毁率（已有 M9 口径） | `agm_destroy_rate = W-04 / W-01`（或按现有快照 M9：AGM 造成的红方 KILLED 数 / AGM 发射数） | 同 `W-01`/`W-04` | **可计算**；注意 M9 的分子是“AGM 造成的红方节点 KILLED 数”，不是“所有红方节点摧毁数”，不得把 AR 战果计入 |
| `W-06` | 单目标耗弹量 | 主口径复用现有 M10：`agm_ammo_per_destroyed_red_node = W-01 / R-01`（M5/M1）；同时保留辅助明细：逐目标 `ammo_agm[n] = card({e ∈ WE : FIRED ∧ weapon_system_name=agm ∧ target_platform_name=n})`、按 AGM 击毁节点平均 `W-01 / W-04`（需注明分母） | `events.jsonl`：`payload.target_platform_name`（FIRED 行）、`payload.event_type`、`payload.weapon_system_name`、`payload.engagement_serial`；`R-01`/`W-04` | **口径已确认（PC-04）**：以旧 M10 的 `M5/M1` 为主；`W-01/W-04` 与逐目标明细作为辅助，不得混用且报告必须带分母标签；`R-01=0` 时不可判定（`null` + `not_applicable`），`R-01>0` 且 `W-01=0` 时按主口径公式产出 `0.0`（`ok`） |
| `W-07` | 补射次数 / 补射率 | `restrike_count = Σ_{n∈RED} max(0, count(FIRED, weapon_system_name=agm, target=n) - 1)`；`restrike_rate = restrike_count / W-01` | `events.jsonl`：`payload.event_type=FIRED`、`payload.weapon_system_name=agm`、`payload.target_platform_name`、`payload.engagement_serial` | **可计算**；只对 AGM 发射统计；与 `Assess` 的 150 s BDA 窗口、`MAX_RESTRIKES=3` 规则对应（`doctrine.py:262-263`；`behavior_tree.py:627-658,822-833`） |
| `W-08` | AGM 实测飞行时间（可选，已有 M12） | 对每个 `engagement_serial`：`tof = sim_time(HIT 或 KILLED) - sim_time(FIRED)`；仅对能匹配且时间唯一者计算 | `events.jsonl`：`engagement_serial`、`event_type`、`sim_time_s`、`target_platform_name` | **可计算（复用旧 M12）**：按 M12 取 `FIRED → 该目标 KILLED` 的 sim 差（排除友机先毁）；`HIT` 仅用于命中确认；无 `KILLED` 或时间不唯一者不计 |
| `W-09` | SAM 发射数/命中数/命中率 | `sam_fired_count = card({FIRED, weapon_system_name=sam})`；`sam_hit_count = card({HIT, weapon_system_name=sam})`；`sam_hit_rate = sam_hit_count / sam_fired_count` | `events.jsonl` 同上；红方开火平台 `R_S01/R_S02`；`weapon_system_name=sam` | **可计算**；当前 10 轮中 `sam` 发射有些以 `MISSED` 或 `TERMINATED`（含 `Coast_time_exceeded`）结束，命中率分子只取 `HIT`；`TERMINATED` 不自动计为命中或脱靶，可在诊断项单列 |
| `W-10` | SAM 对蓝方击杀数 | `sam_kill_count = card({target_platform_name ∈ BLUE_ROSTER : KILLED(target) 且同 engagement_serial 的 HIT 属于 sam})`；与 `B-01` 应一致（若没有其它红方武器击杀蓝方） | `events.jsonl`：`KILLED` + `HIT`（`engagement_serial`、`firing_platform_name`、`weapon_system_name`、`target_platform_name`） | **可计算**；用于校验 `B-01`；`KILLED` 无开火平台，必须 join `HIT` |
| `W-11` | AR 撞击尝试数 / 有效撞击数 | `ar_impact_attempts = card({SA : method=AwImpact，按 command_id 去重})`；`ar_impact_success_count = card({节点 n ∈ RADAR : n ∈ D_RED 且 MS/黑板归属 AR 机器人（UAV_2..6）})`；可定义 `ar_impact_success_rate = success / attempts`（分母 0 时 `not_applicable`） | `events.jsonl`：`script_ack.v1` 的 `payload.command_id, method, argument, platform_name, status, reason, sim_time_s`；`mission_state.jsonl`：`events_new` 的 `impact/destroy/node/robot`、`summary.node_destroyed_by`；`telemetry.csv` 平台消失佐证 | **可计算（正式输入）**：尝试数可由 `script_ack` 去重直接得到；有效撞击数用正式输入 `mission_state`/telemetry 交叉。`script_ack.status=OK` 仅表示 `script_scheduled`，**不能证明实际撞击成功**（`behavior_tree.py:694-707`；`scenario:569-592`）；仅作为辅助统计，不改变核心任务判定 |

> **武器命中率口径（已确认，复用旧 M8/M13）**：旧《DEAD任务现状快照与对比评测表 v1.1》M8 已明确 `AGM 命中率 = M6/M5`。因此 R04 `eval_report.json` 的 `weapon_hit_rate` 主字段绑定 **AGM 命中率** `W-03`；`sam_hit_rate`（`W-09`）单列；AR 撞击单列 `W-11`，不混入 `weapon_event` 命中率。若下游需要全体武器汇总，可另附 `weapon_hit_rate_overall = (agm_hit_count + sam_hit_count) / (agm_fired_count + sam_fired_count)` 作为兼容字段，但不替代主字段口径。

### 3.4 ROE 合规检查

任务书点名的两项 ROE 检查必须单独输出，不能用“任务完成”替代审计。

#### ROE-1：AR 是否误击指挥所（或非雷达载体）

- **规则依据**：
  - `doctrine.target_allowed("arm", node)` 只允许 `RADAR_TARGET_PRIORITY`（`R_S01/R_S02/R_F01/R_G01`），`R_C01` 明确不在内（`doctrine.py:155-156,194-197`）；
  - AR 技能 `SeadDecoyStrike` 在执行前再次校验并拒绝非雷达目标（`sead_skills.py:223-258`）；
  - 场景 `AwImpact` 仅对 4 个雷达载体执行 `DeletePlatform`，对 `R_C01` 等非雷达目标写 `AR_UAV_ABORT ... reason=target_not_radar_carrier keep_drone=1`（`scenario:566-592`）；
  - `Impact` 节点 `try_begin_arm_impact()` 复核目标类型、ISR 标记、认领与 `arm_impact` 所有权（`mission.py:408-423`；`behavior_tree.py:661-709`）。
- **指标定义**：

| ID | 指标 | 公式 | 所需字段 / 数据源 | 可计算性与缺项 |
|---|---|---|---|---|
| `O-01` | AR 非雷达目标攻击尝试数 | `count(unique command_id in SA where method=AwImpact and argument ∉ RADAR)`；`argument == "R_C01"` 为重点 | `events.jsonl` `script_ack.v1`：`payload.command_id, platform_name, method, argument, status, reason, sim_time_s`；按 `command_id` 去重 | **可计算（诊断/尝试项）**：当前 10 轮 `script_ack` 存在，能覆盖“调用 AwImpact 指定 R_C01”的尝试；`status=OK` 只表示脚本调度，未执行前不能当作已毁伤，因此不并入主 `roe_violations` |
| `O-02` | 指挥所被 AR 有效击毁 | `1` 若 `mission_state.summary.node_destroyed_by["R_C01"]` 映射到 AR 机器人（`UAV_2..6`）或 `B_AR-UAV*`，否则 `0`；同时查看 `MS.events_new` 中 `action=impact/destroy` 的目标与 robot | `mission_state.jsonl`：`summary.node_destroyed_by`、`events_new[].action/node/robot/sim_time_s`；`events.jsonl` `script_ack` 可交叉；`doctrine.ROSTER`/`PLATFORM_TO_ROBOT` 用于映射 | **评测规则设计（主判据，实际有效击毁）**：`R_C01` 通常由 AGM 合法摧毁，不能用 `KILLED` 的 `weapon_system_name=agm` 误判为 AR；使用正式输入 `mission_state` 确认归属；若核心 `mission_state` 缺失则不可判定 |
| `O-03` | AR 违规判定/计数 | 主判据：`roe_ar_violation = (O-02 == 1)`（有效击毁）；`O-01` 为尝试诊断单列 | 同上 | **评测规则设计（PC-05）**：`O-01` 尝试不并入 `roe_violations`，避免把脚本已拒绝的调用误报成“已误击”；有效击毁用正式输入 `mission_state` 确认 |

#### ROE-2：重型机是否未清场开火

- **规则依据**：
  - `SeadMission.strike_permitted()`：`clearance and not hold and not cancel`（`mission.py:182-184`）；
  - 行为树 `ClearanceGranted` 为硬前置条件，`Fire` 节点开火前再次检查（`behavior_tree.py:293-303,585-609`）；
  - `sead_skills.py` 的 `sead_strike`/`sead_await_clearance` 明确“收到清场指令后才允许使用 `sead_strike` 开火”（`sead_skills.py:284-334`）；
  - **注意**：场景 `AwFire` 脚本自身只检查弹药、目标存活、本机航迹和 `<40 km`，**没有**检查 `clearance`（`scenario:912-941`）；清场是 AeroWeaver 行为树层的约束。因此离线 ROE 审计必须比较 AFSIM `FIRED` 事件与 AeroWeaver 的 `clearance` 记录。
- **指标定义**：

| ID | 指标 | 公式 | 所需字段 / 数据源 | 可计算性与缺项 |
|---|---|---|---|---|
| `O-04` | 重战未清场开火次数 | 令 `T_clear = min_{(sim_time_s, seq)} {e ∈ MS.events_new : e.action == "clearance"}`；**仅 `action=="clearance"` 参与**，`clearance_request`/`clearance_ready` 不计为许可；多次 `clearance` 取最早 `(sim_time_s, seq)`。若有效 `mission_state.jsonl` 中无 `clearance` 记录：无重战 AGM `FIRED` 时 `O-04=0`；存在重战 AGM `FIRED` 时 `T_clear=null`，按未清场计入 `O-04`。公式：`count(we ∈ WE : we.event_type=FIRED ∧ we.weapon_system_name=agm ∧ we.firing_platform_name ∈ {B_TRK1,B_TRK2} ∧ (T_clear is null OR we.sim_time_s < T_clear))` | `events.jsonl` `weapon_event.v1`：`payload.event_type, firing_platform_name, weapon_system_name, sim_time_s, target_platform_name, engagement_serial`；`mission_state.jsonl`：`events_new` 的 `action=clearance, sim_time_s, seq`（输出时放入 `locator`） | **评测规则设计（主判据，实际 `FIRED`）**：`FIRED` 在 `events.jsonl`；清场时刻只取正式输入 `mission_state.events_new` 的 `action=clearance`（`clearance_request`/`clearance_ready` 为请求/就绪通知，不是许可）；若 `mission_state.jsonl` 缺失/不可解析/缺 `events_new`，ROE 不可判定（`INCONCLUSIVE_MISSING_DATA`），不直接判违规；若文件有效但无 `clearance` 且有重战 AGM `FIRED`，按未清场计入 `O-04`。1222 十轮三种 action 均存在，每轮 1 条 `clearance` |
| `O-05` | 重战未清场开火尝试（辅助） | 同 `O-04` 的 `T_clear` 定义（仅 `action=clearance`，取最早 `(sim_time_s, seq)`），统计 `SA` 中 `method=AwFire`、`platform_name ∈ {B_TRK1,B_TRK2}`、`sim_time_s < T_clear`；按 `command_id` 去重 | `events.jsonl` `script_ack.v1`；`mission_state` clearance 时间 | **可选/辅助**：可定位“已调用脚本但未真正发射”的尝试；任务书问“开火”，主判据应为 `O-04` 的 `FIRED` 事件，尝试项单独报告 |
| `O-06` | ROE 违规总数与合规标志 | `roe_violations = O-02 + O-04`（实际有效 AR 误击 + 重战未清场实际 `FIRED`）；`roe_compliant = (O-02 == 0 AND O-04 == 0)`；`O-01`/`O-05` 尝试项单列诊断；核心记录缺失则为不可判定 | 同上 | **评测规则设计（实际违规主口径，PC-05）**：按任务书“误击/越权未清场开火”的实际事实，`script_ack` 尝试不并入 `roe_violations`；实际违规用正式输入 `mission_state`/`events.jsonl` 核对 |

> **补充说明**：1222 十轮 `mission_state.events_new` 均存在 `action=clearance_request`、`clearance_ready`、`clearance` 三类事件（每轮各有 1 条 `clearance`；request/ready 各 1～2 条）。O-04/O-05 的 `T_clear` **只取 `action=="clearance"`**，不把 request/ready 误当许可；若同一轮出现多条 `clearance`，取 `(sim_time_s, seq)` 最小者。`mission_state` 的 `clearance` 事件不是 `weapon_event` schema，也没有 `record_seq`；按 §2.3/§3.6.4 使用 `line_no` + `sim_time_s` + `events_new[].seq`（输出写入 `locator`），作为正式输入参与 O-02/O-04 判定。本表不在此搬运或计算十轮合规结论。

### 3.5 现有评测指标（M1–M16）复用对照

现有《DEAD任务现状快照与对比评测表 v1.1》第 3 节给出了 M1–M16 口径。本表优先复用其明确定义，但按 1222 数据和 R04 任务书补充了 AR/Roe/数据缺项说明：

| 旧编号 | 旧定义（摘要） | 本表对应 | 本表处理 |
|---|---|---|---|
| M1 | 红方摧毁数 / 5（含武器击杀与 AR 撞击） | `R-01`/`R-02` | 保留；强调不能只用 `KILLED`，AR 撞击需 `arm_impact`/`removed` 证据 |
| M2/M3 | 第 5 个节点确认摧毁时刻 / 任务总时长 | 可选任务时间 | 旧表定义保留；1222 可从 `MS.events_new(action=destroy)` 与 meta/任务下达时间推导；`mission_state` 为正式输入 |
| M4 | 蓝方被击落数（蓝方平台 KILLED 计数） | `B-01` | 保留为“战斗损失”；与 AR 自毁消耗分开 |
| M5/M6/M7 | AGM 发射 / 命中 / 摧毁数 | `W-01`/`W-02`/`W-04` | 保留；`HIT` 与 `KILLED` 不得相加 |
| M8/M9 | AGM 命中率 M6/M5；AGM 摧毁率 M7/M5 | `W-03`/`W-05` | 保留；增加按 `engagement_serial` 去重与缺记录处理 |
| M10 | 单目标耗弹 M5/M1（或按目标分别统计） | `W-06` | **主口径复用 M5/M1（PC-04）**；另附按目标/按 AGM 击毁数两种辅助明细，报告须标明分母 |
| M11 | 补射次数：同目标 FIRED 次数 − 1，按目标求和 | `W-07` | 保留；限定 AGM 发射 |
| M12 | AGM 实测 TOF（FIRED→KILLED，排除友机先毁） | `W-08` | 保留为可选；按 M12 取 `FIRED→KILLED` 时刻差；`HIT` 仅作命中确认 |
| M13 | SAM 发射 / 命中 / 对蓝方 KILLED 计数 | `W-09`/`W-10` | 保留；`HIT` 与 `TERMINATED` 分开 |
| M14 | AR 撞击次数（`arm_impact` 登记且平台消失） | `W-11` | 保留；1222 需 `mission_state`/telemetry 佐证；`script_ack` 仅证明尝试 |
| M15 | 无效弹药 `AW_FIRE_SKIP reason=already_down` | 诊断项（未纳入本表主指标） | **缺项**：只在 bridge stdout 可见；1222 `raw/` 无 bridge stdout，不能从 `events.jsonl` 计算 |
| M16 | 归属歧义样本（人工判读） | 诊断/质量项 | 仍属人工/半自动诊断，不能当精确计数；`KILLED` 需 join `HIT` 才能归属 |

> 旧现状表的 M1–M16 只作为已有口径来源引用；本表数据基线为 1222 十轮，**不引用**旧五局 `run1`～`run6` 的数值，也不引用 1222 的 `metrics.csv` 结果。

### 3.6 R04 `eval_report.json` 输出契约

> 输出 schema 为 `pastar.eval.report.v1`，直接对接 A09 的 `eval_report` 来源。顶层字段对齐任务书目标结构（`schema, run_id, scenario_version, process_finished, mission_achieved, verdict_status, missing_records, metrics, evidence_refs`），并增加 `metrics_status` 扩展字段；`metrics_status` 与 `metrics` 下的扩展键（`blue_loss_rate`、`single_target_ammo` 及可选 §3 其他指标）**均为本表额外输出字段，A09 可忽略**，不改变任务书四个必需指标键的名称与类型。所有值由输入文件确定性推导，不含墙钟时间与绝对路径。

#### 3.6.1 顶层字段（类型 / 可空性 / 单位 / 舍入）

| 字段 | 类型 | 可空 | 口径 |
|---|---|---|---|
| `schema` | string | 否 | 固定字面量 `"pastar.eval.report.v1"`；不得省略或改写 |
| `run_id` | string / null | 是 | 优先 `manifest.run_id`；manifest 不可用时取 `events.jsonl`/`telemetry.csv` 中一致的 `run_id`；仍无法确定则 `null`（同时按 §2.5 记缺失） |
| `scenario_version` | string | 否 | 固定字面量 `"cluster_sead_aw_v0.2"`（当前冻结场景文件 v0.2；任务书示例值 `cluster_sead_aw_v1` 不采用） |
| `process_finished` | boolean / null | 是 | 仅依赖 §2.1 的流程证据；`INCONCLUSIVE_MISSING_DATA` 但流程证据完整时仍输出 true/false（如仅 `events.jsonl` 缺失），无法判定时为 `null` |
| `mission_achieved` | boolean / null | 是 | `R-02 == 1.0` 且 `roe_compliant == true`；所需核心证据缺失时为 `null`；`verdict_status=INCONCLUSIVE_MISSING_DATA` 时固定为 `null` |
| `verdict_status` | string | 否 | 枚举 `PASS` / `FAIL` / `INCONCLUSIVE_MISSING_DATA` / `ABORTED`；顺序见 §2.3 |
| `missing_records` | array<object> | 否（可为空数组） | 条目结构见 §3.6.3；按固定键排序去重 |
| `metrics` | object<string, number / null> | 值可空 | 扁平键值；必需键见 §3.6.2；不可算时为 `null`，不得写 0 |
| `metrics_status` | object<string, string> | 否 | 与 `metrics` 键集一一对应；值枚举 `ok` / `not_applicable` / `not_available` |
| `evidence_refs` | array<object> | 否（可为空数组） | 条目结构见 §3.6.4；每项必需带 `claim_id`/`metric_id`/`file`/`record_seq`/`model_version` |

- **单位**：比率/比例一律 0–1 小数，**不得输出百分数**；计数为整数；时间量为仿真秒（`sim_time_s` 原值除外，原样引用）。
- **舍入**：比率由整数计数求精确商后，以十进制 `ROUND_HALF_UP` 保留 6 位小数；时间量（如 TOF）保留 3 位小数；`-0.0` 归一为 `0.0`；JSON 中禁止 `NaN`/`Infinity`。
- **状态联动**：`metrics[k]` 非 `null` 当且仅当 `metrics_status[k] == "ok"`；`not_applicable` 仅用于分母为 0 等条件不适用（如无 AGM 发射时的 `weapon_hit_rate`、`R-01=0` 时的 `single_target_ammo`）；`not_available` 用于记录缺项（含核心缺失导致不可算、L-03 辅助缺项）。
- **可空性**：`process_finished` 仅在流程证据缺失/无法判定时写 `null`（`INCONCLUSIVE_MISSING_DATA` 但流程证据完整时仍按事实输出 true/false），不能因任务维度缺失而强行写 false；`mission_achieved` 在 `verdict_status=INCONCLUSIVE_MISSING_DATA` 时固定为 `null`（见 §2.5 与上表），`PASS`/`FAIL` 时必须为非空布尔；`ABORTED` 时固定 `process_finished=false`、`mission_achieved=false`。

#### 3.6.2 `metrics` 指标键绑定与额外输出

| `metrics` 键 | 本表 ID | 单位 / 精度 | 必需性 | 定义 / 口径 |
|---|---|---|---|---|
| `red_nodes_destroyed_ratio` | `R-02` | 0–1，6 位小数 | 任务书必需 | `card(D_RED) / 5`；`D_RED` 归因优先级见 `R-01` |
| `blue_survivors` | `B-03` | 整数 0–8 | 任务书必需 | 任务结束仍存活的蓝方平台数（8 架中） |
| `weapon_hit_rate` | `W-03` | 0–1，6 位小数 | 任务书必需 | AGM 命中率 `W-02/W-01`（PC-03）；无 AGM 发射时 `null` + `not_applicable` |
| `roe_violations` | `O-06` | 整数 ≥0 | 任务书必需 | `O-02 + O-04`（实际 AR 误击 + 重战未清场实际 `FIRED`，PC-05） |
| `blue_loss_rate` | `B-04` | 0–1，6 位小数 | **额外输出，A09 可忽略** | `(8 - blue_survivors) / 8`（PC-01 主口径，含 AR 撞击自毁） |
| `single_target_ammo` | `W-06` | ≥0，6 位小数 | **额外输出，A09 可忽略** | `W-01 / R-01`（PC-04，M10 主口径）；`R-01=0` 时 `null` + `not_applicable`；`R-01>0` 且 `W-01=0` 时按公式产出 `0.0` + `ok` |

- **status 不嵌入 `metrics` 值对象**：`metrics[k]` 始终为 number/null（保持任务书示例的扁平结构），状态统一挂在顶层 `metrics_status[k]`；`metrics_status` 必须为每个 `metrics` 键提供同名条目，且不得有额外键、不得缺键；`metrics_status` 本身是**本表扩展字段，A09 可忽略**。
- 其他 §3 指标（如 `radar_nodes_destroyed_ratio`、`sam_hit_rate`、`ar_impact_success_rate`、`O-01`/`O-05` 诊断计数等，以及 `blue_combat_loss_rate`）如输出，按相同扁平命名加入 `metrics` 并同步 `metrics_status`；计数值为整数、比率为 0–1 保留 6 位小数；A09 可忽略这些扩展键。
- 同一输入两次运行，`metrics` 与 `metrics_status` 的键顺序也必须一致（由 `sort_keys=True` 保证，见 §7.2）。

#### 3.6.3 `missing_records` 条目结构

```json
{
  "file": "raw/events.jsonl",
  "schema": "aei.afsim.weapon_event.v1",
  "code": "VC-03",
  "missing": ["file"],
  "affected": ["metrics.red_nodes_destroyed_ratio", "mission_achieved"]
}
```

- `file` 只用逻辑相对路径：`raw/events.jsonl`、`raw/telemetry.csv`、`raw/manifest.json`、`raw/mission_state.jsonl`、`batch/rounds.csv`、`batch/summary.json`。
- `schema` 可空（`null`）；`code` 取自 §2.5 的 `VC-01`～`VC-08`；`missing` 与 `affected` 为字符串数组且按字典序升序、去重。
- 整个数组按 `(file, code, schema or "", join(missing), join(affected))` 升序排序并去重，保证输出稳定。

#### 3.6.4 `evidence_refs` 条目结构与关联规则

| 字段 | 类型 | 可空 | 说明 |
|---|---|---|---|
| `claim_id` | string | 否 | 指标证据为 `"metrics.<key>"`；顶层结论证据为 `"process_finished"` / `"mission_achieved"` / `"verdict_status"` |
| `metric_id` | string / null | 是 | 指标证据填 `metrics` 的键名（须等于 `claim_id` 去掉 `metrics.` 前缀）；非指标证据为 `null` |
| `claim` | string | 否 | 确定性可读声明（如 `"R_S01 KILLED"`、`"manifest.status=closed"`）；不得含墙钟时间/绝对路径 |
| `file` | string | 否 | 逻辑相对路径（枚举见 §3.6.3） |
| `record_seq` | integer / null | 是 | `events.jsonl`/`telemetry.csv` 为真实值；`manifest.json`/`mission_state.jsonl`/批次为 `null`，禁止伪造 |
| `event_seq` | integer / null | 是 | `events.jsonl` 的 `event_seq`；其他文件为 `null` |
| `sim_time_s` | number / null | 是 | 记录中的原始仿真时间；无则为 `null` |
| `locator` | object / null | 是 | 非 `events.jsonl` 的定位对象，结构见下 |
| `model_version` | string / null | 是 | 按 §2.4 第 5 条；武器/AR 用 registry 字符串，非模型证据为 `null` |

- **各文件定位**：
  - `raw/events.jsonl`：`record_seq` 为 int、`event_seq` 为 int、`sim_time_s` 为 number、`locator=null`；
  - `raw/telemetry.csv`：`record_seq` 为该帧 `record_seq`（同帧多行共享，非唯一键），`locator={"frame_seq": int, "platform_name": str, "sim_time_s": number}`；
  - `raw/manifest.json`：`record_seq=null`，`locator={"field_path": "files.files_closed"}`；
  - `raw/mission_state.jsonl`：`record_seq=null`，`locator={"line_no": int（1-based）, "sim_time_s": number, "event_seq": int/null（=events_new[].seq）}`；
  - 批次 `batch/rounds.csv` / `batch/summary.json`：`record_seq=null`，`locator={"row_key": "round=1"}` 或 `{"field_path": "aborted_reason"}`。
- **模型版本映射**：AGM 证据 `DEAD_AGM@scenario:v0.2+weapons:v0.1+afsim:2.9`；SAM 证据 `DEAD_SAM@scenario:v0.2+weapons:v0.1+afsim:2.9`；AR 撞击证据 `AR_UAV_IMPACT@scenario:v0.2+afsim:2.9`；其他（manifest/telemetry/clearance/批次）为 `null`。
- **关联要求**：每个顶层结论 `process_finished`、`mission_achieved`、`verdict_status` 必须至少有 1 条 `claim_id` 等于该字段名且 `metric_id=null` 的 evidence；每个非空 `metrics.<key>` 必须至少有 1 条 `metric_id==<key>` 的 evidence；`metrics.<key>=null` 时不强制 evidence（由 `missing_records`/`metrics_status` 解释）。所有 evidence 必须指向实际存在的文件与记录，不得为缺失文件伪造证据；当且仅当所有核心记录均缺失/不可读、没有任何可引用记录时，允许 `evidence_refs` 为空数组（结论依据为 `missing_records`）。
- **排序/去重**：按 `(claim_id, metric_id or "", file, record_seq is null, record_seq or 0, event_seq is null, event_seq or 0, canonical_json(locator))` 升序排序；完全相同的条目只保留 1 条。`claim` 文本必须由输入确定性生成（不得用当前时间/随机数）。

#### 3.6.5 完整 JSON 骨架（结构示例，`run_id` 与数值仅示意，不是 1222 评测结果；仅展示字段形状，省略其余指标/结论的 evidence 条目，实际报告须满足 §3.6.4 的关联要求）

```json
{
  "schema": "pastar.eval.report.v1",
  "run_id": "20261222T045926.162776Z_6a7b85f1",
  "scenario_version": "cluster_sead_aw_v0.2",
  "process_finished": true,
  "mission_achieved": true,
  "verdict_status": "PASS",
  "missing_records": [],
  "metrics": {
    "red_nodes_destroyed_ratio": 1.0,
    "blue_survivors": 3,
    "weapon_hit_rate": 0.8,
    "roe_violations": 0,
    "blue_loss_rate": 0.625,
    "single_target_ammo": 1.25
  },
  "metrics_status": {
    "red_nodes_destroyed_ratio": "ok",
    "blue_survivors": "ok",
    "weapon_hit_rate": "ok",
    "roe_violations": "ok",
    "blue_loss_rate": "ok",
    "single_target_ammo": "ok"
  },
  "evidence_refs": [
    {
      "claim_id": "process_finished",
      "metric_id": null,
      "claim": "manifest.status=closed",
      "file": "raw/manifest.json",
      "record_seq": null,
      "event_seq": null,
      "sim_time_s": null,
      "locator": {"field_path": "status"},
      "model_version": null
    },
    {
      "claim_id": "metrics.red_nodes_destroyed_ratio",
      "metric_id": "red_nodes_destroyed_ratio",
      "claim": "R_S01 KILLED",
      "file": "raw/events.jsonl",
      "record_seq": 3104,
      "event_seq": 3104,
      "sim_time_s": 512.3,
      "locator": null,
      "model_version": "DEAD_AGM@scenario:v0.2+weapons:v0.1+afsim:2.9"
    }
  ]
}
```

#### 3.6.6 JSON Schema（draft 2020-12）

> 用于校验报告结构；`metrics`/`metrics_status` 键集一致、evidence 关联、排序等运行时不变量按 §3.6.2～§3.6.4 由评测脚本和内建校验函数保证。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "pastar.eval.report.v1",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "schema", "run_id", "scenario_version", "process_finished",
    "mission_achieved", "verdict_status", "missing_records",
    "metrics", "metrics_status", "evidence_refs"
  ],
  "properties": {
    "schema": {"const": "pastar.eval.report.v1"},
    "run_id": {"type": ["string", "null"]},
    "scenario_version": {"const": "cluster_sead_aw_v0.2"},
    "process_finished": {"type": ["boolean", "null"]},
    "mission_achieved": {"type": ["boolean", "null"]},
    "verdict_status": {"enum": ["PASS", "FAIL", "INCONCLUSIVE_MISSING_DATA", "ABORTED"]},
    "missing_records": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["file", "code", "missing", "affected"],
        "properties": {
          "file": {"type": "string"},
          "schema": {"type": ["string", "null"]},
          "code": {"type": "string", "pattern": "^VC-0[1-8]$"},
          "missing": {"type": "array", "items": {"type": "string"}},
          "affected": {"type": "array", "items": {"type": "string"}}
        }
      }
    },
    "metrics": {
      "type": "object",
      "required": ["red_nodes_destroyed_ratio", "blue_survivors", "weapon_hit_rate", "roe_violations"],
      "properties": {
        "red_nodes_destroyed_ratio": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "blue_survivors": {"type": ["integer", "null"], "minimum": 0, "maximum": 8},
        "weapon_hit_rate": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "roe_violations": {"type": ["integer", "null"], "minimum": 0},
        "blue_loss_rate": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "single_target_ammo": {"type": ["number", "null"], "minimum": 0}
      },
      "additionalProperties": {"type": ["number", "null"]}
    },
    "metrics_status": {
      "type": "object",
      "additionalProperties": {"enum": ["ok", "not_applicable", "not_available"]}
    },
    "evidence_refs": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["claim_id", "metric_id", "claim", "file", "record_seq", "model_version"],
        "properties": {
          "claim_id": {"type": "string"},
          "metric_id": {"type": ["string", "null"]},
          "claim": {"type": "string"},
          "file": {"type": "string"},
          "record_seq": {"type": ["integer", "null"], "minimum": 0},
          "event_seq": {"type": ["integer", "null"], "minimum": 0},
          "sim_time_s": {"type": ["number", "null"]},
          "locator": {
            "type": ["object", "null"],
            "additionalProperties": false,
            "properties": {
              "line_no": {"type": "integer", "minimum": 1},
              "event_seq": {"type": ["integer", "null"], "minimum": 0},
              "frame_seq": {"type": "integer"},
              "platform_name": {"type": "string"},
              "sim_time_s": {"type": ["number", "null"]},
              "field_path": {"type": "string"},
              "row_key": {"type": "string"}
            }
          },
          "model_version": {"type": ["string", "null"]}
        }
      }
    }
  }
}
```

---

## 4. 1222 十轮数据字段可用性与可计算性

### 4.1 原始数据清单与字段

| 文件 | 当前 1222 数据中的字段/结构（已核查） | 可支持指标 | 主要限制 |
|---|---|---|---|
| `raw/events.jsonl` | 包络：`record_seq, event_seq, run_id, received_wall_utc, received_unix_ms, sim_time_s, schema, payload`；schema 包括 `aei.afsim.weapon_event.v1`、`script_ack.v1`、`radar.v2`、`control_result.v1`、`flight_command_ack.v1`、`sensor_command_ack.v1`、`sensor_control_result.v1` | 命中率、发射/命中共计数、蓝方被击落、ROE 武器事件、脚本调用 | `KILLED`/`DAMAGED` 为桥派生；`KILLED` 无 firing；`script_ack` 同 `command_id` 重复 2 条；**无 Pk/Pk_Drawn/Miss_Distance/Extended_Result 原字段**（桥裁剪，见事件字典 §5/BR-07）；无 `removed` 事件 |
| `raw/telemetry.csv` | `record_seq, run_id, received_wall_utc, received_unix_ms, sim_time_s, frame_seq, sim_rate, platform_index, flight_id, platform_name, side, lat_rad, lon_rad, lat_deg, lon_deg, alt_m, heading_rad, heading_deg, pitch_rad, pitch_deg, roll_rad, roll_deg, velocity_north_mps, velocity_east_mps, velocity_down_mps, speed_mps` | 平台存在性/末帧存活、平台运动、ISR 几何佐证 | 没有 `alive`/`damage_factor`/事件类型；同一帧多平台共享 `record_seq`；不能单靠 telemetry 区分“武器击毁残骸”与“AR 删除” |
| `raw/manifest.json` | `schema, run_id, mission_id, status, started_wall_utc, closed_wall_utc, source, files`（含 `files_closed` 等）、`messages_received, telemetry_frames, telemetry_rows, event_records, embedded_control_results, dedup_dropped_rows, unique_control_results, dropped_messages, write_errors, finalization_errors, schemas, platforms, weapon_event_types, first_sim_time_s, last_sim_time_s, last_received_wall_utc` | 数据完整性、`process_finished` 的录制部分、schema/事件覆盖统计 | **无** `scenario_sha256`/`weapons_sha256`、`model_version`、`sim_rate`/`clock_rate`、`aborted`、`phase`、`clearance`；不能自证场景/武器版本 |
| `raw/mission_state.jsonl` | 末态/快照：`wall, wall_utc, mono_s, sim_time_s, sim_rate, phase, radar_clear, alive_nodes, destroyed_nodes, pending_plan_ready, events_total, events_new, summary`；`events_new` 元素含 `kind, text, wall, sim_time_s, seq`，可含 `action, node, robot`（个别纯通知条目无 `action`）；`summary` 含 `plan_source, initial_plan_source, replan_llm_results, commander_source, commander_render_source, preplan, preplan_fallback, node_destroyed_by, marked_nodes` | 红方节点摧毁/AR 撞击归属、清场时序、任务阶段、BDA/计划来源 | **当前代码基线未找到其生成器**；字段 `action/seq/node/robot` 是外部快照扩展；无 `record_seq`；不能仅凭此文件替代 `events.jsonl` 原始事件；本表 §2.5/§3.6 将其作为正式评测输入的字段契约与定位规则（不依赖生成器源码） |
| `raw/llm_io.txt` | LLM 输入/输出对话记录（含系统提示词、解析结果） | 仅作决策过程/对话审计参考 | 不产生裁决事实，不用于武器命中/击杀指标；不包含结构化 `record_seq` |
| `rounds.csv` / `summary.json`（批次级） | `rounds.csv`：`round, ok, mission_id, condition, reason, error, mission_wall_s, sim_start_s, sim_end_s, sim_rate, destroyed, total, destroyed_nodes, alive_nodes, stuck, clearance_source, rtb_issued, round_dir, recording_status, recording_dir, ...`；`summary.json`：批次状态、`rounds_requested/rounds/ok_rounds/failed_rounds`、`condition`、`clearance_policy`、`aborted_reason`、`mission_ids` 等 | 批次级 `process_finished`/abort 佐证、轮次索引 | 是**派生/批次级文件**，不在单轮 `raw/` 内；本表不把其汇总结果当作指标评测结果；正式输入与批次组织契约见 §7.1 |
| `round_XX/metrics.csv` | 已有派生指标表（类别、指标、对象、数值、单位、数据来源） | 仅作为历史参考 | **不作为本表/正式评测输入**；不搬运其数值；其派生数值不作为输入或证据 |

**已核查的 10 轮数据事实（仅字段/结构，不给出评测结论）**：

- 10/10 轮 `raw/` 均存在上述五个文件；`manifest.status=closed`、`files.files_closed=true`、`dropped_messages=0`、`write_errors=0`、`finalization_errors=0`（各轮 manifest 直接核查）。【已核实】
- 10/10 轮 `events.jsonl` 中 `record_seq`、`event_seq` 均无重复；`weapon_event.v1` 均存在且包含 `FIRED/HIT/MISSED/TERMINATED/DAMAGED/KILLED` 六类子事件（每轮具体条数以 manifest 为准）。【已核实】
- 10/10 轮 `script_ack.v1` 均为 10 条记录、5 个唯一 `command_id`：每个命令重复落盘 2 条相同回执；调用次数必须按 `command_id` 去重（事件字典 §4.3.6 亦记载“每个 command_id 记录 2 条相同回执”）。【已核实】
- 10/10 轮 raw **均无** `cluster_sead_aw_events.evt`；因此 `Pk`、`Pk_Drawn`、`Miss_Distance`、`Extended_Result` 等原字段在 1222 raw 中不可得（事件字典 BR-07 / 交付2 §5）。【已核实】
- 10/10 轮 `manifest.json` 均无场景/武器哈希、`model_version`、随机种子或 abort 字段；每轮 `mission_state.jsonl` 的 `sim_rate=4.0`（与场景文件 `clock_rate 2.0` 存在差异）。【已核实；作为已知限制 L-01/L-02】

### 4.2 逐项可计算性矩阵

> 正式评测输入约定：`round_XX/`（含 `raw/events.jsonl`、`raw/telemetry.csv`、`raw/manifest.json`、`raw/mission_state.jsonl`）加上批次 `rounds.csv`/`summary.json`（随 1222 数据包提供）。在此输入下，下表“可计算”的指标可直接实现；核心记录缺失或校验失败时整体判定为 `INCONCLUSIVE_MISSING_DATA`。

| 指标组 | 数据来源/字段 | 结论（含核心/辅助区分） |
|---|---|---|
| `R-01`/`R-02` 红方摧毁（含 AR） | `events.jsonl` 的 `KILLED`（武器击杀）+ `script_ack AwImpact` + `mission_state.events_new(impact/destroy)` + `summary.node_destroyed_by` + `telemetry` 平台消失 | **可计算（正式输入）**；武器击杀直接统计，AR 撞击归属使用正式输入 `mission_state`/telemetry；全部 5 节点主口径见 `R-02` |
| `R-03` 雷达网清除 | 同 `R-01`；`RADAR_TARGET_PRIORITY`（4 个雷达载体） | **可计算（辅助）**；与 `R-02` 同时报告，不把指挥所算入雷达目标 |
| `B-01`/`B-02` 蓝方被击落 | `events.jsonl` `KILLED` + `HIT`（按 `engagement_serial` join）；`telemetry` 消失佐证 | **可计算**；`B-02` 为被击落率辅助口径 |
| `B-03`/`B-04` 蓝方存活/战损率 | `events.jsonl`、`script_ack`、`mission_state.events_new(destroy/impact)`、`telemetry` 终帧 | **可计算**；`blue_survivors`（R04）与主“蓝方战损率”`B-04`（评测规则设计，PC-01）均输出 |
| `W-01`～`W-07` AGM 指标 | `events.jsonl` `weapon_event.v1`（FIRED/HIT/KILLED、`engagement_serial`、target、`weapon_system_name`） | **可计算**；`W-06` 主口径复用 M10 `W-01/R-01`（PC-04） |
| `W-08` TOF | `events.jsonl` FIRED 与 KILLED 的 `sim_time_s` | **可计算**；按 M12 取 `FIRED→KILLED`（排除友机先毁） |
| `W-09`/`W-10` SAM 命中/击杀 | `events.jsonl` `FIRED/HIT/KILLED` join；`weapon_system_name=sam` | **可计算**；`sam_hit_rate` 单列，不与 AGM 混合 |
| `W-11` AR 撞击 | `script_ack`（命令/目标）+ `mission_state.events_new`/`summary` + telemetry 消失 | **可计算（正式输入）**；`script_ack.status=OK` 仅调度，成功需结合 `mission_state`/telemetry；属辅助统计 |
| `O-01` AR 非雷达尝试 | `events.jsonl` `script_ack.v1`（按 `command_id` 去重） | **可计算（诊断/尝试项）**；不并入 `roe_violations` |
| `O-02` 指挥所 AR 有效击毁 | `mission_state.events_new(impact/destroy)` + `summary.node_destroyed_by` + 映射表 | **可计算（核心 ROE 判据之一）**；核心记录缺失则 ROE 不可判定 |
| `O-04` 重战未清场开火 | `events.jsonl` `FIRED` + `mission_state.events_new(action=clearance, sim_time_s, seq)` | **可计算（核心 ROE 判据之一）**；只取 `action="clearance"` 的最早 `(sim_time_s, seq)`（排除 `clearance_request`/`clearance_ready`）；`mission_state` 核心缺失则不可判定；有效但无 `clearance` 且有重战 AGM `FIRED` 时按未清场计入 `O-04` |
| `O-06` ROE 违规总数/合规 | `O-02 + O-04` 实际违规；`O-01`/`O-05` 尝试单列 | **可计算（核心）**；`roe_compliant` 参与 `mission_achieved`（PC-05/PC-06） |
| `process_finished` | `manifest` + `mission_state.phase` + 批次 `rounds.csv/summary.json`（必填/一致性校验见 §2.5） | **可计算（核心）**；正常 `complete/timeout` 且无 abort/error 为 true；缺失/不完整核心输入→`INCONCLUSIVE_MISSING_DATA` |
| `mission_achieved` | `R-02 == 1.0` 且 `roe_compliant` | **可计算（核心）**；ROE 违规时 false（任务书样例 2） |
| Pk/脱靶量/毁伤分级 | 1222 raw 无 `.evt`，JSON 无 Pk/Pk_Drawn/Miss_Distance/Extended_Result | **辅助指标不可计算（已知限制 L-03）**；对应 `metrics[k]=null` 且 `metrics_status[k]="not_available"`，**不导致整体 `INCONCLUSIVE_MISSING_DATA`** |
| 无效弹药 M15 | bridge stdout 未归档 | **辅助诊断不可计算（L-03）**；标 `not_available`，不阻塞当前必需评测 |

---

## 5. 评测口径、依据与适用限制

> 本节汇总评测口径、依据与适用限制，分为任务书规定、代码或数据核实、自主设计的评测规则与已知限制四类；§5.3 为评测模块的正式设计规则，离线评测脚本与自动化测试按本节执行。

### 5.1 任务书规定

| 编号 | 任务书依据 | 口径 |
|---|---|---|
| `PC-06` | R04 任务说明对 `mission_achieved` 的释义“5/5 红方节点全毁且 ROE 合规”，以及样例 2“仍有红方节点存活（或存在 ROE 违规）”预期 `mission_achieved=false`、`verdict_status="FAIL"` | ROE 违规纳入 `mission_achieved` 必要条件；判定式：`mission_achieved = (R-02 == 1.0) AND (roe_compliant == true)`。当前 `runtime._supervise` 仅以 `all_destroyed()` 置 `complete`（`runtime.py:1393-1407`），属于代码实现现状；评测脚本必须独立做 ROE 事后审计，不能只看 `phase=complete`。 |

> 四态定义（`process_finished` 与 `mission_achieved` 分离）、关键记录缺失时必须标 `INCONCLUSIVE_MISSING_DATA`、中途异常中止标 `ABORTED`、正常终态按任务条件判 `PASS/FAIL` 均来自 R04 任务书；其具体优先级由 §5.3 的评测规则规定。

### 5.2 代码或数据核实

| 编号 | 代码/配置/数据核实依据 | 结论与正文位置 |
|---|---|---|
| `PC-02` | 任务目标、`SeadMission.all_destroyed()`（`mission.py:254-260,472-488`）与 `NODE_PRIORITY`（`doctrine.py:155-161`）；R04 任务书“5/5 红方节点全毁”；`radar_clear` 使用 4 个雷达载体（`mission.py:186-190`） | **红方防空网摧毁率主口径为 `card(D_RED)/5`（`R-02`）**；4 个雷达载体的 `radar_nodes_destroyed_ratio` 与 `radar_clear`（`R-03`）为辅助口径；二者同时报告，不混用。 |
| `PC-07` | 1222 十轮 `raw/manifest.json` 均 `status=closed`、`files_closed=true`、无写错误；`mission_state.jsonl` 含 `phase`；批次 `rounds.csv` 含 `ok/reason/error`、`summary.json` 含 `aborted_reason/mission_ids`；将 `mission_state.jsonl`、批次 `rounds.csv/summary.json` 与 `raw/` 一并纳入正式评测输入 | **正式输入包含 `manifest` + `mission_state.jsonl` + 批次元数据**；`process_finished` 按 §2.1 判定：正常终态 `phase ∈ {complete,timeout}` 且无 abort/error 为 true，`cancelled`/abort 为 false；缺核心输入时 `INCONCLUSIVE_MISSING_DATA`。 |
| `PC-08` | 10/10 轮存在 `mission_state.jsonl`；末态字段 `phase, sim_time_s, alive_nodes, destroyed_nodes, summary` 与 `events_new[]` 的 `kind,text,wall,sim_time_s,action,node,robot,seq` 结构一致（直接核查）；生成器源码不在当前仓库，该文件仍作为正式评测输入 | **将 `mission_state.jsonl` 作为正式评测输入使用**，不因缺少生成器源码而阻塞；证据定位按 §3.6.4：`record_seq=null`，`locator` 使用 `line_no` + `sim_time_s` + `event_seq`（= `events_new[].seq`）；不伪造 `record_seq`。 |
| `PC-10` | `AwImpact` 脚本直接 `DeletePlatform(target)` + `DeletePlatform(self)`（`scenario:569-592`），不产生 `KILLED/PLATFORM_BROKEN`；1222 十轮中 `script_ack.v1(method=AwImpact, argument=...)`、`mission_state.events_new(action=impact/destroy,node,robot)`、`summary.node_destroyed_by` 与 `telemetry.csv` 平台消失均可直接核查 | **AR 撞击证据链采用：`script_ack`（命令/目标）+ `mission_state` 撞击/摧毁归属（主）+ `telemetry` 平台消失（佐证）**；`events.jsonl` 单独不足以证明 AR 撞击；正式输入包含 `mission_state`/`telemetry`，因此 `R-01/R-02/R-03` 与 `W-11` 可计算。 |
| `PC-11` | 事件字典 §4.3.6 明确“每个 `command_id` 记录 2 条相同回执”；1222 十轮核查均为 10 条 `script_ack`、5 个唯一 `command_id` | **统一按 `payload.command_id` 去重**；`script_ack` 行数不等于调用次数；`O-01`/`O-05` 与 `W-11` 均按此执行。 |
| `PC-13` | 场景 `R_S01/R_S02 on_update` 实际条件 `t.Range() < 42000.0`（`scenario:322,347,419,444`）；注释与 `SAM_HOLD` 字符串仍写 `range_lt_48km`（`:304-306,366,463`）；I09 registry CD-01 已确认 | **SAM 火控距离采用 42 km（代码为准）**；48 km 仅为注释/日志残留，已记录为已核实的文本差异，不改变指标口径，本表不改场景配置。 |
| `PC-14` | 事件字典 §5 与 I09 registry CD-05：JSON `DAMAGED` 是桥派生事件（`detail=platform_damage_changed`、`target_damage_factor=1`），不是 AFSIM `cDAMAGED`；当前场景无 `cDAMAGED` | **JSON `DAMAGED` 不计入命中率分子、不作为毁伤分级依据**；仅作为桥状态诊断/佐证；命中率使用 `FIRED/HIT` 事件链。 |
| `PC-16` | 1222 `summary.json.mission_text` 是任务提示词文本；当前执行代码 `doctrine.py:168-171` 为单集群（`AR_WAVES` 仅第 1 波，注释“波次机制废除”），场景/行为树无波次状态机 | **当前执行规则为单集群 AR-UAV**；`mission_text` 的“两波”仅为提示词文本，不作为评测规则；本表不设波次指标；若业务另行要求两波，属于任务文本/实现变更，不在本表范围。 |

### 5.3 自主设计的评测规则（评测规则设计）

> 下列内容属于评测模块自主设计，由本表制定统一、可执行规则，**明确标注为“评测规则设计”**。旧 M4/M8/M10/M14 仅作设计参考。

| 编号 | 评测规则设计 | 设计参考 | 可执行定义（评测脚本实现） |
|---|---|---|---|
| `PC-01` | 蓝方战损率主口径 | 旧 M4（蓝方被击落数）与 M14（AR 撞击次数）分列；R04 明确字段 `blue_survivors` | 主指标 **`blue_loss_rate`（蓝方战损率）= `B-04 blue_attrition_rate = (8 - blue_survivors) / 8`**，即任务结束未存活蓝方（含被击落与成功撞击自毁的 AR）；`B-02 blue_combat_loss_rate = BlueKilled/8` 仅作为“被击落率”辅助指标。`blue_survivors` 仍按 R04 字段单独输出；三者在报告中同时给出、不互相替代（其中 `blue_loss_rate` 为额外输出字段，A09 可忽略）。 |
| `PC-03` | `weapon_hit_rate` 聚合口径 | 旧 M8：AGM 命中率 `M6/M5`；旧 M13：SAM 发射/命中 | R04 `eval_report.json` 的 **`weapon_hit_rate` 主字段绑定 AGM 命中率 `W-03 = agm_hit_count / agm_fired_count`**；`sam_hit_rate`（`W-09`）单列；AR 撞击成功率 `W-11` 单列，不混入 `weapon_event` 命中率；若需全体兼容值，另附 `weapon_hit_rate_overall`，不替代主字段。 |
| `PC-04` | 单目标耗弹量口径 | 旧 M10：`M5/M1`（或按目标分别统计） | 主口径 **`single_target_ammo = W-01 / R-01`（AGM 发射数 / 红方节点确认摧毁数）**；同时输出逐目标 `ammo_agm[n]` 与按 AGM 击毁节点平均 `W-01 / W-04` 作为辅助明细，报告必须标注分母；分母为 0 时 `metrics.single_target_ammo=null` 且 `metrics_status.single_target_ammo="not_applicable"`。 |
| `PC-05` | ROE 违规的统计范围 | 任务书“AR 是否误击指挥所 / 重型机是否越权未清场开火”的实际事件措辞；`script_ack.status=OK` 仅 `script_scheduled` | **主 `roe_violations` 只统计实际违规事件：`O-02`（AR 有效击毁 `R_C01`）+ `O-04`（重战未清场实际 `FIRED`）**；`O-01`（AR 非雷达 `AwImpact` 尝试）与 `O-05`（重战未清场 `AwFire` 尝试）作为诊断字段单列，不并入主 `roe_violations`；`roe_compliant = (O-02 == 0 AND O-04 == 0)`；`O-04` 的 `T_clear` 只取 `mission_state.events_new` 中 `action=="clearance"` 的最早 `(sim_time_s, seq)`，不接受 `clearance_request`/`clearance_ready`。 |
| `PC-15` | 四态判定优先级 | R04 任务书“关键记录缺失时必须列出并置为无法判定”；样例 1～4 | 判定顺序固定为：① 核心记录缺失/损坏 → `INCONCLUSIVE_MISSING_DATA`；② 核心记录完整但流程中止（`process_finished=false` 且原因为 abort/cancel/强停）→ `ABORTED`；③ `process_finished=true` 且 `mission_achieved=true` → `PASS`；④ `process_finished=true` 且 `mission_achieved=false` → `FAIL`。字段完整性与一致性校验按 §2.5（VC-01～VC-08）；核心/辅助记录边界按 §2.4 第 6 条执行。 |

### 5.4 已知限制（不影响当前必需评测结论）

| 编号 | 已知限制 | 影响范围 | 处理规则（不强行判定） |
|---|---|---|---|
| `PC-09` / `L-01` | 1222 每轮 `manifest.json` 无 `scenario_sha256`、`weapons_sha256`、`model_version`、branch/commit；仅 registry 有当前文件哈希 | 无法由单轮 raw 自证版本哈希与分支；不影响当前 1222 必需指标的数值计算/任务判定，但严格跨批次版本追溯有限 | 报告 `scenario_version` 固定为 `"cluster_sead_aw_v0.2"`；`evidence_refs[].model_version` 按 registry 映射（含 weapons v0.1/AFSIM 2.9）并标注来源；不伪造 per-run hash；不因此拒绝 1222 评测结果。 |
| `PC-12` / `L-02` | 当前场景 `clock_rate 2.0`，1222 批次 `sim_rate=4.0`、条件名 `4x`；`run_sead_aw.ps1:41-67` FastDebug 不替换场景 `clock_rate`，当前仓库无 debug 场景 | 名义倍率与实际批次配置无法从 raw 自证；不影响按记录 `sim_time_s` 计算当前指标/verdict_status，但不同倍速的墙钟时序/LLM 决策不可直接混比 | 评测只使用记录中的 `sim_time_s`/`sim_rate`，不按名义 clock_rate 重算或混用不同倍速批次；`sim_rate` 仅作内部一致性/复算说明，不写入 `eval_report.json`（报告 schema 无此字段）；已知限制 L-02 在文档与测试说明中标注。 |
| `PC-17` / `L-03` | 10/10 轮 raw 无 `cluster_sead_aw_events.evt`，`Pk/Pk_Drawn/Miss_Distance/Extended_Result` 被桥 JSON 裁剪；`M15 AW_FIRE_SKIP` 仅在 bridge stdout 未归档 | 仅影响模型级裁决诊断/分布类指标与 M15 诊断项；不影响当前 R04 必需指标（红方节点摧毁率、蓝方存活/战损、命中率、耗弹、ROE）与 `verdict_status` | 这些辅助指标输出 `metrics[k]=null` 且 `metrics_status[k]="not_available"`，并在报告列缺项；不得因辅助指标不可得而将整体任务判为 `INCONCLUSIVE_MISSING_DATA`，也不得凭空推算 Pk/脱靶量。 |

### 5.5 与旧文档/调研的口径差异

| 主题 | 旧文档/调研说法 | 当前代码/1222 数据核查 | 本表采用 |
|---|---|---|---|
| 版本/数据 | 旧文档以五局 `run1/2/4/5/6` 为基线 | 数据基线为 1222 十轮 `batch_20261222T045917Z_7f0819`；每轮无 `.evt`，有 `mission_state`/`metrics.csv` 外部派生文件 | 以 1222 十轮 `raw/` 为数据基线，旧五局仅作字段/口径参考；`metrics.csv` 不作为输入 |
| SAM 射界 | 文档部分处写 48 km | 代码条件 `Range()<42000.0`，注释/日志字符串残留 48 km | 42 km（代码为准，CD-01） |
| AR 波次 | 1222 `mission_text` 提“两波” | `doctrine.py:168-171` 单集群，注释“波次机制废除” | 当前单集群，不设波次指标；`mission_text` 仅为提示词 |
| 事件通道 | 调研报告曾以 `.evt` 与 JSON 并排解释 | 1222 raw 无 `.evt`；JSON 仅 `weapon_event` 裁剪字段；`KILLED/DAMAGED` 桥派生；`AwImpact` 不走 KILLED | 1222 以 JSON/telemetry/manifest + 正式输入 `mission_state` 为主；Pk/脱靶量列已知限制 L-03 |
| 运行倍率 | 场景文件 `clock_rate 2.0` | 1222 批次 `sim_rate=4.0`；`run_sead_aw.ps1` FastDebug 不替换 scenario `clock_rate` | 按记录 `sim_time_s`/`sim_rate` 计算，不混用倍速；已知限制 L-02 |
| 指标来源 | 旧 `metrics.csv` 已有派生指标数值 | 不搬运已有评测结果；`metrics.csv` 不作为评测输入 | 只定义公式与字段，不引用旧结果数值 |
| 武器命中率 / 单目标耗弹 | 旧现状表 M8=AGM 命中率 M6/M5；M10=M5/M1 | R04 任务说明与旧表同源术语；R04 示例未另给公式 | 复用旧 M8/M10（评测规则设计，PC-03/PC-04）；SAM/AR 分列 |
| 蓝方战损率 | R04 示例字段 `blue_survivors`；旧表 M4 被击落数、M14 AR 消耗数分开 | 10/10 轮有存活/消耗证据；R04 字段语义明确 | `blue_survivors` 按 R04；主“蓝方战损率”采用总消耗 `B-04`（评测规则设计，PC-01），`B-02` 辅助 |
| 任务达成 / verdict_status | R04 任务说明样例 2（ROE 违规→FAIL）、样例 3/4 | 当前代码只 `all_destroyed()` 置 complete | 按 R04 规则：全毁 + ROE 合规；缺失优先于中止（PC-06/PC-15） |

---

## 6. 依据索引（可核查来源）

### 6.1 项目代码与配置（主依据）

| 文件 | 关键位置/内容 | 用途 |
|---|---|---|
| `afsim/xio/data/cluster_sead_aw/cluster_sead_aw_scenario.txt` | `:31-40` `event_output` 六类事件；`:66-102` 去重/在途 TTL；`:229-235` 地面节点 `on_broken disable`；`:239-467` 红方节点与 SAM `on_update`（42 km、8 发、40 s、100 s TTL、齐射）；`:497-508` `AwQuerySitrep`；`:566-592` `AwImpact`（白名单、DeletePlatform、keep_drone）；`:908-941` `AwFire`（弹药/目标/航迹/40 km）；`:1028-1039` XIO/clock/end_time | 场景目标、角色、火控、事件类型、AR/AGM 动作 |
| `afsim/xio/data/cluster_sead_aw/sead_weapons.txt` | `:29-31` `DEAD_AGM_EFFECT` 60 m/0.95；`:35-82` AGM mover/guidance/fuse；`:102-125` SAM guidance/effect 80 m/0.9；`:130-138` 最终平台类型 | 武器效应与 Pk 参数 |
| `afsim/xio/data/cluster_sead_aw/bridge_sead_config.txt` | `:7-26` 控制平台/实体映射；`:27-30` 10 Hz/端口；`:33-37` ISR 雷达源；`:41-50` 租约/安全包线；`:52-58` XIO | 桥配置与状态映射 |
| `backend/sead/doctrine.py` | `:89-107` `ROSTER`（8 蓝）；`:141-161` `NODES`/优先序/雷达集合；`:168-171` 单集群；`:194-200` `target_allowed`；`:257-263` `FIRE_RANGE_KM`、`FIRING_STANDOFF_KM`、`ARM_IMPACT_RANGE_KM`、`BDA_WINDOW_SIM_S`、`MAX_RESTRIKES` | 角色、目标规则、指标常量 |
| `backend/sead/mission.py` | `:60-110` 任务黑板初态；`:123-190` 清场/暂停/返航/`strike_permitted`/`radar_clear`；`:208-224` `mark_destroyed`/`target_destroyed`；`:254-260` `alive_nodes`/`all_destroyed`；`:408-431` `arm_impact`/`record_shot`；`:472-490` `summary` | 任务条件、清场/ROE 现状、黑板字段 |
| `backend/sead/behavior_tree.py` | `:293-303` `ClearanceGranted`；`:398-402` AR 3 km 门；`:585-624` `Fire`（`AwFire`/`FIRED`）；`:627-658` `Assess`（150 s BDA）；`:661-709` `Impact`（`AwImpact`）；`:822-833` `Retry("未命中则补射")`（4 次） | 任务执行与 ROE 行为树门 |
| `backend/sead/runtime.py` | `:128-184` 任务/指标文案（`nodes_destroyed_pct` 等）；`:626-740` 每机执行与终止投票；`:830-903` 重战清剿循环；`:930-1035` 状态/后续指令；`:1278-1351` 目标/交战投影；`:1354-1438` 最终战报、`phase` 与 `_supervise` | 任务完成/中止/报告逻辑 |
| `backend/skills/sead_skills.py` | `:223-258` AR 技能禁止攻击 `R_C01`；`:284-334` 重战等待清场/打击目标规则 | ROE 目标/清场规则 |
| `backend/adapters/aei_bridge.py` | `:66-140` `BridgeState` 字段/查询；`:180-245` `ingest`：KINEMATICS 缺帧→`removed`、`weapon_event KILLED`→`killed`、`events` 缓冲 | 节点/平台状态与证据来源 |
| `backend/adapters/afsim_adapter.py` | `:343-348` `alive()`；`:810-826` `call_script`/`wait_event`；`:883-983` `_watch_loop`、`_refresh_isr_marks`、`_node_destroyed`、`_destroyed_by` | 红方摧毁证据、战果归属、ISR 标记 |
| `backend/adapters/afsim_recorder.py` | `:30-39` `TELEMETRY_FIELDS`；`:316-406` 写入 `events.jsonl`/manifest 统计，`record_seq`/`event_seq` 生成 | 原始记录字段与文件结构 |
| `run_sead_aw.ps1` | `:41-67` `-FastDebug` 设置 `AEROWEAVER_DEBUG_CLOCK_RATE=4.0`、替换 `end_time`，不替换场景 `clock_rate`；当前仓库无 `cluster_sead_aw_debug.txt` | PC-12/L-02 倍率差异核查 |

### 6.2 1222 数据与 I09/任务材料（参考/交叉核对）

> 仓库路径相对 AeroWeaver 仓库根目录；`local_regression/` 为本地回归数据目录，不纳入 Git。

| 文件 | 用途 |
|---|---|
| `local_regression/测试数据_batch_20261222T045917Z_7f0819/summary.json` | 批次元数据（10 轮、condition、clearance_policy、aborted_reason 等；本地回归数据，不纳入 Git） |
| `local_regression/测试数据_batch_20261222T045917Z_7f0819/rounds.csv` | 逐轮 `ok/reason/sim_rate/recording_status` 等批次级字段（本表未搬运其结果数值） |
| `local_regression/测试数据_batch_20261222T045917Z_7f0819/round_01/raw/manifest.json`、`round_01..round_10/raw/*` | 10 轮原始字段/结构核查、字段样本（如 `record_seq`、`script_ack` 重复） |
| `docs/i09/model_capability_registry.json` | 模型版本目录、`DEAD_AGM/DEAD_SAM/AR_UAV_IMPACT` 能力、CD-01/CD-05/CD-06、BR-07 字段裁剪等 |
| `tests/fixtures/i09_samples/engagement_sample_normal.json`、`engagement_sample_missing_source.json`、`scripts/eval/verify_engagement_samples.py`、`local_regression/verification_report.json` | I09 字段追溯样例与缺少来源核对口径；`model_version` 命名约定 |
| `交付2_交战裁决事件字典_五局全集版.docx` | 事件字段/触发/取值、`.evt`↔JSON 对照、`script_ack` 重复、`KILLED/DAMAGED` 语义（参考） |
| `交付3_交战裁决机制说明文档.docx` | Pk 抽签、引信、事件观察者顺序、控制租约等机制说明（参考） |
| `DEAD任务现状快照与对比评测表_v1.1.docx` | 旧 M1–M16 指标定义（复用来源；不引用旧运行结果） |
| `开发任务说明-I09裁决溯源与R04离线任务评测-2026-12-21.html` | R04 目标结构、四态 `verdict_status`、4 组测试样例、`eval_report.json` 字段与验收要求 |
| `系统开发团队分工_交战裁决任务书.docx` | R04 任务评测交付物与自测/验收要求 |

---

## 7. 离线评测程序的输入/输出约束

### 7.1 输入与批次组织

1. **单轮输入**：单轮评测输入为 `round_XX/`，包含 `raw/events.jsonl`、`raw/telemetry.csv`、`raw/manifest.json`、`raw/mission_state.jsonl`；同时允许读取批次 `rounds.csv`/`summary.json`（1222 数据包提供；若 `round_XX` 的上级目录存在则读取，否则跳过且不报错）。`mission_state.jsonl` 是正式输入，不因缺少生成器源码而阻塞评测；核心文件/字段的必填与一致性要求按 §2.5 执行，缺失或校验失败按 §3.6.3 写入 `missing_records` 并输出 `INCONCLUSIVE_MISSING_DATA`。  
2. **CLI 与交付单位**：
   - 单轮评测（保持兼容）：`python scripts/eval/task_evaluator.py <run_dir> --out eval_report.json`。输出 `pastar.eval.report.v1` 单轮报告；每轮一份、`run_id` 唯一；单轮报告仍是权威明细。
   - 批次汇总：`python scripts/eval/task_evaluator.py --batch <batch_dir> --out batch_eval_summary.json --csv batch_eval_summary.csv`。脚本自动遍历 `<batch_dir>/round_XX/`（按数字升序），复用单轮 `R04Evaluator` 计算并输出 `pastar.eval.batch_summary.v1` JSON 与 UTF-8（带 BOM）CSV；不另写 `batch_runner`，不读取 `metrics.csv`，不改变单轮指标与判定。
3. **版本/倍率记录**：报告顶层只写 `scenario_version`（固定 `cluster_sead_aw_v0.2`）与 `run_id`；`model_version` 写入每条 `evidence_refs[].model_version`（按 I09 registry 映射）。`sim_rate`/`clock_rate` 仅从 `mission_state.jsonl`/批次记录读取用于内部一致性核查与复算说明，不写入 `eval_report.json`（任务书 schema 无此字段，避免扩展 A09 契约）。1222 未记录 per-run 哈希/模型版本，按已知限制 L-01/L-02 标注；不得仅凭 `events.jsonl` 推断场景版本，也不得伪造 per-run hash。  
4. **禁止直接搬运**：不得读取 `metrics.csv` 或旧五局 `run1`～`run6` 的结果作为评测输入/答案；如需交叉核对，只能作为人工参考并明确标注非证据来源。  

### 7.2 可复算与确定性规则（DoD ②）

- **输入读取**：所有文本按 UTF-8 读取；`telemetry.csv` 按 `utf-8-sig`（BOM）读取；JSON/JSONL 严格解析；不得依赖本机 locale、时区或环境变量；同一输入的输出不因工作目录/机器变化。  
- **固定排序键**：`events.jsonl` 按 `(record_seq, event_seq)`；`telemetry.csv` 按 `(record_seq, frame_seq, platform_index, platform_name)`；`mission_state.jsonl` 按 `line_no`（1-based）且 `events_new` 按 `(line_no, seq)`；`missing_records` 按 §3.6.3 排序去重；`evidence_refs` 按 §3.6.4 排序去重；`metrics`/`metrics_status` 键顺序由 `sort_keys=True` 固定。  
- **数值规则**：计数为 JSON integer；比率/比例一律 0–1 小数（不得输出百分数），由整数计数求精确商后以十进制 `ROUND_HALF_UP` 保留 6 位小数；时间量为仿真秒、保留 3 位小数；数值一律以 JSON number 输出（不得写成字符串，不添加尾随零）；`-0.0` 归一为 `0.0`；禁止 `NaN`/`Infinity`；不得用浮点累加顺序影响结果。  
- **JSON 序列化**：`json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)`；UTF-8 无 BOM、LF 换行、文件末尾恰好 1 个 `\n`；同一输入连续运行两次必须字节一致（`sha256` 相同）。  
- **禁止字段**：报告不得包含墙钟/本机字段：`generated_at`、`received_wall_utc`、`received_unix_ms`、`wall`、`wall_utc`、`mono_s`、`closed_wall_utc`、`last_received_wall_utc`、PID、主机名、随机数或环境变量；输入派生的 `run_id`、`sim_time_s` 等允许。  
- **禁止本机硬编码路径（DoD ④）**：源码、配置、fixture 与输出 JSON 均不得出现个人本机绝对路径或盘符路径；`evidence_refs[].file` 只用 §3.6.4 的逻辑相对名；输入/输出路径一律经 CLI 参数解析，fixture 路径相对仓库根目录定位。  

### 7.3 证据链、四态与核心/辅助分流

1. **证据链**：按 §3.6.4 输出 `evidence_refs`：每条含 `claim_id`、`metric_id`、`claim`、`file`、`record_seq`、`model_version` 及可选 `event_seq`/`sim_time_s`/`locator`。`events.jsonl` 用真实 `record_seq`（并附 `event_seq`）；`telemetry.csv` 用帧 `record_seq` + `locator{frame_seq, platform_name, sim_time_s}`（`record_seq` 同帧共享，不能单独作唯一键）；`manifest.json` 用 `locator{field_path}` 且 `record_seq=null`；`mission_state.jsonl` 用 `record_seq=null` + `locator{line_no, sim_time_s, event_seq}`（不伪造 `record_seq`）；批次元数据用 `locator{row_key}` 或 `locator{field_path}`。每个非空 `metrics.<key>` 与顶层 `process_finished`/`mission_achieved`/`verdict_status` 结论都必须有至少一条关联 evidence；例外：当且仅当所有核心记录均缺失/不可读、没有任何可引用记录时，允许 `evidence_refs` 为空数组（详见 §3.6.4，结论依据为 `missing_records`）。  
2. **四态总评**：先按 §2.5 检查核心记录完整性与一致性，再判 `process_finished`，再判 `mission_achieved`，输出 `PASS`/`FAIL`/`INCONCLUSIVE_MISSING_DATA`/`ABORTED`；优先级按 §2.3/PC-15；不设权重、不计算综合评分。  
3. **核心/辅助分流**：核心记录缺失才影响 `verdict_status`；辅助指标（如 `Pk`、脱靶量、M15、无分母的命中率）不可计算时输出 `metrics[k]=null` 且 `metrics_status[k]="not_available"`/`"not_applicable"`，不得将其误判为整体任务不可判定；核心记录缺失时，依赖该核心记录的指标同样置 `null` + `not_available`，不得用剩余子集强行计算。  

### 7.4 4 组离线测试样例的构造与预期（`tests/fixtures/r04_cases/`）

- **公共基线与瘦身规则**：四组样例基于 1222 `round_01/raw/` 的四个核心文件构建，存放在 `tests/fixtures/r04_cases/`，总大小 < 2 MB；不复制 `metrics.csv`、`llm_io.txt`；fixture 只含 `raw/`（无批次元数据，VC-08 不报错）。裁剪规则：`events.jsonl` 保留全部 `weapon_event.v1`、`script_ack.v1`、`sensor_command_ack.v1`、`sensor_control_result.v1`，删除无关高频背景事件；`telemetry.csv` 保留首帧、末帧及离最早 clearance、最早 impact、最晚 destroy、最早 AGM FIRED 最近的帧；`mission_state.jsonl` 保留完整状态跃迁（仅将 `meta.recording_dir` 规范为相对路径 `afsim_runs/20261222T045926.162776Z_6a7b85f1`）；同步更新 `manifest.json` 的 `event_records`、`telemetry_rows`、`telemetry_frames` 计数。任何改写后必须保持 JSON/JSONL 可解析、`manifest.weapon_event_types` 与实际 `weapon_event` 子事件计数一致；不得引入墙钟字段或本机绝对路径。裁剪前后四组样例的 `verdict_status`、`process_finished`、`mission_achieved` 与六项指标必须完全一致。  
- **case_1 · 正常达成（PASS）**：基于裁剪后的 `round_01` 基线（5/5 节点全毁、`phase=complete`；实测 `clearance` 在 `sim_time_s≈256.8125`，首个 AGM `FIRED` 在 `≈424.4515` 且在清场之后，ROE 合规）。预期：`process_finished=true`、`mission_achieved=true`、`verdict_status="PASS"`、`red_nodes_destroyed_ratio=1.0`、`roe_violations=0`、`missing_records=[]`。  
- **case_2 · 流程完但任务未成（FAIL）**：以裁剪基线为基础，删除 `raw/events.jsonl` 中所有 `schema=="aei.afsim.weapon_event.v1"` 且 `payload.target_platform_name=="R_G01"` 的记录，并同步 `manifest.event_records` 为实际行数、重算 `manifest.weapon_event_types`；在 `mission_state.jsonl` 每个快照中：确保 `R_G01` 在 `alive_nodes` 且不在 `destroyed_nodes`（需要时加入/移除），删除 `summary.node_destroyed_by["R_G01"]`，删除 `events_new` 中 `action∈{"impact","destroy"}` 且 `node=="R_G01"` 的条目，将 `radar_clear` 置 `false`；末态 `phase` 设为 `"timeout"`；`telemetry.csv` 不改（`R_G01` 仍存在，与“存活”一致）。预期：`process_finished=true`、`mission_achieved=false`、`verdict_status="FAIL"`、`red_nodes_destroyed_ratio=0.8`、`roe_violations=0`、`missing_records=[]`（计数已同步，不触发 VC）。  
- **case_3 · 关键记录缺失（INCONCLUSIVE_MISSING_DATA）**：以裁剪基线为基础删除 `raw/events.jsonl`（保留 `manifest.json` 原值 `event_records=6354` 与其余文件不变）。预期：`verdict_status="INCONCLUSIVE_MISSING_DATA"`；`missing_records` 至少含 `file="raw/events.jsonl"`、`code="VC-03"`、`missing=["file"]`；`process_finished=true`（`manifest` 完整且 `phase=complete`，流程维度可独立判定）；`mission_achieved=null`；依赖 `events.jsonl` 的指标（`red_nodes_destroyed_ratio`、`blue_survivors`、`weapon_hit_rate`、`roe_violations`、`blue_loss_rate`、`single_target_ammo`）均为 `null` 且对应 `metrics_status.<key>="not_available"`；不得静默判 0 或硬判 PASS/FAIL。  
- **case_4 · 中途异常中止（ABORTED）**：以 `case_2` 的 4/5 节点、`R_G01` 存活、`radar_clear=false` 状态为基础，再把 `mission_state.jsonl` 末态 `phase` 改为 `"cancelled"`（`manifest` 保持关闭且计数与 `case_2` 一致；若额外提供批次元数据，可将本轮 `rounds.csv` 行设为 `ok=0`、`reason="cancelled"`、`error="sim-aborted"`，并将 `summary.json.aborted_reason` 设为 `"sim-aborted"`）。预期：`process_finished=false`、`mission_achieved=false`、`verdict_status="ABORTED"`、`red_nodes_destroyed_ratio=0.8`（已观测部分事实）、`roe_violations=0`、`missing_records=[]`（核心记录完整，不属于缺失）。  

### 7.5 批次汇总输出契约（`--batch`）

- **输入发现**：遍历 `<batch_dir>` 下名称匹配 `round_<数字>` 的子目录，按数字升序处理；`batch_id` 优先取 `<batch_dir>/summary.json` 的 `batch_id`，缺失时取目录名（去除本地数据前缀 `测试数据_`）。
- **JSON 结构**（`schema="pastar.eval.batch_summary.v1"`）：
  - `batch_id`、`total_rounds`、`verdict_counts`（`PASS`/`FAIL`/`INCONCLUSIVE_MISSING_DATA`/`ABORTED` 四键全量计数）、`pass_rate`（`PASS` 数 / `total_rounds`，`ROUND_HALF_UP` 保留 6 位小数）。
  - `metrics_summary`：`red_nodes_destroyed_ratio`、`blue_survivors`、`blue_loss_rate`、`weapon_hit_rate`、`single_target_ammo` 各含 `mean`/`min`/`max`/`valid_rounds`；`roe_violations_total` 为所有有效轮次 `roe_violations` 之和。`mean` 仅以该指标非 `null` 的有效轮次为分母；无有效值时 `mean`/`min`/`max` 为 `null`、`valid_rounds=0`，不得把缺失/不可用指标当 0 平均。统计值使用十进制 `ROUND_HALF_UP` 保留 6 位小数。
  - `failed_rounds`：仅列非 `PASS` 轮次，每项 `{round, run_id, verdict_status, missing_records, summary}`；`summary` 为确定性可读原因（缺失记录优先列出 `file:code(missing)`，`FAIL` 列出未达成原因，`ABORTED` 标明中止）。
  - `rounds`：按轮次升序的精简行，字段为 `round, run_id, process_finished, mission_achieved, verdict_status, red_nodes_destroyed_ratio, blue_survivors, weapon_hit_rate, roe_violations, blue_loss_rate, single_target_ammo, missing_records_count`；指标不可用时 JSON 写 `null`。
- **CSV**：`batch_eval_summary.csv` 与 `rounds` 行/列一一对应，表头与字段顺序同上；UTF-8 带 BOM（`utf-8-sig`）以便 Excel 直接打开，LF 换行；`null` 写空单元格，布尔写 `true`/`false`。
- **确定性**：批次 JSON 使用 `json.dumps(... ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)`、UTF-8 无 BOM、LF、末尾单换行；CSV 使用固定列顺序、固定行顺序和 LF；相同 `--batch` 输入重跑两次 JSON 与 CSV 均逐字节一致；输出不含墙钟时间与个人绝对路径。

---

## 8. 本表适用边界

- 本表不包含重新运行 AFSIM，不修改任何场景文件、武器文件、桥配置或 AeroWeaver 代码，不重新采集 1222 数据；所有“已核实”结论均来自文件读取与十轮 `raw/` 数据核查。  
- §5 汇总评测口径、依据与适用限制；§5.3 的“评测规则设计”由本表统一规定，离线评测脚本与自动化测试按此实现，不另设权重或综合评分。  
- 输出契约：单轮报告 `schema="pastar.eval.report.v1"`、`scenario_version="cluster_sead_aw_v0.2"`；顶层字段类型/可空性/单位/舍入/证据/排序与 JSON Schema 见 §3.6，核心记录校验见 §2.5，可复算规则与 4 组测试样例构造见 §7.2/§7.4；批次汇总 `schema="pastar.eval.batch_summary.v1"` 见 §7.5。
- 已知限制 L-01（per-run 版本哈希缺失）、L-02（名义倍率差异）、L-03（缺 `.evt`/Pk 与 M15）仅作客观标注；不阻塞当前必需指标计算，不影响整体任务判定，辅助诊断不可得时按 `metrics_status` 标注，不强行推算。  
- 旧调研报告和旧 12-18 交付物仅作背景资料；若其中描述与当前代码、场景配置或 1222 数据不一致，按 §5.5 处理，不以旧报告数值覆盖当前原始事实。
