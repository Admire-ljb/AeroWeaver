"""Generate the offline dark-terrain basemap for the tactical map (Taiwan region).

Pipeline:
  1. Download Mapzen "terrarium" DEM tiles (AWS Open Data, no auth) covering
     22.5-25.8N / 118.5-122.5E at zoom 10, cached under tools/basemap/cache/.
  2. Resample the web-mercator mosaic onto the same flat-earth km frame the
     backend uses (backend/sead/doctrine.py: origin 24.30N/121.12E,
     111.32 km per degree lat, east scaled by cos(origin lat)) so the basemap
     aligns with [north_km, east_km] telemetry by construction.
  3. Render a dark military style: depth-shaded sea, hypsometric land tinted by
     NW hillshade, coastline stroke, simplified-Chinese city labels.
  4. Emit frontend/public/basemaps/taiwan_terrain.png plus a metadata JSON at
     frontend/src/basemaps/taiwan_terrain.json consumed by src/basemapConfig.js.

DEM source attribution: Terrain Tiles, Mapzen (USGS/NASA SRTM & ETOPO1 et al.).
"""

from __future__ import annotations

import json
import math
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ── coverage & frame ─────────────────────────────────────────────────────────
ZOOM = 10
BOUND_NORTH_LAT, BOUND_SOUTH_LAT = 25.8, 22.5
BOUND_EAST_LON, BOUND_WEST_LON = 122.5, 118.5
M_PER_PX = 140.0

ORIGIN_LAT_DEG = 24.30
ORIGIN_LON_DEG = 121.12
KM_PER_DEG_LAT = 111.32
COS_ORIGIN = math.cos(math.radians(ORIGIN_LAT_DEG))

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
FRONTEND_DIR = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "frontend"))

# ── mercator helpers ─────────────────────────────────────────────────────────


def lat_to_merc_y(lat_deg):
    """Web-mercator y fraction; vectorized so numpy grids can pass through."""
    lat = np.radians(np.clip(lat_deg, -85.05112878, 85.05112878))
    return (1.0 - np.log(np.tan(lat) + 1.0 / np.cos(lat)) / np.pi) / 2.0


def global_pixel(lon_deg: float, lat_deg: float) -> tuple[float, float]:
    x = (lon_deg + 180.0) / 360.0 * (1 << ZOOM) * 256.0
    y = lat_to_merc_y(lat_deg) * (1 << ZOOM) * 256.0
    return x, y


# ── flat-earth frame (must mirror doctrine.py to_display/from_display) ───────


def latlon_to_km(lat_deg: float, lon_deg: float) -> tuple[float, float]:
    north_km = (lat_deg - ORIGIN_LAT_DEG) * KM_PER_DEG_LAT
    east_km = (lon_deg - ORIGIN_LON_DEG) * KM_PER_DEG_LAT * COS_ORIGIN
    return north_km, east_km


def km_to_latlon(north_km: float, east_km: float) -> tuple[float, float]:
    lat = ORIGIN_LAT_DEG + north_km / KM_PER_DEG_LAT
    lon = ORIGIN_LON_DEG + east_km / (KM_PER_DEG_LAT * COS_ORIGIN)
    return lat, lon


# ── tile download ────────────────────────────────────────────────────────────


def tile_xy_range() -> tuple[int, int, int, int]:
    x0, y0 = global_pixel(BOUND_WEST_LON, BOUND_NORTH_LAT)
    x1, y1 = global_pixel(BOUND_EAST_LON, BOUND_SOUTH_LAT)
    tx0, ty0 = int(x0 // 256), int(y0 // 256)
    tx1, ty1 = int(x1 // 256), int(y1 // 256)
    return tx0, tx1, ty0, ty1


def fetch_tile(tx: int, ty: int) -> tuple[int, int, np.ndarray]:
    path = os.path.join(CACHE_DIR, str(ZOOM), f"{tx}_{ty}.png")
    if os.path.exists(path):
        with Image.open(path) as img:
            return tx, ty, np.asarray(img, dtype=np.float32)
    request = urllib.request.Request(TILE_URL.format(z=ZOOM, x=tx, y=ty),
                                     headers={"User-Agent": "aeroweaver-basemap-gen/1.0"})
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = response.read()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(payload)
            import io
            with Image.open(io.BytesIO(payload)) as img:
                return tx, ty, np.asarray(img, dtype=np.float32)
        except Exception as exc:  # noqa: BLE001 - retry any network hiccup
            last_error = exc
    raise RuntimeError(f"tile {ZOOM}/{tx}/{ty} failed after retries: {last_error}")


def build_mosaic() -> np.ndarray:
    tx0, tx1, ty0, ty1 = tile_xy_range()
    cols, rows = tx1 - tx0 + 1, ty1 - ty0 + 1
    print(f"tiles z{ZOOM}: x {tx0}..{tx1} ({cols}), y {ty0}..{ty1} ({rows}) = {cols * rows}")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda t: fetch_tile(*t),
                                [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]))
    mosaic = np.empty((rows * 256, cols * 256), dtype=np.float32)
    for tx, ty, tile in results:
        mosaic[(ty - ty0) * 256:(ty - ty0 + 1) * 256,
               (tx - tx0) * 256:(tx - tx0 + 1) * 256] = tile[:, :, 0] * 256.0 + tile[:, :, 1] + tile[:, :, 2] / 256.0 - 32768.0
    mosaic = np.maximum(mosaic, -12000.0)  # terrarium nodata floor guard
    return mosaic, tx0, ty0


