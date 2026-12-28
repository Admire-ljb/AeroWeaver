import './a03Panels.css'

/**
 * 顶部请示清场提醒条：当外部重型机智能体发起清场请示、且操作员当前不在「指挥通信 → UAV-7」视图时显示，
 * 一键跳转至 UAV-7 审批确认。
 */
export function ClearanceAlertBanner({ request, onJumpToApprove, onDismiss }) {
  if (!request || request.status !== 'pending') return null
  return (
    <div className="a03-alert-bar" role="alert">
      <div className="a03-alert-text">
        <span className="a03-badge purple">外部智能体 · MCP</span>
        <strong>{request.agentName}（{request.entityLabel}）请示清场出击：</strong>
        <span>{request.summary}</span>
      </div>
      <div className="a03-row">
        <button type="button" className="a03-btn primary" onClick={onJumpToApprove}>
          前往 {request.entityLabel} 审批 →
        </button>
        {onDismiss && (
          <button
            type="button"
            className="a03-btn"
            onClick={onDismiss}
            aria-label="暂时收起提醒"
            style={{ padding: '4px 8px' }}
          >
            ×
          </button>
        )}
      </div>
    </div>
  )
}

/**
 * ExternalAgentDecisionCard.jsx — 改造 ③ 外部智能体（MCP）决策思考与审批卡片（皮肤无关独立组件）。
 * 放在「指挥通信 → UAV-7」对话区中，呈现「查态势 → 自主判断 → 请示决策 → 核验回执」四步链路。
 */
export default function ExternalAgentDecisionCard({
  request,
  onApprove,
  onDefer,
  onResetDemo,
}) {
  if (!request) return null

  const statusMeta = {
    pending: { label: '待指挥官审批', tone: 'warn' },
    approved: { label: '已批准 · 已生效', tone: 'ok' },
    auto_approved: { label: '已由外部智能体（MCP）自主清场 · 已生效', tone: 'ok' },
    deferred: { label: '已暂缓 · 继续待机', tone: 'info' },
  }[request.status] || { label: '待审批', tone: 'warn' }
  const isEffective = request.status === 'approved' || request.status === 'auto_approved'

  return (
    <div className="a03-mcp-card">
      <div className="a03-hdr">
        <div className="a03-row" style={{ gap: 8 }}>
          <strong>{request.agentName}（{request.entityLabel}）</strong>
          <span className="a03-badge purple">外部智能体 · MCP</span>
          {request.isDemo && <span className="a03-badge info">流程演示</span>}
        </div>
        <span className={`a03-badge ${statusMeta.tone}`}>{statusMeta.label}</span>
      </div>

      <div className="a03-mcp-steps">
        <div className="a03-mcp-step">
          <span className="a03-mcp-tag">查态势</span>
          <span>
            {request.observeText}
            {request.sourceRef ? <em className="a03-sub" style={{ marginLeft: 6 }}>（来源：{request.sourceRef}）</em> : null}
          </span>
        </div>
        <div className="a03-mcp-step think">
          <span className="a03-mcp-tag">自主判断</span>
          <span>{request.reasonText}</span>
        </div>
        <div className="a03-mcp-step act">
          <span className="a03-mcp-tag">请示决策</span>
          <span>{request.proposalText}</span>
        </div>
        {isEffective && (
          <div className="a03-mcp-step ack">
            <span className="a03-mcp-tag">核验回执</span>
            <span>
              {request.receiptText || '已向编队下发清场指令，回执已同步记入「接入」对账台（状态：已生效）。'}
            </span>
          </div>
        )}
      </div>

      <div className="a03-mcp-actions">
        {request.status === 'pending' ? (
          <>
            <span className="a03-sub">等待指挥官确认后执行清场突击</span>
            <div className="a03-row">
              <button type="button" className="a03-btn primary" onClick={onApprove}>
                批准清场出击
              </button>
              <button type="button" className="a03-btn warn" onClick={onDefer}>
                暂缓 / 继续待机
              </button>
            </div>
          </>
        ) : (
          <>
            <span className="a03-sub">
              {request.status === 'auto_approved'
                ? `已于 ${request.decidedAt || '刚刚'} 由外部智能体（MCP）自主生效`
                : request.status === 'approved'
                  ? `已于 ${request.decidedAt || '刚刚'} 批准执行 · run_id: ${request.runId}`
                  : `已于 ${request.decidedAt || '刚刚'} 暂缓，保持防区外待机`}
            </span>
            {onResetDemo && (
              <button type="button" className="a03-btn" onClick={onResetDemo}>
                重新演示请示
              </button>
            )}
          </>
        )}
      </div>
    </div>
  )
}
