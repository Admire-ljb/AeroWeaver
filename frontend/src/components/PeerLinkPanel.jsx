export default function PeerLinkPanel({ links, language }) {
  const zh = language === 'zh'
  const active = links.filter(link => link.status === 'active')
  return <details className="comm-network-strip comm-network-fold">
    <summary>
      <span className="comm-network-chevron" aria-hidden="true">▸</span>
      <strong>{active.length
        ? active.length + (zh ? ' 条活动同伴链路' : ' active peer links')
        : (zh ? '暂无活动同伴链路记录' : 'No active peer links reported')}</strong>
      <span className="comm-network-expand">{zh ? '展开详情' : 'Show details'}</span>
      <span className="comm-network-collapse">{zh ? '收起' : 'Hide'}</span>
    </summary>
    <div className="comm-link-list" role="region" aria-label={zh ? '同伴链路详情' : 'Peer link details'} tabIndex={0}>
      {active.map(link => <span className="comm-link" key={link.id}>
        {String(link.source).replace('_', '-')} ↔ {String(link.target).replace('_', '-')}
      </span>)}
      {!active.length && <span className="comm-link idle">{zh
        ? '不含任务下达者与 AI智能参谋的消息，不代表控制台断线。'
        : 'Excludes operator and staff messages; this does not indicate a console disconnect.'}</span>}
    </div>
  </details>
}
