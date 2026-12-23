import { useCallback, useEffect, useRef, useState } from 'react'
import EntityTraceCard from './EntityTraceCard'
import { applyQueryResponse, upsertPendingQuery } from '../a03/receiptStore'
import './a03Panels.css'

/**
 * AgentAccessPanel.jsx — A03 外部智能体接入与查询回执台（皮肤无关独立组件）。
 *
 * 命中 A03 验收项 2 + A04 四态验收：
 * - 从运行清单加载外部 MCP 智能体服务；
 * - 按 run_id + request_id 查询回执（含心跳开关）；
 * - 内置逆序答复防串位、重复回执去重、超时/无权/空分组自测注入按钮。
 */
export default function AgentAccessPanel({ apiBase = '' }) {
  const [manifest, setManifest] = useState(null)
  const [requestId, setRequestId] = useState('a168a3d3-7d3a-420f-880c-4ce3e3a995b7')
  const [includeHeartbeat, setIncludeHeartbeat] = useState(false)
  const [useUnauthorized, setUseUnauthorized] = useState(false)
  const [showSelfTest, setShowSelfTest] = useState(false)
  const [rows, setRows] = useState([])
  const seqRef = useRef(0)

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
  }) => {
    seqRef.current += 1
    const clientQueryId = `q-${seqRef.current}`
    const runId = manifest?.run_id || ''
    const tok = tokenOverride ?? tokenToUse

    setRows((prev) => upsertPendingQuery(prev, {
      clientQueryId,
      label: label || `查回执 ${rid}`,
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
  }, [apiBase, includeHeartbeat, manifest, tokenToUse])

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
          <strong>智能体查询回执台（防逆序串位 · 重复去重）</strong>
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
          <input
            className="a03-input"
            style={{ flex: 1, minWidth: 160 }}
            value={requestId}
            onChange={(e) => setRequestId(e.target.value)}
            placeholder="输入 request_id / command_id"
          />
          <label className="a03-sub" style={{ display: 'flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap' }}>
            <input
              type="checkbox"
              checked={includeHeartbeat}
              onChange={(e) => setIncludeHeartbeat(e.target.checked)}
            />
            含心跳
          </label>
          <label className="a03-sub" style={{ display: 'flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap' }}>
            <input
              type="checkbox"
              checked={useUnauthorized}
              onChange={(e) => setUseUnauthorized(e.target.checked)}
            />
            无权Token
          </label>
          <button
            type="button"
            className="a03-btn"
            onClick={() => runReceiptQuery({ rid: requestId, label: `手动查回执` })}
          >
            查回执
          </button>
        </div>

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
          </div>
        )}

        <div className="a03-receipt-list">
          {rows.map((row) => (
            <div key={row.clientQueryId} className="a03-receipt-item">
              <div className="a03-hdr">
                <span>
                  <b>{row.label}</b> · <code>{row.request_id || '--'}</code>
                </span>
                <span className={`a03-badge ${badgeTone(row.code, row.status)}`}>
                  {row.code}{row.status && row.status !== row.code ? ` / ${row.status}` : ''}
                </span>
              </div>
              <div className="a03-sub">
                run_id: {row.run_id || '--'}
                {row.effective_sim_time_s != null ? ` ｜ 生效 T=${row.effective_sim_time_s}s` : ''}
                {row.source_ref?.file ? ` ｜ 来源 ${row.source_ref.file}#${row.source_ref.record_seq}` : ''}
                {row.duplicateSuppressed ? ` ｜ 已去重折叠 ${row.duplicateSuppressed} 次` : ''}
              </div>
              {(row.reason || row.message) && (
                <div className="a03-sub" style={{ color: '#cbd5e1' }}>
                  说明：{row.reason || row.message}
                  {Array.isArray(row.history) && row.history.length > 0
                    ? ` ｜ 轨迹: ${row.history.map((h) => `${h.status}@${h.sim_time_s}s`).join(' → ')}`
                    : ''}
                </div>
              )}
            </div>
          ))}
          {!rows.length && (
            <div className="a03-sub">点击「查回执」或上方 A03 自测按钮，验证逆序答复、重复去重与超时展示。</div>
          )}
        </div>
      </div>
    </div>
  )
}