# ── resample onto the flat-earth km grid ─────────────────────────────────────


def resample(mosaic: np.ndarray, tx0: int, ty0: int) -> np.ndarray:
    north_top, _ = latlon_to_km(BOUND_NORTH_LAT, BOUND_WEST_LON)
    north_bottom, east_left = latlon_to_km(BOUND_SOUTH_LAT, BOUND_WEST_LON)
    _, east_right = latlon_to_km(BOUND_NORTH_LAT, BOUND_EAST_LON)
    width = int(round((east_right - east_left) * 1000.0 / M_PER_PX))
    height = int(round((north_top - north_bottom) * 1000.0 / M_PER_PX))
    print(f"flat-earth extent: east {east_left:.1f}..{east_right:.1f} km, north {north_bottom:.1f}..{north_top:.1f} km")
    print(f"output {width} x {height} px @ {M_PER_PX:.0f} m/px")

    # Output pixel centers -> km -> geodetic -> global mercator px.
    east_px = np.arange(width, dtype=np.float64) + 0.5
    north_px = np.arange(height, dtype=np.float64) + 0.5
    east_km = east_left + east_px * M_PER_PX / 1000.0
    north_km = north_top - north_px * M_PER_PX / 1000.0
    lon_grid = ORIGIN_LON_DEG + east_km / (KM_PER_DEG_LAT * COS_ORIGIN)
    lat_grid = ORIGIN_LAT_DEG + north_km / KM_PER_DEG_LAT
    gx, gy = np.meshgrid(lon_grid, lat_grid)
    gx, gy = global_pixel(gx, gy)

    mx = gx - tx0 * 256.0
    my = gy - ty0 * 256.0
    mx = np.clip(mx, 0.0, mosaic.shape[1] - 2)
    my = np.clip(my, 0.0, mosaic.shape[0] - 2)
    fx, fy = np.floor(mx).astype(np.int32), np.floor(my).astype(np.int32)
    wx, wy = mx - fx, my - fy
    elev = (mosaic[fy, fx] * (1 - wx) * (1 - wy) + mosaic[fy, fx + 1] * wx * (1 - wy)
            + mosaic[fy + 1, fx] * (1 - wx) * wy + mosaic[fy + 1, fx + 1] * wx * wy)
    return elev.astype(np.float32)


# ── rendering ────────────────────────────────────────────────────────────────

LAND_ELEV_STOPS = [0.0, 100.0, 500.0, 1000.0, 2000.0, 3500.0]
LAND_RAMP = np.array([
    [26, 40, 34],   # coastal plain - dark green-gray
    [30, 47, 34],   # lowland green
    [44, 55, 39],   # olive foothills
    [58, 59, 43],   # mid-slope brown-olive
    [73, 65, 49],   # high belt
    [95, 84, 64],   # peaks - pale tan
], dtype=np.float32)

WATER_SHALLOW = np.array([22, 52, 78], dtype=np.float32)
WATER_DEEP = np.array([5, 15, 30], dtype=np.float32)
COAST_COLOR = np.array([80, 124, 156], dtype=np.float32)
DOT_COLOR = (200, 216, 232)
LABEL_FILL = (216, 228, 240)
LABEL_STROKE = (8, 14, 22)

