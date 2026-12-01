import { useState } from 'react'
import { communicationNodeLabel, groupCommunicationMessages, localizeCommunication } from '../communicationDisplay'

export default function CommunicationFeed({ messages, language, selectedAgentId, formatTime }) {
  const zh = language === 'zh'
  const [mode, setMode] = useState('grouped')
  const [expanded, setExpanded] = useState({})
  const groups = groupCommunicationMessages(messages)
  const isOpen = (key) => expanded[key] ?? (key === 'global' || key === selectedAgentId)
  const label = (key) => key === 'global' ? (zh ? '任务下达与总体反馈' : 'Mission & overall feedback')
    : key === 'peers' ? (zh ? '无人机间通信' : 'Peer messages')
    : communicationNodeLabel(key, language) + (zh ? ' · 任务与回复' : ' · Assignments & replies')
  const renderMessage = (message, index) => {
    const tone = message.sender === 'Operator' ? 'operator' : message.sender === 'COMMANDER' ? 'commander' : 'uav'
    return <article className={'agent-message ' + tone} key={message.id || String(index)}>
      <div className="agent-message-meta">
        <strong>{communicationNodeLabel(message.sender, language)}</strong><span aria-hidden="true">→</span>
        <strong>{communicationNodeLabel(message.receiver, language)}</strong><time>{formatTime(message.ts)}</time>
      </div>
      <p>{localizeCommunication(message.content, language)}</p>
    </article>
  }
  return <div className="communication-feed">
    <div className="communication-toolbar">
      <div role="group" aria-label={zh ? '消息显示方式' : 'Message view'}>
        <button type="button" aria-pressed={mode === 'grouped'} onClick={() => setMode('grouped')}>{zh ? '按无人机分组' : 'Grouped'}</button>
        <button type="button" aria-pressed={mode === 'timeline'} onClick={() => setMode('timeline')}>{zh ? '时间顺序' : 'Timeline'}</button>
      </div>
      {mode === 'grouped' && <div>
        <button type="button" onClick={() => setExpanded(Object.fromEntries(groups.map(g => [g.key, true])))}>{zh ? '全部展开' : 'Expand all'}</button>
        <button type="button" onClick={() => setExpanded(Object.fromEntries(groups.map(g => [g.key, false])))}>{zh ? '全部收起' : 'Collapse all'}</button>
      </div>}
    </div>
    {mode === 'timeline' ? <div className="communication-timeline">{messages.map(renderMessage)}</div>
      : groups.map(group => {
        const open = isOpen(group.key)
        const latest = group.messages.at(-1)
        const bodyId = 'communication-group-' + group.key
        return <section className="communication-group" key={group.key}>
          <button type="button" className="communication-group-heading" aria-expanded={open} aria-controls={bodyId}
            onClick={() => setExpanded(prev => ({ ...prev, [group.key]: !open }))}>
            <span aria-hidden="true">{open ? '▾' : '▸'}</span><strong>{label(group.key)}</strong>
            <span className="communication-count">{group.messages.length}{zh ? ' 条' : ' messages'}</span>
          </button>
          {!open && <div className="communication-preview">
            <span>{zh ? '最新：' : 'Latest: '}{communicationNodeLabel(latest.sender, language)} → {communicationNodeLabel(latest.receiver, language)} · {formatTime(latest.ts)}</span>
            <p>{localizeCommunication(latest.content, language)}</p>
          </div>}
          <div id={bodyId} className="communication-group-body" hidden={!open}>{open && group.messages.map(renderMessage)}</div>
        </section>
      })}
  </div>
}
