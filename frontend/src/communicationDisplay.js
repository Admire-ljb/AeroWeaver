// Presentation only: preserve the original messages sent to agents.
// 兜底英译中：历史消息库里可能残留 LLM 早期生成的英文任务文本（新任务已要求
// 中文生成）；这里按 SEAD 场景的固定任务句式做正则映射，未命中的原样透传。
const EN_PHRASE_RULES = [
  [/Patrol and mark enemy radar nodes \(([^)]+)\) for AR-UAVs?/gi,
    '巡逻并标记敌雷达节点（$1），为反辐射无人机提供目标指示'],
  [/Patrol and mark enemy radar nodes?([^.]*)?/gi,
    (m, rest) => `巡逻并标记敌雷达节点${rest ? `（${rest.trim()}）` : ''}，为反辐射无人机提供目标指示`],
  [/Target\s+(R_[A-Z0-9]+)\s+with anti-radiation capability/gi,
    '以反辐射能力打击 $1'],
  [/Standby for ['"]clear field['"] command;\s*attack remaining targets if issued/gi,
    '在防区外待命，等待“清场”指令；如下达则打击残余目标'],
  [/Standby for ['"]clear field['"] command/gi, '待命，等待“清场”指令'],
  [/attack remaining targets if issued/gi, '如下达指令则打击残余目标'],
  [/Communication link established\.?\s*My assigned subtask:\s*/gi, '已建立数据链，受领任务：'],
]

export function localizeCommunication(text) {
  let value = String(text || '')
  for (const [pattern, replacement] of EN_PHRASE_RULES) {
    value = value.replace(pattern, replacement)
  }
  return value
    .replace(/〔任务分解来源[：:]\s*(?:Commander LLM|指挥官\s*LLM|参谋LLM)〕/g, '')
    .replace(/指挥官\s*LLM/g, '参谋LLM')
    .replace(/【指挥官综述（/g, '【AI智能参谋综述（')
    .replace(/Shared decision-round movement budget:\s*[\d.]+\s*m\.\s*Propose a translational path with this aggregate distance unless the subtask is already complete or safety requires holding; the runtime will enforce the same budget for every moving UAV\./g, '')
    .replace(/本轮统一移动距离预算[：:]\s*[\d.]+\s*米。\s*请按这一总距离规划移动路径；如果子任务已完成或出于安全需要保持原位，则可不移动。\s*运行时将对每架移动中的无人机应用相同的距离预算。/g, '')
    .replace(/\n[ \t]*\n(?:[ \t]*\n)+/g, '\n\n')
    .trim()
}

export function communicationNodeLabel(id, language) {
  if (id === 'COMMANDER') return language === 'zh' ? 'AI智能参谋' : 'AI Staff Assistant'
  if (id === 'Operator') return language === 'zh' ? '任务下达者' : 'Operator'
  return String(id || '').replace('_', '-')
}


// Each message belongs to one display group; this does not imply request/reply pairing.
export function groupCommunicationMessages(messages) {
  const groups = new Map()
  const isUav = (id) => /^UAV[_-]\d+$/i.test(String(id || ''))
  for (const message of messages) {
    const senderUav = isUav(message.sender)
    const receiverUav = isUav(message.receiver)
    const key = senderUav && receiverUav ? 'peers'
      : senderUav ? String(message.sender).replace('-', '_')
      : receiverUav ? String(message.receiver).replace('-', '_') : 'global'
    if (!groups.has(key)) groups.set(key, { key, messages: [] })
    groups.get(key).messages.push(message)
  }
  const rank = (key) => key === 'global' ? 0 : key === 'peers' ? 2 : 1
  return [...groups.values()].sort((a, b) =>
    rank(a.key) - rank(b.key) || a.key.localeCompare(b.key, undefined, { numeric: true }))
}
