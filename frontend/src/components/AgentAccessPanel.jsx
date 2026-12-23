import { useCallback, useEffect, useRef, useState } from 'react'
import EntityTraceCard from './EntityTraceCard'
import { applyQueryResponse, upsertPendingQuery } from '../a03/receiptStore'
import './a03Panels.css'

const ACTION_LABELS = {
  WAYPOINT: '航点指令',
  ROUTE_PLAN: '航路计划',
  CLEARANCE_QUERY: '清场查询',
  CLEARANCE: '清场指令',
  RTB: '返航指令',
}

const STATUS_LABELS = {
  PENDING: '查询中',
  RECEIVED: '已受理',
  APPLIED: '已生效',
  LEASE_RENEWED: '续租心跳',
  LEASE_EXPIRED: '租约过期',
  TIMEOUT: '超时',
  UNAUTHORIZED: '无权访问',
  UNKNOWN_ENTITY: '未找到',
  EMPTY_RESULT: '空结果',
  FAILED: '失败',
}

function formatReceiptOption(opt) {
  const eid = String(opt?.entity_id || '系统').replace('_', '-')
  const act = ACTION_LABELS[opt?.action] || opt?.action || '控制请求'
  const st = STATUS_LABELS[opt?.status] || opt?.status || ''
  const sim = opt?.effective_sim_time_s != null ? ` · T=${opt.effective_sim_time_s}s` : ''
  return `${eid} · ${act}（${st}${sim}）`
}

function shortRequestId(rid) {
  const text = String(rid || '')
  return text.length > 18 ? `${text.slice(0, 8)}…${text.slice(-4)}` : text
}

/**
 * AgentAccessPanel.jsx — A03 外部智能体接入与查询回执台（皮肤无关独立组件）。
 *
 * 命中 A03 验收项 2 + A04 四态验收：
 * - 从运行清单加载外部 MCP 智能体服务；
 * - 近期指令人话下拉选择 + 可选手动输入 request_id 精确查询；
 * - 内置逆序答复防串位、重复回执去重、超时/无权自测注入（默认收起）。
 */
