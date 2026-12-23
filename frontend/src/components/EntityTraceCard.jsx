import { useCallback, useEffect, useState } from 'react'
import './a03Panels.css'

/**
 * EntityTraceCard.jsx — A03 实体状态 / 图像 / 缺帧 / 来源溯源卡（皮肤无关独立组件）。
 *
 * 命中 A03 验收项 1：
 * - 选择实体和仿真时刻/版本，展示状态、单位、图像及 source_ref；
 * - 缺帧时刻显式标红/橙告警，绝不静默填 0；
 * - 回放定位与容器管理页链接严格绑定当前 run_id。
 */
export default function EntityTraceCard({ apiBase = '', manifest = null, initialEntityId = 'UAV_7' }) {
  const entities = manifest?.entities || []
  const [entityId, setEntityId] = useState(initialEntityId || 'UAV_7')
  const [version, setVersion] = useState('v1')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [linkNotice, setLinkNotice] = useState(null)

  const activeEntity = entities.find((e) => e.entity_id === entityId) || entities[0]
  const versions = activeEntity?.versions || ['v1', 'v2', 't120_missing']
  const runId = manifest?.run_id || ''
  const token = manifest?.default_token || ''
  const displayEntityId = String(entityId || '').replace('_', '-')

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
    if (manifest?.run_id) {
      fetchEntityState(entityId, version)
    }
  }, [manifest, entityId, version, fetchEntityState])

  const data = result?.data || null
  const isMissing = data?.frame_status === 'MISSING_FRAME'
  const simTime = result?.sim_time_s ?? data?.sim_time_s ?? ''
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
          <strong>实体版本溯源与图像查验（A03 / A04）</strong>
          <div className="a03-sub">run_id: {runId || '--'}</div>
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

        <select
          className="a03-select"
          value={version}
          onChange={(e) => setVersion(e.target.value)}
        >
          {versions.map((v) => (
            <option key={v} value={v}>
              {v === 't120_missing' ? 'T=120.0s（缺帧测试）' : `版本 ${v}`}
            </option>
          ))}
        </select>

        <button
          type="button"
          className="a03-btn"
          onClick={() => fetchEntityState(entityId, version)}
          disabled={loading}
        >
          {loading ? '查询中...' : '刷新状态'}
        </button>

        {result?.code && (
          <span className={`a03-badge ${isMissing ? 'warn' : result.code === 'OK' ? 'ok' : 'err'}`}>
            {isMissing ? 'MISSING_FRAME' : result.code}
          </span>
        )}
      </div>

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

      {isMissing ? (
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
              <span>可追溯来源 (source_ref)</span>
              <b>{sourceRef?.file ? `${sourceRef.file}#${sourceRef.record_seq ?? '-'}` : '--'}</b>
            </div>
          </div>

          <div className="a03-sub">
            关联图像：{data.image_ref ? `${data.image_ref.channel} · ${data.image_ref.path}（${data.image_ref.caption}）` : '该时刻无图像帧'}
          </div>
        </>
      ) : (
        <div className="a03-sub">{result?.message || '请选择实体与版本发起查询'}</div>
      )}
    </div>
  )
}
