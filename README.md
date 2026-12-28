# AeroWeaver × AFSIM：数字孪生综合显控系统（`afsim_aei` 分支）

[English](https://github.com/Admire-ljb/AeroWeaver/blob/main/README.md)

`afsim_aei` 分支把 AeroWeaver 的自然语言指挥、AI 参谋规划、每机技能选择与行为树接入 AFSIM P6DOF 仿真。当前集成场景为 **DEAD（摧毁敌方防空）**：1 架侦察机、5 架反辐射无人机（单一突击集群）、2 架重型战斗机，由指挥官通过统一 Web 页面下达任务。

- **参谋层（AI 规划）**：指挥官 → AI智能参谋（LLM 任务分配 + 正式命令渲染）→ 指挥官确认 → 8 机受领子任务。
- **执行层（确定性）**：每机技能计划 → 确定性校验 → 行为树 → 航路租约与开火许可；任务中的认领、改派、清场、返航全部零 LLM。
- **仿真层**：AeroWeaver → UDP/JSON 集成桥（XIO）→ AFSIM/Warlock（P6DOF），状态流 10Hz 回传。
- **可信态势**：ISR 标记仅来自真实 `B_ISR1/geo` 几何航迹（高度 ≤3500 m、距冻结几何 ≤15 km、新鲜度 ≤8 s 三道门）；战果、战损、拒收与清场反馈均以仿真与桥端事实为准。
- **任务区域底图（新增）**：战术图内置任务所在地区的离线暗色地形底图（山地晕渲 + 海岸线 + 城市标注），与 AFSIM 场景原点（WGS84 经纬度）配准，平台位置与真实地理自动对齐，可在"图层"弹窗开关；比例尺/测距按场景单位（km）真实读数。
- **综合显控 A03/A04 与外部 MCP 智能体闭环（2026-12-28 更新）**：全中文重构「接入 / 指挥通信 / 态势 / 日志」四大核心视图，对接 A04 只读查询内核（`a04_query_service.py`）与 11 个 MCP 工具（`8 commander_* + 3 A04/sim_*`），支持独立外部重型机智能体脚本（`scripts/demos/external_strike_agent.py`）通过 `/mcp` 实时查态势、自主下发清场并自动同步 `:5002` 审批状态。完整版本迭代与 PR 记录见 [CHANGELOG.md](CHANGELOG.md)。

## 运行界面

以下截图取自 2026-12-14 实际运行实例（4x 倍速调试模式）。

### 数字孪生综合显控系统（Web UI）

态势页：8 机实时位置与航向、红方节点、任务黑板投影（交战连线、目标"打击中·待战果评估"、战果归属）、编队节点与指挥官指令输入。左侧战术图叠加了任务区域（台湾地区）的离线暗色地形底图——中央山脉晕渲、台湾海峡与主要城市清晰可辨，红方防空节点恰好落在东侧山区、蓝方集群位于海峡上空，指挥官可直接判读平台所在的真实地理区域。

![数字孪生综合显控系统实际运行页面](docs/images/sead-aw-ui-v2.png)

### 综合显控「接入」页签与 A03/A04 能力升级（2026-12-24）

围绕试验应用层 **A03（综合显控与外部智能体接入）** 与 **A04（MCP 只读查询服务）** 验收标准，对 Web UI v2 进行了重点升级：

- **实体状态溯源与图像查验（`EntityTraceCard`）**：顶栏显式绑定 `run_id` 与「回放定位 / 容器归档」联动入口；支持 **`● 实时运行` / `⏪ 历史回放`** 双模式切换与仿真时间轴拖动回溯（`0s ~ 450s` 及关键刻度），同屏展示经纬高、航速、关联图像与原始数据来源行号，缺帧时刻显式弹出橙色告警横幅（绝不静默填 0）。
- **外部智能体服务清单与回执对账台（`AgentAccessPanel`）**：全中文展示已接入的外部 MCP 智能体（`重型战斗机（UAV-7）` 及 4 项中文能力标签）；采用「选智能体 → 选查询事项 → 提交查询」两步流与全中文回执进度单，内置逆序答复防串位、重复回执自动去重及可折叠「A03 验收自测 / 高级检索 / 外场真机接入」抽屉。
- **指挥通信与日志体验打磨**：在 `UAV-7` 线程集成外部智能体 4 步决策审批卡，仅在红方防空雷达全灭或反辐射集群全部消耗时弹出跨页签清场提醒条；活动同伴链路随飞机战损/消耗实时断链；日志页签默认折叠连续正常 `ACCEPTED` 航路指令，突出告警、错误与关键战报；全局移除冗余英文切换与遗留 AirSim 按钮。

![综合显控接入页签与历史回放时间轴](docs/images/sead-aw-ui-access-a03.png)

### AFSIM Warlock 仿真窗口

Warlock 加载 DEAD 场景（台湾地区），左下 Interactive Output 实时输出 AEI 集成桥下发的高层指令（`AEI P6DOF high-level command applied`）与红方 SAM 的交战逻辑日志，Console Output 显示 P6DOF 自动驾驶与仿真时钟状态。

![AFSIM Warlock 实际运行窗口](docs/images/sead-aw-warlock.png)

## 反辐射集群战法（两层架构）

**AI参谋初步规划 + 人在回路确认 + 黑板动态认领**：参谋层只做集群级任务分配（不写死目标编号），打击决策由确定性任务黑板执行，执行前须经指挥官确认。

1. **受令**：反辐射突击集群（UAV_2~UAV_6 共 5 机）向东机动至任务区东南集结点编队待命；
2. **人在回路确认门**：参谋完成任务分解后不自动执行——方案在指挥通信页带【待确认】徽标落屏，指挥官审阅后点〔✓ 确认执行〕或〔✕ 取消〕；等待确认期间全机在出生点以北的安全驻留区朝北往返巡逻，不漂移、不接敌；
3. **放行**：ISR 标记任一存活雷达目标后集群同时进入打击段；
4. **打击**：各机在黑板上原子认领存活雷达目标实施反辐射撞击——已摧毁/被认领的目标自动跳过；目标被友机摧毁或撞击未中自动改派下一目标；认领者中途战损时，跟进到跟前的跟进机自动晋升接管认领；5 机对 4 雷达时第 5 架编入跟进组随队共打，不滞留待命；友机撞击在飞时跟进机自动停止突防转入待命；
5. **清场**：重型战斗机 UAV_7/UAV_8 防区外待命，只有指挥官明确下达"清场"才允许开火（交战规则硬门，发射前/发射中双查）；清场后清剿**全部残余红方节点**（含反辐射机群未能摧毁的雷达载体），计划跑完后自动续战认领直到清空，未命中自动补射（最多 4 次尝试）；
6. **返航**：任务完成或中途需要回收时，"返航"为正式指令——全体存活飞机真飞回出生空域，态势页同步显示返航状态；
7. **反馈**：清场回复实时列出可打击目标与战果归属，态势页显示"已摧毁 · UAV-x 战果"、认领连线与"打击中·待战果评估"（发射后 150 s 战果评估窗口），打完后明确提示可返航。

| 角色 | 界面编号 | AFSIM 平台 | 任务边界 |
| --- | --- | --- | --- |
| 侦察机 | UAV-1 | `B_ISR1` | 前沿巡逻、真实几何标记、毁伤评估，不直接攻击 |
| 反辐射无人机（突击集群） | UAV-2～UAV-6 | `B_AR-UAV1`～`B_AR-UAV5` | 集群东进编队，ISR 标记后动态认领并撞击雷达载体（R_S01/R_S02/R_F01/R_G01） |
| 重型战斗机 | UAV-7、UAV-8 | `B_TRK1`、`B_TRK2` | 收到人工"清场"后，清剿全部残余红方节点（R_S01/R_S02/R_F01/R_C01/R_G01） |

AR-UAV 不是反辐射导弹，不攻击无雷达的 `R_C01` 指挥所。`sead`、`arm`、`striker` 等内部标识仅为兼容键，不代表对外机型名称。

## 快速开始（推荐：一键链路）

前置：Windows、已安装的 AFSIM 2.9（`mission.exe`/`warlock.exe`）、Node.js、本地或内网 LLM（验证用 Ollama）。

```powershell
# 启动（默认 45 分钟仿真，4x 下约 11 分钟墙钟，够跑完 下发命令→清场→返航 三步交互）
powershell -NoProfile -ExecutionPolicy Bypass -File "start-ui-v2.ps1" -FastDebug

# 关闭；上限只是保护值，随时可提前关
powershell -NoProfile -ExecutionPolicy Bypass -File "stop-ui-v2.ps1"
```

可选参数：`-Record` 记录任务数据到 `results\afsim_runs`；`-SimMinutes N` 调整仿真上限（默认 45，钳 5~240）。若需演示「外部重型机 MCP 智能体自主清场」，可在另一终端加载 A04 Token 后运行 `python scripts/demos/external_strike_agent.py`（详见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/a04-mcp-query-api.md](docs/a04-mcp-query-api.md)）。

