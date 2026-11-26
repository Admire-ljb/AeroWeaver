import { useEffect, useLayoutEffect, useRef } from 'react'
import { layoutUavLabels, markerColor, roleLabel, teamFor } from '../missionPresentation'

// Callout boxes glide onto their layout targets instead of teleporting, and the
// leader line is pinned to the same eased point so box and line stay joined.
// Zoom / pan re-anchor the whole map at once, so those jumps land instantly.
const GLIDE_TAU_MS = 120
const SNAP_JUMP_PX = 200

export default function MapUavLabels({ uavs, task, language, viewport, mapSize, selectedUavId, onSelectUav }) {
  const previousRef = useRef(null)
  // Sticky placement: remember the last layout together with the viewport it was
  // made in, so the next layout prefers each label's previous spot (and carries
  // it along on pan/zoom) instead of reshuffling on every telemetry tick.
  // The memory is animation bookkeeping read back on the next render on purpose.
  // eslint-disable-next-line react-hooks/refs
  const labels = layoutUavLabels(uavs, viewport, mapSize, previousRef.current)
  const targetRef = useRef(labels)
  const boxRef = useRef(new Map())
  const lineRef = useRef(new Map())
  const glideRef = useRef(new Map())
  const viewRef = useRef(null)
  useLayoutEffect(() => {
    targetRef.current = labels
    const view = viewRef.current
    if (view && (view.scale !== viewport.scale || view.x !== viewport.x || view.y !== viewport.y)) {
      for (const label of labels) {
        const eased = glideRef.current.get(label.uav.id)
        if (eased) { eased.x = label.x; eased.y = label.y }
      }
    }
    viewRef.current = viewport
    previousRef.current = {
      viewport, size: mapSize,
      items: new Map(labels.map((label) => [label.uav.id, {
        cx: label.x + label.width / 2, cy: label.y + label.height / 2,
        ax: label.anchorX, ay: label.anchorY,
      }])),
    }
    // Apply the eased positions before the browser paints this render, so a
    // mid-glide label never flashes to its new target for one frame.
    for (const label of labels) {
      let eased = glideRef.current.get(label.uav.id)
      if (!eased) {
        eased = { x: label.x, y: label.y }
        glideRef.current.set(label.uav.id, eased)
      }
      const box = boxRef.current.get(label.uav.id)
      if (box) box.style.transform = `translate3d(${eased.x}px, ${eased.y}px, 0)`
      const line = lineRef.current.get(label.uav.id)
      if (line) {
        line.setAttribute('x2', String(Math.max(eased.x, Math.min(eased.x + label.width, label.anchorX))))
        line.setAttribute('y2', String(Math.max(eased.y, Math.min(eased.y + label.height, label.anchorY))))
      }
    }
  })

  useEffect(() => {
    let frame
    let lastNow = performance.now()
    const draw = (now) => {
      const dt = Math.min(100, Math.max(4, now - lastNow))
      lastNow = now
      const alpha = 1 - Math.exp(-dt / GLIDE_TAU_MS)
      const glide = glideRef.current
      const seen = new Set()
      for (const label of targetRef.current) {
        const id = label.uav.id
        seen.add(id)
        const eased = glide.get(id)
        if (!eased) continue
        if (Math.hypot(label.x - eased.x, label.y - eased.y) > SNAP_JUMP_PX) {
          eased.x = label.x
          eased.y = label.y
        } else {
          eased.x += (label.x - eased.x) * alpha
          eased.y += (label.y - eased.y) * alpha
        }
        const box = boxRef.current.get(id)
        if (box) box.style.transform = `translate3d(${eased.x}px, ${eased.y}px, 0)`
        const line = lineRef.current.get(id)
        if (line) {
          line.setAttribute('x2', String(Math.max(eased.x, Math.min(eased.x + label.width, label.anchorX))))
          line.setAttribute('y2', String(Math.max(eased.y, Math.min(eased.y + label.height, label.anchorY))))
        }
      }
      for (const id of glide.keys()) {
        if (!seen.has(id)) { glide.delete(id); boxRef.current.delete(id); lineRef.current.delete(id) }
      }
      frame = requestAnimationFrame(draw)
    }
    frame = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(frame)
  }, [])

  const zh = language === 'zh'
  return <div className="map-uav-labels">
    <svg width="100%" height="100%" aria-hidden="true">
      {labels.map(label => {
        const color = markerColor(task, label.uav.role)
        return <g key={label.uav.id}>
          <line x1={label.anchorX} y1={label.anchorY} x2={label.anchorX} y2={label.anchorY} stroke={color}
            ref={(node) => { if (node) lineRef.current.set(label.uav.id, node); else lineRef.current.delete(label.uav.id) }} />
          <circle cx={label.anchorX} cy={label.anchorY} r="2.5" fill={color} />
        </g>
      })}
    </svg>
    {labels.map(({ uav, width, height }) => {
      const team = teamFor(task, uav.role)
      // A fixed-roster fleet (AFSIM SEAD) is coloured by role; the mock tasks keep their team colours.
      const color = markerColor(task, uav.role)
      const side = team === 'friendly' ? (zh ? '蓝方' : 'Blue')
        : team === 'opposing' ? (zh ? '红方' : 'Red') : ''
      return <button type="button" key={uav.id}
        ref={(node) => { if (node) boxRef.current.set(uav.id, node); else boxRef.current.delete(uav.id) }}
        className={'map-uav-callout ' + team + (selectedUavId === uav.id ? ' selected' : '')}
        style={{ left: 0, top: 0, width, height, '--team-color': color }}
        aria-label={[uav.id, side, roleLabel(uav.role, language)].filter(Boolean).join(' · ')}
        aria-pressed={selectedUavId === uav.id} onClick={() => onSelectUav(uav)}>
        <i className={'team-symbol ' + team} style={{ borderColor: color }} />
        <span><strong>{uav.id}</strong><small>{[side, roleLabel(uav.role, language)].filter(Boolean).join(' · ')}</small></span>
      </button>
    })}
  </div>
}
