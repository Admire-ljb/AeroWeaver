import { useEffect, useRef, useState } from 'react'
const KEY = 'aw-ui-v2-skill-zoom'
const clamp = (n) => Math.max(80, Math.min(220, n))
export default function ZoomSurface({ language, children }) {
  const zh = language === 'zh'
  const viewport = useRef(null)
  const [percent, setPercent] = useState(() => {
    try {
      const saved = Number(localStorage.getItem(KEY))
      return Number.isFinite(saved) && saved >= 80 && saved <= 220 ? saved : 125
    } catch { return 125 }
  })
  useEffect(() => {
    try { localStorage.setItem(KEY, String(percent)) } catch { /* Optional storage. */ }
  }, [percent])
  useEffect(() => {
    const el = viewport.current
    if (!el) return
    const wheel = (event) => {
      if (event.altKey || event.deltaY === 0) return
      if (event.target.closest('input, textarea, select, [contenteditable="true"]')) return
      event.preventDefault()
      event.stopPropagation()
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1)
      const change = Math.min(10, Math.max(1, Math.abs(delta) / 10))
      setPercent((n) => clamp(Math.round(n + (delta < 0 ? change : -change))))
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [])
  return <div className="skill-zoom-surface">
    <div className="skill-zoom-toolbar" role="group" aria-label={zh ? 'Skill 缩放' : 'Skill zoom'}>
      <span>{zh ? '滚轮缩放 · Alt+滚轮滚动' : 'Wheel zoom · Alt+wheel scroll'}</span>
      <button type="button" aria-label={zh ? '缩小 Skill 字体' : 'Zoom out Skill'} disabled={percent <= 80} onClick={() => setPercent((n) => clamp(n - 10))}>−</button>
      <output aria-live="polite">{percent}%</output>
      <button type="button" aria-label={zh ? '放大 Skill 字体' : 'Zoom in Skill'} disabled={percent >= 220} onClick={() => setPercent((n) => clamp(n + 10))}>+</button>
      <button type="button" onClick={() => setPercent(100)}>{zh ? '复位' : 'Reset'}</button>
    </div>
    <div className="skill-zoom-viewport" ref={viewport} tabIndex={0} aria-label={zh ? '可缩放的技能与上下文' : 'Zoomable skills and context'}>
      <div className="skill-zoom-content" style={{ zoom: percent / 100 }}>{children}</div>
    </div>
  </div>
}
