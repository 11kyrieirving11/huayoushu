// 概览页 AI 建议的日期范围回归测试（可重复执行，属于项目资产）
//
// 背景：概览页有「本月 / 上月 / 近 30 天 / 全部」四个统计范围，图表按范围取数；
// 但 AI 面板一开始只发 { kind, request_key }，导致「图表是上月、AI 讲的是全部」。
// 后端 /api/ai/analyze 早就支持 start/end（会进 facts 和 facts_hash），缺的是前端传。
//
// 这个文件盯住四件事：
//   1) 生成 AI 建议时，请求体带 start/end，并且和 /api/stats/summary 的查询参数完全一致；
//   2) 换范围后再生成，请求体的范围跟着变；
//   3) 「全部」不传日期边界（由后端解释），不是前端瞎猜一个区间；
//   4) 生成之后换范围，旧建议被标成「数据变了，重新生成」，不会冒充新范围的结果。
//
// 它跑的是 frontend/dist 里的**构建产物**（jsdom + 固定假接口），不是真实浏览器。
// 用法：
//   cd frontend
//   npm run build
//   npm run test:ai-range

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { JSDOM } from 'jsdom'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const DIST = path.join(FRONTEND, 'dist')

if (!fs.existsSync(path.join(DIST, 'index.html'))) {
  console.error('找不到 frontend/dist/index.html，先运行：npm run build')
  process.exit(2)
}

const html = fs.readFileSync(path.join(DIST, 'index.html'), 'utf8')
const entryMatch = html.match(/src="\/?(assets\/[^"]+\.js)"/)
if (!entryMatch) {
  console.error('dist/index.html 里没有找到 JS 入口，构建产物可能不完整')
  process.exit(2)
}
const entryFile = path.join(DIST, entryMatch[1])
if (!fs.existsSync(entryFile)) {
  console.error(`构建入口不存在：${entryFile}`)
  process.exit(2)
}

// ---------- 假接口数据（形状与后端一致，只覆盖概览页用到的部分）----------
const META = {
  ok: true,
  app: { name: '花有数', version: '0.7.0-stage3b' },
  categories: [
    { key: '餐饮', hint: '食堂、外卖' },
    { key: '交通', hint: '公交、打车' },
    { key: '日用', hint: '日用品' },
    { key: '其他', hint: '暂时分不清的' },
  ],
  urgency_options: [{ key: 'medium', label: '早晚要买，但不急' }],
  data_policy: [],
}

const ME = {
  ok: true,
  authenticated: false,
  is_admin: false,
  login_required: false,
  env: 'development',
  env_label: '开发环境',
  user: null,
  registration: { open: false, invite_required: false },
}

const OVERVIEW = {
  ok: true,
  budget: {
    has_plan: true,
    plan: {
      id: 1,
      mode: 'total',
      mode_label: '全额口径',
      start_date: '2026-10-01',
      end_date: '2026-10-31',
      baseline_date: '2026-10-01',
      include_baseline_day: 1,
      opening_cents: 200000,
      savings_goal_cents: 20000,
      buffer_cents: 10000,
      focus_categories: ['餐饮'],
      rule_text: '从计划开始日（含当天）起扣减支出。',
    },
    totals: {
      expense_cents: 46000,
      refund_cents: 0,
      spent_cents: 46000,
      available_cents: 154000,
      pending_count: 0,
      counted_transactions: 6,
    },
    allocation: {
      necessary_cents: 90000,
      necessary_spent_cents: 30000,
      necessary_reserved_cents: 60000,
      savings_cents: 20000,
      buffer_cents: 10000,
      reserved_cents: 90000,
      free_total_cents: 80000,
      free_cents: 64000,
      allocated_cents: 20000,
      unallocated_cents: 60000,
      unallocated_remaining_cents: 60000,
      unbudgeted_spent_cents: 0,
    },
    period: { total_days: 31, days_left: 4, today: '2026-10-28' },
    warnings: [],
  },
  totals: { expense_cents: 46000, refund_cents: 0, income_cents: 0, transfer_cents: 0, net_expense_cents: 46000, counted_count: 6, pending_count: 0, failed_count: 0, closed_count: 0 },
  by_category: [{ category: '餐饮', amount_cents: 30000 }, { category: '日用', amount_cents: 16000 }],
  net_total_cents: 46000,
  top_items: [{ merchant: '第三食堂', amount_cents: 12000, count: 4 }],
  coverage: { first_date: '2026-10-01', last_date: '2026-10-27', counted_count: 6 },
  by_source: [{ source: 'manual', count: 6 }],
  has_demo: false,
  completeness_text: '数据完整性尚未确认：这里的统计只覆盖你已录入或已导入的账单，并不代表整月全部流水。',
  ai: { configured: true, note: '' },
}

