import { localizeCommunication } from './communicationDisplay.js'

// Canonical Chinese names aligned by skill ID with the supplied role-tool inventory.
// Read-only presentation: never use these labels to construct execution requests.
export const SKILL_NAMES_ZH = {
  create_composite_skill: '创建组合技能',
  sead_recon_patrol: '前沿侦察巡逻',
  sead_aru_standby: 'AR-UAV进入待命空域',
  sead_decoy_strike: '反辐射雷达目标撞击',
  sead_standoff_hold: '防区外待命',
  sead_await_clearance: '待机等待清场',
  sead_strike: '滑翔弹打击',
  sead_rtb: '返航',
  report: '战况报告',
  alert: '发送警报',
  ask_user: '请求人工确认',
  update_map: '更新场景地图',
}
export const COMPOSITE_DESCRIPTION_ZH = '通过组合已注册的技能，创建并立即注册可复用、可执行的高级技能。不允许包含源代码或命令行指令。'
const FIELD_NAMES = {
  plan:'执行计划', step:'步骤', skill:'技能', parameters:'参数', type:'返回类型', text:'回复内容',
  reply:'回复内容', content:'内容', message:'消息', reason:'原因', reasoning:'判断依据',
  summary:'摘要', success:'是否成功', status:'状态', result:'结果', error:'错误',
  target:'目标', target_id:'目标编号', target_position:'目标位置', robot_id:'无人机编号',
  duration:'持续时间', duration_s:'耗时（秒）', speed:'速度', altitude:'高度', distance:'距离',
  level:'级别', severity:'重要程度', label:'标签', name:'名称', description:'说明',
  steps:'步骤列表', input_schema:'输入格式', version:'版本', question:'问题', priority:'优先级',
  landmark_name:'地标名称', allowed:'允许使用的技能', explanation:'说明', confidence:'置信度',
}
const VALUE_NAMES = {
  plan:'执行计划', running:'执行中', done:'已完成', success:'成功', failed:'失败',
  error:'错误', idle:'待命', pending:'等待中', cancelled:'已取消', warning:'警告',
  critical:'紧急', info:'信息', high:'高', medium:'中', low:'低', llm:'大模型', fallback:'默认计划',
}
export function skillNameZh(name) {
  return SKILL_NAMES_ZH[name] || (/^[^A-Za-z]*[\u3400-\u9fff]/.test(String(name || '')) ? name : '自定义技能（中文名称待补充）')
}
export function skillReadingText(value, language = 'zh') {
  if (language !== 'zh') return localizeCommunication(value)
  let text = localizeCommunication(value, 'zh')
  // Display the output contract in prose; keep the exact schema in the original view.
  text = text.replace(/^\s*4[.．、]\s*只输出一个 JSON 代码块，格式：.*$/gm, '4. 仅输出结构化执行计划，包含步骤序号、技能名称和参数。')
  text = text.replace('不要提问、不要征求许可、不要只回复文字——你的身体只听 JSON plan', '请直接返回结构化执行计划，不以提问、许可请求或纯文本说明代替计划')
  text = text.replace(/\b[a-z][a-z0-9_]*\b/g, token => SKILL_NAMES_ZH[token] || token)
  return text.replace(/JSON plan/g, '结构化执行计划').replace(/\bJSON\b/g, '结构化数据')
    .replace(/\bLLM\b/g, '大模型').replace(/\bSAM\b/g, '地空导弹')
    .replace(/\bAFSIM\b/g, '仿真平台').replace(/\bCommander\b|\bCOMMANDER\b/g, 'AI智能参谋')
    .replace(/\bOperator\b|操作员/g, '任务下达者').replace(/Skill/g, '技能')
    .replace(/WORLD_MAP\.md/g, '场景地图文件')
}
export function skillDescriptionZh(entry) {
  if (entry.name === 'create_composite_skill') return COMPOSITE_DESCRIPTION_ZH
  const text = entry.description_zh || entry.description || ''
  return /[\u3400-\u9fff]/.test(text)
    ? skillReadingText(text)
    : '该技能说明尚无中文译文，可在“查看原文”中核对。'
}
export function parseModelReply(raw) {
  if (raw && typeof raw === 'object') return { ok: true, value: raw }
  const text = String(raw || '').trim()
  const fenced = text.match(/^\x60{3}(?:json)?\s*([\s\S]*?)\s*\x60{3}$/i)
  try { return { ok: true, value: JSON.parse(fenced ? fenced[1] : text) } }
  catch { return { ok: false, value: text } }
}
export function readingValue(value, field = '') {
  if (value === null || value === undefined) return '未提供'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'number') return String(value)
  if (typeof value === 'string') {
    if (field === 'skill') return skillNameZh(value)
    if (VALUE_NAMES[value]) return VALUE_NAMES[value]
    const parsed = parseModelReply(value)
    if (parsed.ok && parsed.value && typeof parsed.value === 'object') return readingValue(parsed.value)
    const text = skillReadingText(value)
    if (/^[A-Za-z0-9_.:/-]+$/.test(text)) return text // Identifiers, paths and units are data.
    return /[\u3400-\u9fff]/.test(text) || !/[A-Za-z]/.test(text) ? text : '此段尚无中文译文，请查看原文。'
  }
  if (Array.isArray(value)) return value.length
    ? value.map((item, index) => String(index + 1) + '. ' + readingValue(item, field)).join('\n')
    : '无'
  if (!Object.keys(value).length) return '无'
  return Object.entries(value).map(([key, item], index) =>
    (FIELD_NAMES[key] || '补充字段 ' + (index + 1)) + '：' + readingValue(item, key)).join('\n')
}
export function formatSkillParameters(parameters, language) {
  if (!parameters || !Object.keys(parameters).length) return language === 'zh' ? '无需参数' : 'No parameters'
  return language === 'zh' ? readingValue(parameters) : JSON.stringify(parameters, null, 2)
}
