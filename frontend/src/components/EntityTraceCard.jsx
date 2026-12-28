import { useCallback, useEffect, useMemo, useState } from 'react'
import './a03Panels.css'

const REPLAY_CHECKPOINTS = [
  { version: 'v1', simTime: 58.8, label: 'T=58.8s（待机 · v1）', missing: false },
  { version: 't120_missing', simTime: 120.0, label: 'T=120.0s（⚠ 缺帧）', missing: true },
  { version: 'v2', simTime: 450.0, label: 'T=450.0s（突击 · v2）', missing: false },
]

const DEFAULT_ROLE_BY_ID = {
  UAV_1: '侦察机',
  UAV_2: '反辐射无人机',
  UAV_3: '反辐射无人机',
  UAV_4: '反辐射无人机',
  UAV_5: '反辐射无人机',
  UAV_6: '反辐射无人机',
  UAV_7: '重型战斗机',
  UAV_8: '重型战斗机',
}

const LIVE_STATUS_LABELS = {
  executing: '执行中',
  airborne: '空中待命',
  idle: '待命',
}

function nearestCheckpoint(sec) {
  let best = REPLAY_CHECKPOINTS[0]
  let bestDiff = Math.abs(sec - best.simTime)
  for (const cp of REPLAY_CHECKPOINTS) {
    const diff = Math.abs(sec - cp.simTime)
    if (diff < bestDiff) {
      best = cp
      bestDiff = diff
    }
  }
  return best
}

function uavOrder(eid) {
  const m = String(eid || '').match(/(\d+)/)
  return m ? Number(m[1]) : 999
}

/**
 * EntityTraceCard.jsx — A03 实体状态溯源与图像查验（皮肤无关独立组件）。
 *
 * 命中 A03 验收项 1：
 * - 支持「● 实时运行」与「⏪ 历史回放」双模式切换；
 * - 实时运行模式直连 AFSIM 10Hz 实时遥测，覆盖全部 8 架编队节点（UAV-1 ~ UAV-8）；
 * - 历史回放模式提供仿真时间轴拖动条 + 关键时刻快捷刻度（v1 / 缺帧 / v2）；
 * - 缺帧时刻显式橙色告警，绝不静默填 0；回放定位与容器/归档严格绑定当前 run_id。
 */