function statsPayload(start, end) {
  return {
    ok: true,
    summary: {
      range: { start, end, count: 6, filtered: false },
      totals: {
        expense_cents: 46000,
        consumption_cents: 46000,
        consumption_refund_cents: 0,
        refund_cents: 0,
        income_cents: 0,
        transfer_cents: 0,
        redpacket_cents: 0,
        count: 6,
        consumption_count: 6,
        pending_count: 0,
        failed_count: 0,
        closed_count: 0,
      },
      net_cents: 46000,
      by_category: [
        { category: '餐饮', amount_cents: 30000, count: 4, pct: 65 },
        { category: '日用', amount_cents: 16000, count: 2, pct: 35 },
      ],
      by_nature: [],
      top_merchants: [{ merchant: '第三食堂', amount_cents: 12000, count: 4 }],
      daily: [
        { date: '2026-10-20', expense_cents: 20000 },
        { date: '2026-10-26', expense_cents: 26000 },
      ],
      monthly: [],
      completeness: {
        total_records: 6,
        counted_records: 6,
        pending_count: 0,
        missing_category_count: 0,
        has_demo: false,
        by_platform: [{ platform: 'unknown', label: '不确定', count: 6 }],
        by_source: [{ source: 'manual', label: '手动录入', count: 6 }],
        by_category_source: [{ source: 'user', label: '你改的', count: 6 }],
        text: '数据完整性尚未确认。',
      },
      unmatched_refund_hint: '',
    },
    budget: { has_plan: true, available_cents: 154000, consumption_vs_budget: 46000 },
    note: '',
  }
}

const AI_STATUS = {
  ok: true,
  ai: { configured: true, status_text: '已配置文本模型' },
  preferences: {
    consent: true,
    consent_at: '2026-10-27T10:00:00',
    effective_persona: { id: 1, name: '温和伙伴' },
  },
  quota: { user_used: 0, user_limit: 20, global_used: 0, global_limit: 50 },
  limits: {},
  sent_fields: { consumption: ['消费合计', '分类占比', '主要商户'] },
  not_sent: ['原始 Excel'],
  text: { configured: true, status_text: '已配置文本模型' },
  vision: { configured: false, status_text: '未配置图片识别服务' },
  daily_call_limit: 50,
}

function advicePayload(body) {
  return {
    ok: true,
    kind: 'consumption',
    advice: {
      headline: `AI 说了一句：这段时间一共花了 ${body.start || '全部'}`,
      points: ['餐饮占了大头', '还有 4 天，可以放慢一点'],
      suggestions: ['把外卖换成食堂一次'],
      data_note: '按程序算出的数字解释。',
    },
    persona: { id: 1, name: '温和伙伴' },
    persona_fallback: { fell_back: false },
    generated_at: '2026-10-28T10:24:00',
    cached: false,
    facts_range: { start: body.start || null, end: body.end || null },
  }
}

// ---------- 场景执行 ----------
let caseSeq = 0
const failures = []

function makeResponse(data) {
  return {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    async json() {
      return data
    },
    async text() {
      return JSON.stringify(data)
    },
  }
}