交互流程：在页面底部输入框（选中 **AI智能参谋**）下发全局任务 → 在指挥通信页审阅参谋方案并〔确认执行〕→ 观察集群东进编队与 ISR 标记 → 下发"清场"释放重型战斗机 → 需要回收时下发"返航"（全体）或逐机选中（UAV-x）下发"返航"。任务进行中的"暂停 / 汇报战况"等命令同样是即时生效的确定性规则。

## 快速开始（源码方式）

```bash
python -m venv .venv
pip install -r requirements/mock.txt
python backend/run_server.py
```

打开 [http://127.0.0.1:5001](http://127.0.0.1:5001)。完整使用指南见 [docs/USAGE.md](docs/USAGE.md) 与 [docs/USAGE_CN.md](docs/USAGE_CN.md)。

- Web UI v2（`frontend/`）随分支提供生产构建（`frontend/dist`）；如需自行构建，进入 `frontend` 用 Node.js 执行构建脚本（详见 docs/USAGE.md），页面由 vite preview 服务在 5002 端口。
- 后端测试：仓库根目录运行 `python -m pytest tests/`。

## 数据流（自然语言如何控制 AFSIM 飞机）

```
指挥官输入 ──socket──► AI智能参谋【LLM①任务分配 → 校验 → LLM②命令渲染】
   → 指挥官确认（人在回路）→ 8 机各领子任务【每机 1 次技能选择 LLM】→ 确定性校验
   → 技能执行（行为树 + 航路租约，零 LLM）
   → UDP 19002 ──► XIO 集成桥 ──► AFSIM/Warlock 平台
   ◄── UDP 19001 @10Hz 平台状态/KILLED/武器事件 ──
   黑板更新（目标存活/认领/清场许可/战果归属）→ 行为树随机应变 + 态势页/指挥通信实时呈现
```

任务进行中的清场/暂停/返航/战况全部是零 LLM 确定性规则；改派由黑板认领簿驱动；战果归属、毁伤结果由仿真事实驱动，不由 LLM 叙述。

## 任务区域底图

战术图底图为离线静态资产（运行时不依赖任何在线地图服务），由 DEM 高程数据渲染：

- 生成脚本：[`frontend/tools/basemap/make_basemap.py`](frontend/tools/basemap/make_basemap.py) —— 从 Mapzen Terrain Tiles（AWS Open Data，USGS/NASA SRTM & ETOPO1）下载任务区域高程瓦片，重采样到与后端场景原点一致的平面 km 坐标系，输出暗色军事风格地形图（`frontend/public/basemaps/`）与配准元数据（`frontend/src/basemaps/`）。
- 换任务区域：改后端场景原点（`backend/sead/doctrine.py` 的 `ORIGIN_LAT_DEG/ORIGIN_LON_DEG`）→ 同步 `frontend/src/basemapConfig.js` 常量 → 重跑生成脚本。
- DEM 数据来源已在"图层"弹窗的底图条目悬停提示中注明。

## 环境与目录边界

需要协作者自备：

1. Windows、Python 3.10+ 及 `requirements/` 中的依赖（FastAPI 后端见 `requirements/fastapi.txt`）。
2. 已安装并可运行的 AFSIM 2.9（含 `mission.exe`、`warlock.exe`）。
3. 本地或内网 LLM 服务；当前验证使用 Ollama。模型不可用时自动走确定性默认计划，但不得据此宣称智能体规划成功。
4. Web UI v2 需 Node.js；生产构建已随分支提供。

**本仓库不包含 AFSIM 安装包或 AFSIM 源码**，也不包含桥端 C/C++ 源码、运行日志、录制数据或 LLM 密钥。`afsim/xio/data/` 仅为本场景及集成所需数据文件（场景脚本、P6DOF 平台数据）；`runtime/xio_sead/` 是 Windows x64 集成桥、插件及依赖运行库。

```text
AeroWeaver/
├── backend/            FastAPI 后端、DEAD 任务黑板、行为树与适配器
├── frontend/           Web UI v2（源码 + dist 构建，5002 端口；含地形底图生成脚本 tools/basemap）
├── afsim/xio/data/     本场景数据文件（非 AFSIM 源码）
├── runtime/xio_sead/   Windows x64 集成桥与运行库
├── run_sead_aw.ps1     AFSIM 链路启动器（Warlock + 桥 + 后端）
├── start-ui-v2.ps1     一键启动全链（FastDebug 4x、SimMinutes 可调）
├── stop-ui-v2.ps1      一键关闭全链
├── docs/               使用指南与文档
└── tests/              后端测试套件（pytest）
```

## 许可

与主分支一致，见 [LICENSE](LICENSE)。
