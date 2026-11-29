import { useLayoutEffect, useRef, useState } from 'react'

export default function ScrollFeed({ children, revision, className, language }) {
  const viewport = useRef(null)
  const follow = useRef(true)
  const [atEnd, setAtEnd] = useState(true)
  useLayoutEffect(() => {
    const el = viewport.current
    if (el && follow.current) el.scrollTop = el.scrollHeight
  }, [revision])
  const onScroll = () => {
    const el = viewport.current
    follow.current = el.scrollHeight - el.clientHeight - el.scrollTop < 32
    setAtEnd(follow.current)
  }
  const latest = () => {
    follow.current = true
    setAtEnd(true)
    viewport.current.scrollTop = viewport.current.scrollHeight
  }
  return <div className="scroll-feed">
    <div ref={viewport} className={className} onScroll={onScroll} tabIndex={0}
      aria-label={language === 'zh' ? '对话与执行日志历史' : 'Dialogue and execution log history'}>{children}</div>
    {!atEnd && <button type="button" className="feed-latest" onClick={latest}>
      {language === 'zh' ? '回到最新 ↓' : 'Latest ↓'}
    </button>}
  </div>
}
