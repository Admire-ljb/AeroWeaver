export default function PeerLinkPanel({ links, uavs }) {
  const lostIds = new Set(
    (uavs || [])
      .filter((uav) => uav?.alive === false)
      .map((uav) => String(uav.robotId || uav.id || '').replace('-', '_'))
  )
  const active = (links || []).filter((link) => {
    if (link?.status !== 'active') return false
    const src = String(link.source || '').replace('-', '_')
    const dst = String(link.target || '').replace('-', '_')
    return !lostIds.has(src) && !lostIds.has(dst)
  })
  if (!active.length) {
    return (
      <div className="comm-network-strip comm-network-fold" style={{ padding: '8px 12px' }}>
        <strong>暂无活动同伴链路记录</strong>
      </div>
    )
  }
  return <details className="comm-network-strip comm-network-fold">
    <summary>
      <span className="comm-network-chevron" aria-hidden="true">▸</span>
      <strong>{active.length} 条活动同伴链路</strong>
      <span className="comm-network-expand">展开详情</span>
      <span className="comm-network-collapse">收起</span>
    </summary>
    <div className="comm-link-list" role="region" aria-label="同伴链路详情" tabIndex={0}>
      {active.map(link => <span className="comm-link" key={link.id}>
        {String(link.source).replace('_', '-')} ↔ {String(link.target).replace('_', '-')}
      </span>)}
    </div>
  </details>
}
