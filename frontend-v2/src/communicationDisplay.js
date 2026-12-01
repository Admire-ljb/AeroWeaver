// Presentation only: preserve the original messages sent to agents.
export function localizeCommunication(text) {
  return String(text || '')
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
