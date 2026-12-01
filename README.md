# AeroWeaver × AFSIM：多机技能协同交互系统

`afsim_aei` 分支将 AeroWeaver 的自然语言指挥、每机技能选择与行为树，接入 AFSIM P6DOF 仿真。当前集成场景为 DEAD（摧毁敌方防空）：1 架侦察机、5 架反辐射无人机（AR-UAV）和 2 架重型战斗机，由指挥官通过统一页面下达任务。

- **指挥层**：指挥官 → AI智能参谋（参谋LLM）→ 各机任务与候选技能。
- **执行层**：每机智能体选择技能，后端确定性校验、行为树和航路租约负责实际执行。
- **仿真层**：AeroWeaver → UDP/JSON 集成桥 → XIO/P6DOF → AFSIM/Warlock。
- **可信态势**：ISR 标记仅来自真实 `B_ISR1/geo` 几何航迹；毁伤、消耗、损失和拒收依据仿真与桥端反馈显示。

## 运行界面

以下图片取自 2026-12-01 当前实际运行实例，不是示意图。UI 中的任务进度、战损和目标状态仅表示当时快照，不代表本分支最新编队版本已经完成整局验收。

### 多机技能协同交互系统（UI v2）

![多机技能协同交互系统实际运行页面](docs/images/sead-aw-ui-v2.png)

### AFSIM Warlock 仿真窗口

![AFSIM Warlock 实际运行窗口](docs/images/sead-aw-warlock.png)

## 当前能力

- 未下达全局任务时，也持续同步真实 ISR 目标；未发现的预置节点不提前显示。
- 目标显示存活/已摧毁、观测来源与坐标，不使用无实际意义的目标完成百分比。
- 地图标签采用粘滞布局和平滑移动；按角色显示侦察机、反辐射无人机和重型战斗机。
- 态势编队节点以单行显示编号、状态与位置；已消耗 AR-UAV 和真实战损分开标注。
- 技能页支持八机切换、本机技能、受领子任务、规划候选与模型上下文；支持滚轮缩放。
- 左右分隔条可拖动；指挥通信、结构化航路日志、轨迹和报告共享同一后端状态。
- AFSIM 遥测与事件可异步写入 `telemetry.csv`、`events.jsonl` 和 `manifest.json`，输出默认不纳入 Git。
- 航路续租区分指令拒收、ACK 超时和真实运动无响应；新桥只在与已激活指令完整匹配时豁免相对高度/速度差复验，绝对包线、航点范围和 TTL 继续生效。

## 编成与交战约束

| 角色 | 界面编号 | AFSIM 平台 | 任务边界 |
| --- | --- | --- | --- |
| 侦察机 | UAV-1 | `B_ISR1` | 前沿巡逻、真实几何标记、毁伤评估 |
| 反辐射无人机（第一波） | UAV-2、UAV-3 | `B_AR-UAV1`、`B_AR-UAV2` | 对获 ISR 标记的雷达或雷达载体实施撞击 |
| 反辐射无人机（第二波） | UAV-4～UAV-6 | `B_AR-UAV3`～`B_AR-UAV5` | 第一波结束后接续未被认领的有效雷达目标；无目标时待命 |
| 重型战斗机 | UAV-7、UAV-8 | `B_TRK1`、`B_TRK2` | 收到人工“清场”后，打击残余 SAM 发射车和指挥所 |

AR-UAV 不是反辐射导弹，不得攻击无雷达的 `R_C01` 指挥所。两波分别使用公共机动中心、僚机固定错位与高度分层、共享盘旋航线；脱离编队攻击前先进行受控加速。这属于区域协同编队，不宣称是严格等间隔的 leader-follow 自动驾驶。

`sead`、`arm`、`striker` 等内部标识仅为兼容键，不代表对外机型名称。原 `cluster_sead`、`cluster_sead_iads`、`cluster_sead_opt`、`cluster_sead_dedup` 场景不由本分支替换。

## 环境与目录边界

需要协作者自备：

1. Windows、Python 3.10+ 及 `requirements/base.txt` 中的依赖。
2. 已安装并可运行的 AFSIM 2.9（含 `mission.exe`、`warlock.exe`）。
3. 本地或内网 LLM 服务；当前验证使用 Ollama 的 `qwen3-vl:4b`。模型不可用时可走确定性默认计划，但不能据此宣称智能体规划成功。
4. 启动新版 UI v2 需要 Node.js，并在 `frontend-v2` 执行一次 `npm ci`。原始前端和 UI v2 的生产构建均随本分支提供。

**本仓库不包含 AFSIM 安装包或 AFSIM 源码，也不包含 `AFSIM_dev`、桥端 C/C++ 源码、A5 原始备份、运行日志、录制数据、个人笔记或 LLM 密钥。** `afsim/xio/data/` 中仅是本场景及集成所需数据文件；`runtime/xio_sead/` 中是 Windows x64 集成桥、插件及依赖运行库。

