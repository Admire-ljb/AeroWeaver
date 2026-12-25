# A04 只读查询内核与 MCP 接口契约

本文件是 A04 阶段对接文档：给外部智能体、A09 数据汇总和 A03 回放使用。
实现位于 `backend/app/a04_query_service.py`，MCP 入口在 `backend/app/mcp_server.py` 的 `query_*` / `sim_get_status` 三个工具。

## 1. 工具清单

三个工具都只读，不写 raw，不下发指令，不调用 `fly_to` / `release` / `call_script`。

| MCP 工具 | 内核函数 | 用途 |
|---|---|---|
| `query_entity_state` | `query_entity_state` | 查单实体或分组的位姿、速度与出处 |
| `query_request_receipt` | `query_request_receipt` | 查一条指令的回执终态、历史与心跳 |
| `sim_get_status` | `sim_get_status` | 查当前在线仿真或离线 run 的运行状态 |

### 签名

```python
query_entity_state(
    run_id: str,
    entity_id: str | None = None,
    group_id: str | None = None,
    version: str = "latest",
    token: str = "",
) -> dict

query_request_receipt(
    run_id: str,
    request_id: str,
    include_heartbeat: bool = False,
    token: str = "",
) -> dict

sim_get_status(
    run_id: str | None = None,
    token: str = "",
) -> dict
```

`entity_id` 和 `group_id` 必须二选一；两个都传或都不传返回 `UNKNOWN_ENTITY`。
`query_entity_state` / `query_request_receipt` 只读取配置的 fixture 或 raw；实时查询请把 `run_id` 指向正在录制的 run，并使用 `version="latest"`。
`sim_get_status` 的 `run_id` 为空或等于当前录制 run_id 时读取当前在线仿真状态（复用 PR #2 逻辑）；其它 `run_id` 读取离线 fixture/raw。

## 2. 四态返回与字段

固定四个 `code`，不要再新增错误码：

```text
OK
EMPTY_RESULT
UNKNOWN_ENTITY
UNAUTHORIZED
```

`ok` 是布尔值：`OK` / `EMPTY_RESULT` 为 true，后两个为 false。

### 2.1 实体查询成功

```json
{
  "ok": true,
  "code": "OK",
  "run_id": "20261217T062035.317336Z_eec0cea5",
  "version": "v1",
  "sim_time_s": 58.8,
  "units": { "alt": "m", "speed": "m/s", "angle": "deg" },
  "data": {
    "entity_id": "UAV_7",
    "group_id": "STRIKER",
    "lat_deg": 24.469966318763937,
    "lon_deg": 120.70000895167283,
    "alt_m": 5000.52338063251,
    "speed_mps": 205.78590289819425
  },
  "source_ref": { "file": "raw/telemetry.csv", "record_seq": 133 }
}
```

- 单实体时 `data` 是对象；分组查询时 `data` 是同一时刻的实体数组。
- `data` 每项固定包含 `entity_id/group_id/lat_deg/lon_deg/alt_m/speed_mps`；`DESTROYED_RED` / `DESTROYED_BLUE` 查询额外带 `destroyed_sim_time_s` 和 `destroyed_source_ref`。
- `units` 固定为 `{"alt":"m","speed":"m/s","angle":"deg"}`。
- `source_ref` 固定为 `{"file": "raw/telemetry.csv", "record_seq": <int>}`，不返回绝对路径。

### 2.1.1 `source_ref` 是什么

`source_ref` 是这次返回值的**出处**，不是计算值，也不是要打开的文件路径。

```json
{ "file": "raw/telemetry.csv", "record_seq": 133 }
```

- `file`：来自哪个原始文件（相对路径）；
- `record_seq`：录制器给这条原始消息分配的编号，**不是 CSV 文件行号**；
- 同一帧的所有实体共享同一个 `record_seq`，所以分组查询的 `source_ref` 指向该帧；
- 回执查询的 `source_ref` 指向最终状态那条 event，不是 `history` 的最后一条；
- 它用于审账和复现：看到响应后可以回到对应原始帧/事件确认数据来源；
- 它只证明“这条结果来自这里”，不改变查询结果，也不会泄露本机绝对路径；
- fixture/raw 的实体、分组和回执查询在返回数据时都带 `source_ref`；`sim_get_status` 只返回状态，不返回 source。


- 实体 ID 用规范外部 ID：蓝方 `UAV_1`～`UAV_8`，红方 `R_G01/R_F01/R_C01/R_S01/R_S02`；`B_TRK1` 这类平台名会映射到规范实体。

### 2.2 合法空结果

