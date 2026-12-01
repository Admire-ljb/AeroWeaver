# -*- coding: utf-8 -*-
"""Generate the AeroWeaver-controlled SEAD scenario (cluster_sead_aw).

The red side, the sensors and the global script block are copied verbatim from
the frozen all-blue-6DOF baseline (cluster_sead_dedup v1.4) so the opponent is
bit-identical; only the blue side is rewritten for external control.
"""
import io
import os

DATA = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC = os.environ.get(
    "SEAD_BASELINE_SCENARIO",
    os.path.join(DATA, "cluster_sead_dedup", "cluster_sead_dedup_scenario.txt"),
)
DST_DIR = os.path.dirname(os.path.abspath(__file__))
DST = os.path.join(DST_DIR, "cluster_sead_aw_scenario.txt")

src = io.open(SRC, encoding="utf-8", newline="").read().replace("\r\n", "\n").split("\n")
# Sanity-check the anchors before slicing.
assert src[23].startswith("include_once ../p6dof_types/environment"), src[23]
assert src[466].startswith("# ============================== 蓝方平台"), src[466]
inherited = src[23:466]          # include .. end of R_S02
out = [line.replace("file cluster_sead_dedup_events.evt",
                    "file cluster_sead_aw_events.evt") for line in inherited]
assert any("cluster_sead_aw_events.evt" in line for line in out)

HEADER = r'''# ****************************************************************************
# 集群作战场景一：踹门（SEAD）AeroWeaver 指挥版 v0.1（cluster_sead_aw）
# 定位：LLM + 行为树多机协同的可行性验证场景。蓝方 8 机全部 FA_LGT P6DOF，
#       由 AeroWeaver（指挥官自然语言 -> 任务分解 -> 技能选择 -> 行为树）
#       经 aei_state_bridge -> aei_p6dof_control 插件外部受控。
# 继承关系（逐字拷贝，未做任何修改）：
#   - 传感器定义、红方 5 节点、红方 SAM 火控（目标去重 + 只打突防无人机 +
#     42km 射界）均来自冻结的 cluster_sead_dedup v1.4；
#   - 文件顶部全局脚本块原样保留（其中的 BDA 全局量在本版不被调用）。
# 蓝方改动（相对 v1.4）：
#   - 删除全部脚本时刻表（定时 Strike / SafetyCheck / ISR 轮询评估 /
#     ARM 航路终点 execute Impact / ARM 超时自毁）——何时去哪、打谁、何时
#     开火，全部由外部决策；
#   - 每机只保留“默认待机航线”：无外部指令或指令租约失效时的安全兜底
#     （起始点 -> 北向 ~40km -> 西南长段，远离敌区，等效返航）；
#   - 提供供外部调用的脚本方法（插件脚本通道，动作类走仿真事件队列）：
#       AwImpact(target)   反辐射无人机撞击指定节点（动作）
#       AwFire(target)     重型战斗机对指定节点发射滑翔弹（动作）
#       AwQuerySitrep()    ISR 查询红方节点存活状态（查询，同步返回）
#       AwQueryStatus()    平台自查：类型 / 弹药（查询，同步返回）
# 运行方式：必须配合 AeroWeaver 一键脚本 run_sead_aw.ps1；单独加载时仿真
#           会停在 T=0 等待桥连接（pause_for_connection）。
# 冻结不动的旧版：cluster_sead / cluster_sead_iads / cluster_sead_opt /
#                 cluster_sead_dedup。
# ****************************************************************************

'''