CITIES = [
    ("台北", 25.0330, 121.5654), ("桃园", 24.9936, 121.3010),
    ("新竹", 24.8138, 120.9675), ("苗栗", 24.5602, 120.8213),
    ("台中", 24.1632, 120.6636), ("南投", 23.9097, 120.6837),
    ("嘉义", 23.4800, 120.4491), ("台南", 22.9987, 120.2120),
    ("高雄", 22.6273, 120.3014), ("屏东", 22.6688, 120.4864),
    ("宜兰", 24.7570, 121.7527), ("花莲", 23.9910, 121.6036),
    ("台东", 22.7583, 121.1444), ("基隆", 25.1276, 121.7394),
    ("马公", 23.5657, 119.6151),
]


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for path in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def render(elev: np.ndarray) -> Image.Image:
    height, width = elev.shape
    land = elev > 0.0

    # Smooth elevation a touch to tame SRTM speckle before shading.
    smoothed = elev.copy()
    for _ in range(2):
        padded = np.pad(smoothed, 1, mode="edge")
        smoothed = (padded[:-2, 1:-1] + padded[2:, 1:-1] + padded[1:-1, :-2] + padded[1:-1, 2:] + smoothed) / 5.0

    # Hypsometric tint.
    t = np.clip((elev - LAND_ELEV_STOPS[0]) / (LAND_ELEV_STOPS[-1] - LAND_ELEV_STOPS[0]), 0.0, 1.0)
    stops = np.asarray(LAND_ELEV_STOPS, dtype=np.float32)
    land_rgb = np.empty((height, width, 3), dtype=np.float32)
    for ch in range(3):
        land_rgb[..., ch] = np.interp(elev, stops, LAND_RAMP[:, ch])

    # NW hillshade (azimuth 315deg, altitude 45deg), screen row 0 = north.
    dz_dnorth, dz_deast = np.gradient(smoothed, M_PER_PX)
    norm = np.sqrt(1.0 + dz_deast ** 2 + dz_dnorth ** 2)
    light = (-0.5, 0.5, 0.70710678)  # (east, north, up)
    shade = np.clip((-dz_deast * light[0] - dz_dnorth * light[1] + light[2]) / norm, 0.0, 1.0)
    brightness = 0.30 + 0.72 * shade ** 1.15
    land_rgb *= brightness[..., None]

    # Depth-shaded sea.
    depth = np.clip(-elev, 0.0, None)
    td = np.clip(depth / 2500.0, 0.0, 1.0) ** 0.7
    water_rgb = WATER_SHALLOW[None, None, :] * (1 - td[..., None]) + WATER_DEEP[None, None, :] * td[..., None]
    rng = np.random.default_rng(7)
    water_rgb += rng.uniform(-1.5, 1.5, size=(height, width, 1)).astype(np.float32)

    rgb = np.where(land[..., None], land_rgb, water_rgb)

    # Coastline stroke: land/water boundary, widened to 2px.
    edge = np.zeros_like(land)
    edge[1:, :] |= land[1:, :] != land[:-1, :]
    edge[:-1, :] |= land[1:, :] != land[:-1, :]
    edge[:, 1:] |= land[:, 1:] != land[:, :-1]
    edge[:, :-1] |= land[:, 1:] != land[:, :-1]
    coast = COAST_COLOR[None, None, :] / 255.0
    rgb = np.where(edge[..., None], rgb / 255.0 * 0.3 + coast * 0.7, rgb / 255.0)
    rgb = np.clip(rgb * 255.0, 0, 255).astype(np.uint8)

    image = Image.fromarray(rgb, mode="RGB")
    draw = ImageDraw.Draw(image)
    font = load_font(30)
    km_top, km_left = latlon_to_km(BOUND_NORTH_LAT, BOUND_WEST_LON)
    for name, lat, lon in CITIES:
        north_km, east_km = latlon_to_km(lat, lon)
        px = (east_km - km_left) * 1000.0 / M_PER_PX
        py = (km_top - north_km) * 1000.0 / M_PER_PX
        if not (0 <= px < width and 0 <= py < height):
            continue
        draw.ellipse((px - 4, py - 4, px + 4, py + 4), fill=DOT_COLOR)
        draw.text((px + 10, py - 18), name, font=font, fill=LABEL_FILL,
                  stroke_width=4, stroke_fill=LABEL_STROKE)
    return image


# ── main ─────────────────────────────────────────────────────────────────────


def main() -> int:
    mosaic, tx0, ty0 = build_mosaic()
    elev = resample(mosaic, tx0, ty0)
    image = render(elev)

    public_dir = os.path.join(FRONTEND_DIR, "public", "basemaps")
    src_dir = os.path.join(FRONTEND_DIR, "src", "basemaps")
    os.makedirs(public_dir, exist_ok=True)
    os.makedirs(src_dir, exist_ok=True)
    png_path = os.path.join(public_dir, "taiwan_terrain.png")
    image.save(png_path, optimize=True)

    north_top, east_left = latlon_to_km(BOUND_NORTH_LAT, BOUND_WEST_LON)
    north_bottom, east_right = latlon_to_km(BOUND_SOUTH_LAT, BOUND_EAST_LON)
    meta = {
        "id": "taiwan_terrain",
        "name": "台湾地区 · 暗色地形",
        "nameEn": "Taiwan Terrain (dark)",
        "imageUrl": "/basemaps/taiwan_terrain.png",
        "origin": {"lat": ORIGIN_LAT_DEG, "lon": ORIGIN_LON_DEG},
        "kmPerDegLat": KM_PER_DEG_LAT,
        "bounds": {
            "northLat": BOUND_NORTH_LAT, "southLat": BOUND_SOUTH_LAT,
            "westLon": BOUND_WEST_LON, "eastLon": BOUND_EAST_LON,
        },
        "extentKm": {"north": north_top, "south": north_bottom, "west": east_left, "east": east_right},
        "mPerPx": M_PER_PX,
        "widthPx": image.width,
        "heightPx": image.height,
        "attribution": "DEM: USGS/NASA SRTM & ETOPO1 via Mapzen Terrain Tiles (AWS Open Data)",
    }
    json_path = os.path.join(src_dir, "taiwan_terrain.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)

    size_mb = os.path.getsize(png_path) / 1024.0 / 1024.0
    print(f"saved {png_path} ({image.width}x{image.height}, {size_mb:.1f} MB)")
    print(f"saved {json_path}")
    print(meta["attribution"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
