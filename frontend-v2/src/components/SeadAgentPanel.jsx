import { useEffect, useState } from 'react'
import { ROLE_COLORS, roleLabel } from '../missionPresentation'
import { skillNameZh, skillDescriptionZh, skillReadingText, parseModelReply, readingValue, formatSkillParameters } from '../skillPresentation'

const API_BASE = window.location.protocol + '//' + window.location.host
const KIND_LABELS = { isr: ['侦察机', 'ISR'], arm: ['反辐射无人机', 'AR-UAV'], striker: ['重型战斗机', 'Heavy fighter'] }
const displayId = (rid) => String(rid || '').replace('_', '-')
const toRobotId = (id) => String(id || '').replace('-', '_')

function ReadablePlan({ plan, language }) {
  const zh = language === 'zh'
  if (!plan.length) return <p className="sead-agent-muted">{zh ? '暂无计划步骤。' : 'No plan steps.'}</p>
  return <ol className="sead-plan">{plan.map((step, index) =>
    <li key={index}><strong>{zh ? skillNameZh(step.skill) : step.skill}</strong>
      <pre className="skill-parameter-copy">{formatSkillParameters(step.parameters, language)}</pre>
    </li>)}</ol>
}

export default function SeadAgentPanel({ language, initialRobotId }) {
  const zh = language === 'zh'
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState(toRobotId(initialRobotId) || 'UAV_1')
  const [contextOpen, setContextOpen] = useState(false)
  const [expandedGroups, setExpandedGroups] = useState({ mission: false, support: false })
  const [copyState, setCopyState] = useState('')
  useEffect(() => {
    let stop = false
    const poll = async () => {
      try {
        const res = await fetch(API_BASE + '/api/agents/context')
        if (!res.ok) return
        const json = await res.json()
        if (!stop && json?.agents && Object.keys(json.agents).length) setData(json)
      } catch { /* Preserve the last snapshot during transient network errors. */ }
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
  const candidateNames = Array.isArray(selection.allowed) ? selection.allowed : null
  const catalog = agent?.skills || []
  const catalogGroups = [
    { id: 'mission', title: zh ? '任务技能' : 'Mission skills', entries: catalog.filter(entry => entry.origin === 'sead') },
    { id: 'support', title: zh ? '通用技能（跨机型注册）' : 'Shared skills', entries: catalog.filter(entry => entry.origin !== 'sead') },
  ]

  const parsedReply = parseModelReply(selection.raw_reply)
  const copyOriginal = async () => {
    const text = JSON.stringify({ skills: agent?.skills || [], selection, execution }, null, 2)
    try {
      await navigator.clipboard.writeText(text)
      setCopyState(zh ? '已复制原文' : 'Original copied')
    } catch { setCopyState(zh ? '复制失败，请手动选择原文复制' : 'Copy failed; select and copy the original manually') }
  }
  return <div className="sead-agents">
    <div className="sead-agent-chips" role="tablist" aria-label={zh ? '选择飞行智能体' : 'Select a flight agent'}>
      {ids.map(rid => {
        const info = agents[rid] || {}
        return <button key={rid} type="button" role="tab" aria-selected={selected === rid}
          className={'sead-agent-chip' + (selected === rid ? ' selected' : '')}
          style={{ '--chip-color': ROLE_COLORS[info.kind] || '#b2d1e4' }}
          onClick={() => { setSelected(rid); setCopyState('') }}>
          <i className="dot"/><strong>{displayId(rid)}</strong>
          <span>{KIND_LABELS[info.kind]?.[zh ? 0 : 1] || ''}</span>
          {info.execution?.status === 'running' && <i className="run" title={zh ? '技能执行中' : 'Skill running'}/>}
        </button>
      })}
    </div>
    {!agent ? <div className="sead-agent-empty">{zh ? '正在读取智能体状态…' : 'Reading agent state…'}</div> : <>
      <section className="sead-agent-section">
        <h4>{displayId(agent.id)} · {roleLabel(agent.kind, language)} — {zh ? '本机已注册技能' : 'Registered skills'}</h4>
        {catalogGroups.filter(group => group.entries.length).map(group =>
          <div className="skill-catalog-group skill-catalog-accordion" key={group.id}>
            <h4 className="skill-group-heading">
              <button type="button" aria-expanded={expandedGroups[group.id]}
                aria-controls={'skill-group-' + group.id}
                onClick={() => setExpandedGroups(previous => ({ ...previous, [group.id]: !previous[group.id] }))}>
                <span aria-hidden="true">{expandedGroups[group.id] ? '▾' : '▸'}</span>
                <span>{group.title} · {group.entries.length}{zh ? ' 项' : ' skills'}</span>
              </button>
            </h4>
            <div id={'skill-group-' + group.id} className="skill-group-content" hidden={!expandedGroups[group.id]}>
            {group.id === 'support' && <p className="skill-catalog-note">{zh
              ? '提供报告、警报、人工交互、信息记录或技能管理能力；与适配器的基础通信工具分属不同层级。'
              : 'Reporting, alerts, human interaction, records and skill management are distinct from adapter-level channel tools.'}</p>}
            <div className="sead-skill-rows">{group.entries.map(entry =>
              <div key={entry.name} className="sead-skill-row" title={zh ? skillDescriptionZh(entry) : entry.description}>
                <strong className={entry.origin === 'sead' ? 'sead' : ''}>{zh ? skillNameZh(entry.name) : entry.name}</strong>
                <small>{candidateNames?.includes(entry.name)
                  ? (zh ? '本次规划候选' : 'Planning candidate')
                  : (zh ? '已注册' : 'Registered')}</small>
                <p>{zh ? skillDescriptionZh(entry) : entry.description}</p>
              </div>)}</div>
            </div>
          </div>)}
      </section>
      <section className="sead-agent-section">
        <h4>{zh ? '本次规划候选（任务记录）' : 'Planning candidates (task record)'}</h4>
        {!hasSelection ? <p className="sead-agent-muted">{zh ? '尚无任务。向 AI智能参谋下达任务后，此处显示本机受领的子任务与所选技能。' : 'No mission yet. Assigned tasks and skills appear here.'}</p> :
          <div className="sead-selection">
            <p className="sead-task"><strong>{zh ? '受领子任务：' : 'Assigned subtask: '}</strong>{skillReadingText(selection.task, language)}</p>
            <div className="skill-choice-heading">
              <h4>{selection.plan_source === 'llm' ? (zh ? '本机大模型选择' : 'Agent LLM choice')
                : (zh ? '默认计划' : 'Default plan')}</h4>
              <span className="sead-agent-muted">{new Date(selection.selected_at * 1000).toLocaleTimeString(zh ? 'zh-CN' : 'en-US')}</span>
            </div>
            <ol className="sead-plan">{plan.map((step, index) => {
              const current = execution.skill === step.skill
              const running = current && execution.status === 'running'
              const done = current && execution.status === 'done'
              const failed = current && execution.status === 'failed'
              return <li key={index} className={running ? 'running' : failed ? 'failed' : done ? 'done' : ''}>
                <strong>{zh ? skillNameZh(step.skill) : step.skill}</strong>
                {current && (running || done || failed) && <em>{running ? (zh ? '执行中' : 'Running') : done ? (zh ? '已完成' : 'Complete') : (zh ? '执行失败' : 'Failed')}</em>}
                <pre className="skill-parameter-copy">{formatSkillParameters(step.parameters, language)}</pre>
              </li>
            })}</ol>
            {execution.status === 'running' && <p className="sead-agent-muted">{zh ? '行为树正在驱动仿真执行该技能。' : 'The behavior tree is executing this skill in the simulator.'}</p>}
            {execution.status && execution.status !== 'running' && execution.summary &&
              <p className="sead-agent-muted">{zh ? '最近执行反馈：' : 'Latest execution feedback: '}{skillReadingText(execution.summary, language)}（{execution.duration_s ?? '?'}{zh ? ' 秒' : ' s'}）</p>}
          </div>}
      </section>
      <section className="sead-agent-section skill-disclosure-panel">
        <h4 className="sead-context-header">
          <button type="button" aria-expanded={contextOpen} onClick={() => setContextOpen(open => !open)}>
            <span aria-hidden="true">{contextOpen ? '▾' : '▸'}</span><span>{zh ? '智能体上下文' : 'Agent context'}</span>
          </button>
        </h4>
        <div className="skill-disclosure-content" hidden={!contextOpen}>
        {contextOpen && (hasSelection ? <div className="sead-context-body" key={selected}>
          <h4>{zh ? '规划指令' : 'Planning directive'}</h4>
          <pre>{skillReadingText(selection.directive, language)}</pre>
          <h4>{zh ? '大模型返回（未代表校验通过）' : 'Model response (before validation)'}</h4>
          <pre>{zh ? (parsedReply.ok ? readingValue(parsedReply.value) : readingValue(selection.raw_reply || '未记录模型返回')) : selection.raw_reply || '—'}</pre>
          <h4>{zh ? '校验后执行计划' : 'Validated execution plan'}</h4>
          <ReadablePlan plan={plan} language={language}/>
        </div> : <p className="sead-agent-muted">{zh ? '尚无任务上下文。' : 'No mission context yet.'}</p>)}
        </div>
      </section>
      <details className="skill-original skill-disclosure-panel" key={'original-' + selected}>
        <summary><span className="skill-original-chevron" aria-hidden="true">▸</span><span>{zh ? '查看原文（技能标识、模型输入与返回）' : 'View original identifiers, model input and response'}</span></summary>
        <div className="skill-disclosure-content">
        <p className="sead-agent-muted">{zh ? '以下为未翻译的原始记录，用于核对与调试；复制按钮复制原始记录。' : 'Untranslated records for inspection and debugging; copying preserves the originals.'}</p>
        <button type="button" className="sead-copy" onClick={copyOriginal}>{zh ? '复制原文' : 'Copy original'}</button>
        {copyState && <span role="status">{copyState}</span>}
        <h4>{zh ? '原始技能表' : 'Original skill catalog'}</h4><pre>{JSON.stringify(agent.skills || [], null, 2)}</pre>
        <h4>{zh ? '受领任务原文' : 'Original task'}</h4><pre>{selection.task || '—'}</pre>
        <h4>{zh ? '规划指令原文' : 'Original directive'}</h4><pre>{selection.directive || '—'}</pre>
        <h4>{zh ? '大模型原始返回' : 'Original model response'}</h4><pre>{selection.raw_reply || '—'}</pre>
        <h4>{zh ? '校验后计划原始数据' : 'Original validated plan'}</h4><pre>{JSON.stringify(plan, null, 2)}</pre>
        <h4>{zh ? '最近执行原始记录' : 'Original execution record'}</h4><pre>{JSON.stringify(execution, null, 2)}</pre>
        </div>
      </details>
    </>}
  </div>
}
