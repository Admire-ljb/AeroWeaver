import { roleLabel, teamFor, TEAM_COLORS } from '../missionPresentation'

// Mirrors MockTask.observe/peers for the world_communication scenario.
export default function RoleCapabilities({ task, language }) {
  if (task?.task_id !== 'world_communication') return null
  const zh = language === 'zh'
  const rows = [
    { role: 'leader', radius: 100,
      sight: zh ? '可感知半径内的无人机，包括森林内目标；100 米外不可见。' : 'Sees UAVs within 100 m, including those in forests. No global vision.',
      skills: zh ? '追踪可见红方；共享目标位置。共享位置时停止自身移动，不替追捕者下指令。' : 'Pursue visible red UAVs or signal their position. Signaling stops own motion; it does not command pursuers.',
      names: 'pursue_target · signal_target' },
    { role: 'pursuer', radius: 45,
      sight: zh ? '在林外看不到林内无人机；可利用收到的位置报告，但不是实时全局视野。' : 'Outside a forest, cannot see UAVs inside forests. Can use received position reports, not a global live view.',
      skills: zh ? '追踪可见红方，或飞向队友报告的位置；不能觅食。' : 'Pursue visible red UAVs or follow a peer-reported position. Cannot forage.',
      names: 'pursue_target · follow_peer' },
    { role: 'forager', radius: 45,
      sight: zh ? '在林外同样看不到林内无人机；食物和森林也需在 45 米内才能直接感知。' : 'Outside a forest, also cannot see UAVs inside forests. Food and forest objects must be within 45 m.',
      skills: zh ? '寻找食物、进入掩护、躲避可见蓝方；可把动作意图告知附近红方。' : 'Seek food, seek cover or evade visible blue UAVs; share action intent with nearby red peers.',
      names: 'seek_food · seek_cover · evade_peer' },
  ]
  return <details className="role-capabilities" open>
    <summary>{zh ? '角色能力边界' : 'Role capability limits'}<small>{zh ? '领导者 100 m · 其他 45 m · 通信 55 m（半径）' : 'Leader 100 m · Others 45 m · Comms 55 m (radii)'}</small></summary>
    <div className="role-capability-grid">
      {rows.map(row => <article key={row.role} style={{ '--team-color': TEAM_COLORS[teamFor(task, row.role)] }}>
        <h4>{row.role === 'forager' ? (zh ? '红方' : 'Red') : (zh ? '蓝方' : 'Blue')} · {roleLabel(row.role, language)}</h4>
        <strong>{zh ? '感知半径 ' : 'Sensing radius '}{row.radius} m</strong>
        <p>{row.sight}</p><p>{row.skills}</p><code>{row.names}</code>
      </article>)}
    </div>
    <p className="capability-shared">{zh
      ? '感知是“自己直接发现目标”，通信是“和队友交换消息”，是两套独立规则。例如追捕者与蓝方队友相距 50 米：超出 45 米感知半径，仍在 55 米通信半径内，因此可收到队友消息。通信不能直接发现红方，也不会扩大自身感知半径。'
      : 'Sensing directly detects targets; communication exchanges messages with teammates. A blue teammate 50 m from a pursuer is outside its 45 m sensing radius but inside its 55 m communication radius. Messaging cannot directly detect red UAVs or extend sensing range.'}</p>
    <p className="capability-shared">{zh
      ? '通信限制：只向 55 米内的同阵营成员发送，无跨阵营通信或自动中继。位置报告是发送时的快照。三类角色还可探索、保持位置。'
      : 'Communication is same-team only within 55 m, without automatic relay. Position reports are snapshots. All three roles may also explore or hold.'}</p>
    <p className="capability-shared">{zh
      ? '森林规则：仅过滤“观察者在林外、目标在林内”的无人机感知；领导者例外。观察者自身在森林内时，此过滤不生效。进入掩护不等于对蓝方领导者隐身。'
      : 'Forest rule: UAVs inside forests are hidden from outside observers, except the leader. This filter does not apply to observers inside a forest. Cover does not hide red UAVs from the blue leader.'}</p>
  </details>
}

export function CapabilityRangeOverlay({ task, uavs, uav, showSensing, showCommunication }) {
  if (task?.task_id !== 'world_communication') return null
  const blueUavs = uavs.filter(item => ['leader', 'pursuer'].includes(item.role))
  // Positions come from every world-state update, using the map's 2 m / percent projection.
  return <g className="capability-ranges">
    {showSensing && blueUavs.map(item => {
      const radius = item.role === 'leader' ? 100 : 45
      return <g key={item.id} data-uav={item.id} data-sensing-radius={radius} style={{ color: TEAM_COLORS.friendly }}>
        <circle className={'sensing-range ' + item.role} cx={item.x} cy={item.y} r={radius / 2}>
          <title>{item.id + ' · ' + radius + ' m'}</title>
        </circle>
        <circle className="range-center" cx={item.x} cy={item.y} r="0.45" />
      </g>
    })}
    {showCommunication && uav && <circle className="communication-range"
      data-uav={uav.id} data-communication-radius="55" cx={uav.x} cy={uav.y} r={55 / 2} />}
  </g>
}

export function CapabilityRangeLegend({ task, uavs, uav, language, visible, onToggle, communicationVisible, onToggleCommunication }) {
  if (task?.task_id !== 'world_communication') return null
  const zh = language === 'zh'
  const blueUavs = uavs.filter(item => ['leader', 'pursuer'].includes(item.role))
  return <div className="capability-range-legend">
    <div><strong>{zh ? '蓝方感知边界 · 随无人机位置实时更新' : 'Blue sensing boundaries · Follow live positions'}</strong>
      <div className="live-range-members">{blueUavs.map(item => <span key={item.id}>
        <i className={'range-key ' + item.role} />{item.id} · {roleLabel(item.role, language)} {item.role === 'leader' ? 100 : 45} m
      </span>)}</div></div>
    <div className="range-toggle-buttons">
      <button type="button" onClick={onToggle} aria-pressed={visible}>{visible ? (zh ? '隐藏蓝方感知边界' : 'Hide blue sensing') : (zh ? '显示蓝方感知边界' : 'Show blue sensing')}</button>
      <button type="button" onClick={onToggleCommunication} aria-pressed={communicationVisible}>
        {communicationVisible ? (zh ? '隐藏通信范围' : 'Hide comms') : (zh ? '显示通信范围' : 'Show comms')}{uav ? ' · ' + uav.id : ''}
      </button>
    </div>
    <small>{zh
      ? '蓝色粗实线：领导者感知 100 米；蓝色细实线：每名追捕者感知 45 米。通信范围单独开关：显示选中无人机周围 55 米的白色虚线。感知与通信互不替代，森林遮蔽规则仍适用。'
      : 'Thick blue: leader sensing, 100 m. Thin blue: each pursuer, 45 m. The separate comms toggle shows a white dashed 55 m boundary for the selected UAV. Sensing and messaging are different; forest occlusion still applies.'}</small>
    <small>{zh ? '全局地图是操作员视角，不代表智能体全知。边界使用地图的平面坐标比例绘制。' : 'The global operator map is not agent omniscience. Boundaries follow the map’s planar coordinate scale.'}</small>
  </div>
}
