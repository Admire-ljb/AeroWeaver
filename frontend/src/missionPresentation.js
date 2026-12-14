const ROLES = {
  leader: ['领导者', 'Leader'], pursuer: ['追捕者', 'Pursuer'],
  forager: ['觅食者', 'Forager'], evader: ['逃逸者', 'Evader'],
  searcher: ['搜索者', 'Searcher'], formation_member: ['编队成员', 'Formation'],
  speaker: ['发送者', 'Speaker'], listener: ['接收者', 'Listener'],
  sender: ['发送者', 'Sender'], receiver: ['接收者', 'Receiver'],
  eavesdropper: ['窃听者', 'Eavesdropper'], collector: ['收集者', 'Collector'],
  deposit_red: ['红色接收者', 'Red deposit'], deposit_blue: ['蓝色接收者', 'Blue deposit'],
  informed: ['知情者', 'Informed'], adversary: ['对手', 'Adversary'],
  // Fixed-roster fleet (AFSIM SEAD); the roles come from the adapter, not from a mock task.
  isr: ['侦察机', 'ISR'], arm: ['反辐射无人机', 'AR-UAV'], striker: ['重型战斗机', 'Heavy fighter'],
}
export const TEAM_COLORS = { friendly: '#55aaff', opposing: '#ff626b', neutral: '#b2d1e4' }
// Fleet roles: marker/label colour, tag inside the marker, and the duty shown to the operator.
export const ROLE_COLORS = { isr: '#4ade80', arm: '#fbbf24', striker: '#c084fc' }
export const ROLE_TAGS = { isr: '侦', arm: '反', striker: '重' }
// Red-force ground nodes (AFSIM SEAD): target_type → [zh, en] label for map icons.
export const TARGET_TYPES = {
  surveillance_radar: ['预警雷达', 'EW Radar'],
  fire_control_radar: ['火控雷达', 'FC Radar'],
  command_post: ['指挥所', 'Cmd Post'],
  sam_launcher: ['SAM 阵地', 'SAM Site'],
}
export function targetTypeLabel(type, language) {
  return TARGET_TYPES[type]?.[language === 'zh' ? 0 : 1] || String(type || '').replaceAll('_', ' ')
}
export const ROLE_DUTIES = {
  isr: ['前出侦察、态势感知、毁伤评估', 'Reconnaissance, situational awareness, damage assessment'],
  arm: ['组成反辐射突击集群机动至集结点待命；ISR 标记存活雷达后集群动态认领并撞击（已摧毁目标自动跳过）', 'Form an anti-radiation strike cluster and hold at the assembly point; once ISR marks a surviving radar, members dynamically claim and strike it (destroyed targets are skipped)'],
  striker: ['防区外待机，获人工清场许可后打击残余地空导弹与指挥所', 'Holds outside the SAM ring; strikes residual SAMs and the command post only after human clearance'],
}
export const isFleetRole = (role) => Boolean(ROLE_COLORS[role])
export function roleLabel(role, language) {
  return ROLES[role]?.[language === 'zh' ? 0 : 1] || role?.replaceAll('_', ' ') || (language === 'zh' ? '未分配角色' : 'Unassigned')
}
export function isPursuitTask(task) {
  return ['world_communication', 'pursuit'].includes(task?.task_id)
}
export function markerColor(task, role) {
  return ROLE_COLORS[role] || TEAM_COLORS[teamFor(task, role)]
}
export function teamFor(task, role) {
  if (!isPursuitTask(task)) return 'neutral'
  if (['leader', 'pursuer'].includes(role)) return 'friendly'
  if (['forager', 'evader'].includes(role)) return 'opposing'
  return 'neutral'
}
export function teamLabel(team, language) {
  const labels = { friendly: ['蓝方 · 追捕方', 'Blue · Pursuit'], opposing: ['红方 · 躲避方', 'Red · Evasion'], neutral: ['机群', 'Fleet'] }
  return labels[team][language === 'zh' ? 0 : 1]
}
export const LABEL_WIDTH = 146
export const LABEL_HEIGHT = 44
// Sticky labels: how strongly a box prefers its previous attachment over a
// fresh placement. 0.6 keeps the old attachment until a new candidate is
// clearly better, so callouts stop reshuffling on every telemetry tick.
const LABEL_STICKINESS = 0.6
// Tie-break in favour of the carried-forward attachment: without it a grid
// slot drifting fractionally nearer the anchor out-scores the ride spot by
// hundredths of a pixel and nudges the box every so often.
const RIDE_BONUS_PX = 2
const clamp = (n, min, max) => Math.max(min, Math.min(max, n))
const overlaps = (a, b, gap = 7) => a.x < b.x + b.width + gap && a.x + a.width + gap > b.x && a.y < b.y + b.height + gap && a.y + a.height + gap > b.y

