// 所有后端请求集中在这里，页面里不直接写 fetch。
// 统一处理：非 2xx → 抛 ApiError（带后端返回的中文 detail）。

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request(path, { method = 'GET', body, signal, timeoutMs = 0 } = {}) {
  const isForm = typeof FormData !== 'undefined' && body instanceof FormData
  // 可选硬超时：图片识别这类请求后端可能要等模型几十秒，
  // 但绝不允许多占着连接不放，否则界面会永远停在「正在识别」。
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  let timer = null
  if (controller && timeoutMs > 0) {
    timer = setTimeout(() => controller.abort(), timeoutMs)
  }
  const mergedSignal = signal || controller?.signal
  let response
  try {
    response = await fetch(path, {
      method,
      headers: body && !isForm ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
      signal: mergedSignal,
    })
  } catch (error) {
    if (error.name === 'AbortError') {
      if (timeoutMs > 0) {
        throw new ApiError(
          `请求超过 ${Math.round(timeoutMs / 1000)} 秒还没回来，已经停止等待。可以再试一次，或先看看后端窗口有没有报错。`,
          0,
        )
      }
      throw error
    }
    throw new ApiError('连不上后端服务。请确认后端窗口还在运行（127.0.0.1:8000）。', 0)
  } finally {
    if (timer) clearTimeout(timer)
  }

  const text = await response.text()
  let data = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
  }

  if (!response.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : `请求失败（HTTP ${response.status}）`
    throw new ApiError(detail, response.status)
  }
  return data
}

const json = (payload) => JSON.stringify(payload)