```json
{
  "ok": true,
  "code": "EMPTY_RESULT",
  "run_id": "20261217T062035.317336Z_eec0cea5",
  "version": "v1",
  "data": [],
  "message": "分组 DESTROYED_RED 在版本 v1 下暂无记录"
}
```

合法空分组、版本存在但实体暂未出现在该帧、合法空成员，都返回 `EMPTY_RESULT`。
它和 `UNKNOWN_ENTITY` 严格区分：前者是“查得到但为空”，后者是“目标不存在/配置不存在”。

### 2.3 未知实体 / 未知请求 / 未知版本

```json
{
  "ok": false,
  "code": "UNKNOWN_ENTITY",
  "data": null,
  "message": "未找到实体 UAV_99"
}
```

查询不存在的实体、分组、请求、run、版本，以及非法参数组合，统一使用这个码。
不填假 0，不把未知版本悄悄回退到 `latest`。

### 2.4 未授权

```json
{
  "ok": false,
  "code": "UNAUTHORIZED",
  "data": null,
  "message": "Token 无效"
}
```

缺 Token 或 Token 不在白名单都返回此码，并记录 `[MCP][DENY]` 审计日志；日志里不包含 Token 原值。

### 2.5 回执查询成功

```json
{
  "ok": true,
  "code": "OK",
  "run_id": "20261217T062035.317336Z_eec0cea5",
  "request_id": "a168a3d3-7d3a-420f-880c-4ce3e3a995b7",
  "status": "APPLIED",
  "effective_sim_time_s": 61.7290099999971,
  "reason": "temporary_route_applied",
  "history": [
    { "seq": 0, "status": "RECEIVED", "sim_time_s": 61.7290099999971 },
    { "seq": 1, "status": "APPLIED", "sim_time_s": 61.7290099999971 }
  ],
  "source_ref": { "file": "raw/events.jsonl", "record_seq": 150 }
}
```

- 最终状态只取 `APPLIED`、`LEASE_EXPIRED`、`FAILED`；没有终态时才回退到 `RECEIVED`。
- 后面的 `RECEIVED` / `LEASE_RENEWED` 不会把已经生效的 `APPLIED` 降级。
- `history` 每一项固定含 `seq/status/sim_time_s`；默认过滤 `LEASE_RENEWED`，`include_heartbeat=true` 时保留。
- `effective_sim_time_s` 是最终状态的仿真生效时刻，不是墙钟时间。
- `source_ref` 指向最终状态所在的原始事件，不是 history 最后一条。

### 2.6 仿真状态成功

```json
{
  "ok": true,
  "code": "OK",
  "sim_time_s": 815.971109600121,
  "sim_rate": 4.0,
  "ended": false,
  "alive": false,
  "mission_id": "mission-1797488455218-52066a",
  "mission_phase": "complete",
  "mission_active": false
}
```

7 个字段固定为：

```text
sim_time_s, sim_rate, ended, alive,
mission_id, mission_phase, mission_active
```

- `alive` 是当前 AFSIM 状态流是否仍在线（最近 4 秒内仍有帧）。
- `mission_active` 是 `mission_id 非空 且 mission_phase 不在终态集合`，它与 `alive` 不是一回事。
- `sim_get_status` 不返回 `run_id`，以兼容 PR #2 的批处理代码。
- `run_id` 为空或等于当前录制 run 时，字段来自在线状态（`alive` 可能为真）；其它 `run_id` 来自 raw，其中 `mission_phase` 依赖 `mission_state.jsonl`，活跃录制目录通常没有该文件，会返回 `null`。
- 字段原本缺失时返回 `null`；不会把墙钟时间或 0 当成仿真时间。
- raw 的 `ended` 由 manifest 决定：`status=closed` 或 `files.files_closed=true` 时为 true。如果强制结束录制进程，manifest 可能留下 `status=recording`、`files_closed=false`，此时 `sim_get_status(run_id)` 仍会是 `ended=false`，即使遥测/事件已经落盘。
- 实时轮询使用不带 `run_id` 的在线 `sim_get_status()`；如果后端先关闭，轮询连接可能直接以超时结束，最后一条记录不一定是 `ended=true`。轮询收尾后应再用 `sim_get_status(run_id)` 查 raw 的最终状态。

## 3. 数据源与版本

### 3.1 数据源

```text
模式① fixture JSON       →  pytest / 离线四态验收
模式② raw 目录           →  历史版本、回执溯源和实时查询
```

离线配置只能二选一：

```text
AEROWEAVER_A04_FIXTURE   →  fixture JSON 路径
AEROWEAVER_A04_RAW_ROOT  →  真实 raw 目录（可以是 round_XX/raw，也可以是包含多个 run 的父目录）
```

