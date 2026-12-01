import { useEffect, useRef, useState } from 'react'
import { ROLE_COLORS, ROLE_TAGS, roleLabel } from '../missionPresentation'

const API_BASE = window.location.protocol + '//' + window.location.host
const KIND_LABELS = { isr: ['侦察机', 'ISR'], arm: ['反辐射无人机', 'AR-UAV'], striker: ['重型战斗机', 'Heavy fighter'] }
const ZOOM_MIN = 0.7
const ZOOM_MAX = 2.2

const displayId = (rid) => String(rid || '').replace('_', '-')
const toRobotId = (id) => String(id || '').replace('-', '_')

// SEAD per-UAV agent console (Skill tab in afsim mode): pick one of the eight
// agents and see its skill table, what it chose for the current mission, and
// the context it was prompted with. Data: /api/agents/context (1 Hz poll).
// Mouse wheel over the panel zooms (small fonts get readable fast); over a
// scrollable <pre> block the wheel keeps scrolling that block instead.
export default function SeadAgentPanel({ language, initialRobotId }) {
  const zh = language === 'zh'
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState(toRobotId(initialRobotId) || 'UAV_1')
  const [contextOpen, setContextOpen] = useState(false)
  const [zoom, setZoom] = useState(1)
  const rootRef = useRef(null)

  useEffect(() => {
    const el = rootRef.current
    window.__panelEffect = el ? 'attached' : 'no-element'
    if (!el) return undefined
    // React attaches wheel handlers passively; a native non-passive listener
    // is needed to actually preventDefault the page scroll while zooming.
    const onWheel = (event) => {
      window.__wheelFired = (window.__wheelFired || 0) + 1
      window.__wheelTarget = event.target.className && String(event.target.className).slice(0, 40)
      if (event.target.closest('.sead-context-body pre')) return
      event.preventDefault()
      const step = event.deltaY > 0 ? 1 / 1.09 : 1.09
      setZoom((current) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, current * step)))
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [])

  useEffect(() => {
    let stop = false
    const poll = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/agents/context`)
        const json = await res.json()
        if (!stop && json?.agents && Object.keys(json.agents).length) setData(json)
      } catch { /* transient network blip — keep the last frame */ }
    }
    poll()
    const timer = setInterval(poll, 1000)
    return () => { stop = true; clearInterval(timer) }
  }, [])

  const agents = data?.agents || {}
  const ids = Object.keys(agents).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))
  const agent = agents[selected] || null
  const selection = agent?.selection || {}
  const execution = agent?.execution || {}
  const plan = Array.isArray(selection.plan) ? selection.plan : []
  const hasSelection = Boolean(selection.selected_at)

  return <div ref={rootRef} className="sead-agents" style={{ zoom }}>
    <div className="sead-agent-chips" role="tablist" aria-label={zh ? '选择飞行智能体' : 'Select a flight agent'}>
      {ids.map((rid) => {
        const info = agents[rid] || {}
        const running = info.execution?.status === 'running'
        return (
          <button key={rid} type="button" role="tab" aria-selected={selected === rid}
            className={'sead-agent-chip' + (selected === rid ? ' selected' : '')}
            style={{ '--chip-color': ROLE_COLORS[info.kind] || '#b2d1e4' }}
            onClick={() => setSelected(rid)}>
            <i className="dot" />
            <strong>{displayId(rid)}</strong>
            <span>{ROLE_TAGS[info.kind] || ''} {KIND_LABELS[info.kind]?.[zh ? 0 : 1] || ''}</span>
            {running && <i className="run" title={zh ? '技能执行中' : 'Skill running'} />}
          </button>
        )
      })}
      <button type="button" className="sead-zoom" title={zh ? '滚轮缩放，点击恢复 100%' : 'Wheel zooms; click to reset'}
        onClick={() => setZoom(1)}>
        {Math.round(zoom * 100)}%
      </button>
    </div>

    {!agent ? (
      <div className="sead-agent-empty">{zh ? '正在读取智能体状态…' : 'Reading agent state…'}</div>
    ) : (
      <>
        <section className="sead-agent-section">
          <h4>{displayId(agent.id)} · {roleLabel(agent.kind, language)} — {zh ? '本机技能表' : 'Own skill table'}</h4>
          <div className="sead-skill-rows">
            {(agent.skills || []).map((entry) => (
              <div key={entry.name} className="sead-skill-row" title={entry.description}>
                <code className={entry.origin === 'sead' ? 'sead' : ''}>{entry.name}</code>
                <small>{entry.origin === 'sead' ? (zh ? '作战技能' : 'combat') : (zh ? '通用技能' : 'generic')}</small>
                <p>{entry.description}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="sead-agent-section">
          <h4>{zh ? '本次任务选择' : 'Current mission choice'}</h4>
          {!hasSelection ? (
            <p className="sead-agent-muted">{zh ? '尚无任务：向 AI智能参谋下达作战命令后，这里显示该机受领的子任务与所选技能。' : 'No mission yet: the selection appears once the AI Staff Assistant assigns a task.'}</p>
          ) : (
            <div className="sead-selection">
              <p className="sead-task"><strong>{zh ? '受领子任务：' : 'Assigned subtask: '}</strong>{selection.task}</p>
              <p className="sead-meta">
                <span className={'sead-badge ' + (selection.plan_source === 'llm' ? 'llm' : 'fallback')}>
                  {selection.plan_source === 'llm' ? (zh ? 'LLM 选择' : 'LLM choice') : (zh ? '默认计划（LLM 输出未通过校验）' : 'Default plan (LLM output invalid)')}
                </span>
                <span className="sead-agent-muted">{new Date(selection.selected_at * 1000).toLocaleTimeString(zh ? 'zh-CN' : 'en-US')}</span>
              </p>
              <ol className="sead-plan">
                {plan.map((step, index) => {
                  const running = execution.status === 'running' && execution.skill === step.skill
                  const done = execution.status !== 'running' && execution.skill === step.skill
                  return (
                    <li key={index} className={running ? 'running' : (done ? 'done' : '')}>
                      <code>{step.skill}</code>
                      {step.parameters && Object.keys(step.parameters).length > 0
                        && <small>{JSON.stringify(step.parameters)}</small>}
                      {running && <em>{zh ? '执行中' : 'running'}</em>}
                      {done && execution.summary && <small className="sead-summary">{execution.summary}</small>}
                    </li>
                  )
                })}
              </ol>
              {execution.status === 'running' && <p className="sead-agent-muted">{zh ? '该技能正在执行（行为树驱动 AFSIM）…' : 'This skill is executing (behavior tree drives AFSIM)…'}</p>}
              {execution.status && execution.status !== 'running' && execution.summary
                && <p className="sead-agent-muted">{zh ? '最近一次执行：' : 'Last execution: '}{execution.summary}（{execution.duration_s ?? '?'}s）</p>}
            </div>
          )}
        </section>

        <section className="sead-agent-section">
          <h4 className="sead-context-header">
            <button type="button" onClick={() => setContextOpen((open) => !open)}>
              {contextOpen ? '▾' : '▸'} {zh ? '智能体上下文（规划指令 + LLM 原始返回）' : 'Agent context (planning directive + raw LLM reply)'}
            </button>
            {contextOpen && (
              <span>
                <button type="button" className="sead-copy" onClick={() => {
                  const text = `【受领子任务】\n${selection.task || ''}\n\n【规划指令】\n${selection.directive || ''}\n\n【LLM 原始返回】\n${selection.raw_reply || ''}\n\n【校验后计划】\n${JSON.stringify(plan, null, 2)}`
                  navigator.clipboard?.writeText(text)
                }}>{zh ? '复制' : 'Copy'}</button>
              </span>
            )}
          </h4>
          {contextOpen && (
            hasSelection ? (
              <div className="sead-context-body">
                <p>{zh ? '规划指令（发给该机 LLM 的完整输入）：' : 'Planning directive (full prompt sent to this agent LLM):'}</p>
                <pre>{selection.directive}</pre>
                <p>{zh ? 'LLM 原始返回：' : 'Raw LLM reply:'}</p>
                <pre>{selection.raw_reply || '—'}</pre>
                <p>{zh ? '校验后计划：' : 'Validated plan:'}</p>
                <pre>{JSON.stringify(plan, null, 2)}</pre>
              </div>
            ) : (
              <p className="sead-agent-muted">{zh ? '尚无任务上下文。' : 'No mission context yet.'}</p>
            )
          )}
        </section>
      </>
    )}
  </div>
}
