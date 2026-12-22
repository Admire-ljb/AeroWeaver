/**
 * A03 查询与回执纯状态机（与 UI 样式完全解耦，方案 A / 方案 B 100% 复用）。
 *
 * 保障两条 A03 核心验收约束：
 *   1) 逆序答复防串位：每条查询按 clientQueryId 绑定独立槽位，后发先至绝不覆盖先发记录；
 *   2) 重复回执去重：相同 (run_id, request_id, seq, status) 只保留一条。
 */

export function receiptDedupeKey(item) {
  const runId = String(item?.run_id || '')
  const reqId = String(item?.request_id || item?.clientQueryId || '')
  const status = String(item?.status || item?.code || '')
  const lastHist = Array.isArray(item?.history) && item.history.length
    ? item.history[item.history.length - 1]
    : null
  const seq = lastHist?.seq ?? item?.source_ref?.record_seq ?? ''
  return `${runId}|${reqId}|${seq}|${status}`
}

export function upsertPendingQuery(list, pending) {
  const next = list.filter((row) => row.clientQueryId !== pending.clientQueryId)
  return [{ ...pending, pending: true, code: 'PENDING', status: 'PENDING' }, ...next]
}

export function applyQueryResponse(list, clientQueryId, payload) {
  const arrivedAt = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  const incomingKey = receiptDedupeKey({ ...payload, clientQueryId })

  // Check if an identical finalized receipt already exists on another slot (duplicate injection).
  const hasDuplicateFinalized = list.some(
    (row) =>
      row.clientQueryId !== clientQueryId
      && !row.pending
      && payload?.request_id
      && receiptDedupeKey(row) === incomingKey,
  )

  if (hasDuplicateFinalized) {
    // Drop the duplicate pending slot and increment duplicateCount on the existing canonical row.
    return list
      .filter((row) => row.clientQueryId !== clientQueryId)
      .map((row) =>
        receiptDedupeKey(row) === incomingKey
          ? { ...row, duplicateSuppressed: (row.duplicateSuppressed || 0) + 1, lastSeenAt: arrivedAt }
          : row,
      )
  }

  const resolvedStatus = payload?.status ?? (payload?.ok === false ? (payload?.code || 'FAILED') : 'OK')
  let matched = false
  const updated = list.map((row) => {
    if (row.clientQueryId !== clientQueryId) return row
    matched = true
    return {
      ...row,
      ...payload,
      status: resolvedStatus,
      clientQueryId,
      pending: false,
      arrivedAt,
    }
  })

  if (!matched) {
    return [{ ...payload, status: resolvedStatus, clientQueryId, pending: false, arrivedAt }, ...updated]
  }
  return updated
}