如果两个都配置，离线查询返回 `UNKNOWN_ENTITY` 并说明配置冲突。
实体/分组/回执查询只使用 fixture/raw。`sim_get_status` 不传 `run_id` 或传入当前录制 run_id 时读取当前在线仿真状态；其它 `run_id` 读取 fixture/raw。

#### 3.1.1 fixture / raw 统一口径

无论底层是 fixture 还是 raw，对外返回语义一致：

- 普通分组（`AR_GROUP`、`ISR_GROUP`、`STRIKER`、`RED_IADS`）只返回存活节点；全部成员都毁伤时返回 `EMPTY_RESULT`、`data: []`；
- 单实体查询：查询版本中已毁伤的实体返回 `EMPTY_RESULT`（消息为“暂无存活记录”）；
- `DESTROYED_RED` / `DESTROYED_BLUE`：返回已毁伤节点及最后已知位置；
- 判断证据来源可以不同：fixture 用 `destroyed` 元数据，raw 用 `KILLED` / `AwImpact` 的 `script_ack` 事件；
- 但同一个工具在 fixture 与 raw 下的存活/毁伤返回语义必须一致。

### 3.2 fixture 模式

fixture 文件：`tests/fixtures/a04_offline_sample.json`。

当前夹具包含：

- 2 个版本：`v1`（58.8s）、`v2`（450.0s）；默认固定这两个时间点；
- 6 个分组：`AR_GROUP`（存活 3 架：`UAV_3`、`UAV_4`、`UAV_6`）、`ISR_GROUP`、`STRIKER`、`RED_IADS`、`DESTROYED_RED`（固定空组）、`DESTROYED_BLUE`（样例含 `UAV_2`、`UAV_5` 两名已毁伤蓝方）；
- 13 个实体（8 个蓝方、5 个红方）；
- 1 条含 `LEASE_RENEWED` 心跳和 `APPLIED` 终态的回执；
- 合法 Token `tok_ext_agent` 与无权 Token `tok_denied`（无权 Token 只在证书/测试数据中声明，不被服务接受）。

fixture 的 `tokens.valid` 决定有效 Token。
fixture 的 `DESTROYED_RED` 是固定空组；`DESTROYED_BLUE` 带两名样例毁伤实体和 `destroyed_sim_time_s` / `destroyed_source_ref`。raw 的这两个组按 KILLED + AwImpact 事件动态推导。
fixture 的 `AR_GROUP` 已排除 `DESTROYED_BLUE` 中的 `UAV_2`、`UAV_5`，与“普通分组只返回存活节点”的口径保持一致。
`destroyed` 元数据中的 `UAV_2`、`UAV_5` 在单实体查询中也会返回 `EMPTY_RESULT`（消息为“暂无存活记录”）。

### 3.3 raw 模式

`AEROWEAVER_A04_RAW_ROOT` 可以指向：

- 录制器的活跃 run 目录 `results/afsim_runs/<run_id>`：实时查询用；
- `results/batch_runs/<batch>/round_XX/raw`：每轮结束后由 batch_runner 复制的历史副本；
- 包含多个 run 的父目录（如 `results` 或 `results/afsim_runs`）：按 `run_id` 扫描 `manifest.json`。

`RawSource` 读取 `telemetry.csv`、`events.jsonl`、`manifest.json`、`mission_state.jsonl`（存在时）。

telemetry/events 按文件路径、修改时间、大小做内存缓存；文件变化后重建。
活跃录制会持续重写 manifest，A04 也会重新读取 manifest 并刷新新帧；闭集 run 可复用缓存。
缓存不写回 raw。

raw 模式下支持的分组：`AR_GROUP`、`ISR_GROUP`、`STRIKER`、`RED_IADS`、`DESTROYED_RED`、`DESTROYED_BLUE`。

普通分组（`AR_GROUP`、`ISR_GROUP`、`STRIKER`、`RED_IADS`）只返回存活节点：查询帧之前已被 `KILLED` 或 `AwImpact` 的 `status=OK` 事件判为毁伤的节点会从组结果中剔除。因此 `RED_IADS` 只返回存活红方节点；全部红方节点都毁伤/撞击后返回 `EMPTY_RESULT`。

单实体查询使用同一存活口径：查询帧之前已被 `KILLED` 或 `AwImpact` 的 `status=OK` 事件判为毁伤的实体返回 `EMPTY_RESULT`；需要查看已毁伤实体及其最后已知位置时，查 `DESTROYED_RED` / `DESTROYED_BLUE` 分组。

`DESTROYED_RED` / `DESTROYED_BLUE` 的推导规则：