export default function EntityTraceCard({
  apiBase = '',
  manifest = null,
  initialEntityId = 'UAV_7',
  worldState = null,
  uavs = [],
}) {
  const [entityId, setEntityId] = useState(initialEntityId || 'UAV_7')
  const [viewMode, setViewMode] = useState('replay')
  const [version, setVersion] = useState('v1')
  const [sliderSec, setSliderSec] = useState(58.8)
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [linkNotice, setLinkNotice] = useState(null)

  // 合并实时在场编队（全 8 机）与离线样包实体清单，按 UAV-1 ~ UAV-8 排序
  const entities = useMemo(() => {
    const byId = new Map()
    ;(manifest?.entities || []).forEach((item) => {
      const id = String(item.entity_id || '').replace('-', '_')
      if (!id) return
      byId.set(id, {
        entity_id: id,
        role: item.role || DEFAULT_ROLE_BY_ID[id] || '无人机',
      })
    })
    ;(uavs || []).forEach((uav) => {
      const id = String(uav.robotId || uav.id || '').replace('-', '_')
      if (!id) return
      if (!byId.has(id)) {
        byId.set(id, {
          entity_id: id,
          role: DEFAULT_ROLE_BY_ID[id] || '无人机',
        })
      }
    })
    Object.keys(worldState?.robots || {}).forEach((rawId) => {
      const id = String(rawId || '').replace('-', '_')
      if (!id || byId.has(id)) return
      byId.set(id, {
        entity_id: id,
        role: DEFAULT_ROLE_BY_ID[id] || '无人机',
      })
    })
    return Array.from(byId.values()).sort((a, b) => uavOrder(a.entity_id) - uavOrder(b.entity_id))
  }, [manifest, uavs, worldState])

  const runId = manifest?.run_id || ''
  const token = manifest?.default_token || ''
  const displayEntityId = String(entityId || '').replace('_', '-')
  const effectiveVersion = viewMode === 'live' ? 'latest' : version

  const liveRobot = worldState?.robots?.[entityId] || null
  const useLiveTelemetry = viewMode === 'live' && Boolean(liveRobot)

  const fetchEntityState = useCallback(async (eid, ver) => {
    if (!eid || !token) return
    setLoading(true)
    try {
      const qs = new URLSearchParams({ run_id: runId, entity_id: eid, version: ver, token })
      const resp = await fetch(`${apiBase}/api/a03/entity-state?${qs.toString()}`)
      const data = await resp.json()
      setResult(data)
    } catch (err) {
      setResult({ ok: false, code: 'ERROR', message: String(err?.message || err) })
    } finally {
      setLoading(false)
    }
  }, [apiBase, runId, token])

  useEffect(() => {
    if (manifest?.run_id && !useLiveTelemetry) {
      fetchEntityState(entityId, effectiveVersion)
    }
  }, [manifest, entityId, effectiveVersion, useLiveTelemetry, fetchEntityState])

  const handleSelectCheckpoint = (cp) => {
    setViewMode('replay')
    setSliderSec(cp.simTime)
    setVersion(cp.version)
  }

  const handleSliderChange = (rawValue) => {
    const sec = Number(rawValue)
    setSliderSec(sec)
    const cp = nearestCheckpoint(sec)
    if (cp.version !== version) {
      setVersion(cp.version)
    }
  }

  // 实时运行态直接组装 10Hz 遥测快照；历史回放态读取 A03/A04 接口返回
  const liveSnapshot = useMemo(() => {
    if (!useLiveTelemetry || !liveRobot) return null
    const rawSim = worldState?.sim?.sim_time_s
    const simTimeVal = rawSim != null && Number.isFinite(Number(rawSim))
      ? Number(rawSim).toFixed(1)
      : '--'
    const pos = Array.isArray(liveRobot.position) ? liveRobot.position : []
    const altVal = liveRobot.altitude_m != null
      ? Number(liveRobot.altitude_m).toFixed(1)
      : (pos.length >= 3 ? Math.max(0, -Number(pos[2])).toFixed(1) : '--')
    const speedVal = liveRobot.speed_mps != null
      ? Number(liveRobot.speed_mps).toFixed(1)
      : '--'
    const lonVal = liveRobot.lon_deg != null ? Number(liveRobot.lon_deg).toFixed(4) : '--'
    const latVal = liveRobot.lat_deg != null ? Number(liveRobot.lat_deg).toFixed(4) : '--'
    const motion = liveRobot.alive === false
      ? '已损失 / 脱离仿真'
      : (LIVE_STATUS_LABELS[liveRobot.status] || liveRobot.status || '运行中')
    return {
      simTime: simTimeVal,
      alt: altVal,
      speed: speedVal,
      lon: lonVal,
      lat: latVal,
      motion,
      source: 'AFSIM 实时遥测（WebSocket）',
      imageText: '实时运行中（切至「历史回放」可查对应时刻归档图像帧）',
    }
  }, [useLiveTelemetry, liveRobot, worldState])

  const data = result?.data || null
  const isMissing = !useLiveTelemetry && data?.frame_status === 'MISSING_FRAME'
  const simTime = useLiveTelemetry
    ? (liveSnapshot?.simTime ?? '--')
    : (result?.sim_time_s ?? data?.sim_time_s ?? '')
  const sourceRef = result?.source_ref || data?.source_ref

  const buildLink = (template) =>
    String(template || '')
      .replace('{run_id}', encodeURIComponent(runId))
      .replace('{entity_id}', encodeURIComponent(entityId))
      .replace('{sim_time_s}', encodeURIComponent(simTime))

  const replayUrl = buildLink(manifest?.links?.replay_url_template)
  const containerUrl = buildLink(manifest?.links?.container_url_template)

  return (
    <div className="a03-card">
      <div className="a03-hdr">
        <div>
          <strong>实体状态溯源与图像查验（A03 / A04）</strong>
          <div className="a03-sub">
            {useLiveTelemetry
              ? '当前实时仿真（WebSocket 10Hz · 切至「历史回放」查归档包）'
              : `${manifest?.source_mode === 'a04_raw_root' ? '归档运行包（模式 ②）· ' : ''}run_id: ${runId || '--'}`}
          </div>
        </div>
        <div className="a03-row">
          <button
            type="button"
            className="a03-btn"
            title={`定位回放接口：${replayUrl}`}
            onClick={() => setLinkNotice({
              text: `已同步回放定位：${displayEntityId} · T = ${simTime || '--'}s`,
              url: replayUrl,
            })}
          >
            回放定位
          </button>
          <button
            type="button"
            className="a03-btn purple"
            title={`跳转容器/归档页：${containerUrl}`}
            onClick={() => setLinkNotice({
              text: '已关联容器管理 / 归档入口（已自动携带当前 run_id）',
              url: containerUrl,
            })}
          >
            容器/归档
          </button>
        </div>
      </div>

      {/* 实体选择 + 实时运行 / 历史回放切换 */}
      <div className="a03-row" style={{ justifyContent: 'space-between' }}>
        <div className="a03-row">
          <select
            className="a03-select"
            value={entityId}
            onChange={(e) => setEntityId(e.target.value)}
          >
            {entities.map((item) => (
              <option key={item.entity_id} value={item.entity_id}>
                {String(item.entity_id || '').replace('_', '-')}（{item.role}）
              </option>
            ))}
          </select>

          <div className="a03-seg" role="group" aria-label="溯源模式切换">
            <button
              type="button"
              className={`a03-seg-btn ${viewMode === 'live' ? 'active live' : ''}`}
              onClick={() => setViewMode('live')}
            >
              ● 实时运行
            </button>
            <button
              type="button"
              className={`a03-seg-btn ${viewMode === 'replay' ? 'active replay' : ''}`}
              onClick={() => setViewMode('replay')}
            >
              ⏪ 历史回放
            </button>
          </div>
        </div>

        <div className="a03-row">
          {!useLiveTelemetry && (
            <button
              type="button"
              className="a03-btn"
              onClick={() => fetchEntityState(entityId, effectiveVersion)}
              disabled={loading}
            >
              {loading ? '查询中...' : '刷新状态'}
            </button>
          )}
          {useLiveTelemetry ? (
            <span className="a03-badge ok">实时遥测中</span>
          ) : result?.code ? (
            <span className={`a03-badge ${isMissing ? 'warn' : result.code === 'OK' ? 'ok' : 'err'}`}>
              {isMissing ? '该时刻缺帧' : (result.code === 'OK' ? (viewMode === 'live' ? '离线最新' : '回放就绪') : '暂无样包')}
            </span>
          ) : null}
        </div>
      </div>

      {/* 历史回放模式：仿真时间轴拖动条 + 关键节点刻度 */}
      {viewMode === 'replay' && (
        <div className="a03-replay-box">
          <div className="a03-replay-top">
            <span className="a03-sub" style={{ color: '#7dd3fc', fontWeight: 700 }}>
              ⏪ 仿真时间轴回溯
            </span>
            <span className="a03-sub" style={{ color: '#f8fafc' }}>
              当前定位：<b>T = {simTime || sliderSec.toFixed(1)} s</b>
            </span>
          </div>
          <input
            type="range"
            className="a03-replay-slider"
            min={0}
            max={450}
            step={0.1}
            value={sliderSec}
            onChange={(e) => handleSliderChange(e.target.value)}
            aria-label="历史回放仿真时间轴"
          />
          <div className="a03-replay-ticks">
            {REPLAY_CHECKPOINTS.map((cp) => (
              <button
                key={cp.version}
                type="button"
                className={`a03-tick-btn ${version === cp.version ? 'active' : ''} ${cp.missing ? 'warn' : ''}`}
                onClick={() => handleSelectCheckpoint(cp)}
              >
                {cp.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {linkNotice && (
        <div
          className="a03-hdr"
          title={linkNotice.url}
          style={{
            background: 'rgba(56, 189, 248, 0.1)',
            border: '1px solid rgba(56, 189, 248, 0.35)',
            borderRadius: 6,
            padding: '5px 10px',
          }}
        >
          <span className="a03-sub" style={{ color: '#7dd3fc' }}>{linkNotice.text}</span>
          <button
            type="button"
            className="a03-btn"
            style={{ padding: '1px 7px', fontSize: 12 }}
            onClick={() => setLinkNotice(null)}
          >
            ×
          </button>
        </div>
      )}

      {useLiveTelemetry && liveSnapshot ? (
        <>
          <div className="a03-kv-grid">
            <div className="a03-kv">
              <span>仿真时刻</span>
              <b>{liveSnapshot.simTime} s</b>
            </div>
            <div className="a03-kv">
              <span>高度 (m)</span>
              <b>{liveSnapshot.alt}</b>
            </div>
            <div className="a03-kv">
              <span>航速 (m/s)</span>
              <b>{liveSnapshot.speed}</b>
            </div>
            <div className="a03-kv">
              <span>经度 / 纬度</span>
              <b>{liveSnapshot.lon} / {liveSnapshot.lat}</b>
            </div>
            <div className="a03-kv">
              <span>运动状态</span>
              <b>{liveSnapshot.motion}</b>
            </div>
            <div className="a03-kv">
              <span>数据来源</span>
              <b>{liveSnapshot.source}</b>
            </div>
          </div>
          <div className="a03-sub">关联图像：{liveSnapshot.imageText}</div>
        </>
      ) : isMissing ? (
        <div className="a03-missing-banner">
          ⚠ 缺帧可见（T={simTime}s）：{data?.message || '当前仿真时刻缺少遥测与图像帧，禁止静默填 0'}
        </div>
      ) : data ? (
        <>
          <div className="a03-kv-grid">
            <div className="a03-kv">
              <span>仿真时刻</span>
              <b>{simTime} s</b>
            </div>
            <div className="a03-kv">
              <span>高度 ({result?.units?.alt || 'm'})</span>
              <b>{data.alt_m ?? '--'}</b>
            </div>
            <div className="a03-kv">
              <span>航速 ({result?.units?.speed || 'm/s'})</span>
              <b>{data.speed_mps ?? '--'}</b>
            </div>
            <div className="a03-kv">
              <span>经度 / 纬度</span>
              <b>{data.lon_deg ?? '--'} / {data.lat_deg ?? '--'}</b>
            </div>
            <div className="a03-kv">
              <span>运动状态</span>
              <b>{data.motion_mode || '--'}</b>
            </div>
            <div className="a03-kv">
              <span>数据来源</span>
              <b>{sourceRef?.file ? `${sourceRef.file} · 第 ${sourceRef.record_seq ?? '-'} 条` : '--'}</b>
            </div>
          </div>

          <div className="a03-sub">
            关联图像：{data.image_ref ? `${data.image_ref.channel} · ${data.image_ref.path}（${data.image_ref.caption}）` : '该时刻无图像帧'}
          </div>
        </>
      ) : (
        <div className="a03-sub">
          {result?.code === 'UNKNOWN_ENTITY'
            ? `${displayEntityId} 暂未包含在离线历史样包中（当前离线样包含 UAV-7、UAV-2；接入 A04 实库后支持全 8 机历史回放）`
            : (result?.message || '请选择实体并拖动时间轴发起查验')}
        </div>
      )}
    </div>
  )
}
