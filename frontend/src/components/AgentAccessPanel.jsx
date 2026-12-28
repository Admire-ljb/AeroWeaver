import { useCallback, useEffect, useRef, useState } from 'react'
import EntityTraceCard from './EntityTraceCard'
import { applyQueryResponse, upsertPendingQuery } from '../a03/receiptStore'
import './a03Panels.css'

const ACTION_LABELS = {
  WAYPOINT: '航路控制',
  ROUTE_PLAN: '航路规划',
  CLEARANCE_QUERY: '红方雷达毁伤与清场条件',
  CLEARANCE: '清场指令',
  RTB: '返航指令',
}

const STATUS_LABELS = {
  PENDING: '等待答复',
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

const REASON_LABELS = {
  temporary_route_applied: '航路控制指令已下发并由飞控接管生效',
  accepted_for_p6dof_autopilot: '航路控制指令已被 P6DOF 飞控接管生效',
  command_received_by_plugin: '指令已送达 AFSIM 插件并受理',
  upstream_query_timeout_5000ms: '等待外部智能体清场条件评估超时（超过 5 秒无响应）',
  simulated_query_timeout: '查询超时：未在规定时间内收到外部智能体答复',
}

const AGENT_STATUS_LABELS = {
  READY: '已就绪',
  ONLINE: '在线',
  BUSY: '执行中',
  OFFLINE: '离线',
}

const CAPABILITY_LABELS = {
  query_entity_state: '态势查询',
  query_request_receipt: '回执核验',
  sim_get_status: '运行状态',
  commander_issue_order: '清场指令',
}

function formatQueryTaskLabel(opt) {
  if (opt?.action === 'CLEARANCE_QUERY') {
    return '核查红方雷达毁伤与清场条件'
  }
  const eid = String(opt?.entity_id || '系统').replace('_', '-')
  const act = ACTION_LABELS[opt?.action] || opt?.action || '控制请求'
  const simSuffix = opt?.effective_sim_time_s != null ? `（T=${opt.effective_sim_time_s}s）` : ''
  return `核查 ${eid} ${act}回执${simSuffix}`
}

function formatReasonText(reason, message) {
  const key = String(reason || '').trim()
  if (key && REASON_LABELS[key]) return REASON_LABELS[key]
  return message || key || ''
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
 * - 两步操作流：选目标外部智能体 + 选试验查询事项 → 提交后下方实时呈现中文回执进度单；
 * - 高级检索（按请求号精确检索、含底层续租心跳）与 A03 验收自测默认折叠收起。
 */
export default function AgentAccessPanel({ apiBase = '', worldState = null, uavs = [] }) {
  const [manifest, setManifest] = useState(null)
  const [selectedAgentId, setSelectedAgentId] = useState('')
  const [requestId, setRequestId] = useState('a168a3d3-7d3a-420f-880c-4ce3e3a995b7')
  const [includeHeartbeat, setIncludeHeartbeat] = useState(false)
  const [useUnauthorized, setUseUnauthorized] = useState(false)
  const [showSelfTest, setShowSelfTest] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [rows, setRows] = useState([])
  const seqRef = useRef(0)
  const autoLoadedRef = useRef(false)

  const loadManifest = useCallback(async () => {
    try {
      const resp = await fetch(`${apiBase}/api/a03/manifest`)
      const data = await resp.json()
      setManifest(data)
      if (data?.external_agents?.length) {
        setSelectedAgentId(data.external_agents[0].agent_id)
      }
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

  const agents = manifest?.external_agents || []
  const activeAgent = agents.find((a) => a.agent_id === selectedAgentId) || agents[0]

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
      label: label || `精确核查回执 ${shortRequestId(rid)}`,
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

  // 初次进入页面自动拉取近期回执进度单，展示正常生效与超时两类典型场景
  useEffect(() => {
    if (!manifest?.receipt_options?.length || autoLoadedRef.current) return
    autoLoadedRef.current = true
    const defaultAgentName = manifest?.external_agents?.[0]?.name || '重型战斗机'
    manifest.receipt_options.forEach((opt) => {
      runReceiptQuery({
        rid: opt.request_id,
        label: `${defaultAgentName} · ${formatQueryTaskLabel(opt)}`,
        manifestOverride: manifest,
      })
    })
  }, [manifest, runReceiptQuery])

  // A03 自测 1：连续发两条查询，第 1 条慢(600ms)、第 2 条快(50ms)，逆序返回但不串位
  const triggerOutOfOrderTest = () => {
    runReceiptQuery({
      rid: 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7',
      label: '逆序自测 #1（先发慢返 600ms）',
      delayMs: 600,
    })
    runReceiptQuery({
      rid: 'req-timeout-demo',
      label: '逆序自测 #2（后发快返 50ms）',
      delayMs: 50,
    })
  }

  // A03 自测 2：连续注入两条同一回执，验证重复回执只显示一次
  const triggerDuplicateTest = () => {
    const rid = 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7'
    runReceiptQuery({ rid, label: '重复回执自测 A' })
    setTimeout(() => runReceiptQuery({ rid, label: '重复回执自测 B（应去重）' }), 120)
  }

  // A03 自测 3：超时注入
  const triggerTimeoutTest = () => {
    runReceiptQuery({
      rid: 'req-timeout-injected',
      label: '超时回执自测',
      simulateTimeout: true,
    })
  }

  // A04 自测 4：无权 Token 拦截
  const triggerUnauthorizedTest = () => {
    runReceiptQuery({
      rid: 'a168a3d3-7d3a-420f-880c-4ce3e3a995b7',
      label: '无权访问拦截自测',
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

  const handleSubmitQuery = () => {
    const matched = receiptOptions.find((o) => o.request_id === requestId)
    const agentPrefix = activeAgent?.name ? `${activeAgent.name} · ` : ''
    const taskLabel = matched ? formatQueryTaskLabel(matched) : `精确核查回执 ${shortRequestId(requestId)}`
    runReceiptQuery({
      rid: requestId,
      label: `${agentPrefix}${taskLabel}`,
    })
  }

  return (
    <div className="a03-root">
      {/* 1. 实体版本溯源、图像、缺帧可见、回放与容器链接 */}
      <EntityTraceCard apiBase={apiBase} manifest={manifest} worldState={worldState} uavs={uavs} />

      {/* 2. 从运行清单加载外部 MCP 智能体服务 */}
      <div className="a03-card">
        <div className="a03-hdr">
          <strong>外部智能体服务清单（MCP / A04）</strong>
          <span className="a03-sub">
            数据源：{
              manifest?.source_mode === 'a04_raw_root' ? 'A04 真实运行包'
                : manifest?.source_mode === 'a04_fixture' ? 'A04 离线夹具'
                  : manifest?.source_mode === 'offline_fixture' ? '离线样包'
                    : (manifest?.source_mode || '加载中')
            }
          </span>
        </div>
        {agents.map((agent) => {
          const capLabels = (agent.capabilities || []).map((c) => CAPABILITY_LABELS[c] || c)
          const stLabel = AGENT_STATUS_LABELS[agent.status] || agent.status || '已就绪'
          return (
            <div
              key={agent.agent_id}
              className="a03-receipt-item"
              title={`接入端点：${agent.endpoint || '/mcp'}（${agent.protocol || 'MCP'}）`}
            >
              <div className="a03-hdr">
                <span><b>{agent.name}</b></span>
                <span className="a03-badge ok">{stLabel}</span>
              </div>
              <div className="a03-sub">
                已授权能力：{capLabels.join(' · ') || '基础只读查询'}
              </div>
            </div>
          )
        })}
      </div>

      {/* 3. 外部智能体查询与指令回执（操作员两步流 + 中文进度单） */}
      <div className="a03-card">
        <div className="a03-hdr">
          <div>
            <strong>外部智能体查询与指令回执</strong>
            <div className="a03-sub" style={{ marginTop: 2 }}>
              仅追踪外部智能体 / 操作员主动发起的试验查询与关键回执（不重复刷屏底层飞控日志）
            </div>
          </div>
          <div className="a03-row">
            <button
              type="button"
              className="a03-btn"
              onClick={() => setShowAdvanced((prev) => !prev)}
            >
              {showAdvanced ? '▾ 收起高级' : '▸ 高级检索'}
            </button>
            <button
              type="button"
              className={`a03-btn ${showSelfTest ? 'purple' : ''}`}
              onClick={() => setShowSelfTest((prev) => !prev)}
            >
              {showSelfTest ? '▾ 收起自测' : '▸ A03 验收自测'}
            </button>
            <button type="button" className="a03-btn" onClick={() => setRows([])}>清空</button>
          </div>
        </div>

        <div className="a03-row">
          <select
            className="a03-select"
            style={{ minWidth: 130 }}
            value={selectedAgentId}
            onChange={(e) => setSelectedAgentId(e.target.value)}
            title="选择要查询的外部智能体"
          >
            {agents.map((agent) => (
              <option key={agent.agent_id} value={agent.agent_id}>
                {agent.name}
              </option>
            ))}
          </select>
          <select
            className="a03-select"
            style={{ flex: 1, minWidth: 180 }}
            value={receiptOptions.some((o) => o.request_id === requestId) ? requestId : ''}
            onChange={(e) => e.target.value && setRequestId(e.target.value)}
          >
            <option value="" disabled>选择要核查的试验查询或指令事项…</option>
            {receiptOptions.map((opt) => (
              <option key={opt.request_id} value={opt.request_id}>
                {formatQueryTaskLabel(opt)}
              </option>
            ))}
          </select>
          <button type="button" className="a03-btn primary" onClick={handleSubmitQuery}>
            提交查询
          </button>
        </div>

        {showAdvanced && (
          <div className="a03-row">
            <input
              className="a03-input"
              style={{ flex: 1, minWidth: 180 }}
              value={requestId}
              onChange={(e) => setRequestId(e.target.value)}
              placeholder="按完整请求号（request_id / command_id）精确检索"
            />
            <label className="a03-sub" style={{ display: 'flex', alignItems: 'center', gap: 5, whiteSpace: 'nowrap' }}>
              <input
                type="checkbox"
                checked={includeHeartbeat}
                onChange={(e) => setIncludeHeartbeat(e.target.checked)}
              />
              含底层续租心跳
            </label>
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
            const answerText = formatReasonText(row.reason, row.message)
            const progressText = Array.isArray(row.history) && row.history.length > 0
              ? row.history.map((h) => `${STATUS_LABELS[h.status] || h.status} (${h.sim_time_s}s)`).join(' → ')
              : ''
            return (
              <div key={row.clientQueryId} className="a03-receipt-item a03-receipt-hoverable">
                <div className="a03-hdr">
                  <span><b>{row.label}</b></span>
                  <div className="a03-row" style={{ gap: 6 }}>
                    <span className="a03-trace-hint">溯源 ⓘ</span>
                    <span className={`a03-badge ${badgeTone(row.code, row.status)}`}>
                      {stText}
                    </span>
                  </div>
                </div>
                {(answerText || progressText) && (
                  <div className="a03-sub" style={{ color: '#e2e8f0' }}>
                    {answerText ? `答复：${answerText}` : ''}
                    {answerText && progressText ? ' ｜ ' : ''}
                    {progressText ? `进度：${progressText}` : ''}
                  </div>
                )}
                <div className="a03-trace-popover" role="tooltip">
                  <div><span>run_id</span><code>{row.run_id || '--'}</code></div>
                  <div><span>数据来源</span><code>{row.source_ref?.file ? `${row.source_ref.file} · 第 ${row.source_ref.record_seq} 条` : '--'}</code></div>
                  <div><span>请求号</span><code>{row.request_id || '--'}</code></div>
                  {row.duplicateSuppressed ? (
                    <div><span>去重统计</span><code>已自动去重 {row.duplicateSuppressed} 次</code></div>
                  ) : null}
                </div>
              </div>
            )
          })}
          {!rows.length && (
            <div className="a03-sub">暂无查询记录，请在上方选择智能体与查询事项后点击「提交查询」。</div>
          )}
        </div>
      </div>
    </div>
  )
}