- KILLED：`raw/events.jsonl` 中 `schema=aei.afsim.weapon_event.v1`（或 `aei.afsim.weapon_event`）、
  `event_type` 或 `result` 为 `KILLED`，`target_platform_name` 是红方节点（`DESTROYED_RED`）或蓝方 UAV（`DESTROYED_BLUE`）；
- AwImpact：`schema=aei.afsim.script_ack.v1`、`method="AwImpact"`、`status="OK"`。
  当前实现按 `status=OK` 直接判定两侧毁伤：
  - 蓝方 `platform_name` 进入 `DESTROYED_BLUE`；
  - 红方 `argument` 进入 `DESTROYED_RED`；
  - 不再用遥测消失做二次确认。
  注意 `status=OK` 只表示脚本被调度，abort 分支也可能被当前实现误判为毁伤；这是为了实时性做的简化。
- KILLED 事件按仿真时刻 `sim_time_s` 截止到查询帧；AwImpact 事件优先按 `record_seq` 截止到查询帧；每个节点取最早一条毁伤事件；
- 位置和速度取该节点在查询帧及之前最后一帧 telemetry 的数值，节点已从遥测消失时使用最后已知帧；
- 没有 KILLED/AwImpact 记录时返回 `EMPTY_RESULT`、`data: []`；
- 每个 data 项额外带 `destroyed_sim_time_s` 和 `destroyed_source_ref`（指向 `raw/events.jsonl` 的 record_seq）；
- 顶层 `source_ref` 仍指向本次查询帧的 `raw/telemetry.csv`。

当前毁伤证据认 KILLED 与 AwImpact 的 `status=OK` 脚本回执；前者是武器结果事件，后者是脚本调度回执，存在将 abort 误判为毁伤的风险。

### 3.4 实时读取：录制中的 raw

`query_entity_state` / `query_request_receipt` 的实时查询，就是把 `run_id` 指向正在录制的 run，并使用 `version="latest"`。实时读取的是 `results/afsim_runs/<run_id>`（录制器活跃目录），不是 `results/batch_runs`（每轮结束后的副本）。录制器会持续写入 raw，因此不需要单独的 live 查询模式：

- 录制器约每 1 秒 flush `telemetry.csv`、`events.jsonl`，并重写 `manifest.json`；
- `RawSource` 按文件 mtime、size 和 `telemetry_frames` 让缓存失效并重新读取；
- `version="latest"` 取当前已写入帧中 `sim_time_s` 最大的一帧；
- 查询结果带 `source_ref`，可回溯到 raw 文件。
- 实时 `latest` 只纳入 `record_seq` 不大于当前遥测帧的事件；事件更晚时，等下一帧或下一次查询再纳入。

外部智能体按 3 秒左右轮询当前 run 的 `latest`，即可得到接近实时的状态；`sim_get_status` 不传 `run_id`，或传入当前录制 run_id 时，读取在线仿真状态（`alive` / `ended` / `mission_phase`）。

### 3.5 版本键

fixture：

- `latest`：已提交版本中 `sim_time_s` 最大者；
- `v1`、`v2`：直接查对应的固定时间点；
- `t=58.8`：查版本时间最近的版本；
- `450` / `450s`：同样按最近时间查（`version` 也接受数字时间）。

返回的 `version` 字段回显调用方传入的版本键；实际命中的时刻看 `sim_time_s`。

raw：

- `latest`：已提交帧中 `sim_time_s` 最大者；
- `t=58.8`、裸数字 `450`、`450s`：最近的完整帧，距离相同取较早帧；
- `v1` / `v2`：优先读 raw 自带的 `manifest.versions`；
- raw 没有版本表时，使用固定锚点 `v1=58.8s`、`v2=450.0s`；
- 其它没有版本表的 `vN` 按完整帧升序取第 N 帧，建议需要稳定版本时在 manifest 提供版本表。

## 4. Token 配置

### 4.1 服务端白名单

后端 `config.py` 启动时会自动加载仓库根目录 `.env`（该文件被 `.gitignore` 忽略）：

```text
AEROWEAVER_A04_TOKENS=tok_ext_agent,tok_a09
```

`AEROWEAVER_A04_TOKENS` 是服务端允许的 Token 白名单，可以有多个，逗号分隔。

### 4.2 batch_runner 的 Token 选择规则

`batch_runner.py` 默认不需要单独配置客户端 Token。它按下面的顺序取 Token：

```text
1. 命令行 --a04-token（显式覆盖）
2. 环境变量 AEROWEAVER_A04_TOKEN（如果设置了）
3. AEROWEAVER_A04_TOKENS 的第一个 Token
```

