import AircraftGlyph from './AircraftGlyph'
import { isFleetRole, isPursuitTask, markerColor, ROLE_COLORS, ROLE_DUTIES, roleLabel, teamFor, teamLabel, TEAM_COLORS } from '../missionPresentation'

export default function MissionBriefing({ task, language }) {
  if (!task) return null
  const zh = language === 'zh'
  const world = task.task_id === 'world_communication'
  const pursuit = task.task_id === 'pursuit'
  const title = world ? (zh ? '世界通信 · 协同追捕与觅食' : 'World communication · Pursuit & foraging')
    : pursuit ? (zh ? '多机追逃' : 'Pursuit & evasion') : task.title
  const status = { running: ['进行中', 'Running'], cancelled: ['已停止', 'Stopped'],
    complete: ['已完成', 'Complete'], horizon: ['轮次结束', 'Horizon reached'],
    error: ['任务异常', 'Error'], ready: ['准备就绪', 'Ready'] }
  const metrics = task.metrics || {}
  return <section className="mission-briefing" aria-label={zh ? '当前任务说明' : 'Mission briefing'}>
    <div className="mission-briefing-heading">
      <div><small>{zh ? '当前任务 · MOCK 仿真' : 'CURRENT MISSION · MOCK'}</small><h3>{title}</h3></div>
      <span className={task.status === 'running' ? 'mission-state running' : 'mission-state'}>
        {status[task.status]?.[zh ? 0 : 1] || task.status} · {zh ? '第 ' : 'Round '}{task.round ?? 0}{zh ? ' 轮' : ''}
      </span>
    </div>
    {isPursuitTask(task) ? <>
      <div className="mission-objectives">
        <p className="friendly"><strong>{zh ? '蓝方目标' : 'Blue objective'}</strong>
          {world ? (zh ? '领导者共享红方位置，追捕者协同接近觅食者。' : 'The leader shares target locations; pursuers close in on foragers.')
            : (zh ? '追捕者协同接近逃逸者，形成捕获。' : 'Pursuers coordinate to capture evaders.')}</p>
        <p className="opposing"><strong>{zh ? '红方目标' : 'Red objective'}</strong>
          {world ? (zh ? '觅食者寻找食物，利用森林掩护并躲避追捕。' : 'Foragers seek food, use forest cover, and evade pursuit.')
            : (zh ? '逃逸者保持移动，躲避蓝方追捕。' : 'Evaders keep moving to avoid capture.')}</p>
      </div>
      <p className="mission-rule">{world
        ? (zh ? '结束规则：达到设定轮数或手动停止；接触红方不会自动判胜。食物可重复访问。' : 'Ends at the round limit or manual stop; contact is not a victory. Food can be revisited.')
        : (zh ? '捕获规则：每名逃逸者附近 6 米内至少有 2 名追捕者。' : 'Capture requires at least two pursuers within 6 m of each evader.')}</p>
    </> : <p className="mission-rule">{task.objective}</p>}
    {world && <div className="mission-metrics" aria-label={zh ? '任务实时指标' : 'Live mission metrics'}>
      <span title={zh ? '当前距离小于 3 米的追捕方—觅食方配对数量，不是累计捕获数' : 'Current pursuit–forager pairs within 3 m; not captures'}>
        <b>{metrics.pursuit_contacts ?? 0}</b>{zh ? '当前接触对数' : 'Current contacts'}</span>
      <span title={zh ? '重复到访同一个食物点也会计数' : 'Repeat visits to the same food count'}>
        <b>{metrics.food_visits ?? 0}</b>{zh ? '累计食物访问' : 'Food visits'}</span>
      <span><b>{metrics.foragers_in_cover ?? 0}</b>{zh ? '掩护中红方无人机' : 'Foragers in cover'}</span>
    </div>}
  </section>
}

export function TeamRoster({ uavs, task, language, selectedUavId, onSelectUav, total, fleet }) {
  if (fleet) {
    return <FleetRoster uavs={uavs} language={language} selectedUavId={selectedUavId} onSelectUav={onSelectUav}
      total={total ?? uavs.length} />
  }
  const zh = language === 'zh'
  const groups = ['friendly', 'opposing', 'neutral'].map(team => ({
    team, members: uavs.filter(uav => teamFor(task, uav.role) === team),
  })).filter(group => group.members.length)
  return <section className="team-roster" aria-label={zh ? '阵营与无人机列表' : 'Teams and UAVs'}>
    <div className="team-roster-heading">
      <strong>{zh ? '阵营与角色' : 'Teams & roles'}</strong>
      <small>{isPursuitTask(task)
        ? (zh ? '蓝方追捕 · 红方躲避 · 点击选择无人机' : 'Blue pursues · Red evades · Select a UAV')
        : (zh ? '点击选择无人机' : 'Select a UAV')}</small>
    </div>
    <div className="team-roster-groups">
      {groups.map(({ team, members }) => <div className={'team-roster-group ' + team} key={team}>
        <div className="team-group-title"><i className={'team-symbol ' + team} /><strong>{teamLabel(team, language)}</strong><span>{members.length}</span></div>
        <div className="team-members">{members.map(uav => <button type="button" key={uav.id}
          className={selectedUavId === uav.id ? 'team-member selected' : 'team-member'}
          aria-pressed={selectedUavId === uav.id} onClick={() => onSelectUav(uav)}
          style={{ '--team-color': TEAM_COLORS[team] }}>
          <strong>{uav.id}</strong><small>{roleLabel(uav.role, language)}</small>
        </button>)}</div>
      </div>)}
    </div>
  </section>
}

/** Fixed-roster fleet (AFSIM SEAD): every aircraft with its role, who is still on scene,
 * and the duty of each role. Aircraft no longer in the simulation are not listed. */
function FleetRoster({ uavs, language, selectedUavId, onSelectUav, total }) {
  const zh = language === 'zh'
  return <section className="team-roster fleet-roster" aria-label={zh ? '编队组成与角色' : 'Fleet composition and roles'}>
    <div className="team-roster-heading">
      <strong>{zh ? 'DEAD（摧毁敌方防空） · 编队组成与角色' : 'DEAD (Destruction of Enemy Air Defenses) · Fleet composition & roles'}</strong>
      <small>{zh ? `在场 ${uavs.length} / ${total} · 点击选择无人机` : `${uavs.length} / ${total} on scene · Select a UAV`}</small>
    </div>
    <div className="team-roster-groups"><div className="team-roster-group neutral">
      <div className="team-members">{uavs.map(uav => <button type="button" key={uav.id}
        className={selectedUavId === uav.id ? 'team-member selected' : 'team-member'}
        aria-pressed={selectedUavId === uav.id} onClick={() => onSelectUav(uav)}
        style={{ '--team-color': markerColor(null, uav.role) }}
        title={ROLE_DUTIES[uav.role]?.[zh ? 0 : 1] || roleLabel(uav.role, language)}>
        <strong>{uav.id}</strong><small>{roleLabel(uav.role, language)}</small>
      </button>)}</div>
    </div></div>
    <p className="fleet-duty-legend">{Object.keys(ROLE_COLORS).map(role => <span key={role} style={{ '--uav-color': ROLE_COLORS[role] }}>
      <AircraftGlyph role={role} className="legend-aircraft" />
      {roleLabel(role, language)}：{ROLE_DUTIES[role][zh ? 0 : 1]}
    </span>)}</p>
  </section>
}