async function open() {
  caseSeq += 1
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://127.0.0.1:8000/',
    pretendToBeVisual: true,
  })
  const { window } = dom

  const errors = []
  const calls = []
  window.addEventListener('error', (event) => errors.push(`window.onerror: ${event.message}`))
  window.addEventListener('unhandledrejection', (event) =>
    errors.push(`unhandledrejection: ${event.reason && event.reason.message}`),
  )
  const realConsoleError = console.error
  console.error = (...args) => {
    errors.push(`console.error: ${args.map((a) => (a instanceof Error ? a.message : String(a))).join(' ')}`)
  }

  // canvas：jsdom 没实现，给个什么都能调的空壳，免得 ECharts 抛错
  const ctxStub = new Proxy(
    {
      measureText: () => ({ width: 10 }),
      getImageData: () => ({ data: [] }),
      createLinearGradient: () => ({ addColorStop() {} }),
      createRadialGradient: () => ({ addColorStop() {} }),
      createPattern: () => ({}),
      getLineDash: () => [],
      canvas: { width: 600, height: 400 },
    },
    {
      get: (target, prop) => (prop in target ? target[prop] : () => undefined),
      set: (target, prop, value) => {
        target[prop] = value
        return true
      },
    },
  )
  window.HTMLCanvasElement.prototype.getContext = () => ctxStub
  window.HTMLCanvasElement.prototype.toDataURL = () => 'data:image/png;base64,'

  const fakePerf = {
    now: () => Date.now(),
    mark: () => {},
    measure: () => {},
    getEntriesByName: () => [],
    getEntriesByType: () => [],
    clearMarks: () => {},
    clearMeasures: () => {},
  }
  Object.defineProperty(window, 'performance', { value: fakePerf, configurable: true })
  Object.defineProperty(globalThis, 'performance', { value: fakePerf, configurable: true })

  for (const key of [
    'window',
    'document',
    'navigator',
    'HTMLElement',
    'HTMLCanvasElement',
    'Element',
    'Node',
    'Event',
    'CustomEvent',
    'PopStateEvent',
    'MouseEvent',
    'getComputedStyle',
    'requestAnimationFrame',
    'cancelAnimationFrame',
    'MutationObserver',
    'ResizeObserver',
    'IntersectionObserver',
    'localStorage',
    'sessionStorage',
  ]) {
    if (window[key] !== undefined) {
      Object.defineProperty(globalThis, key, { value: window[key], configurable: true, writable: true })
    }
  }
  if (!window.ResizeObserver) {
    window.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    globalThis.ResizeObserver = window.ResizeObserver
  }

  globalThis.fetch = async (input, options) => {
    const url = typeof input === 'string' ? input : input?.url || String(input)
    const pathnameOnly = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const query = url.includes('?') ? Object.fromEntries(new URL(url, 'http://x').searchParams) : {}
    let body = null
    if (options?.body) {
      try {
        body = typeof options.body === 'string' ? JSON.parse(options.body) : null
      } catch {
        body = null
      }
    }
    calls.push({ path: pathnameOnly, query, body })

    if (pathnameOnly === '/api/meta') return makeResponse(META)
    if (pathnameOnly === '/api/auth/me') return makeResponse(ME)
    if (pathnameOnly === '/api/overview') return makeResponse(OVERVIEW)
    if (pathnameOnly === '/api/stats/summary') {
      return makeResponse(statsPayload(query.start || null, query.end || null))
    }
    if (pathnameOnly === '/api/ai/status') return makeResponse(AI_STATUS)
    if (pathnameOnly === '/api/ai/analyze') return makeResponse(advicePayload(body || {}))
    return makeResponse({ ok: true, items: [] })
  }

  const url = `${pathToFileURL(entryFile).href}?case=${caseSeq}`
  try {
    await import(url)
  } catch (error) {
    errors.push(`import 失败: ${error && error.message}`)
  }
  await settle(window)
  console.error = realConsoleError
  return { window, errors, calls }
}

async function settle(window, minLength = 200, timeoutMs = 6000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    await new Promise((resolve) => setTimeout(resolve, 50))
    if (bodyText(window).length >= minLength) {
      await new Promise((resolve) => setTimeout(resolve, 150))
      return
    }
  }
}

async function waitFor(window, predicate, timeoutMs = 4000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    await new Promise((resolve) => setTimeout(resolve, 60))
    if (predicate(window)) return true
  }
  return false
}

function bodyText(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

function findButton(window, text) {
  return [...window.document.querySelectorAll('button')].find(
    (node) => (node.textContent || '').trim() === text,
  )
}

async function click(window, text) {
  const button = findButton(window, text)
  if (!button) return false
  button.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }))
  await new Promise((resolve) => setTimeout(resolve, 250))
  return true
}