因此，只配置白名单时：

```text
AEROWEAVER_A04_TOKENS=tok_ext_agent,tok_a09
```

`batch_runner` 会自动使用第一个 `tok_ext_agent`，不需要再设置 `AEROWEAVER_A04_TOKEN`。

`batch_runner.py` / `live_monitor.py` 共用的 `batch_runner_mcp.py` 也会自动加载仓库根目录 `.env`。
`batch_runner.py` 的 `_safe()` 和 `batch_runner_mcp.py::call_tool` 都会对 A04 工具自动补 Token，旧调用点无需逐个修改。

如果希望批处理使用白名单里的另一个 Token，可以额外设置：

```text
AEROWEAVER_A04_TOKEN=tok_a09
```

或在命令行显式指定：

```powershell
python scripts/experiments/batch_runner.py --a04-token "tok_a09" ...
```

这两项都是可选的；不设置时取白名单第一个。

外部智能体如果不使用这个内部自动逻辑，仍需在自己的 MCP 调用参数中显式传 `token`，且该值必须在服务端白名单内。

### 4.3 fixture 模式

fixture 模式使用 fixture 里的 `tokens.valid`，不读取服务端的 `AEROWEAVER_A04_TOKENS`。

## 5. MCP 调用示例

```python
result = await session.call_tool(
    "query_entity_state",
    {
        "run_id": "20261217T062035.317336Z_eec0cea5",
        "entity_id": "UAV_7",
        "version": "v1",
        "token": "tok_ext_agent",
    },
)
```

```python
result = await session.call_tool(
    "query_entity_state",
    {
        "run_id": "20261217T062035.317336Z_eec0cea5",
        "group_id": "RED_IADS",
        "version": "latest",
        "token": "tok_ext_agent",
    },
)
```

```python
result = await session.call_tool(
    "query_request_receipt",
    {
        "run_id": "20261217T062035.317336Z_eec0cea5",
        "request_id": "a168a3d3-7d3a-420f-880c-4ce3e3a995b7",
        "include_heartbeat": False,
        "token": "tok_ext_agent",
    },
)
```

```python
result = await session.call_tool(
    "sim_get_status",
    {
        "run_id": "20261217T062035.317336Z_eec0cea5",
        "token": "tok_ext_agent",
    },
)
```

## 6. A09 直接调用

MCP 层只做参数转发；A09 可以直接 import 内核，避免重复实现：

```python
from app.a04_query_service import query_entity_state, query_request_receipt, sim_get_status

state = query_entity_state(run_id, entity_id="UAV_7", version="v1", token=token)
receipt = query_request_receipt(run_id, request_id, token=token)
sim = sim_get_status(run_id, token=token)
```

如果要指定 fixture/raw 路径，实例化 `A04QueryService`：

```python
from app.a04_query_service import A04QueryService

service = A04QueryService(fixture_path="tests/fixtures/a04_offline_sample.json")
result = service.query_entity_state("...", entity_id="UAV_7", token="tok_ext_agent")
```

## 7. 运行与验收

每个代码块都可以单独复制。每个块开头都有“只改这里”的路径变量，把 `<repo-root>`、`<python.exe>`、`<AFSIM_BIN>`、`<node-bin>` 换成自己的本机路径即可，下面的命令不需要再跳转或拼接。`$Token` 默认是 `tok_ext_agent`；只有你的 `.env` 使用其它 Token 时才需要改。

### 7.1 测试与直连 raw 检查

#### 7.1.1 跑测试

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
# ===== 以下不用改 =====

Set-Location $Repo

& $Python -m pytest -q
& $Python -m pytest tests/test_a04_mcp_query.py -o addopts='' -s -vv
```

- 第一行跑全量测试；
- 第二行只看 A04，并显示每条用例的完整输入/输出；
- `-s` 显示打印内容，`-vv` 显示每条测试名称。

#### 7.1.2 raw 单实体检查（不经过 MCP）

下面示例使用最新一次 run 和 `UAV_1`，验证 `query_entity_state`。
它直接读 `results\afsim_runs` 下的 raw，不启动或停止仿真，也不经过 MCP。

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
$RunId = "20261225T052409.430309Z_b98fc08a"
$EntityId = "UAV_1"
# ===== 以下不用改 =====

Set-Location $Repo
$env:PYTHONPATH = "backend"
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token

& $Python -c "import json; from app.a04_query_service import query_entity_state; print(json.dumps(query_entity_state('$RunId', entity_id='$EntityId', version='latest', token='$Token'), ensure_ascii=False, indent=2))"
```

示例结果（对应上面的 `run_id` / `entity_id`）：

