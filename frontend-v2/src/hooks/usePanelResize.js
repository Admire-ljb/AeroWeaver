import { useEffect, useRef, useState } from 'react'
const KEY = 'aw-ui-v2-right-percent'
const clamp = (n, lo = 15, hi = 85) => Math.min(hi, Math.max(lo, n))
export default function usePanelResize() {
  const [rightColPct, setRightColPct] = useState(() => {
    try {
      const n = Number(localStorage.getItem(KEY))
      return n >= 15 && n <= 85 ? n : 50
    } catch { return 50 }
  })
  const drag = useRef(null)
  const end = () => {
    drag.current = null
    document.body.classList.remove('splitter-dragging')
  }
  useEffect(() => {
    try { localStorage.setItem(KEY, String(rightColPct)) } catch { /* Optional storage. */ }
  }, [rightColPct])
  useEffect(() => () => document.body.classList.remove('splitter-dragging'), [])
  const onPointerDown = (event) => {
    if (event.button !== 0) return
    const el = event.currentTarget
    const parent = el.parentElement
    const style = getComputedStyle(parent)
    const width = parent.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
      - el.getBoundingClientRect().width - 2 * parseFloat(style.columnGap)
    if (width <= 0) return
    const initial = parent.querySelector('.right-column').getBoundingClientRect().width / width * 100
    drag.current = { x: event.clientX, width, initial, pointer: event.pointerId }
    el.setPointerCapture(event.pointerId)
    event.preventDefault()
    document.body.classList.add('splitter-dragging')
  }
  const onPointerMove = (event) => {
    const d = drag.current
    if (!d || d.pointer !== event.pointerId) return
    const lower = Math.max(15, 300 / d.width * 100)
    const upper = Math.min(85, (1 - 200 / d.width) * 100)
    if (lower <= upper) setRightColPct(clamp(d.initial - (event.clientX - d.x) / d.width * 100, lower, upper))
  }
  const onPointerUp = (event) => {
    end()
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId)
  }
  const onKeyDown = (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End', 'Enter'].includes(event.key)) return
    event.preventDefault()
    setRightColPct((n) => event.key === 'Home' ? 15 : event.key === 'End' ? 85 : event.key === 'Enter' ? 50 : clamp(n + (event.key === 'ArrowLeft' ? 2 : -2)))
  }
  return { rightColPct, splitterProps: {
    role: 'separator', tabIndex: 0, 'aria-orientation': 'vertical',
    'aria-label': '拖动调整左右面板宽度 / Resize panels',
    'aria-valuemin': 15, 'aria-valuemax': 85, 'aria-valuenow': Math.round(rightColPct),
    'aria-valuetext': '右侧面板 ' + Math.round(rightColPct) + '%',
    title: '左右拖动调整宽度 · 双击复位 · 方向键微调',
    onPointerDown, onPointerMove, onPointerUp, onPointerCancel: onPointerUp,
    onLostPointerCapture: end, onKeyDown, onDoubleClick: () => setRightColPct(50),
  } }
}
