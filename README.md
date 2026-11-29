# AeroWeaver × AFSIM 压制敌方防空（踹门）多机协同指挥版


## 前端阅读与布局更新（2026-11-29）

本次更新包含可拖动分栏、日志历史滚动、通信消息分组折叠、地图悬停标签及技能页中文阅读视图。
指挥通信中使用“任务下达者”和“AI 智能参谋”称呼。输入框固定在右侧底部。
技能页默认展示中文名称、说明和上下文，原始技能标识、模型输入与返回保存在“查看原文”中。
界面翻译不改变执行标识、后端消息或模型输入。

在仓库根目录启动新版独立前端（需要 Node.js 和已安装的前端依赖）：

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-ui-v2.ps1
~~~

已有后台运行在 5001 端口时，可加 -UiOnly；后台尚未启动时不要加该选项。
新版页面地址为 http://127.0.0.1:5002/。-BackendLauncher 可指定已有的后台启动脚本，
默认使用仓库根目录的 run_sead_aw.ps1。这两个页面连接同一个后台。

开发或重新构建前端：

~~~powershell
cd frontend
npm ci
npm run build
~~~

本分支继续附带 frontend/dist/ 构建文件；原来的 5001 端口启动方式也会使用更新后的界面。
日志最多保留当前可获得的 2000 条；已被后台清除的历史无法由前端恢复。
地图仅在悬停或键盘聚焦时显示单机标签；点击选中后不会固定显示标签。
本次提交仅更新前端、界面启动入口和说明，没有新增或更新 AFSIM 源码、仿真运行库及场景模型。


本目录是 AeroWeaver 的 **afsim_aei** 变体完整工程：在原 AeroWeaver（多无人机技能协同
交互系统）之上，融合 AFSIM 仿真与 LLM+行为树指挥链，实现“操作员用自然语言指挥 8 架
无人机执行 SEAD（踹门 / 压制敌方防空）作战任务”。本分支为`Admire-ljb/AeroWeaver` 仓库 `afsim_aei` 分支

一条命令启动（在本仓库根目录）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "E:\pastar\AEI_code\AeroWeaver_afsim_aei\run_sead_aw.ps1"
```

启动后浏览器打开 `http://127.0.0.1:5001`，在“全局任务输入”框对指挥官下命令即可。

运行效果（左侧：AeroWeaver 指挥台，8 架无人机按编成标注角色与职责；右侧：Warlock 中的 AFSIM 仿真，红方 SAM 阵地与传感器覆盖）：

![SEAD-AW 运行效果：AeroWeaver 指挥台 + Warlock 中的 AFSIM 仿真](docs/sead_aw_console.png)

---

## 1. 与上游 main 分支的关系

本目录包含上游 AeroWeaver 的全部代码，另加三层内容：

| 层 | 位置 | 内容 |
|---|---|---|
| 场景层 | `afsim/xio/data/cluster_sead_aw/` | SEAD 想定（8 蓝机 vs 5 红方节点）、武器定义、桥配置、场景生成器 `make_aw_scenario.py`、无界面自动化验证 `e2e_sead_aw.py` |
| 机型层 | `afsim/xio/data/p6dof_types/` | 蓝机 P6DOF 机型 FA_LGT（气动表/发动机/飞控）与环境配置，场景以相对路径 `../p6dof_types/...` 引用 |
| 运行时层 | `runtime/xio_sead/` | AEI 桥 `bridge/aei_state_bridge.exe` 及其依赖 DLL、WSF 插件 `wsf_plugins/`（含 `aei_p6dof_control.dll`——把航路点/脚本指令注入 P6DOF 飞控的插件） |

对 AeroWeaver 本体的改动（相对 main）：

- 新增后端模块：`backend/adapters/aei_bridge.py`（UDP/JSON 桥客户端）、
  `backend/adapters/afsim_adapter.py`（遥测/租约/航路看门狗/角色与损失判定）、
  `backend/sead/{doctrine,mission,behavior_tree,runtime}.py`（编成与几何、任务黑板、
  py_trees 行为树、任务运行时）、`backend/skills/sead_skills.py`（8 机 SEAD 技能）。