```json
{
  "ok": true,
  "code": "OK",
  "run_id": "20261225T052409.430309Z_b98fc08a",
  "version": "latest",
  "sim_time_s": 873.695016400125,
  "units": {
    "alt": "m",
    "speed": "m/s",
    "angle": "deg"
  },
  "data": {
    "entity_id": "UAV_1",
    "group_id": "ISR_GROUP",
    "lat_deg": 24.338898497114524,
    "lon_deg": 120.92707010658968,
    "alt_m": 9927.55924483854,
    "speed_mps": 199.8663800282975
  },
  "source_ref": {
    "file": "raw/telemetry.csv",
    "record_seq": 9063
  }
}
```

`version='latest'` 查询最新帧；需要特定版本时改成 `v1` 等版本号。
已毁伤实体在单实体查询中返回 `EMPTY_RESULT`；最后已知位置查 `DESTROYED_RED` / `DESTROYED_BLUE`。
换其它实体时只改 `$RunId` 和 `$EntityId`。
这里的 `run_id` 是文档示例，代码和测试中不要硬编码真实 run_id。

#### 7.1.3 事件回执检查（不经过 MCP）

下面示例使用最新一次 run 和其中一条临时航线请求，验证 `query_request_receipt`。
它直接读 `results\afsim_runs` 下的 raw，不启动或停止仿真，也不经过 MCP。

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
$RunId = "20261225T052409.430309Z_b98fc08a"
$RequestId = "5e7cf6de-bac8-4872-938d-644f28abc8ad"
# ===== 以下不用改 =====

Set-Location $Repo
$env:PYTHONPATH = "backend"
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token

& $Python -c "import json; from app.a04_query_service import query_request_receipt; print(json.dumps(query_request_receipt('$RunId', '$RequestId', include_heartbeat=False, token='$Token'), ensure_ascii=False, indent=2))"
```

示例结果（对应上面的 `run_id` / `request_id`）：

```json
{
  "ok": true,
  "code": "OK",
  "run_id": "20261225T052409.430309Z_b98fc08a",
  "request_id": "5e7cf6de-bac8-4872-938d-644f28abc8ad",
  "status": "APPLIED",
  "effective_sim_time_s": 252.081766799995,
  "reason": "temporary_route_applied",
  "history": [
    {
      "seq": 1340,
      "status": "RECEIVED",
      "sim_time_s": 252.081766799995
    },
    {
      "seq": 1341,
      "status": "APPLIED",
      "sim_time_s": 252.081766799995
    }
  ],
  "source_ref": {
    "file": "raw/events.jsonl",
    "record_seq": 3141
  }
}
```

`status=APPLIED` 表示该请求已生效；`history` 保留 RECEIVED → APPLIED 轨迹。
`include_heartbeat=False` 会过滤 `LEASE_RENEWED`；设为 `True` 可保留心跳轨迹。
换其它请求时只改 `$RunId` 和 `$RequestId`。
这里的 `run_id`/`request_id` 是文档示例，代码和测试中不要硬编码真实 run_id。

#### 7.1.4 结束状态复核

实时轮询使用在线 `sim_get_status()`；如果后端先关闭，轮询可能以连接超时结束，最后一条不一定是 `ended=true`。
拿到 `run_id` 后，直接用 raw 复核最终状态：

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
$RunId = "20261225T052409.430309Z_b98fc08a"
# ===== 以下不用改 =====

Set-Location $Repo
$env:PYTHONPATH = "backend"
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token

& $Python -c "import json; from app.a04_query_service import sim_get_status; print(json.dumps(sim_get_status('$RunId', token='$Token'), ensure_ascii=False, indent=2))"
```

示例结果：

```json
{
  "ok": true,
  "code": "OK",
  "sim_time_s": 874.095016400125,
  "sim_rate": 4.0,
  "ended": true,
  "alive": false,
  "mission_id": "mission-1798176268855-bfc819",
  "mission_phase": null,
  "mission_active": false
}
```

`ended=true` 表示录制文件已正常收尾、run 已关闭。
若某个历史 run 的 manifest 仍是 `recording`、`files_closed=false`，raw `sim_get_status` 会返回 `ended=false`；这通常是停栈时没有正常 finalize 导致的。

### 7.2 只跑 batch_runner（无界面，1 轮）

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token

# 先停止旧栈
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force