export default function AgentAccessPanel({ apiBase = '' }) {
  const [manifest, setManifest] = useState(null)
  const [requestId, setRequestId] = useState('a168a3d3-7d3a-420f-880c-4ce3e3a995b7')
  const [includeHeartbeat, setIncludeHeartbeat] = useState(false)
  const [useUnauthorized, setUseUnauthorized] = useState(false)
  const [showSelfTest, setShowSelfTest] = useState(false)
  const [showManualInput, setShowManualInput] = useState(false)
  const [rows, setRows] = useState([])
  const seqRef = useRef(0)
  const autoLoadedRef = useRef(false)

  const loadManifest = useCallback(async () => {
    try {
      const resp = await fetch(`${apiBase}/api/a03/manifest`)
      const data = await resp.json()
      setManifest(data)
      if (data?.receipt_ids?.length) {
        setRequestId(data.receipt_ids[0])
      }
    } catch {
      // Offline backend fallback kept silent until backend starts.
    }
  }, [apiBase])

  useEffect(() => {
    loadManifest()
  }, [loadManifest])

  const tokenToUse = useUnauthorized
    ? (manifest?.unauthorized_token || 'tok_unauthorized_demo')
    : (manifest?.default_token || 'tok_console_operator')

  const runReceiptQuery = useCallback(async ({
    rid,
    label,
    delayMs = 0,
    simulateTimeout = false,
    tokenOverride = null,
    manifestOverride = null,
  }) => {
    const activeManifest = manifestOverride || manifest
    seqRef.current += 1
    const clientQueryId = `q-${seqRef.current}`
    const runId = activeManifest?.run_id || ''
    const tok = tokenOverride ?? (
      useUnauthorized
        ? (activeManifest?.unauthorized_token || 'tok_unauthorized_demo')
        : (activeManifest?.default_token || 'tok_console_operator')
    )

    setRows((prev) => upsertPendingQuery(prev, {
      clientQueryId,
      label: label || `查回执 ${shortRequestId(rid)}`,
      run_id: runId,
      request_id: rid,
    }))

    try {
      const qs = new URLSearchParams({
        run_id: runId,
        request_id: rid,
        include_heartbeat: String(includeHeartbeat),
        token: tok,
        delay_ms: String(delayMs),
        simulate_timeout: String(simulateTimeout),
      })
      const resp = await fetch(`${apiBase}/api/a03/receipt?${qs.toString()}`)
      const data = await resp.json()
      setRows((prev) => applyQueryResponse(prev, clientQueryId, data))
    } catch (err) {
      setRows((prev) => applyQueryResponse(prev, clientQueryId, {
        ok: false,
        code: 'ERROR',
        status: 'FAILED',
        reason: String(err?.message || err),
      }))
    }
  }, [apiBase, includeHeartbeat, manifest, useUnauthorized])

  // 初次进入页面自动拉取近期回执列表，避免大块空白
  useEffect(() => {
    if (!manifest?.receipt_options?.length || autoLoadedRef.current) return
    autoLoadedRef.current = true
    manifest.receipt_options.forEach((opt) => {
      runReceiptQuery({
        rid: opt.request_id,
        label: formatReceiptOption(opt),
        manifestOverride: manifest,
      })
    })
  }, [manifest, runReceiptQuery])

  // A03 自测 1：连续发两条查询，第 1 条慢(600ms)、第 2 条快(50ms)，逆序返回但不串位
  const triggerOutOfOrderTest = () => {
    runReceiptQuery({
      rid: 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7',
      label: '查询 #1（先发慢返 600ms）',
      delayMs: 600,
    })
    runReceiptQuery({
      rid: 'req-timeout-demo',
      label: '查询 #2（后发快返 50ms）',
      delayMs: 50,
    })
  }

  // A03 自测 2：连续注入两条同一回执，验证重复回执只显示一次
  const triggerDuplicateTest = () => {
    const rid = 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7'
    runReceiptQuery({ rid, label: '重复注入 A' })
    setTimeout(() => runReceiptQuery({ rid, label: '重复注入 B（应去重）' }), 120)
  }

  // A03 自测 3：超时注入
  const triggerTimeoutTest = () => {
    runReceiptQuery({
      rid: 'req-timeout-injected',
      label: '超时回执注入',
      simulateTimeout: true,
    })
  }

  // A04 自测 4：无权 Token 拦截
  const triggerUnauthorizedTest = () => {
    runReceiptQuery({
      rid: 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7',
      label: '无权 Token 拦截测试',
      tokenOverride: manifest?.unauthorized_token || 'tok_unauthorized_demo',
    })
  }

  const badgeTone = (code, status) => {
    if (code === 'PENDING') return 'info'
    if (code === 'OK' && status === 'APPLIED') return 'ok'
    if (code === 'EMPTY_RESULT') return 'info'
    if (code === 'UNAUTHORIZED' || code === 'TIMEOUT' || status === 'TIMEOUT') return 'err'
    return 'warn'
  }

  const receiptOptions = manifest?.receipt_options || []

  const handleSelectOption = (rid) => {
    setRequestId(rid)
    const matched = receiptOptions.find((o) => o.request_id === rid)
    runReceiptQuery({
      rid,
      label: matched ? formatReceiptOption(matched) : `查回执 ${shortRequestId(rid)}`,
    })
  }

  return (
    <div className="a03-root">
      {/* 1. 实体版本溯源、图像、缺帧可见、回放与容器链接 */}
      <EntityTraceCard apiBase={apiBase} manifest={manifest} />

      {/* 2. 从运行清单加载外部 MCP 智能体服务 */}
      <div className="a03-card">
        <div className="a03-hdr">
          <strong>外部智能体服务清单（MCP / A04）</strong>
          <span className="a03-sub">
            数据源：{manifest?.source_mode === 'offline_fixture' ? '离线样包' : (manifest?.source_mode || '加载中')}
          </span>
        </div>
        {(manifest?.external_agents || []).map((agent) => (
          <div key={agent.agent_id} className="a03-receipt-item">
            <div className="a03-hdr">
              <span><b>{agent.name}</b></span>
              <span className="a03-badge ok">{agent.status}</span>
            </div>
            <div className="a03-sub">
              端点：{agent.endpoint}（{agent.protocol}）｜ 工具：{(agent.capabilities || []).join(', ')}
            </div>
          </div>
        ))}
      </div>

      {/* 3. 操作员请求回执查询与 A03 自测验证台 */}
      <div className="a03-card">
        <div className="a03-hdr">
          <strong>智能体指令回执追踪</strong>
          <div className="a03-row">
            <button
              type="button"
              className={`a03-btn ${showSelfTest ? 'purple' : ''}`}
              onClick={() => setShowSelfTest((prev) => !prev)}
            >
              {showSelfTest ? '▾ 收起 A03 验收自测' : '▸ A03 验收自测'}
            </button>
            <button type="button" className="a03-btn" onClick={() => setRows([])}>清空列表</button>
          </div>
        </div>

        <div className="a03-row">
          <select
            className="a03-select"
            style={{ flex: 1, minWidth: 200 }}
            value={receiptOptions.some((o) => o.request_id === requestId) ? requestId : ''}
            onChange={(e) => e.target.value && handleSelectOption(e.target.value)}
          >
            <option value="" disabled>选择本轮指令查看回执…</option>
            {receiptOptions.map((opt) => (
              <option key={opt.request_id} value={opt.request_id}>
                {formatReceiptOption(opt)}
              </option>
            ))}
          </select>
          <label className="a03-sub" style={{ display: 'flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap' }}>
            <input
              type="checkbox"
              checked={includeHeartbeat}
              onChange={(e) => setIncludeHeartbeat(e.target.checked)}
            />
            含心跳
          </label>
          <button
            type="button"
            className="a03-btn"
            onClick={() => {
              const matched = receiptOptions.find((o) => o.request_id === requestId)
              runReceiptQuery({
                rid: requestId,
                label: matched ? formatReceiptOption(matched) : `精确查询 ${shortRequestId(requestId)}`,
              })
            }}
          >
            查回执
          </button>
          <button
            type="button"
            className="a03-btn"
            onClick={() => setShowManualInput((prev) => !prev)}
            title="按完整 request_id / command_id 精确检索"
          >
            {showManualInput ? '收起精确检索' : '按请求号检索'}
          </button>
        </div>

        {showManualInput && (
          <div className="a03-row">
            <input
              className="a03-input"
              style={{ flex: 1, minWidth: 180 }}
              value={requestId}
              onChange={(e) => setRequestId(e.target.value)}
              placeholder="粘贴完整 request_id / command_id 进行精确检索"
            />
          </div>
        )}

        {showSelfTest && (
          <div
            className="a03-row"
            style={{
              background: 'rgba(167, 139, 250, 0.08)',
              border: '1px dashed rgba(167, 139, 250, 0.4)',
              borderRadius: 6,
              padding: '7px 10px',
            }}
          >
            <span className="a03-sub" style={{ color: '#ddd6fe' }}>自测注入：</span>
            <button type="button" className="a03-btn purple" onClick={triggerOutOfOrderTest}>
              模拟逆序答复
            </button>
            <button type="button" className="a03-btn warn" onClick={triggerDuplicateTest}>
              模拟重复回执
            </button>
            <button type="button" className="a03-btn warn" onClick={triggerTimeoutTest}>
              模拟超时
            </button>
            <button type="button" className="a03-btn warn" onClick={triggerUnauthorizedTest}>
              无权拦截
            </button>
            <label className="a03-sub" style={{ display: 'flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap' }}>
              <input
                type="checkbox"
                checked={useUnauthorized}
                onChange={(e) => setUseUnauthorized(e.target.checked)}
              />
              全局无权Token
            </label>
          </div>
        )}

        <div className="a03-receipt-list">
          {rows.map((row) => {
            const stText = STATUS_LABELS[row.status] || STATUS_LABELS[row.code] || row.status || row.code
            return (
              <div key={row.clientQueryId} className="a03-receipt-item">
                <div className="a03-hdr">
                  <span title={row.request_id || ''}>
                    <b>{row.label}</b>
                    {row.request_id ? <span className="a03-sub" style={{ marginLeft: 8 }}>({shortRequestId(row.request_id)})</span> : null}
                  </span>
                  <span className={`a03-badge ${badgeTone(row.code, row.status)}`}>
                    {stText}
                  </span>
                </div>
                <div className="a03-sub">
                  run_id: {row.run_id || '--'}
                  {row.effective_sim_time_s != null ? ` ｜ 生效 T=${row.effective_sim_time_s}s` : ''}
                  {row.source_ref?.file ? ` ｜ 来源 ${row.source_ref.file} · 第 ${row.source_ref.record_seq} 条` : ''}
                  {row.duplicateSuppressed ? ` ｜ 已去重折叠 ${row.duplicateSuppressed} 次` : ''}
                </div>
                {(row.reason || row.message) && (
                  <div className="a03-sub" style={{ color: '#cbd5e1' }}>
                    说明：{row.reason || row.message}
                    {Array.isArray(row.history) && row.history.length > 0
                      ? ` ｜ 轨迹: ${row.history.map((h) => `${STATUS_LABELS[h.status] || h.status}@${h.sim_time_s}s`).join(' → ')}`
                      : ''}
                  </div>
                )}
              </div>
            )
          })}
          {!rows.length && (
            <div className="a03-sub">暂无回执记录，请在上方下拉选择指令或展开「A03 验收自测」体验。</div>
          )}
        </div>
      </div>
    </div>
  )
}