// Previous placements were made against the previous anchors and viewport.
// Re-project each stored box centre and anchor into the current frame. Two
// things can then have moved: the map (pan/zoom), which carries grid-fallback
// boxes along, and the aircraft themselves, which carry anchor-relative boxes.
function previousLabelItems(previous, viewport, size) {
  if (!previous?.items?.size || !previous.viewport || !previous.size) return null
  const oldW = Number(previous.size.width), oldH = Number(previous.size.height)
  const oldScale = Number(previous.viewport.scale)
  const newW = Number(size.width), newH = Number(size.height)
  if (!(oldW > 0) || !(oldH > 0) || !(oldScale > 0) || !(newW > 0) || !(newH > 0)) return null
  const project = (px, py) => {
    const pctX = (px - Number(previous.viewport.x)) / (oldW * oldScale) * 100
    const pctY = (py - Number(previous.viewport.y)) / (oldH * oldScale) * 100
    return [pctX / 100 * newW * Number(viewport.scale) + Number(viewport.x),
      pctY / 100 * newH * Number(viewport.scale) + Number(viewport.y)]
  }
  const items = new Map()
  for (const [id, item] of previous.items) {
    const [bx, by] = project(item.cx, item.cy)
    const [ax, ay] = project(item.ax, item.ay)
    if ([bx, by, ax, ay].every(Number.isFinite)) items.set(id, { bx, by, ax, ay })
  }
  return items.size ? items : null
}

