// 阶段 3B.1 前端回归：分类记忆 / AI 猜分类 / 已分类复核（可重复执行，属于项目资产）
//
// 它把 frontend/dist 的构建产物挂进 jsdom，接口全部用固定假数据（形状按真实响应抄，
// 已脱敏），然后真的点按钮。覆盖：
//   1) 数据设置页的消费统计选项能保存，分类记忆删除/清空需要确认；
//   2) 账单页「复核已分类」是独立流程：显示当前分类与候选，逐条确认才 PATCH；
//   3) 导入预览里命中记忆的行会标出来源，商户级可以「本次不采用」。
//
// 用法：
//   cd frontend
//   npm run build
//   npm run test:memory
//
// 注意：jsdom 不是真实浏览器，真实浏览器验收要另外做，不能拿这个冒充。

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
  console.error('dist/index.html 里没有找到 JS 入口')
  process.exit(2)
}
const entryFile = path.join(DIST, entryMatch[1])
if (!fs.existsSync(entryFile)) {
  console.error(`构建入口不存在：${entryFile}`)
  process.exit(2)
}

const failures = []
function check(name, condition, detail) {
  if (condition) console.log(`  PASS ${name}`)
  else {
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`)
    failures.push(name)
  }
}

const META = {
  ok: true,
  app: { name: '花有数', version: '0.7.2-stage3b1' },
  categories: [
    { key: '餐饮', hint: '食堂、外卖' },
    { key: '交通', hint: '公交、打车' },
    { key: '学习', hint: '书、课程' },
    { key: '日用', hint: '日用品' },
    { key: '娱乐社交', hint: '电影、聚会' },
    { key: '医疗', hint: '药品、看病' },
    { key: '住宿水电', hint: '房租、水电' },
    { key: '通讯', hint: '话费、流量' },
    { key: '其他', hint: '暂时分不清的' },
  ],
  urgency_options: [{ key: 'high', label: '近期必须用' }],
  data_policy: [],
}
const ME = {
  ok: true,
  authenticated: true,
  user: { id: 1, username: 'tester', role: 'user' },
  env: 'development',
  env_label: '开发',
  login_required: false,
  registration: { open: false, invite_required: true },
  is_admin: false,
}
const AI_STATUS = {
  ok: true,
  ai: {
    configured: true,
    status_text: '已配置文本模型',
    model: 'fake-model',
    consent: true,
    used_today: 1,
    daily_limit: 20,
    personas: [{ id: 1, name: '温和伙伴', summary: '语气温和' }],
    persona_id: 1,
  },
  text: { configured: true, model: 'fake-model' },
  vision: { configured: false, status_text: '未配置图片识别服务' },
}
const MEMORY = {
  ok: true,
  rules: [
    {
      id: 11,
      scope: 'merchant_product',
      merchant_raw: '三食堂',
      product_raw: '午饭',
      category: '餐饮',
      source: 'manual',
      created_at: '2026-10-28T10:00:00',
      updated_at: '2026-10-28T10:00:00',
    },
    {
      id: 12,
      scope: 'merchant',
      merchant_raw: '打印店',
      product_raw: '',
      category: '学习',
      source: 'ai_confirmed',
      created_at: '2026-10-28T09:00:00',
      updated_at: '2026-10-28T09:00:00',
    },
  ],
  summary: { total: 2, merchant_product: 1, merchant: 1 },
  scope_labels: { merchant_product: '商户 + 商品', merchant: '只按商户' },
  source_labels: { manual: '你手动改的', ai_confirmed: '你确认过的 AI 建议', import_confirmed: '导入时你改的' },
  note: '',
}

const TX = [
  {
    id: 101,
    trade_date: '2026-10-20',
    amount_cents: 1800,
    direction: 'expense',
    status: 'success',
    merchant: '三食堂',
    product: '午饭',
    category: '交通',
    nature: 'consumption',
    source: 'manual',
    external_platform: 'unknown',
  },
  {
    id: 102,
    trade_date: '2026-10-21',
    amount_cents: 800,
    direction: 'expense',
    status: 'success',
    merchant: '打印店',
    product: '打印',
    category: '学习',
    nature: 'consumption',
    source: 'manual',
    external_platform: 'unknown',
  },
]

const REVIEW = {
  ok: true,
  kind: 'review',
  flagged_count: 1,
  candidates: [
    {
      tx_id: 101,
      merchant: '三食堂',
      amount_cents: 1800,
      current_category: '交通',
      suggested_category: '餐饮',
      has_suggestion: true,
      reason: '食堂消费更像餐饮',
    },
    {
      tx_id: 102,
      merchant: '打印店',
      amount_cents: 800,
      current_category: '学习',
      suggested_category: '学习',
      has_suggestion: false,
      reason: '',
    },
  ],
  memory_applied: 1,
  ai_requested: 1,
  model: { called: true },
}

const PREVIEW = {
  ok: true,
  sheet: '账单',
  header_row: 1,
  headers: ['交易时间', '金额', '收支方向', '交易状态', '商户', '分类'],
  mapping: { trade_date: 0, amount: 1, direction: 2, status: 3, merchant: 4, category: 5 },
  missing_required: [],
  counts: { parsed: 1, importable: 1, needs_fix: 0, skipped: 0, defaulted: {} },
  offset: 0,
  total_rows: 1,
  has_more: false,
  memory: { applied: 1, exact: 0, merchant: 1, note: '' },
  rows: [
    {
      row_no: 2,
      action: 'import',
      use_defaults: [],
      values: {
        trade_date: '2026-10-20',
        amount_cents: 1800,
        direction: 'expense',
        status: 'success',
        merchant: '打印店',
        product: '',
        category: '学习',
        category_source: 'memory',
        note: '',
        external_id: '',
      },
      issues: [],
      memory: { scope: 'merchant', label: '这个商户以前的分类', hint: '只有商户记忆' },
    },
  ],
}

const UPLOAD = {
  ok: true,
  file: { file_id: 'file-abc', filename: 'synthetic.xlsx', size_bytes: 1024, sha256: 'a'.repeat(64) },
  sheets: [
    {
      name: '账单',
      index: 0,
      max_row: 3,
      max_column: 6,
      header_row: 1,
      too_wide: false,
      columns: [
        { index: 0, letter: 'A', name: '交易时间', samples: ['2026-10-20'] },
        { index: 1, letter: 'B', name: '金额', samples: ['18.00'] },
        { index: 2, letter: 'C', name: '收支方向', samples: ['支出'] },
        { index: 3, letter: 'D', name: '交易状态', samples: ['交易成功'] },
        { index: 4, letter: 'E', name: '商户', samples: ['打印店'] },
        { index: 5, letter: 'F', name: '分类', samples: ['学习'] },
      ],
      mapping_suggestions: { trade_date: 0, amount: 1, direction: 2, status: 3, merchant: 4, platform_category: 5 },
      sample_rows: [{ row_no: 2, cells: ['2026-10-20', '18.00', '支出', '交易成功', '打印店', '学习'] }],
    },
  ],
  limits: { supported: ['.xlsx'], max_bytes: 5242880, max_rows: 10000, max_columns: 60 },
  platform: { platform: 'unknown', label: '不确定', evidence: '看不出这是哪家平台导出的', score: 0 },
}

function settle(window, ms = 140) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

let caseSeq = 0
function buildDom() {
  caseSeq += 1
  const dom = new JSDOM(html.replace(/<script[^>]*src="[^"]*"[^>]*><\/script>/g, ''), {
    url: 'http://127.0.0.1:8000/',
    pretendToBeVisual: true,
    runScripts: 'outside-only',
  })
  const { window } = dom
  return { dom, window }
}

async function mount(route, stubs = {}) {
  const { window, dom } = buildDom()
  const requests = []
  const preferenceWrites = []
  let consumptionPrefs = { include_income: false, include_transfer: false }
  const errors = []
  for (const key of [
    'window',
    'document',
    'navigator',
    'HTMLElement',
    'HTMLInputElement',
    'HTMLSelectElement',
    'HTMLFormElement',
    'HTMLCanvasElement',
    'Element',
    'Node',
    'Event',
    'CustomEvent',
    'PopStateEvent',
    'MouseEvent',
    'File',
    'Blob',
    'getComputedStyle',
    'requestAnimationFrame',
    'cancelAnimationFrame',
    'MutationObserver',
    'ResizeObserver',
    'localStorage',
    'sessionStorage',
  ]) {
    if (window[key] !== undefined) {
      Object.defineProperty(globalThis, key, { value: window[key], configurable: true, writable: true })
    }
  }
  if (stubs.route) window.history.replaceState({}, '', stubs.route)

  globalThis.fetch = async (input, init = {}) => {
    const url = typeof input === 'string' ? input : input?.url || String(input)
    const pathname = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const method = (init.method || 'GET').toUpperCase()
    requests.push(`${method} ${pathname}`)
    const respond = (data, status = 200) => ({
      ok: status >= 200 && status < 300,
      status,
      headers: { get: () => 'application/json' },
      async json() {
        return data
      },
      async text() {
        return JSON.stringify(data)
      },
    })
    if (pathname === '/api/meta') return respond(META)
    if (pathname === '/api/auth/me') return respond(ME)
    if (pathname === '/api/ai/status') return respond(AI_STATUS)
    if (pathname === '/api/ai/personas') return respond({ ok: true, items: [] })
    if (pathname === '/api/preferences/consumption') {
      if (method === 'PUT') {
        consumptionPrefs = JSON.parse(init.body)
        preferenceWrites.push(consumptionPrefs)
      }
      return respond({ ok: true, preferences: consumptionPrefs })
    }
    if (pathname === '/api/category-memory') {
      if (method === 'DELETE') return respond({ ok: true, removed: 2, message: '已清空 2 条分类记忆。' })
      return respond(MEMORY)
    }
    if (/^\/api\/category-memory\/\d+$/.test(pathname)) {
      if (method === 'DELETE') return respond({ ok: true, removed: 1, message: '已删除' })
      return respond({ ...MEMORY, message: '已改成新分类' })
    }
    if (pathname === '/api/ai/review') return respond(REVIEW)
    if (pathname === '/api/ai/classify') return respond({ ok: true, candidates: [] })
    if (pathname === '/api/stats') {
      return respond({ ok: true, counts: { transactions: 2, demo_transactions: 0, plans: 0, purchases: 0, expense_cents: 2600 }, storage: { where: '本机' } })
    }
    if (pathname === '/api/transactions') {
      if (method === 'PATCH') return respond({ ok: true, item: { ...TX[0], category: '餐饮' } })
      return respond({
        ok: true,
        items: TX,
        total: 2,
        offset: 0,
        limit: 50,
        summary: { expense: 2600, refund: 0, income: 0, transfer: 0, count: 2 },
      })
    }
    if (pathname === '/api/transactions/bulk-category') return respond({ ok: true, updated: 1, skipped: 0 })
    if (pathname === '/api/purchases') return respond({ ok: true, items: [] })
    if (pathname === '/api/plan') return respond({ ok: true, budget: { has_plan: false }, form: null })
    if (pathname === '/api/overview') return respond({ ok: true, has_plan: false })
    if (pathname === '/api/import/samples') return respond({ ok: true, items: [{ name: '模拟账单_内部统一格式.xlsx', size_bytes: 6473, label: '模拟数据' }] })
    if (pathname === '/api/import/upload') return respond(UPLOAD)
    if (pathname === '/api/import/columns') {
      return respond({ ok: true, sheet: '账单', header_row: 1, columns: UPLOAD.sheets[0].columns, mapping_suggestions: UPLOAD.sheets[0].mapping_suggestions, sample_rows: [] })
    }
    if (pathname === '/api/import/preview') return respond(PREVIEW)
    return respond({ ok: true, items: [] })
  }

  const realError = console.error
  console.error = (...args) => errors.push(args.join(' '))
  try {
    await import(`${pathToFileURL(entryFile).href}?case=${caseSeq}`)
  } catch (error) {
    errors.push(`import 失败: ${error && error.message}`)
  }
  await settle(window, 220)
  console.error = realError
  return { window, errors, requests, preferenceWrites }
}

function text(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

function clickButton(window, needle, index = 0) {
  const buttons = Array.from(window.document.querySelectorAll('button')).filter((button) =>
    (button.textContent || '').includes(needle),
  )
  const target = buttons[index]
  if (!target) return false
  target.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  return true
}

async function clickAndSettle(window, needle, index = 0) {
  const ok = clickButton(window, needle, index)
  await settle(window, 160)
  return ok
}

/** 只点「分类记忆」表格里那一行的删除按钮，别点到删账号那些。 */
async function clickMemoryDelete(window) {
  const rows = Array.from(window.document.querySelectorAll('table.ledger tbody tr'))
  for (const row of rows) {
    if (!(row.textContent || '').includes('打印店')) continue
    const button = Array.from(row.querySelectorAll('button')).find(
      (node) => (node.textContent || '').trim() === '删除',
    )
    if (button) {
      button.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
      return true
    }
  }
  return false
}

async function scenarioMemorySettings() {
  console.log('\n[1] 数据设置页：分类记忆列表 / 删除确认 / 清空确认')
  const { window, errors, requests } = await mount('/', { route: '/settings' })
  const body = text(window)
  check('设置页显示「分类记忆」标题', body.includes('分类记忆'))
  check('列出了商户+商品规则', body.includes('三食堂') && body.includes('午饭'))
  check('列出了只按商户的规则', body.includes('打印店'))
  check('显示记忆来源', body.includes('你手动改的'))
  check('无未捕获异常', errors.length === 0, errors.join(' | '))

  check('点删除先要求确认', await clickMemoryDelete(window))
  await settle(window, 160)
  check('确认前没有发 DELETE', !requests.some((item) => item.startsWith('DELETE /api/category-memory/')))
  check('出现「确定删除」', text(window).includes('确定删除'))
  await clickAndSettle(window, '确定删除')
  check('确认后发出 DELETE', requests.some((item) => item.startsWith('DELETE /api/category-memory/')))

  const beforeClear = requests.filter((item) => item === 'DELETE /api/category-memory').length
  await clickAndSettle(window, '清空全部分类记忆')
  check('清空也要先确认', text(window).includes('确定清空全部记忆'))
  check('确认前没有清空请求', requests.filter((item) => item === 'DELETE /api/category-memory').length === beforeClear)
  await clickAndSettle(window, '确定清空全部记忆')
  check('确认后发出清空请求', requests.filter((item) => item === 'DELETE /api/category-memory').length > beforeClear)
}

async function scenarioConsumptionPreferences() {
  console.log('\n[2] 数据设置页：收入和转账消费统计开关')
  const { window, errors, preferenceWrites } = await mount('/', { route: '/settings' })
  const labels = Array.from(window.document.querySelectorAll('.consumption-pref-row'))
  check('设置页分别提供收入与转账开关', labels.length === 2)
  check('默认收入与转账都不计入', labels.every((row) => !row.querySelector('input')?.checked))

  const income = labels[0]?.querySelector('input')
  income?.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  await settle(window, 180)
  check('开启收入开关会保存到后端', preferenceWrites[0]?.include_income === true)
  check('保存收入设置时保留转账关闭', preferenceWrites[0]?.include_transfer === false)

  const transfer = Array.from(window.document.querySelectorAll('.consumption-pref-row'))[1]?.querySelector('input')
  transfer?.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  await settle(window, 180)
  check('开启转账开关会保留收入设置', preferenceWrites[1]?.include_income === true && preferenceWrites[1]?.include_transfer === true)
  check('没有未捕获异常', errors.length === 0, errors.join(' | '))
}

async function scenarioReview() {
  console.log('\n[2] 账单页：复核已分类（独立按钮、逐条确认）')
  const { window, errors, requests } = await mount('/', { route: '/bills' })
  check('无未捕获异常', errors.length === 0, errors.join(' | '))

  // 勾选两笔支出（批量条出现后才有这两个按钮）
  const boxes = Array.from(window.document.querySelectorAll('input[type="checkbox"]'))
  check('账单页有勾选框', boxes.length > 0)
  for (const box of boxes.slice(-2)) {
    box.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  }
  await settle(window, 160)
  check('账单页有两个不同按钮', text(window).includes('让 AI 猜分类') && text(window).includes('复核已分类'))
  await clickAndSettle(window, '复核已分类')
  check('调用了 /api/ai/review', requests.includes('POST /api/ai/review'))
  const body = text(window)
  check('显示当前分类与候选', body.includes('现在') || body.includes('交通'))
  check('只显示有疑点的一条', body.includes('食堂消费更像餐饮'))
  check('提示确认后才改', body.includes('确认后才改'))

  const patchBefore = requests.filter((item) => item.startsWith('PATCH /api/transactions/')).length
  await clickAndSettle(window, '保持原样')
  check('保持原样不发 PATCH', requests.filter((item) => item.startsWith('PATCH /api/transactions/')).length === patchBefore)

  await clickAndSettle(window, '复核已分类')
  await clickAndSettle(window, '改成这个')
  check('确认候选后才 PATCH', requests.filter((item) => item.startsWith('PATCH /api/transactions/')).length > patchBefore)
}

async function scenarioImportMemory() {
  console.log('\n[3] 导入预览：命中记忆的标签与「本次不采用」')
  const { window, errors } = await mount('/', { route: '/bills/import' })
  check('导入页正常渲染', text(window).includes('上传文件'))
  const input = window.document.querySelector('input[type="file"]')
  check('有文件输入框', Boolean(input))
  const file = new window.File([new Uint8Array([0x50, 0x4b, 0x03, 0x04])], 'synthetic.xlsx', {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  input.dispatchEvent(new window.Event('change', { bubbles: true }))
  await settle(window, 220)
  await clickAndSettle(window, '解析并预览')
  const body = text(window)
  check('预览表出现', body.includes('逐行核对'))
  check('标出商户历史分类', body.includes('这个商户以前的分类'))
  check('提供本次不采用', body.includes('本次不采用'))
  const before = Array.from(window.document.querySelectorAll('select'))
    .map((node) => node.value)
    .join(',')
  await clickAndSettle(window, '本次不采用')
  const after = Array.from(window.document.querySelectorAll('select'))
    .map((node) => node.value)
    .join(',')
  check('本次不采用把分类改成其他', before !== after && after.includes('其他'))
  check('无未捕获异常', errors.length === 0, errors.join(' | '))
}

console.log('阶段 3B.1 前端回归（jsdom + 构建产物，不是真实浏览器）')
await scenarioMemorySettings()
await scenarioConsumptionPreferences()
await scenarioReview()
await scenarioImportMemory()

console.log('')
if (failures.length) {
  console.log(`有 ${failures.length} 项失败：`)
  for (const name of failures) console.log(` - ${name}`)
  process.exit(1)
}
console.log('全部分类记忆 / 复核 / 导入标签用例通过')
