# A03 综合显控与外部智能体接入 · 页面字段对照表（v1）

> 适用模块：`A03 综合显控与外部智能体接入`（负责人：李志豪）  
> 联动模块：`A04 MCP 只读查询服务`（桑晨晰）、`回放服务`（崔冠军）、`容器与归档`（张松）、`图像服务`（杜奥）、`实体快照`（肖文豪）  
> 离线自测样包：`tests/fixtures/a03_console_sample.json`

---

## 1. 实体状态、图像与来源字段对照（`EntityTraceCard.jsx`）

| 界面展示栏位 | JSON 路径 | 类型 | 单位 / 枚举 | 缺失或异常处理 |
|---|---|---|---|---|
| 运行编号 | `run_id` | `string` | — | 全局绑定至回放、容器管理页 URL |
| 实体编号 / 平台名 | `data.entity_id` / `data.platform` | `string` | `UAV_1~UAV_8` | 查无实体时返回 `code="UNKNOWN_ENTITY"`，前端显式提示，不填 0 |
| 编组 / 角色 | `data.group_id` / `data.role` | `string` | `STRIKER / AR_GROUP / DESTROYED_RED` | 合法空分组返回 `code="EMPTY_RESULT"` + `data=[]` |
| 快照版本 | `version` | `string` | `v1 / v2 / latest / t120_missing` | 支持同实体多版本对比 |
| 仿真时刻 | `sim_time_s` | `float` | `s` | 与回放定位参数 `sim_time_s` 保持一致 |
| 经度 / 纬度 / 高度 | `data.lon_deg` / `data.lat_deg` / `data.alt_m` | `float` | `deg` / `deg` / `m` | 缺帧时显示 `—` 并弹出缺帧告警 |
| 速度 / 航向 | `data.speed_mps` / `data.heading_deg` | `float` | `m/s` / `deg` | 随 `units` 字段统一标注单位 |
| 帧完整态（缺帧可见） | `data.frame_status` | `string` | `OK / MISSING_FRAME` | `MISSING_FRAME` 时显示橙色缺帧横幅与 `reason`，禁止静默复用上一帧 |
| 关联图像 | `data.image_ref.path` / `caption` | `object \| null` | — | 无图或缺帧时显示占位说明“该时刻无图像帧” |
| 可追溯来源 | `source_ref.file` + `source_ref.record_seq` | `object` | 如 `raw/telemetry.csv#102` | 点开可核对原始文件与序号，与外部 MCP 智能体同源 |

---

## 2. 外部智能体接入与请求回执字段对照（`AgentAccessPanel.jsx`）

| 界面展示栏位 | JSON 路径 | 类型 | 枚举 / 说明 | 验收约束（防串位 / 去重） |
|---|---|---|---|---|
| 智能体名称与协议 | `agent_id` / `name` / `protocol` | `string` | `mcp-streamable-http` | 从运行清单动态加载，不写死 |
| 接入端点与状态 | `endpoint` / `status` | `string` | `/mcp`，`READY / OFFLINE` | 展示权限状态 |
| 请求编号 | `request_id` | `string` | UUID 或唯一请求 ID | **前端按 `request_id` 精确映射回填**，确保连续两条查询答复逆序返回时不串位 |
| 业务返回码（四态） | `code` | `string` | `OK / UNKNOWN_ENTITY / EMPTY_RESULT / UNAUTHORIZED` | 四态独立颜色徽章，严格区分未知实体、空分组与无权访问 |
| 受理 / 生效状态 | `status` | `string` | `PENDING / RECEIVED / APPLIED / LEASE_EXPIRED / TIMEOUT / FAILED` | 超时或失败时显式展示 `reason` |
| 生效仿真时刻 | `effective_sim_time_s` | `float \| null` | `s` | 失败/超时时为 `null` |
| 历史轨迹（可选心跳） | `history[]` | `array` | `{seq, status, sim_time_s}` | 默认过滤 `LEASE_RENEWED`；去重键 `(request_id, seq, status)` 保证重复回执只显示一次 |
| 回执溯源 | `source_ref` | `object` | `{file, record_seq}` | 指向去重后的 `raw/events.jsonl` 行号 |

---

## 3. 跨模块联动链接契约

| 操作按钮 | 目标接口 / URL 模板 | 携带参数 | 验收核对项 |
|---|---|---|---|
| **回放定位**（崔冠军） | `/replay?run_id={run_id}&entity_id={entity_id}&sim_time_s={sim_time_s}` | 当前 `run_id`、实体、仿真时刻 | 实时与回放指向同一实体记录 |
| **容器管理页**（张松） | `/ops/containers?run_id={run_id}` | 当前 `run_id` | 打开的管理页与当前运行号相同 |
| **运行归档入口**（张松） | `/ops/archive/{run_id}` | 当前 `run_id` | 指向同一运行编号归档包 |

---

## 4. 薄 REST 接口契约（`backend/app/routers/a03_console.py`）

- `GET /api/a03/manifest`：返回运行编号、外链模板、实体列表与外部智能体清单（支持离线夹具，A04 合入后无缝切换真实查询内核）。
- `GET /api/a03/entity-state?run_id=...&entity_id=...&group_id=...&version=...&token=...`：查询指定实体/分组在指定版本的状态、图像与来源；返回统一四态信封（`OK / UNKNOWN_ENTITY / EMPTY_RESULT / UNAUTHORIZED`），缺帧显式返回 `frame_status="MISSING_FRAME"`。
- `GET /api/a03/receipt?run_id=...&request_id=...&include_heartbeat=false&token=...&delay_ms=0&simulate_timeout=false`：查询请求回执（支持离线自测逆序延迟与超时注入）。
