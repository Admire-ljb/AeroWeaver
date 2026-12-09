"""DEAD (摧毁敌方防空) domain constants for the AeroWeaver × AFSIM scenario.

The package/file names retain the original SEAD integration keys for compatibility;
product-facing terminology is DEAD and AR-UAV, never anti-radiation missile (ARM).
Everything here is scenario knowledge that both the staff planner and the per-UAV
behavior trees need: fleet, targets, and tactical geometry.
"""

from __future__ import annotations

import math

# ── display frame ─────────────────────────────────────────────────────────────
# AeroWeaver's WorldModel positions are [north, east, down] in "meters" on a
# 0-100 map canvas (2 m per percent point).  The SEAD battlefield is ~200 km
# wide, so one WorldModel unit is one kilometre and the origin is the midpoint
# of the red air-defence cluster.
ORIGIN_LAT_DEG = 24.30
ORIGIN_LON_DEG = 121.12
_KM_PER_DEG_LAT = 111.32


def to_display(lat_deg: float, lon_deg: float, alt_m: float = 0.0) -> list[float]:
    """Geodetic → WorldModel position ([north_km, east_km, -alt_km])."""
    north = (lat_deg - ORIGIN_LAT_DEG) * _KM_PER_DEG_LAT
    east = (lon_deg - ORIGIN_LON_DEG) * _KM_PER_DEG_LAT * math.cos(math.radians(ORIGIN_LAT_DEG))
    return [round(north, 3), round(east, 3), round(-alt_m / 1000.0, 3)]


def from_display(position) -> tuple[float, float, float]:
    """WorldModel position → (lat_deg, lon_deg, alt_m)."""
    north, east, down = (float(v) for v in list(position)[:3])
    lat = ORIGIN_LAT_DEG + north / _KM_PER_DEG_LAT
    lon = ORIGIN_LON_DEG + east / (_KM_PER_DEG_LAT * math.cos(math.radians(ORIGIN_LAT_DEG)))
    return lat, lon, -down * 1000.0


def to_km_offsets(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """(north_km, east_km) of point 2 relative to point 1."""
    return (
        (lat2 - lat1) * _KM_PER_DEG_LAT,
        (lon2 - lon1) * _KM_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) * 0.5)),
    )


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    north = (lat2 - lat1) * _KM_PER_DEG_LAT
    east = (lon2 - lon1) * _KM_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) * 0.5))
    return math.hypot(north, east)


