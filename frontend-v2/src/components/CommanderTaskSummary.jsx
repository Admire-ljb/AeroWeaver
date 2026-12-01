import { useEffect, useState } from 'react'
import { localizeCommunication } from '../communicationDisplay'
import { skillNameZh } from '../skillPresentation'

// Read-only presentation of the same execution records used by the Skill page.
// Votes, generic progress percentages and default distances are not task outcomes.
export default function CommanderTaskSummary({ progress, language }) {
  const zh = language === 'zh'
  const [snapshot, setSnapshot] = useState({ agents: {}, loading: true, stale: false })
  useEffect(() => {
    let stopped = false
    let timer
    let controller
    const poll = async () => {
      controller = new AbortController()
      const timeout = setTimeout(() => controller.abort(), 8000)
      try {
        const response = await fetch('/api/agents/context', { signal: controller.signal })
        if (!response.ok) throw new Error('Execution records unavailable')
        const data = await response.json()
        if (!data?.agents || typeof data.agents !== 'object' || Array.isArray(data.agents)) {
          throw new Error('Invalid execution records')
        }
        if (!stopped) setSnapshot({ agents: data.agents, loading: false, stale: false })
      } catch {
        if (!stopped) setSnapshot(previous => ({ ...previous, loading: false, stale: true }))
      } finally {
        clearTimeout(timeout)
        if (!stopped) timer = setTimeout(poll, 1000)
      }
    }
    poll()
    return () => { stopped = true; clearTimeout(timer); controller?.abort() }
  }, [])
  const normalize = id => String(id || '').replace('-', '_')
  const assigned = Array.isArray(progress.agents) ? progress.agents : Object.values(progress.agents || {})
  const ids = [...new Set(assigned.map(item => normalize(item.robot_id)).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))
  const rows = ids.map(id => ({ id, execution: snapshot.agents[id]?.execution || {} }))
  const stopped = progress.status === 'cancelled'
  const hasRunning = rows.some(row => row.execution.status === 'running')
  const allFinished = rows.length > 0 && rows.every(row => ['done', 'failed'].includes(row.execution.status))
  const phase = stopped ? (zh ? '已停止' : 'Stopped')
    : snapshot.loading ? (zh ? '正在读取状态' : 'Loading status')
      : snapshot.stale ? (zh ? '状态未同步' : 'Status unavailable')
        : hasRunning ? (zh ? '执行中' : 'Executing')
          : allFinished ? (zh ? '执行已结束' : 'Execution ended')
            : (zh ? '状态待确认' : 'Status pending')
  const statusLabel = execution => {
    if (snapshot.loading) return zh ? '正在读取' : 'Loading'
    if (snapshot.stale) return zh ? '状态未同步' : 'Unavailable'
    if (stopped && execution.status === 'running') return zh ? '已请求停止' : 'Stop requested'
    const labels = {
      running: ['执行中', 'Executing'],
      done: ['已完成', 'Completed'],
      failed: ['执行失败', 'Failed'],
    }
    return labels[execution.status]?.[zh ? 0 : 1] || (zh ? '暂无执行记录' : 'No execution record')
  }
  return <section className="commander-briefing commander-task-summary" aria-label={zh ? '任务执行概览' : 'Task execution overview'}>
    <div className="task-summary-state"><span>{zh ? '任务状态' : 'Task status'}</span><strong>{phase}</strong></div>
    <div className="task-summary-aircraft">
      <h4>{zh ? '各机执行情况' : 'Aircraft execution'}</h4>
      <div className="task-summary-table-wrap"><table>
        <thead><tr><th>{zh ? '飞机' : 'Aircraft'}</th><th>{zh ? '技能' : 'Skill'}</th><th>{zh ? '执行状态' : 'Execution status'}</th></tr></thead>
        <tbody>{rows.map(({ id, execution }) => <tr key={id}>
          <th scope="row">{id.replace('_', '-')}</th>
          <td>{execution.skill ? (zh ? skillNameZh(execution.skill) : execution.skill) : '—'}</td>
          <td><span className={'execution-record-status ' + (snapshot.stale || stopped ? 'unknown' : execution.status || 'unknown')}>{statusLabel(execution)}</span></td>
        </tr>)}</tbody>
      </table></div>
      {!rows.length && <p className="task-summary-note">{zh ? '暂无飞机执行记录。' : 'No aircraft execution records.'}</p>}
    </div>
    <div className="commander-report">
      <span>{zh ? 'AI智能参谋报告' : 'AI Staff Report'}</span>
      <p>{localizeCommunication(progress.latest_report || progress.strategy)}</p>
    </div>
  </section>
}