# 启动无界面 AFSIM 并跑 1 轮
& $Python (Join-Path $Repo 'scripts\experiments\batch_runner.py') --rounds 1 --condition sim-get-status-check
```

这条命令不会打开 Warlock 或 A03 UI；`batch_runner` 会在轮次结束后自动停止自己拉起的栈。
本场景不启动 Vite/A03 UI，所以不需要设置 `$NodeBin` 或 `$env:Path`；Node 只在 7.3、7.4 调用 `start-ui-v2.ps1` 时需要。
结果看 `results\batch_runs\batch_<...>\`。

#### 7.2.1 轮询 MCP（另开一个 PowerShell 窗口）

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_A04_TOKENS = $Token

$run = (Get-ChildItem results\afsim_runs -Directory |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1).Name
$run

@'
import asyncio
import json
import sys
from datetime import datetime, timezone

sys.path.insert(0, "scripts/experiments")
from batch_runner_mcp import open_session, call_tool


async def main(run_id):
    async with open_session("http://127.0.0.1:5001/mcp/") as session:
        poll_index = 1
        while True:
            try:
                status = await call_tool(session, "sim_get_status")

                groups = {}
                for group in ("AR_GROUP", "ISR_GROUP", "STRIKER", "RED_IADS", "DESTROYED_RED", "DESTROYED_BLUE"):
                    groups[group] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "group_id": group,
                        "version": "latest",
                    })

                entities = {}
                for entity in (
                    "UAV_1", "UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6", "UAV_7", "UAV_8",
                    "R_G01", "R_F01", "R_C01", "R_S01", "R_S02",
                ):
                    entities[entity] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "entity_id": entity,
                        "version": "latest",
                    })

                record = {
                    "wall_utc": datetime.now(timezone.utc).isoformat(
                        timespec="milliseconds"
                    ).replace("+00:00", "Z"),
                    "run_id": run_id,
                    "poll_index": poll_index,
                    "sim_get_status": status,
                    "groups": groups,
                    "entities": entities,
                }

                print(f"\n==== poll {poll_index} ====")
                print(json.dumps(record, ensure_ascii=False, indent=2))
                poll_index += 1

                if status.get("ended"):
                    print("仿真已结束，停止轮询")
                    break
            except Exception as exc:
                print("MCP 轮询结束:", type(exc).__name__, exc)
                break
            await asyncio.sleep(3)


asyncio.run(main(sys.argv[1]))
'@ | Set-Content "$env:TEMP\a04_live_poll.py" -Encoding UTF8

& $Python "$env:TEMP\a04_live_poll.py" $run
```

### 7.3 Warlock + A03 UI 可视化（手动，1 轮）

#### 7.3.1 启动

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
$NodeBin = "<node-bin>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token
$env:Path = "$NodeBin;$env:Path"

# 先停止旧栈
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force

# 启动 Warlock + A03 UI
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'start-ui-v2.ps1') -Record -FastDebug
```

启动后在 UI 操作：

1. 打开 `http://127.0.0.1:5002/`；
2. 顶部选择“自主”；
3. 在“指挥官指令输入”中输入 `启动 DEAD 任务`，点“发送”；
4. 等 AI 智能参谋出现“待确认”，点“确认执行”；
5. Warlock 中观察起飞、发现、标记和交战；
6. 清场条件成熟时点快捷指令“清场”。

#### 7.3.2 轮询 MCP（另开一个 PowerShell 窗口）

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_A04_TOKENS = $Token

$run = (Get-ChildItem results\afsim_runs -Directory |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1).Name
$run

@'
import asyncio
import json
import sys
from datetime import datetime, timezone

sys.path.insert(0, "scripts/experiments")
from batch_runner_mcp import open_session, call_tool


async def main(run_id):
    async with open_session("http://127.0.0.1:5001/mcp/") as session:
        poll_index = 1
        while True:
            try:
                status = await call_tool(session, "sim_get_status")

                groups = {}
                for group in ("AR_GROUP", "ISR_GROUP", "STRIKER", "RED_IADS", "DESTROYED_RED", "DESTROYED_BLUE"):
                    groups[group] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "group_id": group,
                        "version": "latest",
                    })

                entities = {}
                for entity in (
                    "UAV_1", "UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6", "UAV_7", "UAV_8",
                    "R_G01", "R_F01", "R_C01", "R_S01", "R_S02",
                ):
                    entities[entity] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "entity_id": entity,
                        "version": "latest",
                    })

                record = {
                    "wall_utc": datetime.now(timezone.utc).isoformat(
                        timespec="milliseconds"
                    ).replace("+00:00", "Z"),
                    "run_id": run_id,
                    "poll_index": poll_index,
                    "sim_get_status": status,
                    "groups": groups,
                    "entities": entities,
                }

                print(f"\n==== poll {poll_index} ====")
                print(json.dumps(record, ensure_ascii=False, indent=2))
                poll_index += 1

                if status.get("ended"):
                    print("仿真已结束，停止轮询")
                    break
            except Exception as exc:
                print("MCP 轮询结束:", type(exc).__name__, exc)
                break
            await asyncio.sleep(3)