def offset_km(lat: float, lon: float, north_km: float, east_km: float) -> tuple[float, float]:
    return (
        lat + north_km / _KM_PER_DEG_LAT,
        lon + east_km / (_KM_PER_DEG_LAT * math.cos(math.radians(lat))),
    )


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, degrees clockwise from north."""
    north_km, east_km = to_km_offsets(lat1, lon1, lat2, lon2)
    return math.degrees(math.atan2(east_km, north_km)) % 360.0


def angle_diff_deg(a: float, b: float) -> float:
    """Smallest absolute angle between two bearings, 0-180 deg."""
    return abs((a - b + 180.0) % 360.0 - 180.0)

# 就近选择巡逻进入端：	依据本机位置与航向决定先飞前沿线北端还是南端：就近优先，但若另一端已在正前方则不强制空中调头
def cycle_from(points, lat: float, lon: float, heading_deg: float = 0.0) -> list[tuple]:
    """Order a two-point patrol for an aircraft at (lat, lon).

    The nearer end comes first, unless the other end lies ahead: no reversal is
    forced when a patrol is entered or handed over mid-leg.
    """
    first, second = points[0], points[1]
    near, far = (first, second) if distance_km(lat, lon, first[0], first[1]) <= distance_km(lat, lon, second[0], second[1]) else (second, first)
    ahead_near = angle_diff_deg(bearing_deg(lat, lon, near[0], near[1]), heading_deg)
    ahead_far = angle_diff_deg(bearing_deg(lat, lon, far[0], far[1]), heading_deg)
    if ahead_near > 120.0 and ahead_far < 60.0:
        near, far = far, near
    return [near, far]


# ── blue roster ───────────────────────────────────────────────────────────────
# AeroWeaver robot id → AFSIM platform, physical role and default flight state.
# kind="arm" remains an internal role key; AFSIM platforms use the actual AR-UAV name.
AR_PLATFORM_PREFIX = "B_AR-UAV"
ROSTER: dict[str, dict] = {
    "UAV_1": {"platform": "B_ISR1", "kind": "isr", "callsign": "侦察机", "alt_m": 10000.0, "speed_mps": 200.0},
    "UAV_2": {"platform": "B_AR-UAV1", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 7000.0, "speed_mps": 300.0},
    "UAV_3": {"platform": "B_AR-UAV2", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 7000.0, "speed_mps": 300.0},
    "UAV_4": {"platform": "B_AR-UAV3", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 7000.0, "speed_mps": 300.0},
    "UAV_5": {"platform": "B_AR-UAV4", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 7000.0, "speed_mps": 300.0},
    "UAV_6": {"platform": "B_AR-UAV5", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 7000.0, "speed_mps": 300.0},
    "UAV_7": {"platform": "B_TRK1", "kind": "striker", "callsign": "重型战斗机", "alt_m": 5000.0, "speed_mps": 190.0},
    "UAV_8": {"platform": "B_TRK2", "kind": "striker", "callsign": "重型战斗机", "alt_m": 5000.0, "speed_mps": 190.0},
}
PLATFORM_TO_ROBOT = {spec["platform"]: robot for robot, spec in ROSTER.items()}
ROBOT_IDS = sorted(ROSTER, key=lambda rid: int(rid.split("_")[1]))

KIND_LABEL = {"isr": "侦察机", "arm": "反辐射无人机", "striker": "重型战斗机"}

# Initial positions of the cluster_sead_aw scenario (lat, lon, alt_m).
def _dms(deg: float, minute: float, second: float = 0.0) -> float:
    """Degrees-minutes-seconds → degrees."""
    return deg + minute / 60.0 + second / 3600.0


SPAWN: dict[str, tuple[float, float, float]] = {
    "UAV_1": (_dms(24, 20), _dms(120, 55), 10000.0),
    # AR 出生高度 5000 m：保证集结槽位（7000+0~2000 m 层）与出生高度差全部
    # 落在 fly_to 4000 m 高度差安全包线内（3500 m 时高层槽位会被拒收）。
    "UAV_2": (_dms(24, 21, 10), _dms(120, 56), 5000.0),
    "UAV_3": (_dms(24, 20, 30), _dms(120, 56), 5000.0),
    "UAV_4": (_dms(24, 19, 50), _dms(120, 56), 5000.0),
    "UAV_5": (_dms(24, 20, 10), 121.0, 5000.0),
    "UAV_6": (_dms(24, 21, 40), 121.0, 5000.0),
    "UAV_7": (_dms(24, 22), _dms(120, 42), 5000.0),
    "UAV_8": (_dms(24, 19), _dms(120, 42), 5000.0),
}

def ar_idle_hold(robot: str) -> list[tuple[float, float, float]]:
    """任务前空闲驻留的往返柱（确认门审阅期）：初始朝北，驻留西南缓冲区。

    两点往返：① 出生点正北 25 km——初始状态一律朝北（与场景出生航向一致，
    指挥官对初始姿态的要求）；② 西南缓冲区端点（出生点西 45 km 南 15 km）。
    cycle_from 就近排序：出生点距正北点 25 km < 缓冲区端点 ~47 km，首段自动
    向北。选位约束：驻留主体须全程远离红方传感接战包线——出生柱原地驻留曾
    在确认门等待期发生整队损失（红方接战边界远于 SAM 的 48 km 弹包线），
    西南缓冲区距最近红方节点 ≥110 km，为实战验证过的安全驻留区；正北点仅
    作为转弯端点短暂经过（~80 km），不做停留。桥激活 control_platform 后
    场景出生航路失效，由 runtime._idle_hold 循环下发。"""
    lat, lon, alt = SPAWN[robot]
    north_pt = offset_km(lat, lon, 25.0, 0.0)
    buffer_pt = offset_km(lat, lon, -15.0, -45.0)
    return [(north_pt[0], north_pt[1], alt), (buffer_pt[0], buffer_pt[1], alt)]


# ── red air-defence nodes (frozen cluster_sead_dedup geometry) ────────────────
NODES: dict[str, dict] = {
    "R_G01": {"lat": _dms(24, 20), "lon": _dms(121, 40), "label": "监视雷达",
              "target_type": "surveillance_radar", "has_radar": True},
    "R_F01": {"lat": _dms(24, 21), "lon": _dms(121, 41), "label": "火控雷达",
              "target_type": "fire_control_radar", "has_radar": True},
    "R_C01": {"lat": _dms(24, 19, 30), "lon": _dms(121, 40, 30), "label": "防空指挥所",
              "target_type": "command_post", "has_radar": False},
    "R_S01": {"lat": _dms(24, 18), "lon": _dms(121, 38), "label": "SAM 阵地 1（含火控雷达）",
              "target_type": "sam_launcher", "has_radar": True},
    "R_S02": {"lat": _dms(24, 22), "lon": _dms(121, 42), "label": "SAM 阵地 2（含火控雷达）",
              "target_type": "sam_launcher", "has_radar": True},
}
# All-node order remains a mission-completion/reporting concept. Role-specific
# filters below, rather than this global list, decide what an aircraft may attack.
NODE_PRIORITY = ["R_S01", "R_S02", "R_F01", "R_C01", "R_G01"]
RADAR_TARGET_PRIORITY = [node for node in NODE_PRIORITY if NODES[node]["has_radar"]]
# 重型战斗机：清场前 strike_permitted 门禁止开火（集合在此期间不被消费）；清场后
# 清剿全部残余红方单元——含反辐射机群未能摧毁的雷达载体（2026-12-07 清场指令
# 扩权）。顺序沿用 NODE_PRIORITY：先打仍在射击的 SAM 阵地，再火控雷达、指挥所、
# 监视雷达。
STRIKER_TARGET_PRIORITY = list(NODE_PRIORITY)
# 预案式初始认领（2026-12-09）：预案目标迟迟未被 ISR 标记时的等待上限（仿真秒）。
# 条件回退：仅当"其他雷达已有标记"（证明传感链路在工作）且超时才撤销预案转动态
# 认领/跟进——ROE 是"接近以真实标记为前提"，什么都没标记时回退毫无意义。
AR_SEED_MARK_TIMEOUT_SIM_S = 600.0


def preplan_pairing() -> dict[str, str | None]:
    """预案式初始配对（确定性，零 LLM，2026-12-09 指挥官确认门升级）。

    AR 集群按 RADAR_TARGET_PRIORITY 顺次领受初始目标，末机（若有）补位跟进；
    重型战斗机首机领受 AR 不可打击的最高优先节点（R_C01 指挥所），其余机动清剿。
    配对在确认卡〔目标预案〕展示，确认后作为开局认领簿种子真实生效；执行期动态
    认领机制原样保留为偏离修正层（目标被毁/未标记超时/跟进晋升）。集群成员均在
    同一集结点编队，个体几何差异由集结点消解，故按打击优先序配对即可解释、可复算。
    """
    plan: dict[str, str | None] = {}
    arm = [rid for rid in ROBOT_IDS if ROSTER[rid]["kind"] == "arm"]
    for index, robot in enumerate(arm):
        plan[robot] = RADAR_TARGET_PRIORITY[index] if index < len(RADAR_TARGET_PRIORITY) else None
    ar_locked = [node for node in STRIKER_TARGET_PRIORITY if not NODES[node]["has_radar"]]
    strikers = [rid for rid in ROBOT_IDS if ROSTER[rid]["kind"] == "striker"]
    for index, robot in enumerate(strikers):
        plan[robot] = ar_locked[index] if index < len(ar_locked) else None
    return plan
# Every platform the bridge maps: the blue fleet and the red nodes.
MAPPED_PLATFORMS = [spec["platform"] for spec in ROSTER.values()] + sorted(NODES)

# 反辐射突击集群：5 机单集群（2026-12-04 集群战法，波次机制废除）——
# 受令后集群向东机动到任务区东南集结点编队；ISR 标记任一存活雷达后集群同时放行，
# 成员各自动态认领存活雷达目标实施撞击（已摧毁/被认领自动跳过）。
AR_STRIKE_GROUP = ("UAV_2", "UAV_3", "UAV_4", "UAV_5", "UAV_6")
AR_WAVES = {1: AR_STRIKE_GROUP}
AR_WAVE = {robot: 1 for robot in AR_STRIKE_GROUP}
AR_WAVE_LEAD = {1: "UAV_2"}
# Compact, deconflicted group geometry. Every member uses the same assembly centre;
# lateral/longitudinal offsets and altitude layers avoid a single-point merge.
AR_GROUP_CENTRE = (24.12, 121.40, 6500.0)   # 任务区东南安全边（红簇以南 ≈20 km；含 0~2000 m 高度分层后与出生 5000 m 的高度差 ≤3500 m，全部落在 4000 m 安全包线内）
AR_WAVE_CENTRE = {1: AR_GROUP_CENTRE}       # 兼容别名
AR_FORMATION_SLOT = {
    "UAV_2": (0.0, 0.0, 0.0), "UAV_3": (-3.0, -6.0, 500.0),
    "UAV_4": (3.0, -6.0, 1000.0), "UAV_5": (-3.0, 6.0, 1500.0),
    "UAV_6": (3.0, 6.0, 2000.0),
}
AR_FORMATION_HEADING_DEG = 90.0
AR_FORMATION_MAX_SPEED_MPS = 180.0
AR_FORMATION_LEAD_SPEED_MPS = 160.0
AR_ASSEMBLY_RADIUS_KM = 3.0
AR_FORMATION_LEG_KM = 8.0
# 攻击转换指令速度与转换半径。行为树加速门限取本值的 87.5%（=210）：仿真自驾驶
# 对 240 指令的稳定值随高度/转弯在 226-232 间浮动，且实测加速率 ~0.33 m/s²
# （180→228 需 ~145 仿真秒 = 36 墙秒），旧 228 硬门限 + 30 墙秒窗口在 4x 调试
# 倍率下数学上不可达（2026-12-07 五机全部以 226.3 m/s 判"加速超时"）。
AR_ATTACK_TRANSITION_SPEED_MPS = 240.0
AR_ATTACK_TRANSITION_RADIUS_KM = 8.0


def target_allowed(kind: str, node: str) -> bool:
    """Single target-type policy shared by planning, execution and scenario gates."""
    if kind == "arm":  # legacy role key for AR-UAV
        return node in RADAR_TARGET_PRIORITY
    if kind == "striker":
        return node in STRIKER_TARGET_PRIORITY
    return False

# ── tactical geometry ─────────────────────────────────────────────────────────
# ISR front patrol: a fixed north-south line ≈50 km west of the SAM sites.  The ISR
# flies it for the whole mission and keeps it afterwards until it is recalled.  Each
# leg is commanded as a single waypoint (behavior_tree.LegCycler), so the patrol is a
# two-point cycle rather than a multi-waypoint route.
ISR_PATROL = [
    (24.54, 121.12, 10000.0),   # north end
    (24.00, 121.14, 10000.0),   # south end
]

def ar_standoff(robot: str) -> tuple[float, float, float]:
    """Fixed wave-relative assembly slot; all members of one wave stay compact."""
    lat, lon, alt = AR_WAVE_CENTRE[AR_WAVE[robot]]
    north, east, layer = AR_FORMATION_SLOT[robot]
    lat, lon = offset_km(lat, lon, north, east)
    return lat, lon, alt + layer


def ar_wave_holding(robot: str) -> list[tuple[float, float]]:
    """A short west-east leg, always entered toward the red air-defence area."""
    centre = AR_WAVE_CENTRE[AR_WAVE[robot]]
    return [
        ar_patrol_slot(robot, offset_km(centre[0], centre[1], 0.0, -AR_FORMATION_LEG_KM)),
        ar_patrol_slot(robot, offset_km(centre[0], centre[1], 0.0, AR_FORMATION_LEG_KM)),
    ]


def ar_patrol_slot(robot: str, point) -> tuple[float, float]:
    """A wingman's offset follows the shared racetrack endpoint, not a private orbit."""
    north, east, _ = AR_FORMATION_SLOT[robot]
    return offset_km(point[0], point[1], north, east)