- 修改：`backend/server.py`（SIM_ADAPTER=afsim 分支）、`backend/brain/commander.py`、
  `backend/brain/chat_mode.py`、`backend/adapters/adapter_manager.py`。
- 前端：快捷指令行（清场/暂停/汇报战况/返航）、地图角色标注与击落移除、防跳标签、
  `frontend/src/missionPresentation.js/.css`、`components/MapUavLabels.jsx`、
  `components/MissionBriefing.jsx`、`App.jsx`、`App.css`；`frontend/dist/` 已随目录附带构建产物。

## 2. 前置条件（其它开发者机器的一次性准备）

1. **AFSIM 2.9 安装**：需要有 `mission.exe` / `warlock.exe` 的目录（本机默认
   `E:\pastar\AFSIM\afsim2.9_src\bin`）。不同机器用参数覆盖：
   `... run_sead_aw.ps1 -AfsimBin "D:\afsim\bin"`。
   AFSIM 源码树本身**不在本仓库内**（协作者自备），本仓库也不修改 AFSIM 安装。
2. **Python 3.10+** 与依赖：`pip install -r requirements/base.txt`（本机用的解释器是
   Miniconda `cc` 环境，可用 `-Python` 参数指定）。
3. **LLM**：默认用本机 Ollama 的 `qwen3-vl:4b`（页面“设置”里 provider=ollama_local）。
   没有本地模型时可在界面里切换其它已配置的 provider——LLM 只做任务分解与技能选择，
   全部输出经确定性校验，校验不过走默认计划，不会阻塞仿真。
4. **Node.js**：仅当要改前端时需要（`cd frontend && npm install && npm run build`）。
   只跑任务不需要：本分支把 `frontend/dist/` 构建产物连同仓库一起提交
   （分支 .gitignore 已放行 `frontend/dist/`），克隆即用。

## 3. 启动参数

| 参数 | 默认 | 说明 |
|---|---|---|
| （无） | — | Warlock 可视化 + 自动开浏览器（推荐， Warlock 里能看到 8 架飞机和武器轨迹） |
| `-Headless` | — | 用 `mission.exe` 无界面跑（自动化验证用，时钟立即放开） |
| `-NoBrowser` | — | 不自动打开浏览器 |
| `-Port` | 5001 | AeroWeaver 控制台端口 |
| `-AfsimBin` | `E:\pastar\AFSIM\afsim2.9_src\bin` | AFSIM 可执行目录 |
| `-Python` | `D:\software\Miniconda\envs\cc\python.exe` | 后端解释器 |

注意：脚本会先清理上一轮残留（只结束本套件自己的桥/仿真进程和 5001 端口上的
AeroWeaver），如果 5001 被其它程序占用会直接报错。

## 4. 任务怎么跑（三条指令）

1. **下达作战命令**（自然语言，例如）：
   > 启动 SEAD（压制敌方防空）作战计划。目标是彻底瘫痪敌方防空网络。侦察机前出建立全域态势感知。自杀式无人机群负责诱饵与消耗，炸弹卡车在防区外待机，等待我下达清场指令。所有单位保持数据链畅通

   指挥官 LLM 分解任务 → 8 架无人机各自用 LLM 选技能 → 行为树驱动 AFSIM。
   编成：UAV-1 侦察机（绿色，固定巡逻线）、UAV-2~6 反辐射无人机（琥珀色，诱饵+撞击）、
   UAV-7/8 炸弹卡车（紫色，防区外待机）。LLM 调用只在三处：分解 1 次、每机选技能各
   1 次、终局战报 1 次；清场/返航等后续指令走确定性关键词规则，不调用 LLM。
2. **清场**：两架卡车到达待机位后会请求清场，输入框发送 `清场`（快捷按钮已内置），
   卡车出击打击剩余节点。
