import { useEffect, useState } from 'react'
import { ROLE_COLORS, roleLabel } from '../missionPresentation'
import { skillNameZh, skillDescriptionZh, skillReadingText, formatSkillParameters } from '../skillPresentation'

const API_BASE = window.location.protocol + '//' + window.location.host
const KIND_LABELS = { isr: ['侦察机', 'ISR'], arm: ['反辐射无人机', 'AR-UAV'], striker: ['重型战斗机', 'Heavy fighter'] }
const displayId = (rid) => String(rid || '').replace('_', '-')
const toRobotId = (id) => String(id || '').replace('-', '_')

export default function SeadAgentPanel({ language, initialRobotId }) {
  const zh = language === 'zh'
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState(toRobotId(initialRobotId) || 'UAV_1')
  const [skillsOpen, setSkillsOpen] = useState(false)
  const [supportOpen, setSupportOpen] = useState(false)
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
  // 任务技能按机型注册（ISR 1 项 / arm 2 项 / striker 3 项），折叠展示；通用技能
  // （report/alert/ask_user/update_map/create_composite）全体飞行智能体共用同一
  // 目录——作为独立折叠块在面板渲染一次，不随每机卡片重复（2026-12-07 用户裁定）。
  const missionSkills = (agent?.skills || []).filter(entry => entry.origin === 'sead')
  const supportSkills = (agent?.skills || []).filter(entry => entry.origin !== 'sead')

  return <div className="sead-agents">
    {ids.length > 0 &&
      <div className="sead-agent-chips" role="tablist" aria-label={zh ? '选择飞行智能体' : 'Select a flight agent'}>
        {ids.map(rid => {
          const info = agents[rid] || {}
          return <button key={rid} type="button" role="tab" aria-selected={selected === rid}
            className={'sead-agent-chip' + (selected === rid ? ' selected' : '')}
            style={{ '--chip-color': ROLE_COLORS[info.kind] || '#b2d1e4' }}
            onClick={() => setSelected(rid)}>
            <i className="dot"/><strong>{displayId(rid)}</strong>
            <span>{KIND_LABELS[info.kind]?.[zh ? 0 : 1] || ''}</span>
            {info.execution?.status === 'running' && <i className="run" title={zh ? '技能执行中' : 'Skill running'}/>}
          </button>
        })}
      </div>}
    {agent && <>
      <section className="sead-agent-section skill-catalog-group skill-catalog-accordion">
        <h4 className="skill-group-heading">
          <button type="button" aria-expanded={skillsOpen}
            aria-controls="sead-mission-skills"
            onClick={() => setSkillsOpen(open => !open)}>
            <span aria-hidden="true">{skillsOpen ? '▾' : '▸'}</span>
            <span>{displayId(agent.id)} · {roleLabel(agent.kind, language)} — {zh ? '任务技能' : 'Mission skills'}
              · {missionSkills.length}{zh ? ' 项' : ' skills'}</span>
          </button>
        </h4>
        <div id="sead-mission-skills" className="skill-group-content" hidden={!skillsOpen}>
          {missionSkills.length
            ? <div className="sead-skill-rows">{missionSkills.map(entry =>
              <div key={entry.name} className="sead-skill-row" title={zh ? skillDescriptionZh(entry) : entry.description}>
                <strong className={entry.origin === 'sead' ? 'sead' : ''}>{zh ? skillNameZh(entry.name) : entry.name}</strong>
                <small>{candidateNames?.includes(entry.name)
                  ? (zh ? '本次规划候选' : 'Planning candidate')
                  : (zh ? '已注册' : 'Registered')}</small>
                <p>{zh ? skillDescriptionZh(entry) : entry.description}</p>
              </div>)}</div>
            : <p className="sead-agent-muted">{zh ? '本机没有机型任务技能。' : 'No kind-specific mission skills.'}</p>}
        </div>
      </section>
      <section className="sead-agent-section">
        <h4>{zh ? '本次规划候选（任务记录）' : 'Planning candidates (task record)'}</h4>
        {!hasSelection ? <p className="sead-agent-muted">{zh ? '尚无任务。指挥官/AI智能参谋下达任务后，此处显示本机受领的子任务与所选技能。' : 'No mission yet. Once the commander / AI staff officer assigns one, the assigned subtask and chosen skills appear here.'}</p> :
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
      <section className="sead-agent-section skill-catalog-group skill-catalog-accordion">
        <h4 className="skill-group-heading">
          <button type="button" aria-expanded={supportOpen}
            aria-controls="sead-support-skills"
            onClick={() => setSupportOpen(open => !open)}>
            <span aria-hidden="true">{supportOpen ? '▾' : '▸'}</span>
            <span>{zh ? '通用技能（跨机型注册）' : 'Shared skills'} · {supportSkills.length}{zh ? ' 项' : ' skills'}</span>
          </button>
        </h4>
        <div id="sead-support-skills" className="skill-group-content" hidden={!supportOpen}>
          <p className="skill-catalog-note">{zh
            ? '报告、警报、人工交互、信息记录与技能组合管理，为全体飞行智能体共用；与机型任务技能分属不同层级。'
            : 'Reporting, alerts, human interaction, records and skill management are shared by every flight agent, distinct from kind-specific mission skills.'}</p>
          <div className="sead-skill-rows">{supportSkills.map(entry =>
            <div key={entry.name} className="sead-skill-row" title={zh ? skillDescriptionZh(entry) : entry.description}>
              <strong>{zh ? skillNameZh(entry.name) : entry.name}</strong>
              <small>{candidateNames?.includes(entry.name)
                ? (zh ? '本次规划候选' : 'Planning candidate')
                : (zh ? '已注册' : 'Registered')}</small>
              <p>{zh ? skillDescriptionZh(entry) : entry.description}</p>
            </div>)}</div>
        </div>
      </section>
    </>}
  </div>
}