def ar_formation_speed(robot: str, position: dict | None = None) -> float:
    """Lead may slow inside the assembly area so wingmen can close without a sprint."""
    if robot not in AR_WAVE or not position:
        return AR_FORMATION_MAX_SPEED_MPS
        lat, lon, _ = AR_WAVE_CENTRE[AR_WAVE[robot]]
        if distance_km(position["lat_deg"], position["lon_deg"], lat, lon) < 20.0:
            return AR_FORMATION_LEAD_SPEED_MPS
    return AR_FORMATION_MAX_SPEED_MPS


# Compatibility import for other UI/reporting code; use ar_standoff() for control.
AR_STANDOFF = {robot: ar_standoff(robot) for robot in AR_WAVE}
ISR_MARK_FRESHNESS_S = 8.0

# Bomb trucks hold here until the operator clears them: ≈56 km from R_S01,
# outside the SAM engagement envelope, inside the 60 km target sensor footprint
# once they push east.
STRIKER_STANDOFF = {
    "UAV_7": (24.22, 121.05, 5000.0),
    "UAV_8": (24.19, 121.05, 5000.0),
}
STANDOFF_LEG_KM = 18.0          # north/south leg of the station-keeping pattern
FIRE_RANGE_KM = 32.0            # launch when target is inside this range (≤ 40 km weapon limit)
FIRING_STANDOFF_KM = 26.0       # aim point distance from the target while shooting
ARM_IMPACT_RANGE_KM = 3.0       # anti-radiation drone impact trigger range
ARRIVE_RADIUS_KM = 6.0
PATROL_SWITCH_RADIUS_KM = 8.0
BDA_WINDOW_SIM_S = 150.0        # time-of-flight + fuse margin before a shot is judged a miss
MAX_RESTRIKES = 3
