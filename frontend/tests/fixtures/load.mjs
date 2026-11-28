// 把真实后端返回的 JSON 形状改成测试要的样子：
// 金额是合成值，但字段结构来自跑着的隔离实例（tmp/5b/noplan.db），避免手写 fixture 缺字段。
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = path.dirname(fileURLToPath(import.meta.url))

export function load(name) {
  const raw = fs.readFileSync(path.join(HERE, name), 'utf8').replace(/^\uFEFF/, '')
  return JSON.parse(raw)
}

export function withConsumption(payload, { start, end, cents }) {
  const copy = JSON.parse(JSON.stringify(payload))
  copy.summary.range = { ...(copy.summary.range || {}), start, end }
  copy.summary.totals.consumption_cents = cents
  copy.summary.totals.consumption_count = cents > 0 ? 1 : 0
  copy.summary.totals.count = 1
  copy.summary.net_cents = cents
  return copy
}