BLUE = r'''# ============================== 蓝方平台（AeroWeaver 外部受控版）==============================
# 编成 1-5-2：B_ISR1 侦察机 / B_AR-UAV1..5 反辐射无人机 / B_TRK1..2 重型战斗机。
# AeroWeaver 机器人编号映射：UAV_1=ISR，UAV_2..6=ARM1..5，UAV_7..8=TRK1..2。

# --- 侦察无人机（1）：低 RCS + P6DOF + 90km 几何传感器（态势感知来源）---
platform_type SEAD_ISR WSF_PLATFORM
   side blue
   spatial_domain air
   radar_signature AEI_ISR_LO
   mover WSF_P6DOF_MOVER
      p6dof_object_type FA_LGT
      update_interval 0.01667 sec
      follow_vertical_track
   end_mover
   add sensor geo WSF_GEOMETRIC_SENSOR
      on
      internal_link tp
      frame_time 2 sec
      maximum_range 90 km
      reports_location
      reports_range
      ignore_same_side
   end_sensor
   add processor tp WSF_TRACK_PROCESSOR
      purge_interval 5 sec
   end_processor
   # 查询：红方 5 节点存活位图（供 AeroWeaver 做毁伤评估）
   script string AwQuerySitrep()
      string s = "";
      if (NodeAlive("R_G01")) { s = s + "R_G01=1;"; } else { s = s + "R_G01=0;"; }
      if (NodeAlive("R_F01")) { s = s + "R_F01=1;"; } else { s = s + "R_F01=0;"; }
      if (NodeAlive("R_C01")) { s = s + "R_C01=1;"; } else { s = s + "R_C01=0;"; }
      if (NodeAlive("R_S01")) { s = s + "R_S01=1;"; } else { s = s + "R_S01=0;"; }
      if (NodeAlive("R_S02")) { s = s + "R_S02=1;"; } else { s = s + "R_S02=0;"; }
      return s;
   end_script
   script string AwQueryStatus()
      return "kind=isr";
   end_script
end_platform_type

platform B_ISR1 SEAD_ISR
   icon Global_Hawk
   route
      position 24:20:00.000n 120:55:00.000e altitude 10000 m speed 200 m/s
      position 24:56:00.000n 120:55:00.000e altitude 10000 m
      position 24:30:00.000n 119:50:00.000e altitude 10000 m
   end_route
end_platform

# --- 反辐射无人机（5）：P6DOF，撞击动作由外部触发 ---
platform_type SEAD_ARM_DRONE WSF_PLATFORM
   side blue
   spatial_domain air
   radar_signature AEI_SMALL_AIR
   mover WSF_P6DOF_MOVER
      p6dof_object_type FA_LGT
      update_interval 0.01667 sec
      follow_vertical_track
   end_mover
   script string AwQueryStatus()
      return "kind=arm";
   end_script
   # 动作：撞击指定节点。目标已毁则按“目标消失”退出（与 v1.4 的 ARM_ABORT 同义）。
   script void AwImpact(string aTarget)
      WsfPlatform t = WsfSimulation.FindPlatform(aTarget);
      if (t.IsValid() && (t.DamageFactor() < 0.5))
      {
         writeln("ARM_IMPACT t=", TIME_NOW, " drone=", Name(),
                 " target=", aTarget, " by=aeroweaver");
         WsfSimulation.DeletePlatform(aTarget);
      }
      else
      {
         writeln("ARM_ABORT t=", TIME_NOW, " drone=", Name(),
                 " reason=target_down(", aTarget, ") by=aeroweaver");
      }
      WsfSimulation.DeletePlatform(Name());
   end_script
end_platform_type

platform B_AR-UAV1 SEAD_ARM_DRONE
   icon ucav
   route
      position 24:21:10.000n 120:56:00.000e altitude 3500 m speed 180 m/s
      position 24:22:00.000n 121:02:00.000e altitude 3500 m
      position 24:20:00.000n 120:58:00.000e altitude 3500 m
   end_route
end_platform

platform B_AR-UAV2 SEAD_ARM_DRONE
   icon ucav
   route
      position 24:20:30.000n 120:56:00.000e altitude 3500 m speed 180 m/s
      position 24:21:30.000n 121:02:00.000e altitude 4000 m
      position 24:19:30.000n 120:58:00.000e altitude 4000 m
   end_route
end_platform

platform B_AR-UAV3 SEAD_ARM_DRONE
   icon ucav
   route
      position 24:19:50.000n 120:56:00.000e altitude 3500 m speed 180 m/s
      position 24:20:50.000n 121:02:00.000e altitude 3500 m
      position 24:18:50.000n 120:58:00.000e altitude 3500 m
   end_route
end_platform

platform B_AR-UAV4 SEAD_ARM_DRONE
   icon ucav
   route
      position 24:20:10.000n 121:00:00.000e altitude 3500 m speed 180 m/s
      position 24:20:40.000n 121:02:00.000e altitude 4000 m
      position 24:19:10.000n 120:58:00.000e altitude 4000 m
   end_route
end_platform

platform B_AR-UAV5 SEAD_ARM_DRONE
   icon ucav
   route
      position 24:21:40.000n 121:00:00.000e altitude 3500 m speed 180 m/s
      position 24:21:10.000n 121:02:00.000e altitude 4500 m
      position 24:19:40.000n 120:58:00.000e altitude 4500 m
   end_route
end_platform

# --- 重型战斗机（2）：P6DOF + 8 枚滑翔弹，发射动作由外部触发 ---
platform_type SEAD_STRIKER WSF_PLATFORM
   side blue
   spatial_domain air
   indestructible
   radar_signature AEI_SMALL_AIR
   mover WSF_P6DOF_MOVER
      p6dof_object_type FA_LGT
      update_interval 0.01667 sec
      follow_vertical_track
   end_mover
   add weapon agm WSF_EXPLICIT_WEAPON
      launched_platform_type SEAD_AGM
      quantity 8
      launch_computer WSF_LAUNCH_COMPUTER
         commanded_loft_angle 10 deg
      end_launch_computer
   end_weapon
   add sensor geo WSF_GEOMETRIC_SENSOR
      on
      internal_link tp
      frame_time 1 sec
      maximum_range 60 km
      reports_location
      reports_range
      ignore_same_side
   end_sensor
   add processor tp WSF_TRACK_PROCESSOR
      purge_interval 3 sec
   end_processor
   # 查询：类型与剩余弹药
   script string AwQueryStatus()
      int ammo = (int) WeaponEntry(0).QuantityRemaining();
      if (ammo > 7) { return "kind=striker;ammo=8"; }
      if (ammo > 6) { return "kind=striker;ammo=7"; }
      if (ammo > 5) { return "kind=striker;ammo=6"; }
      if (ammo > 4) { return "kind=striker;ammo=5"; }
      if (ammo > 3) { return "kind=striker;ammo=4"; }
      if (ammo > 2) { return "kind=striker;ammo=3"; }
      if (ammo > 1) { return "kind=striker;ammo=2"; }
      if (ammo > 0) { return "kind=striker;ammo=1"; }
      return "kind=striker;ammo=0";
   end_script
   # 动作：对指定节点发射 1 枚滑翔弹（沿用 v1.4 的 Fire(track) 三重校验：
   # 目标存活 + 本机航迹存在 + 距离 <40km）。结果以 WEAPON_FIRED 事件为准。
   script void AwFire(string aTarget)
      WsfPlatform t = WsfSimulation.FindPlatform(aTarget);
      if (!t.IsValid() || (t.DamageFactor() > 0.5))
      {
         writeln("AW_FIRE_SKIP t=", TIME_NOW, " shooter=", Name(),
                 " target=", aTarget, " reason=already_down");
         return;
      }
      int i = 0;
      while (i < MasterTrackList().Size())
      {
         WsfTrack trk = MasterTrackList().Entry(i);
         if ((trk.TargetName() == aTarget) && (trk.Range() < 40000.0))
         {
            WeaponEntry(0).Fire(trk);
            writeln("AW_FIRE t=", TIME_NOW, " shooter=", Name(),
                    " target=", aTarget, " range=", trk.Range());
            return;
         }
         i = i + 1;
      }
      writeln("AW_FIRE_SKIP t=", TIME_NOW, " shooter=", Name(),
              " target=", aTarget, " reason=no_track_or_out_of_range");
   end_script
end_platform_type

platform B_TRK1 SEAD_STRIKER
   icon F-18E
   route
      position 24:22:00.000n 120:42:00.000e altitude 5000 m speed 180 m/s
      position 24:52:00.000n 120:42:00.000e altitude 5000 m
      position 24:26:00.000n 119:38:00.000e altitude 5000 m
   end_route
end_platform

platform B_TRK2 SEAD_STRIKER
   icon F-18E
   route
      position 24:19:00.000n 120:42:00.000e altitude 5000 m speed 180 m/s
      position 24:49:00.000n 120:42:00.000e altitude 5000 m
      position 24:23:00.000n 119:38:00.000e altitude 5000 m
   end_route
end_platform

# XIO：等待 AeroWeaver 桥连接后才放开 T=0（先规划、后开演）。
xio_interface
   unicast 127.0.0.1 send_port 1234 receive_port 1235
   pause_for_connection yes
end_xio_interface

# ============================== 运行控制 ==============================
# clock_rate 2.0：给本地 LLM 留出决策时间（v1.4 观察版为 4.0）。
end_time 30 min
clock_rate 2.0

realtime
'''

os.makedirs(DST_DIR, exist_ok=True)
io.open(DST, "w", encoding="utf-8", newline="").write(HEADER + "\n".join(out) + "\n" + BLUE)
print("written", DST, "lines:", len((HEADER + "\n".join(out) + "\n" + BLUE).split("\n")))
