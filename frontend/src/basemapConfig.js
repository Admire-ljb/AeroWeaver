// 任务区域底图（战术图页签）配置与地理换算。
// 常量必须与 backend/sead/doctrine.py 的 ORIGIN_LAT_DEG / ORIGIN_LON_DEG /
// _KM_PER_DEG_LAT 保持一致——那里是场景原点的唯一定义点，更换任务区域时需同步。
import taiwanTerrainMeta from './basemaps/taiwan_terrain.json'

export const MAP_GEO_ORIGIN = { lat: 24.3, lon: 121.12 } // mirrors doctrine.py:18-19
export const KM_PER_DEG_LAT = 111.32 // mirrors doctrine.py:20
export const MAP_KM_PER_PERCENT = 2 // 与 App.jsx 的 MAP_WORLD_SCALE 同源：AFSIM 位置为 km，画面 0-100 百分比每点对应 2 km

// 经纬度 → WorldModel km 偏移（等价于 doctrine.py to_display 的平面近似）。
export function geoToWorldKm(lat, lon) {
  return {
    n: (lat - MAP_GEO_ORIGIN.lat) * KM_PER_DEG_LAT,
    e: (lon - MAP_GEO_ORIGIN.lon) * KM_PER_DEG_LAT * Math.cos((MAP_GEO_ORIGIN.lat * Math.PI) / 180),
  }
}

// 经纬度 → 0-100 画面百分比（与 App.jsx 的 worldToMapPercent 同一映射）。
export function geoToWorldPercent(lat, lon) {
  const { n, e } = geoToWorldKm(lat, lon)
  return { x: 50 + e / MAP_KM_PER_PERCENT, y: 50 - n / MAP_KM_PER_PERCENT }
}

export const BASEMAPS = [taiwanTerrainMeta].map((meta) => ({
  ...meta,
  imageUrl: meta.imageUrl.startsWith('/') ? meta.imageUrl : `/${meta.imageUrl}`,
}))

const ACTIVE_BASEMAP_ID = 'taiwan_terrain'
export const activeBasemap = BASEMAPS.find((meta) => meta.id === ACTIVE_BASEMAP_ID) || null

// 底图地理边界 → 画面百分比定位样式。放进 .map-world-base 后随平移缩放自动同步，
// 符号层与底图共用同一 worldToMapPercent 映射，天然对齐。
export function basemapPlacementStyle(meta) {
  const nw = geoToWorldPercent(meta.bounds.northLat, meta.bounds.westLon)
  const se = geoToWorldPercent(meta.bounds.southLat, meta.bounds.eastLon)
  return {
    left: `${Number(nw.x.toFixed(4))}%`,
    top: `${Number(nw.y.toFixed(4))}%`,
    width: `${Number((se.x - nw.x).toFixed(4))}%`,
    height: `${Number((se.y - nw.y).toFixed(4))}%`,
  }
}
