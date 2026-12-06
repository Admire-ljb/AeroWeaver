import { useEffect, useState } from 'react'
import { communicationNodeLabel, localizeCommunication } from '../communicationDisplay'

// 流式气泡里的耗时计时器（1s 粒度即可）。
function Elapsed({ startedAt }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  const seconds = Math.max(0, Math.round((now - startedAt) / 1000))
  return <span className="chat-elapsed">{seconds}s</span>
}

// 指挥通信页统一聊天气泡流：AI 参谋线程（指挥官 ↔ AI智能参谋）与单机视图
// （AI智能参谋下发 ↔ UAV-x 返回）同构。滚动与"回到最新 ↓"由外层 ScrollFeed 负责。
export default function CommunicationFeed({ messages, language, selectedAgentId, formatTime, commanderStream, onPlanConfirm }) {
  const zh = language === 'zh'
  const cs = commanderStream
  const streaming = Boolean(cs && (cs.active || cs.awaiting))
  const commanderThread = !selectedAgentId || selectedAgentId === 'COMMANDER'
  // 人在回路：待确认任务分解的指挥官决定（气泡级状态，点击后锁定）。
  // pending 是单槽：只有最后一条 PENDING 可操作，更早的显示"已被新计划取代"。
  const [planDecisions, setPlanDecisions] = useState({})
  const decidePlan = (key, approved) => {
    setPlanDecisions((prev) => ({ ...prev, [key]: approved ? 'confirmed' : 'cancelled' }))
    onPlanConfirm?.(approved)
  }
  let lastPendingKey = null
  messages.forEach((message, index) => {
    if (message.intent === 'PENDING' && message.sender !== 'Operator') {
      lastPendingKey = String(message.id || message.ts || 'pending-' + index)
    }
  })

  // 聊天气泡单标签：指挥官 / AI智能参谋 / 具体无人机。
  const speakerLabel = (sender) => sender === 'Operator' ? (zh ? '指挥官' : 'Commander')
    : sender === 'COMMANDER' ? (zh ? 'AI智能参谋' : 'AI Staff Assistant')
      : communicationNodeLabel(sender, language)

  const renderBubble = (message, index) => {
    const fromOperator = message.sender === 'Operator'
    const fromCommander = message.sender === 'COMMANDER'
    const tone = fromOperator ? 'operator' : fromCommander ? 'commander' : 'uav'
    // 气泡侧向（2026-12-04 用户定稿）：对手方（AI参谋命令 + 本机 UAV 回复）靠左，
    // 指挥官的下发命令靠右——体现"我发在右、对方回在左"的交互过程。
    const fromRight = fromOperator
    // 徽标（已校验/参谋报告/待确认）仅 AI 参谋线程显示，单机视图保持纯净。
    const validated = commanderThread && !fromOperator
      ? (message.intent === 'COMMAND' || message.intent === 'ORDER' || String(message.kind || '').includes('assignment'))
      : false
    const isReport = commanderThread && message.intent === 'REPORT'
    const isPendingPlan = commanderThread && !fromOperator && message.intent === 'PENDING'
    const planKey = isPendingPlan ? String(message.id || message.ts || 'pending-' + index) : null
    const decision = planKey ? planDecisions[planKey] : null

    const article = <article key={message.id || 'bubble-' + index} className={'chat-bubble-row ' + (fromRight ? 'from-right' : 'from-agent')}>
      <div className={'chat-bubble ' + tone}>
        <div className="chat-bubble-meta">
          <strong>{speakerLabel(message.sender)}</strong>
          {isReport && <span className="chat-badge report">{zh ? '参谋报告' : 'Staff report'}</span>}
          {validated && <span className="chat-badge validated">{zh ? '已校验' : 'Validated'}</span>}
          {isPendingPlan && !decision && <span className="chat-badge pending">{zh ? '待确认' : 'Awaiting confirm'}</span>}
          {isPendingPlan && decision === 'confirmed' && <span className="chat-badge validated">{zh ? '已确认' : 'Confirmed'}</span>}
          {isPendingPlan && decision === 'cancelled' && <span className="chat-badge cancelled">{zh ? '已取消' : 'Cancelled'}</span>}
          <time>{formatTime(message.ts)}</time>
        </div>
        <p>{localizeCommunication(message.content, language)}</p>
      </div>
    </article>

    if (!planKey) return article
    const actionable = planKey === lastPendingKey
    return <div key={planKey} className="plan-confirm-group">
      {article}
      <div className="plan-confirm-bar">
        {decision ? (
          <span className={'plan-decision ' + decision}>
            {decision === 'confirmed'
              ? (zh ? '已确认 · 任务执行中' : 'Confirmed · mission running')
              : (zh ? '已取消 · 未执行' : 'Cancelled · not executed')}
          </span>
        ) : actionable ? (
          <>
            <span className="plan-confirm-hint">{zh ? '等待指挥官确认后开始执行' : 'Awaiting commander confirmation'}</span>
            <button type="button" className="plan-confirm-btn"
              onClick={() => decidePlan(planKey, true)}>{zh ? '确认执行' : 'Confirm'}</button>
            <button type="button" className="plan-cancel-btn"
              onClick={() => decidePlan(planKey, false)}>{zh ? '取消' : 'Cancel'}</button>
          </>
        ) : (
          <span className="plan-decision cancelled">{zh ? '已被新计划取代' : 'Superseded by a newer plan'}</span>
        )}
      </div>
    </div>
  }

  // 流式气泡只负责直播阶段（拟制状态行 → 正文逐字）；权威回复入列后由正式气泡顶替。
  const renderStreamingBubble = () => {
    if (!streaming || !cs) return null
    const phase = cs.awaiting ? 'awaiting' : (cs.phase || 'planning')
    const badgeText = phase === 'awaiting' ? (zh ? '校验中' : 'Validating')
      : phase === 'reply' ? (zh ? '生成中' : 'Generating')
        : (zh ? '拟制中' : 'Planning')
    const badgeClass = phase === 'awaiting' ? 'validating'
      : phase === 'reply' ? 'draft' : 'thinking'
    const body = phase === 'reply'
      ? (cs.text || (zh ? '正在拟制作战命令…' : 'Drafting the mission order…'))
      : (zh ? '正在解读作战命令并拟制作战方案…' : 'Interpreting the order and drafting the plan…')
    return <article className="chat-bubble-row from-agent" key="commander-stream">
      <div className={'chat-bubble commander' + (phase !== 'awaiting' ? ' streaming' : '')}>
        <div className="chat-bubble-meta">
          <strong>{speakerLabel('COMMANDER')}</strong>
          <span className={'chat-badge ' + badgeClass}>{badgeText}</span>
          {cs.active && <Elapsed startedAt={cs.startedAt || Date.now()} />}
        </div>
        <p>{body}{cs.active && phase === 'reply' && <span className="cursor-blink" aria-hidden="true">▊</span>}</p>
      </div>
    </article>
  }

  const threadTitle = commanderThread
    ? (zh ? 'AI智能参谋 · 任务与回复' : 'AI Staff Assistant · Tasks & replies')
    : communicationNodeLabel(selectedAgentId, language) + (zh ? ' · 任务与回复' : ' · Tasks & replies')

  return <div className="communication-feed chat-mode">
    <div className="chat-thread-head">{threadTitle}</div>
    <div className="chat-thread">
      {messages.map(renderBubble)}
      {renderStreamingBubble()}
    </div>
  </div>
}
