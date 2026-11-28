// 金额与日期的工具函数。
// 金额在前端也只以"整数分"参与运算，只有显示时才格式化，避免出现 0.1 + 0.2 的问题。

export function formatCents(cents, { withSymbol = true } = {}) {
  const value = Number(cents || 0)
  const negative = value < 0
  const abs = Math.abs(Math.round(value))
  const yuan = (abs / 100).toFixed(2)
  const [intPart, decimal] = yuan.split('.')
  const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${negative ? '-' : ''}${withSymbol ? '¥' : ''}${grouped}.${decimal}`
}

// 大额展示用：¥1.23 万，仅用于概览的大数字，不参与计算
export function formatShortCents(cents) {
  const value = Math.round(Number(cents || 0)) / 100
  if (Math.abs(value) >= 10000) {
    return `${(value / 10000).toFixed(2)} 万`
  }
  return value.toFixed(2)
}

const YUAN_PATTERN = /^\d{1,7}(\.\d{1,2})?$/

export function parseYuanToCents(raw) {
  const text = String(raw ?? '')
    .replace(/[,，\s￥¥+]/g, '')
    .trim()
  if (!text) {
    throw new Error('请填写金额')
  }
  if (text.startsWith('-')) {
    throw new Error('金额不能是负数')
  }
  if (!YUAN_PATTERN.test(text)) {
    throw new Error('金额最多两位小数，且不能是 0')
  }
  const [intPart, decimal = ''] = text.split('.')
  const cents = Number(intPart) * 100 + Number(decimal.padEnd(2, '0'))
  if (cents <= 0) {
    throw new Error('金额需要大于 0')
  }
  return cents
}

export function centsToInput(cents) {
  return (Number(cents || 0) / 100).toFixed(2)
}

export function todayIso() {
  const now = new Date()
  const offset = now.getTimezoneOffset() * 60000
  return new Date(now.getTime() - offset).toISOString().slice(0, 10)
}

export function monthRange(date = new Date()) {
  const start = new Date(date.getFullYear(), date.getMonth(), 1)
  const end = new Date(date.getFullYear(), date.getMonth() + 1, 0)
  const toIso = (value) => {
    const offset = value.getTimezoneOffset() * 60000
    return new Date(value.getTime() - offset).toISOString().slice(0, 10)
  }
  return { start: toIso(start), end: toIso(end), today: toIso(date) }
}

export function formatDate(iso) {
  if (!iso) return '—'
  const [year, month, day] = String(iso).slice(0, 10).split('-')
  if (!year || !month || !day) return iso
  return `${Number(month)}月${Number(day)}日`
}

export function formatDateFull(iso) {
  if (!iso) return '—'
  const [year, month, day] = String(iso).slice(0, 10).split('-')
  if (!year || !month || !day) return iso
  return `${year}-${month}-${day}`
}

export const DIRECTION_LABELS = {
  expense: '支出',
  income: '收入',
  refund: '退款',
  transfer: '转账',
}

export const STATUS_LABELS = {
  success: '成功',
  pending: '待确认',
  failed: '失败',
  closed: '已关闭',
}

export const SOURCE_LABELS = {
  manual: '手动录入',
  excel: 'Excel 导入',
  screenshot: '截图识别',
  purchase_confirm: '确认购买',
}
