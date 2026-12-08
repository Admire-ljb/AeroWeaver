import TargetGlyph from './TargetGlyph'
import { TEAM_COLORS, targetTypeLabel } from '../missionPresentation'

// Red-force ground nodes on the mission map (AFSIM SEAD `world_state.targets`).
// Display rules (operator preference): no persistent labels, no frames, destroyed
// nodes are removed from the map entirely (the right-hand target list keeps the
// battle-damage record). Identity shows in a screen-space HTML callout on hover
// (TargetCallout, rendered by MissionMap) — the same crisp overlay style as the
// UAV hover labels. Unobserved contacts stay dimmed with a "?" mark.
//
// The markers live in a screen-space layer OUTSIDE the scaled `.map-world`
// (same coordinate math as the hover callouts): the glyph SVG is rasterized at
// final screen size, so it stays sharp at any zoom level and device pixel ratio.
// Inside the scaled layer the browser stretches the layer texture at a stale
// raster scale after wheel zooming, which visually blurred the glyph. Symbol
// size still follows the map panel size (not the zoom), matching the previous
// C2-map constant-size convention.
const GLYPH_SIZE_RATIO = 0.0464 // 80-unit silhouette ≈ 36-38 px on the ~800 px map stage

export default function TargetOverlay({ targets, language, viewport, mapSize, strikePhases, onHoverTarget }) {
  const alive = Array.isArray(targets) ? targets.filter((t) => t?.status !== 'destroyed') : []
  const width = Number(mapSize?.width) || 0
  const height = Number(mapSize?.height) || 0
  if (alive.length === 0 || width <= 0 || height <= 0) return null
  const scale = Number(viewport?.scale) || 1
  const glyphSize = Math.round(Math.min(44, Math.max(28, width * GLYPH_SIZE_RATIO)))

  // Map percent → screen px inside `.city-map`; identical to the TargetCallout anchor.
  const toScreen = (xPct, yPct) => [
    xPct / 100 * width * scale + (Number(viewport?.x) || 0),
    yPct / 100 * height * scale + (Number(viewport?.y) || 0),
  ]

  return <div className="map-target-layer" aria-hidden="false">
    {alive.map((target) => {
      const position = Array.isArray(target?.position) ? target.position : []
      const xPct = 50 + (Number(position[1]) || 0) / 2
      const yPct = 50 - (Number(position[0]) || 0) / 2
      const observed = Boolean(target?.observed)
      const id = String(target?.target_id || '')
      const [px, py] = toScreen(xPct, yPct)
      // 打击中投影（黑板 shots/arm_impact 的 BDA 窗口）：脉冲虚线环 + "打击中"徽标，
      // title 区分"已发射·待战果评估"与"撞击在飞"。
      const strike = strikePhases?.[id]
      const zh = language === 'zh'
      const strikeTitle = strike === 'impacting'
        ? (zh ? '撞击在飞' : 'Impact in flight')
        : (zh ? '已发射 · 待战果评估' : 'Shot fired — battle-damage assessment pending')
      return (
        <div key={id || 'target'}
          className={`map-target-marker ${observed ? 'observed' : 'unobserved'} ${strike ? 'striking' : ''}`}
          style={{ transform: `translate3d(${px}px, ${py}px, 0) translate(-50%, -50%)`, '--team-color': TEAM_COLORS.opposing }}
          onMouseEnter={() => onHoverTarget?.(target, px, py)}
          onMouseLeave={() => onHoverTarget?.(null)}>
          <svg width={glyphSize} height={glyphSize} viewBox="0 0 80 80" aria-hidden="true">
            <TargetGlyph type={target?.target_type} />
          </svg>
          {strike && <span className="target-strike-badge" title={strikeTitle} aria-label={strikeTitle}
            aria-hidden="false">{zh ? '打击中' : 'ENGAGED'}</span>}
          {!observed && <span className="target-unknown-badge" aria-hidden="true">?</span>}
        </div>
      )
    })}
  </div>
}

// Screen-space hover callout for one red-force node — structural twin of the UAV
// hover callout (MapUavLabels): circle icon, node id, red type text below. Rendered
// outside the transformed map layers, so text stays crisp at any zoom level.
export function TargetCallout({ target, language, anchorX, anchorY }) {
  if (!target) return null
  const zh = language === 'zh'
  const observed = Boolean(target.observed)
  const typeLabel = observed
    ? targetTypeLabel(target.target_type, language)
    : (zh ? '未探测目标' : 'Undetected contact')
  const name = observed ? String(target.target_id || '') : '?'
  return <div className="map-uav-callout map-target-callout" role="tooltip"
    style={{
      transform: `translate3d(${Math.max(6, anchorX)}px, ${Math.max(6, anchorY - 54)}px, 0)`,
      '--team-color': TEAM_COLORS.opposing,
    }}>
    <i className="target-callout-dot" aria-hidden="true" />
    <span><strong>{name}</strong><small>{typeLabel}</small></span>
  </div>
}
