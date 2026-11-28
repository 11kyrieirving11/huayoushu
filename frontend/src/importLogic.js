// 导入预览里"按当前值重新判断"的纯逻辑。
// 抽成独立文件是为了能脱离 React 直接测（复核意见第 1、2、3 条都落在这些函数上）。

// 这四个字段由前端**按当前值**重新校验：
// 只保留后端对"没被改过的字段"的判断，改过的字段一律按同一套规则重算。
export const VALIDATED_FIELDS = ['trade_date', 'amount', 'direction', 'status']

export function issue(field, code, message) {
  return { field, code, level: 'error', message }
}

export function defaultRowValues() {
  return {
    trade_date: null,
    trade_time: null,
    amount_cents: null,
    direction: null,
    status: null,
    merchant: '',
    category: null,
    note: '',
    external_id: null,
  }
}

export function validateTouched(field, values, amountText) {
  if (field === 'trade_date') {
    if (!values.trade_date) return issue('trade_date', 'date_missing', '这一行没有日期，需要你补上')
    return null
  }
  if (field === 'amount') {
    if (values.amount_cents === null || values.amount_cents === undefined) {
      return issue(
        'amount',
        'amount_invalid',
        amountText
          ? `「${amountText}」不是能用的金额（最多两位小数，不能是 0 或负数）`
          : '这一行没有金额，无法导入',
      )
    }
    return null
  }
  if (field === 'direction') {
    if (!values.direction) return issue('direction', 'direction_missing', '要选一个收支方向，程序不会替你猜')
    return null
  }
  if (field === 'status') {
    if (!values.status) return issue('status', 'status_missing', '要选一个交易状态，程序不会替你猜')
    return null
  }
  return null
}

/** 把一次编辑并进"这一行的编辑记录"（row_no 为键，跨页保留）。 */
export function applyEdit(before, field, value, baseValues, parseAmount) {
  const next = {
    values: { ...(before?.values || baseValues || defaultRowValues()) },
    touched: [...(before?.touched || [])],
    amountText: before?.amountText,
  }
  if (!next.touched.includes(field)) next.touched.push(field)
  if (field === 'amount') {
    const text = String(value).replace(/[^\d.-]/g, '')
    next.amountText = text
    if (text === '') {
      next.values.amount_cents = null
    } else {
      try {
        next.values.amount_cents = parseAmount(text)
      } catch {
        next.values.amount_cents = null
      }
    }
  } else if (field === 'trade_date' || field === 'direction' || field === 'status' || field === 'category') {
    next.values[field] = value || null
  } else {
    next.values[field] = value
  }
  return next
}

/** 编辑后的这一行最终显示哪些问题：没改过的字段沿用后端判断，改过的按当前值重算。 */
export function resolveIssues(baseIssues, edit, values) {
  const base = baseIssues || []
  if (!edit) return base
  const touched = edit.touched || []
  const kept = base.filter((item) => !item.field || !touched.includes(item.field))
  const fresh = []
  for (const field of VALIDATED_FIELDS) {
    if (!touched.includes(field)) continue
    const found = validateTouched(field, values, edit.amountText)
    if (found) fresh.push(found)
  }
  return [...kept, ...fresh]
}

export function resolveAction(rawAction, issues) {
  if (rawAction === 'skip') return 'skip'
  return (issues || []).some((item) => item.level === 'error') ? 'needs_fix' : 'import'
}

/** 只有"可导入"的行能勾；用户没明确点过的可导入行默认勾上。 */
export function isRowSelected(action, selected, rowNo) {
  if (action !== 'import') return false
  const explicit = selected?.[rowNo]
  return explicit === undefined ? true : Boolean(explicit)
}
