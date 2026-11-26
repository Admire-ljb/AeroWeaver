"""SEAD (踹门 / 压制敌方防空) domain constants for the AeroWeaver × AFSIM scenario.

Everything here is scenario knowledge that both the commander brief and the
per-UAV behavior trees need: who is in the fleet, what the targets are, and the
tactical geometry (patrol line, standoff anchor, firing range).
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
ROSTER: dict[str, dict] = {
    "UAV_1": {"platform": "B_ISR1", "kind": "isr", "callsign": "侦察机", "alt_m": 10000.0, "speed_mps": 200.0},
    "UAV_2": {"platform": "B_ARM1", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 4500.0, "speed_mps": 190.0},
    "UAV_3": {"platform": "B_ARM2", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 4500.0, "speed_mps": 190.0},
    "UAV_4": {"platform": "B_ARM3", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 4500.0, "speed_mps": 190.0},
    "UAV_5": {"platform": "B_ARM4", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 4500.0, "speed_mps": 190.0},
    "UAV_6": {"platform": "B_ARM5", "kind": "arm", "callsign": "反辐射无人机", "alt_m": 4500.0, "speed_mps": 190.0},
    "UAV_7": {"platform": "B_TRK1", "kind": "striker", "callsign": "炸弹卡车", "alt_m": 5000.0, "speed_mps": 190.0},
    "UAV_8": {"platform": "B_TRK2", "kind": "striker", "callsign": "炸弹卡车", "alt_m": 5000.0, "speed_mps": 190.0},
}
PLATFORM_TO_ROBOT = {spec["platform"]: robot for robot, spec in ROSTER.items()}
ROBOT_IDS = sorted(ROSTER, key=lambda rid: int(rid.split("_")[1]))

KIND_LABEL = {"isr": "侦察机", "arm": "反辐射自杀无人机", "striker": "炸弹卡车"}

# Initial positions of the cluster_sead_aw scenario (lat, lon, alt_m).
def _dms(deg: float, minute: float, second: float = 0.0) -> float:
    """Degrees-minutes-seconds → degrees."""
    return deg + minute / 60.0 + second / 3600.0


SPAWN: dict[str, tuple[float, float, float]] = {
    "UAV_1": (_dms(24, 20), _dms(120, 55), 10000.0),
    "UAV_2": (_dms(24, 21, 10), _dms(120, 56), 3500.0),
    "UAV_3": (_dms(24, 20, 30), _dms(120, 56), 3500.0),
    "UAV_4": (_dms(24, 19, 50), _dms(120, 56), 3500.0),
    "UAV_5": (_dms(24, 20, 10), 121.0, 3500.0),
    "UAV_6": (_dms(24, 21, 40), 121.0, 3500.0),
    "UAV_7": (_dms(24, 22), _dms(120, 42), 5000.0),
    "UAV_8": (_dms(24, 19), _dms(120, 42), 5000.0),
}

# ── red air-defence nodes (frozen cluster_sead_dedup geometry) ────────────────
NODES: dict[str, dict] = {
    "R_G01": {"lat": _dms(24, 20), "lon": _dms(121, 40), "label": "监视雷达"},
    "R_F01": {"lat": _dms(24, 21), "lon": _dms(121, 41), "label": "火控雷达"},
    "R_C01": {"lat": _dms(24, 19, 30), "lon": _dms(121, 40, 30), "label": "防空指挥所"},
    "R_S01": {"lat": _dms(24, 18), "lon": _dms(121, 38), "label": "SAM 阵地 1"},
    "R_S02": {"lat": _dms(24, 22), "lon": _dms(121, 42), "label": "SAM 阵地 2"},
}
# Strike priority when the operator / LLM does not name a target: SAM sites
# first (they are the only nodes that shoot back), then the fire-control radar.
NODE_PRIORITY = ["R_S01", "R_S02", "R_F01", "R_C01", "R_G01"]
# Every platform the bridge maps: the blue fleet and the red nodes.
MAPPED_PLATFORMS = [spec["platform"] for spec in ROSTER.values()] + sorted(NODES)

# Default one-to-one pairing used when neither the commander nor the UAV agent
# names a target for an anti-radiation drone.
ARM_DEFAULT_TARGET = {
    "UAV_2": "R_S01",
    "UAV_3": "R_S02",
    "UAV_4": "R_F01",
    "UAV_5": "R_G01",
    "UAV_6": "R_C01",
}

# ── tactical geometry ─────────────────────────────────────────────────────────
# ISR front patrol: a fixed north-south line ≈50 km west of the SAM sites.  The ISR
# flies it for the whole mission and keeps it afterwards until it is recalled.  Each
# leg is commanded as a single waypoint (behavior_tree.LegCycler), so the patrol is a
# two-point cycle rather than a multi-waypoint route.
ISR_PATROL = [
    (24.54, 121.12, 10000.0),   # north end
    (24.00, 121.14, 10000.0),   # south end
]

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