3. **返航**：战报发布后 ISR 继续巡逻、卡车回到待机航线；发送 `返航` 释放全部航路。
   其它可用命令：`汇报战况`、`暂停`。
4. 全部 5 个红方节点确认摧毁后，指挥官自动发布战报（只复述经 AFSIM 事件核实的战果）。

被击落/消耗的飞机会从地图和编成列表中移除，顶部显示在场数量。

## 5. 目录结构

```
AeroWeaver_afsim_aei/
├── run_sead_aw.ps1 / .cmd        一键启动（Warlock 可视化 / -Headless 无界面）
├── backend/                      AeroWeaver 后端（含 SEAD 融合模块）
├── frontend/                     前端（src 源码 + dist 构建产物）
├── requirements/                 Python 依赖清单
├── afsim/xio/data/
│   ├── cluster_sead_aw/          SEAD 想定 + 桥配置 + 生成器 + 自动化验证脚本
│   │   └── logs/                 运行日志（aeroweaver / afsim / bridge）
│   └── p6dof_types/              蓝机 P6DOF 机型（FA_LGT）与环境
├── runtime/xio_sead/             AEI 桥 + WSF 插件（Windows x64 二进制）
└── docs/ experiments/ tests/     上游原有内容，与本任务无关可不关注
```

## 6. 开发与验证

- **改后端**：重启控制台（重跑本脚本）后生效；`backend/server.py` 的日志在
  `afsim/xio/data/cluster_sead_aw/logs/aeroweaver.stderr.log`。
- **改前端**：`cd frontend && npm install && npm run build`，然后刷新页面。
- **改场景**：想定主体在 `afsim/xio/data/cluster_sead_aw/cluster_sead_aw_scenario.txt`，
  也可以用 `python make_aw_scenario.py` 重新生成；改完先跑一遍
  `-Headless` + `e2e_sead_aw.py` 自动化验证再上可视化。
- **无界面自动化验证**：`run_sead_aw.ps1 -Headless -NoBrowser` 起栈后，在另一窗口
  `python afsim/xio/data/cluster_sead_aw/e2e_sead_aw.py 5011`，它会扮演操作员发命令、
  自动批清场、打印完整战报（详见该文件头部注释）。
- 全部通信都在 127.0.0.1：控制台 5001、桥↔AeroWeaver UDP 19001/19002、桥↔AFSIM XIO
  1234/1235。多实例并行时用 `AEROWEAVER_PORT` + `AEI_BRIDGE_STATE_PORT/COMMAND_PORT`
  环境变量和改过端口的场景/桥配置副本隔离。

## 7. 本分支已验证口径（2026-11-26）

- **隔离端口端到端（全程 575 s）**：从本目录启动全套（仓库相对布局的场景 + 仓库自带的
  桥/插件二进制 + 仓库根的 AeroWeaver），下令 → 8 机技能计划全部来自 LLM → 行为树驱动
  → **5/5 红方节点摧毁、归属清晰**（R_S01→UAV_2 诱饵撞击，R_S02/R_G01→UAV_7，
  R_F01/R_C01→UAV_8）→ 自动批清场 → 指挥官发布战报（只含 AFSIM 核实事实）→
  战报后保持（ISR 巡逻、卡车待机，110 s 保持窗口租约持续续约）→ `返航` → 三架幸存机
  各释放 1 次航路并恢复场景航线（桥 ROUTE_RESUMED, explicit_resume_scenario_route）→
  战后 `清场` 被正确拒绝（"当前没有进行中的 SEAD 任务"）。
- 服务端 stderr 0 字节；场景 include 链（`../p6dof_types/...`、`./sead_weapons.txt`、
  FA_LGT→propulsion）在仓库内全部闭合。
- Warlock 可视化与 headless 两种入口共用同一想定文件；`-AfsimBin` / `-Python` 可把
  AFSIM 安装位置和解释器换成其它开发者的本机路径。