```text
AeroWeaver/
├── backend/                         AeroWeaver 后端、SEAD/DEAD 任务与适配器
├── frontend/                        原始页面（5001，dist 已构建）
├── frontend-v2/                     新版页面（5002，代理至同一后端）
├── afsim/xio/data/cluster_sead_aw/   DEAD 场景、桥配置、生成器与 API 验证客户端
├── afsim/xio/data/p6dof_types/      本场景 P6DOF 机型与环境数据
├── runtime/xio_sead/                集成桥及 XIO/P6DOF 插件运行库，无源码
├── tests/                           后端单元测试与回归测试
├── run_sead_aw.ps1                  仓库内后端 + Warlock + 桥启动入口
├── start-ui-v2.ps1                  仓库内新版 UI 启动入口
└── stop-ui-v2.ps1                   列出匹配进程，确认后停止本仓库任务
```

## 启动

### 当前本机工作区

以下命令保持现有工作区布局，不需要移动正在开发的工程：

```powershell
$env:AEROWEAVER_AFSIM_RECORD = '0' # 不记录 AFSIM 任务数据
powershell -NoProfile -ExecutionPolicy Bypass -File "E:\pastar\AEI_code\AeroWeaver-ui-v2\start-ui-v2.ps1"
```

### 克隆本分支后的完整启动

```powershell
git clone --branch afsim_aei https://github.com/Admire-ljb/AeroWeaver.git
Set-Location AeroWeaver
python -m pip install -r requirements/base.txt
Set-Location frontend-v2
npm ci
Set-Location ..

$env:AEROWEAVER_AFSIM_RECORD = '0' # 不记录 AFSIM 任务数据
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-ui-v2.ps1 `
  -AfsimBin "D:\AFSIM\bin" -Python "D:\Python\python.exe"
```

- 新页面：<http://127.0.0.1:5002/>；原页面：<http://127.0.0.1:5001/>。二者不是两套独立任务。
- `start-ui-v2.ps1 -UiOnly` 仅连接已有后端，不启动仿真。
- 仅启动原页面与仿真：`.\run_sead_aw.ps1 -AfsimBin "D:\AFSIM\bin" -Python "D:\Python\python.exe"`。
- 无界面验证：先以 `.\run_sead_aw.ps1 -Headless -NoBrowser -Port 5011 ...` 启动隔离栈，再运行 `python afsim/xio/data/cluster_sead_aw/e2e_sead_aw.py 5011`。**不要对正在执行任务的正式控制台运行验证客户端。**
- 录制默认开启，启动前设为 `0` 即关闭；`AEROWEAVER_AFSIM_RECORD_DIR` 可指定输出根目录。强制杀进程可能使 manifest 保持 `recording`，不能当作正常收尾。
- 启动新版页面、后端或桥后，现有旧进程不会热加载代码；重新启动前请按正常流程保存并结束当前任务。

## 指挥流程

1. 指挥官在“全局任务输入”中向 AI智能参谋下达 DEAD 任务。
2. 参谋LLM 分解任务，各机智能体只从本机允许技能与受领子任务范围中选择。
3. 行为树校验 ISR 标记、目标类型、目标认领、平台状态、清场许可和毁伤反馈后驱动 AFSIM。
4. 两架重型战斗机就位后，需要指挥官明确发送“清场”才可开火；“暂停”“汇报战况”“返航”走确定性指令通道。
5. 已消耗或损失的平台不再绘制在地图上，但态势编队列表保留真实状态。
6. 结束时使用 `stop-ui-v2.ps1`，先查看匹配到的精确 PID 再确认；关闭 Warlock 或终端不会自动结束桥和 Vite 服务。

## 开发与验证

```powershell
python -m unittest tests.test_route_recovery tests.test_dead_doctrine tests.test_afsim_recorder
Set-Location frontend
npm ci
npm run build
Set-Location ..\frontend-v2
npm ci
npm run build
```

场景生成器位于 `afsim/xio/data/cluster_sead_aw/make_aw_scenario.py`。它需要从外部冻结的 `cluster_sead_dedup` 想定继承红方部分；可用 `SEAD_BASELINE_SCENARIO` 指定该输入文件，生成结果写入本目录。**不要用生成器覆盖冻结基线。**

验证状态（2026-12-01）：

- 桥端幂等续租的原生回归测试：28 项断言通过。
- 续租版本的隔离整局曾完成 5/5 节点摧毁；当时平台名仍为旧 `B_ARM*`。
- 当前版本已改名 `B_AR-UAV*`，并加入公共中心、错位共享盘旋与受控加速；相关 Python 回归测试通过。
- **当前最新编队/波次接续版本尚未完成成功的整局 DEAD 验收。** 实测曾出现真实 SAM 战损、首波任务未完成及第二波等待。不得将历史续租版本的 5/5 当作当前版本的通过证明。

## 与上游的关系

本分支保留上游 AeroWeaver 的通用任务、技能、设备协议和文档。AFSIM 集成入口集中在 `backend/adapters/`、`backend/sead/`、`backend/skills/sead_skills.py`、场景数据与两个前端中。界面术语的翻译不会改变内部协议、模型输入或执行标识。

许可证沿用上游 [LICENSE](LICENSE)。