function check(name, condition, detail) {
  if (condition) {
    console.log(`  PASS ${name}`)
  } else {
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`)
    failures.push(name)
  }
}

function lastStats(calls) {
  return [...calls].reverse().find((item) => item.path === '/api/stats/summary')
}

function analyzeCalls(calls) {
  return calls.filter((item) => item.path === '/api/ai/analyze')
}

async function main() {
  console.log('概览页 AI 建议日期范围回归测试（jsdom + 构建产物）')
  console.log(`入口：${path.relative(FRONTEND, entryFile)}\n`)

  console.log('场景 1：本月 —— 生成建议时带上和图表一致的日期范围')
  const a = await open()
  check('页面渲染出内容', bodyText(a.window).length > 200, `${bodyText(a.window).length} 字符`)
  check('停在消费概览', bodyText(a.window).includes('消费概览'))
  const stats1 = lastStats(a.calls)
  check('请求了 /api/stats/summary', Boolean(stats1))
  check('统计请求带 start/end', Boolean(stats1?.query?.start && stats1?.query?.end), JSON.stringify(stats1?.query || {}))
  const clicked1 = await click(a.window, '生成 AI 建议')
  check('点得到「生成 AI 建议」', clicked1)
  const appeared = await waitFor(a.window, (win) => bodyText(win).includes('AI 说了一句'))
  check('建议渲染出来了', appeared)
  const analyze1 = analyzeCalls(a.calls)[0]
  check('请求了 /api/ai/analyze', Boolean(analyze1))
  check('kind 是 consumption', analyze1?.body?.kind === 'consumption', JSON.stringify(analyze1?.body || {}))
  check(
    'AI 请求的 start 与图表统计一致',
    analyze1?.body?.start === stats1?.query?.start,
    `ai=${analyze1?.body?.start} stats=${stats1?.query?.start}`,
  )
  check(
    'AI 请求的 end 与图表统计一致',
    analyze1?.body?.end === stats1?.query?.end,
    `ai=${analyze1?.body?.end} stats=${stats1?.query?.end}`,
  )
  check('没有未捕获异常', a.errors.length === 0, a.errors.join(' | '))
  check('仍停在首页', a.window.location.pathname === '/')

  console.log('\n场景 2：切到上月 —— 范围跟着变，旧建议标记过期')
  const monthStart = stats1?.query?.start
  const switched = await click(a.window, '上月')
  check('点得到「上月」', switched)
  await waitFor(a.window, () => {
    const latest = lastStats(a.calls)
    return latest && latest.query?.start !== monthStart
  })
  const stats2 = lastStats(a.calls)
  check('换范围后重新取了统计', stats2?.query?.start !== monthStart, `start=${stats2?.query?.start}`)
  const staleButton = await waitFor(a.window, (win) => bodyText(win).includes('数据变了，重新生成'))
  check('旧建议被标成「数据变了」', staleButton)
  await click(a.window, '数据变了，重新生成')
  await waitFor(a.window, () => analyzeCalls(a.calls).length >= 2)
  const analyze2 = analyzeCalls(a.calls)[1]
  check('新请求的 start 是上月', analyze2?.body?.start === stats2?.query?.start, `ai=${analyze2?.body?.start} stats=${stats2?.query?.start}`)
  check(
    '新请求的范围和本月不同',
    analyze2?.body?.start !== monthStart,
    `本月的 start=${monthStart}，新请求=${analyze2?.body?.start}`,
  )

  console.log('\n场景 3：切到全部 —— 不传日期边界，由后端解释')
  await click(a.window, '全部')
  await waitFor(a.window, () => {
    const latest = lastStats(a.calls)
    return latest && !latest.query?.start
  })
  const stats3 = lastStats(a.calls)
  check('「全部」的统计请求不带 start', !stats3?.query?.start, JSON.stringify(stats3?.query || {}))
  await click(a.window, '生成 AI 建议')
  const before = analyzeCalls(a.calls).length
  await waitFor(a.window, () => analyzeCalls(a.calls).length > before, 5000)
  const analyze3 = analyzeCalls(a.calls).slice(-1)[0]
  check(
    '「全部」的 AI 请求不传 start/end',
    analyze3 && analyze3.body && !analyze3.body.start && !analyze3.body.end,
    JSON.stringify(analyze3?.body || {}),
  )
  check('三个场景都没有未捕获异常', a.errors.length === 0, a.errors.join(' | '))

  console.log('')
  if (failures.length) {
    console.log(`${failures.length} 项失败：${failures.join('、')}`)
    process.exit(1)
  }
  console.log('全部通过：AI 建议与图表使用同一段日期范围，换范围不会复用旧结果。')
}

main().catch((error) => {
  console.error(error)
  process.exit(1)
})