// Labels use screen pixels; anchors remain at the true map coordinates.
// Placing each rectangle independently keeps all members of a cluster selectable.
// `previous` (the last layout plus the viewport it was made in) makes placement
// sticky in the frame that matters: a box riding its aircraft keeps the same
// offset from the moved anchor, a box parked on the grid keeps its map spot,
// and only a real conflict (overlap, eviction) re-solves the attachment.
export function layoutUavLabels(uavs, viewport, size, previous) {
  const width = Number(size.width), height = Number(size.height)
  if (width < LABEL_WIDTH + 16 || height < 200) return []
  const top = 112, bottom = height - LABEL_HEIGHT - 44
  const anchors = uavs.map(uav => ({
    uav, x: uav.x / 100 * width * viewport.scale + viewport.x,
    y: uav.y / 100 * height * viewport.scale + viewport.y,
  })).filter(a => Number.isFinite(a.x) && Number.isFinite(a.y) && a.x >= 0 && a.x <= width && a.y >= 0 && a.y <= height)
    .sort((a, b) => a.uav.id.localeCompare(b.uav.id, undefined, { numeric: true }))
  const previousItems = previousLabelItems(previous, viewport, size)
  const placed = []
  for (const anchor of anchors) {
    const prev = previousItems?.get(anchor.uav.id)
    // Where the previous box should be now: same offset from its moved anchor
    // (a riding box) or the same map position (a grid box). Candidates score
    // against the nearer expectation.
    const rideX = prev ? anchor.x + prev.bx - prev.ax : 0
    const rideY = prev ? anchor.y + prev.by - prev.ay : 0
    const sticky = (cx, cy) => {
      if (!prev) return 0
      return Math.min(Math.hypot(cx - rideX, cy - rideY), Math.hypot(cx - prev.bx, cy - prev.by))
    }
    const candidates = []
    const add = (x, y) => candidates.push({
      x: clamp(x, 8, width - LABEL_WIDTH - 8),
      y: clamp(y, top, bottom), width: LABEL_WIDTH, height: LABEL_HEIGHT,
    })
    if (prev) {
      // The carried-forward attachment competes directly: same offset from the
      // moved anchor (or same map spot), so an unobstructed box rides its
      // aircraft exactly instead of snapping between discrete ring angles.
      add(rideX - LABEL_WIDTH / 2, rideY - LABEL_HEIGHT / 2)
      candidates[candidates.length - 1].isRide = true
    }
    for (const radius of [40, 88, 146, 212, 290]) {
      for (let i = 0; i < 16; i++) {
        const angle = -Math.PI / 2 + i * Math.PI / 8
        add(anchor.x + Math.cos(angle) * radius - LABEL_WIDTH / 2,
          anchor.y + Math.sin(angle) * radius - LABEL_HEIGHT / 2)
      }
    }
    // A bounded grid provides room for dense 10-UAV clusters, including at edges.
    for (let y = top; y <= bottom; y += LABEL_HEIGHT + 9) {
      for (let x = 8; x <= width - LABEL_WIDTH - 8; x += LABEL_WIDTH + 9) add(x, y)
    }
    const scored = candidates.map(box => ({
      ...box,
      score: Math.hypot(box.x + LABEL_WIDTH / 2 - anchor.x, box.y + LABEL_HEIGHT / 2 - anchor.y)
        + LABEL_STICKINESS * sticky(box.x + LABEL_WIDTH / 2, box.y + LABEL_HEIGHT / 2)
        + placed.filter(other => overlaps(box, other)).length * 100000
        + anchors.filter(a => overlaps(box, { x: a.x - 13, y: a.y - 13, width: 26, height: 26 }, 2)).length * 5000,
    })).map(box => (box.isRide ? { ...box, score: box.score - RIDE_BONUS_PX } : box))
      .sort((a, b) => a.score - b.score)
    const { isRide: _ride, ...best } = scored[0]
    placed.push({ ...best, uav: anchor.uav, anchorX: anchor.x, anchorY: anchor.y })
  }
  // If greedy placements fragment a small viewport, repack into disjoint cells.
  if (placed.some((a, i) => placed.slice(i + 1).some(b => overlaps(a, b, 0)))) {
    const slots = []
    for (let y = top; y <= bottom; y += LABEL_HEIGHT + 9) {
      for (let x = 8; x <= width - LABEL_WIDTH - 8; x += LABEL_WIDTH + 9) {
        slots.push({ x, y, width: LABEL_WIDTH, height: LABEL_HEIGHT })
      }
    }
    if (slots.length >= anchors.length) return anchors.map(anchor => {
      const prev = previousItems?.get(anchor.uav.id)
      const rideX = prev ? anchor.x + prev.bx - prev.ax : 0
      const rideY = prev ? anchor.y + prev.by - prev.ay : 0
      const cost = slot => Math.hypot(slot.x + LABEL_WIDTH / 2 - anchor.x, slot.y + LABEL_HEIGHT / 2 - anchor.y)
        + (prev ? LABEL_STICKINESS * Math.min(
          Math.hypot(slot.x + LABEL_WIDTH / 2 - rideX, slot.y + LABEL_HEIGHT / 2 - rideY),
          Math.hypot(slot.x + LABEL_WIDTH / 2 - prev.bx, slot.y + LABEL_HEIGHT / 2 - prev.by)) : 0)
      slots.sort((a, b) => cost(a) - cost(b))
      return { ...slots.shift(), uav: anchor.uav, anchorX: anchor.x, anchorY: anchor.y }
    })
  }
  return placed
}