export const api = {
  // —— 阶段 3B：AI 建议与人设 ——
  aiStatus: () => request('/api/ai/status'),
  aiFields: () => request('/api/ai/fields'),
  aiPersonas: () => request('/api/ai/personas'),
  aiSavePreferences: (payload) => request('/api/ai/preferences', { method: 'PUT', body: payload }),
  aiAnalyze: (payload) => request('/api/ai/analyze', { method: 'POST', body: payload }),
  aiPurchase: (payload) => request('/api/ai/purchase', { method: 'POST', body: payload }),
  aiClassify: (payload) => request('/api/ai/classify', { method: 'POST', body: payload }),
  aiReview: (payload) => request('/api/ai/review', { method: 'POST', body: payload }),
  // 分类记忆：永远只返回当前登录用户（或本机单人模式）自己的规则
  listMemory: () => request('/api/category-memory'),
  updateMemory: (id, payload) =>
    request(`/api/category-memory/${id}`, { method: 'PATCH', body: payload }),
  deleteMemory: (id) => request(`/api/category-memory/${id}`, { method: 'DELETE' }),
  clearMemory: () => request('/api/category-memory', { method: 'DELETE' }),
  aiLog: (limit = 10) => request(`/api/ai/log?limit=${limit}`),
  adminPersonas: () => request('/api/admin/personas'),
  adminCreatePersona: (payload) => request('/api/admin/personas', { method: 'POST', body: payload }),
  adminUpdatePersona: (id, payload) =>
    request(`/api/admin/personas/${id}`, { method: 'PATCH', body: payload }),
  adminDeletePersona: (id) => request(`/api/admin/personas/${id}`, { method: 'DELETE' }),
  adminDefaultPersona: (id) =>
    request(`/api/admin/personas/${id}/default`, { method: 'POST' }),

  meta: () => request('/api/meta'),
  health: () => request('/api/health'),
  dataStats: () => request('/api/stats'),
  consumptionPreferences: () => request('/api/preferences/consumption'),
  saveConsumptionPreferences: (payload) =>
    request('/api/preferences/consumption', { method: 'PUT', body: payload }),

  getPlan: () => request('/api/plan'),
  savePlan: (payload) => request('/api/plan', { method: 'PUT', body: payload }),
  previewPlan: (payload) => request('/api/plan/preview', { method: 'POST', body: payload }),
  deletePlan: () => request('/api/plan', { method: 'DELETE' }),

  listTransactions: (params = '') => request(`/api/transactions${params}`),
  createTransaction: (payload) => request('/api/transactions', { method: 'POST', body: payload }),
  updateTransaction: (id, payload) => request(`/api/transactions/${id}`, { method: 'PATCH', body: payload }),
  deleteTransaction: (id) => request(`/api/transactions/${id}`, { method: 'DELETE' }),
  bulkCategory: (payload) =>
    request('/api/transactions/bulk-category', { method: 'POST', body: payload }),

  // --- 统计（阶段 2C：全量数据，不分页）---
  statsSummary: (query = '') => request(`/api/stats/summary${query}`),

  previewPurchase: (payload) => request('/api/purchases/preview', { method: 'POST', body: payload }),
  confirmPurchase: (payload) => request('/api/purchases/confirm', { method: 'POST', body: payload }),
  listPurchases: () => request('/api/purchases'),
  cancelPurchase: (id) => request(`/api/purchases/${id}/cancel`, { method: 'POST' }),

  overview: () => request('/api/overview'),

  loadDemo: () => request('/api/data/demo', { method: 'POST' }),
  removeDemo: () => request('/api/data/demo/remove', { method: 'POST' }),
  clearData: (scope) => request('/api/data/clear', { method: 'POST', body: { scope, confirm_text: '清空' } }),

  // --- Excel 导入（阶段 2A：只解析+预览，不写账本）---
  importSamples: () => request('/api/import/samples'),
  importStatus: () => request('/api/import/status'),
  previewImport: (payload) => request('/api/import/preview', { method: 'POST', body: payload }),
  importColumns: (payload) => request('/api/import/columns', { method: 'POST', body: payload }),
  checkImport: (payload) => request('/api/import/check', { method: 'POST', body: payload }),
  commitImport: (payload) => request('/api/import/commit', { method: 'POST', body: payload }),
  listImportBatches: () => request('/api/import/batches'),
  getImportBatch: (id) => request(`/api/import/batches/${encodeURIComponent(id)}`),
  discardImport: (fileId) => request(`/api/import/discard?file_id=${encodeURIComponent(fileId)}`, { method: 'POST' }),
  uploadBill: (file) => {
    const form = new FormData()
    form.append('file', file)
    return request('/api/import/upload', { method: 'POST', body: form })
  },

  // --- 截图导入（阶段 4：先识别出候选行，再走同一套检查/确认导入）---
  imageStatus: () => request('/api/import/images/status'),
  uploadImages: (files) => {
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    return request('/api/import/images', { method: 'POST', body: form, timeoutMs: 120000 })
  },
  recognizeImages: (payload) =>
    request('/api/import/images/recognize', {
      method: 'POST',
      body: payload,
      // 后端自己有 VISION_AI_TIMEOUT（默认 90 秒），这里再宽松一点兜底，
      // 保证即使后端卡住，界面也会在 150 秒时明确报「超时」而不是一直转。
      timeoutMs: 150000,
    }),
  checkImages: (payload) => request('/api/import/images/check', { method: 'POST', body: payload }),
  // 图片发送同意（独立于文本 AI 的同意：这个会把原始截图发出去）
  setImageConsent: (agree) =>
    request('/api/import/images/consent', { method: 'POST', body: { agree: Boolean(agree) } }),
  discardImages: (imageIds) =>
    request('/api/import/images', { method: 'DELETE', body: { image_ids: imageIds } }),

  // --- 账号与会话（阶段 3A）---
  authMe: () => request('/api/auth/me'),
  authLogin: (payload) => request('/api/auth/login', { method: 'POST', body: payload }),
  authRegister: (payload) => request('/api/auth/register', { method: 'POST', body: payload }),
  authLogout: () => request('/api/auth/logout', { method: 'POST' }),
  deleteAccount: (payload) => request('/api/account/delete', { method: 'POST', body: payload }),

  // --- 管理员：邀请码与账号列表（只看账号，不含任何账单）---
  adminInvites: () => request('/api/admin/invites'),
  adminCreateInvite: (payload) => request('/api/admin/invites', { method: 'POST', body: payload }),
  adminRevokeInvite: (id) => request(`/api/admin/invites/${id}/revoke`, { method: 'POST' }),
  adminUsers: () => request('/api/admin/users'),
}

export { json }