asyncio.run(main(sys.argv[1]))
'@ | Set-Content "$env:TEMP\a04_live_poll.py" -Encoding UTF8

& $Python "$env:TEMP\a04_live_poll.py" $run
```

#### 7.3.3 停止

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin

Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force
```

### 7.4 Warlock + A03 UI + batch_runner 自动跑 1 轮

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
$NodeBin = "<node-bin>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin
$env:AEROWEAVER_A04_RAW_ROOT = "results\afsim_runs"
$env:AEROWEAVER_A04_TOKENS = $Token
$env:Path = "$NodeBin;$env:Path"

# 先停止旧栈
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force

# 启动 Warlock + A03 UI
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'start-ui-v2.ps1') -Record -FastDebug

# 复用刚启动的栈，自动跑 1 轮
& $Python (Join-Path $Repo 'scripts\experiments\batch_runner.py') --rounds 1 --condition sim-get-status-check --no-stack-control
```

这一轮由 `batch_runner` 自动发起，不要同时在 UI 手动启动 DEAD 任务。

#### 7.4.1 轮询 MCP（另开一个 PowerShell 窗口）

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$Token = "tok_ext_agent"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_A04_TOKENS = $Token

$run = (Get-ChildItem results\afsim_runs -Directory |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1).Name
$run

@'
import asyncio
import json
import sys
from datetime import datetime, timezone

sys.path.insert(0, "scripts/experiments")
from batch_runner_mcp import open_session, call_tool


async def main(run_id):
    async with open_session("http://127.0.0.1:5001/mcp/") as session:
        poll_index = 1
        while True:
            try:
                status = await call_tool(session, "sim_get_status")

                groups = {}
                for group in ("AR_GROUP", "ISR_GROUP", "STRIKER", "RED_IADS", "DESTROYED_RED", "DESTROYED_BLUE"):
                    groups[group] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "group_id": group,
                        "version": "latest",
                    })

                entities = {}
                for entity in (
                    "UAV_1", "UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6", "UAV_7", "UAV_8",
                    "R_G01", "R_F01", "R_C01", "R_S01", "R_S02",
                ):
                    entities[entity] = await call_tool(session, "query_entity_state", {
                        "run_id": run_id,
                        "entity_id": entity,
                        "version": "latest",
                    })

                record = {
                    "wall_utc": datetime.now(timezone.utc).isoformat(
                        timespec="milliseconds"
                    ).replace("+00:00", "Z"),
                    "run_id": run_id,
                    "poll_index": poll_index,
                    "sim_get_status": status,
                    "groups": groups,
                    "entities": entities,
                }

                print(f"\n==== poll {poll_index} ====")
                print(json.dumps(record, ensure_ascii=False, indent=2))
                poll_index += 1

                if status.get("ended"):
                    print("仿真已结束，停止轮询")
                    break
            except Exception as exc:
                print("MCP 轮询结束:", type(exc).__name__, exc)
                break
            await asyncio.sleep(3)


asyncio.run(main(sys.argv[1]))
'@ | Set-Content "$env:TEMP\a04_live_poll.py" -Encoding UTF8

& $Python "$env:TEMP\a04_live_poll.py" $run
```

它复用上面的 Warlock/UI 栈，不会自动关闭栈。需要停止时复制下面这块：

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin

Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force
```

### 7.5 停止全部

```powershell
# ===== 只改这里 =====
$Repo = "<repo-root>"
$Python = "<python.exe>"
$AfsimBin = "<AFSIM_BIN>"
# ===== 以下不用改 =====

Set-Location $Repo
$env:AEROWEAVER_PYTHON = $Python
$env:AFSIM_BIN = $AfsimBin

Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*batch_runner.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'scripts\experiments\sim_ctl.ps1') -Action stop -WithBackend
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'stop-ui-v2.ps1') -Force
```

这会停止 Warlock/mission、桥、后端和 UI 进程。

## 8. 边界与安全

- 只读：不写 raw，不修改任务，不调用飞控通道。
- 不暴露 `fly_to` / `release` / `call_script`。
- 不返回绝对路径；`source_ref.file` 固定为 `raw/telemetry.csv` 或 `raw/events.jsonl`。
- Token 不进响应、不进日志；拒绝时只记 `[MCP][DENY]` 与原因类别。
- 缺失字段返回 `null`，不编造 0；未知版本不静默回退；未知实体和空结果严格区分。
