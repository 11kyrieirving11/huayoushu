// 截图导入回归测试（可重复执行，属于项目资产）
//
// 阶段 4 的页面比 Excel 导入更容易白屏：识别结果是模型给的 JSON，字段可能缺、
// 可能是字符串、可能是 null。这个文件把 frontend/dist 的构建产物挂进 jsdom，
// 用固定的假接口真点按钮，盯住这些情况：
//   未配置模型 / 正常选图 / 识别中 / 识别成功 / 识别失败 / 空结果 /
//   缺字段 / 待处理行不能勾选 / 两种导入模式互跳 / 窄屏仍然有内容。
//
// 用法：
//   cd frontend
//   npm run build
//   npm run test:screenshot
//
// 注意：jsdom 不做真实布局，所以「窄屏不横向溢出」这里只能验到「窄屏下页面仍有内容、
// 没有未捕获异常」。像素级的横向溢出要在真实浏览器里看，不能拿这个冒充。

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
const entryFile = path.join(DIST, entryMatch[1].replace(/^assets\//, 'assets' + path.sep))
if (!fs.existsSync(entryFile)) {
  console.error(`构建入口不存在：${entryFile}`)
  process.exit(2)
}

// ---------- 假接口数据（形状与后端 /api/import/images/* 一致）----------

const META = {
  ok: true,
  app: { name: '花有数', version: '0.9.0-stage4' },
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
  urgency_options: [{ key: 'medium', label: '早晚要买，但不急' }],
  data_policy: [],
}

const ME = {
  ok: true,
  authenticated: true,
  user: { id: 1, username: 'tester', role: 'admin' },
  env: 'development',
  env_label: '开发',
  login_required: false,
  registration: { open: false, invite_required: true },
  is_admin: true,
}

const STATUS_READY = {
  ok: true,
  configured: true,
  status_text: '已配置图片识别模型',
  model: 'vision-test',
  quota: { used: 0, limit: 20, left: 20, service_left: 190 },
  limits: { max_files: 5, max_bytes: 8388608, daily_limit: 20, ttl_minutes: 30, accepted: ['image/png', 'image/jpeg'] },
  // 图片发送同意：测试里默认已同意，否则按钮会被禁用（另有专门的"未同意"用例）
  consent: { agreed: true, agreed_at: '2026-10-28 09:00', version: '2026-10-28', agreed_version: '2026-10-28' },
  note: '测试用的假数据',
}

const STATUS_NO_CONSENT = {
  ...STATUS_READY,
  quota: { used: 0, limit: 20, left: 20, service_left: 190 },
  consent: { agreed: false, agreed_at: '', version: '2026-10-28', agreed_version: '' },
}

const STATUS_OFF = {
  ok: true,
  configured: false,
  status_text: '未配置图片识别模型',
  model: '',
  quota: { used: 0, limit: 20, left: 20, service_left: 0 },
  limits: { max_files: 5, max_bytes: 8388608, daily_limit: 20, ttl_minutes: 30, accepted: ['image/png', 'image/jpeg'] },
  consent: { agreed: false, agreed_at: '', version: '2026-10-28', agreed_version: '' },
  note: '测试用的假数据',
}

const UPLOAD = {
  ok: true,
  images: [
    { image_id: 'img-1', filename: 'shot-1.png', mime: 'image/png', size_bytes: 2048, sha256: 'a'.repeat(64), expires_in_seconds: 1800 },
  ],
  limits: { max_files: 5, max_bytes: 8388608 },
  message: '收到 1 张截图，还没开始识别。',
}

function row(row_no, overrides = {}) {
  return {
    row_no,
    action: 'import',
    values: {
      trade_date: '2026-10-20',
      trade_time: '12:30:00',
      amount_cents: 2500,
      direction: 'expense',
      status: 'success',
      merchant: '第一食堂',
      product: '午饭',
      category: '餐饮',
      note: '',
      external_id: 'T-1',
      ...overrides,
    },
    issues: [],
    use_defaults: [],
  }
}

const RECOGNIZE_OK = {
  ok: true,
  preview_id: 'preview-abc123',
  preview: {
    rows: [row(1), row(2, { merchant: '校车', amount_cents: 300, category: '交通', external_id: '' })],
    counts: { parsed: 2, importable: 2, needs_fix: 0, skipped: 0, defaulted: {} },
    limits: { max_rows: 200, max_columns: 60 },
    source: 'image',
  },
  platform: { platform: 'alipay', label: '支付宝', source: 'model', note: '平台来自模型识别（请确认）' },
  files: [{ image_id: 'img-1', filename: 'shot-1.png', status: 'ok', status_label: '识别成功', rows: 2 }],
  warnings: [],
  usage: { used: 1, limit: 20, left: 19 },
  writes_ledger: false,
}

const RECOGNIZE_EMPTY = {
  ok: true,
  preview_id: 'preview-empty',
  preview: { rows: [], counts: { parsed: 0, importable: 0, needs_fix: 0, skipped: 0 }, limits: {}, source: 'image' },
  platform: { platform: 'unknown', label: '不确定', source: 'none', note: '平台无法确认，请选择' },
  files: [{ image_id: 'img-1', filename: 'shot-1.png', status: 'empty', status_label: '没读到交易', rows: 0 }],
  warnings: ['这张截图里没有读到像交易的内容。'],
  usage: { used: 1, limit: 20, left: 19 },
  writes_ledger: false,
}

function rowWithMemory(row_no, overrides = {}, memory = null) {
  const base = row(row_no, overrides)
  if (memory) base.memory = memory
  return base
}

const RECOGNIZE_MEMORY = {
  ok: true,
  preview_id: 'preview-memory',
  preview: {
    rows: [
      rowWithMemory(
        1,
        { merchant: '第一食堂', product: '午饭', category: '餐饮', category_source: 'memory', external_id: 'T-9' },
        {
          exact: true,
          scope: 'merchant_product',
          category: '餐饮',
          merchant_key: '第一食堂',
          product_key: '午饭',
          source: 'manual',
        },
      ),
    ],
    counts: { parsed: 1, importable: 1, needs_fix: 0, skipped: 0, defaulted: {} },
    limits: {},
    source: 'image',
  },
  platform: { platform: 'alipay', label: '支付宝', source: 'model', note: '平台来自模型识别（请确认）' },
  files: [{ image_id: 'img-2', filename: 'shot-2.png', status: 'ok', status_label: '识别成功', rows: 1 }],
  warnings: [],
  usage: { used: 1, limit: 20, left: 19 },
  writes_ledger: false,
}

const RECOGNIZE_PARTIAL = {
  ok: true,
  preview_id: 'preview-partial',
  preview: {
    rows: [
      row(1, { amount_cents: null, merchant: '' }),
      row(2, { trade_date: '' }),
    ],
    counts: { parsed: 2, importable: 0, needs_fix: 2, skipped: 0, defaulted: {} },
    limits: {},
    source: 'image',
  },
  platform: { platform: 'wechat', label: '微信', source: 'user', note: '平台来自用户选择' },
  files: [{ image_id: 'img-1', filename: 'shot-1.png', status: 'ok', status_label: '识别成功', rows: 2 }],
  warnings: [],
  usage: { used: 1, limit: 20, left: 19 },
  writes_ledger: false,
}

// 缺字段的行：后端已经标成 needs_fix，前端要显示待处理、且复选框不能勾
RECOGNIZE_PARTIAL.preview.rows[0].issues = [
  { field: 'amount', code: 'amount_missing', level: 'error', message: '截图里看不清金额，请手动填一下' },
]
RECOGNIZE_PARTIAL.preview.rows[0].action = 'needs_fix'
RECOGNIZE_PARTIAL.preview.rows[1].issues = [
  { field: 'trade_date', code: 'date_missing', level: 'error', message: '截图里没有日期，不能猜成今天' },
]
RECOGNIZE_PARTIAL.preview.rows[1].action = 'needs_fix'

const failures = []
let caseSeq = 0

function check(name, condition, detail) {
  if (condition) {
    console.log(`  PASS ${name}`)
  } else {
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`)
    failures.push(name)
  }
}

function bodyText(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

// 取某个接口的 JSON 请求体；没有就返回 null
function asBody(body) {
  return body && typeof body === 'object' ? body : null
}

function sleep(window, ms = 60) {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

async function settle(window, ms = 120) {
  await sleep(window, ms)
  await sleep(window, 0)
}

async function open({ status = STATUS_READY, recognize = RECOGNIZE_OK, recognizeStatus = 200, recognizeDelayMs = 0, pathName = '/bills/import/screenshots' } = {}) {
  caseSeq += 1
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: `http://127.0.0.1:8000${pathName}`,
    pretendToBeVisual: true,
  })
  const { window } = dom

  const errors = []
  const requests = []
  const bodies = {}
  window.addEventListener('error', (event) => errors.push(`window.onerror: ${event.message}`))
  window.addEventListener('unhandledrejection', (event) =>
    errors.push(`unhandledrejection: ${event.reason && event.reason.message}`),
  )
  const realConsoleError = console.error
  console.error = (...args) => {
    errors.push(`console.error: ${args.map((a) => (a instanceof Error ? a.message : String(a))).join(' ')}`)
  }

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
    'location',
    'history',
    'HTMLElement',
    'HTMLInputElement',
    'HTMLFormElement',
    'HTMLCanvasElement',
    'Element',
    'Node',
    'Event',
    'CustomEvent',
    'PopStateEvent',
    'MouseEvent',
    'File',
    'FileList',
    'Blob',
    'FormData',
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

  globalThis.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input?.url || String(input)
    const pathnameOnly = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    requests.push(pathnameOnly)
    // 记下 JSON 请求体，方便断言 request_key 之类的字段（FormData 不记，避免二进制）
    if (typeof init?.body === 'string') {
      try {
        bodies[pathnameOnly] = JSON.parse(init.body)
      } catch {
        bodies[pathnameOnly] = init.body
      }
    }
    const respond = (data, code = 200) => ({
      ok: code >= 200 && code < 300,
      status: code,
      headers: { get: () => 'application/json' },
      async json() {
        return data
      },
      async text() {
        return JSON.stringify(data)
      },
    })
    if (pathnameOnly === '/api/meta') return respond(META)
    if (pathnameOnly === '/api/auth/me') return respond(ME)
    if (pathnameOnly === '/api/import/images/status') return respond(status)
    if (pathnameOnly === '/api/import/images') return respond(UPLOAD)
    if (pathnameOnly === '/api/import/images/recognize') {
      if (recognizeDelayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, recognizeDelayMs))
      }
      if (recognizeStatus !== 200) return respond(recognize, recognizeStatus)
      return respond(recognize)
    }
    if (pathnameOnly === '/api/import/images/check') {
      return respond({ ok: true, check_id: 'check-1', status: 'checked', reused: false, writes_ledger: false, summary: { totals: {} } })
    }
    if (pathnameOnly === '/api/import/commit') {
      return respond({ ok: true, created: 0, message: '测试环境：没有真的写账本' })
    }
    if (pathnameOnly === '/api/transactions') {
      return respond({
        ok: true,
        items: [],
        total: 0,
        offset: 0,
        limit: 50,
        summary: { expense: 0, refund: 0, income: 0, transfer: 0, count: 0 },
      })
    }
    if (pathnameOnly === '/api/stats') {
      return respond({
        ok: true,
        counts: { transactions: 0, demo_transactions: 0, plans: 0, purchases: 0, expense_cents: 0 },
        storage: { where: '本机', note: '' },
      })
    }
    return respond({ ok: true, items: [] })
  }

  const url = `${pathToFileURL(entryFile).href}?case=${caseSeq}`
  try {
    await import(url)
  } catch (error) {
    errors.push(`import 失败: ${error && error.message}`)
  }
  await settle(window)
  console.error = realConsoleError
  return { window, errors, requests, bodies, dom }
}

async function clickButton(window, needle) {
  const buttons = Array.from(window.document.querySelectorAll('button'))
  const target = buttons.find((button) => (button.textContent || '').includes(needle))
  if (!target) return false
  target.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  await settle(window, 120)
  return true
}

async function pickImages(window, names = ['shot-1.png']) {
  const input = window.document.querySelector('input[type="file"]')
  if (!input) return false
  const files = names.map(
    (name) => new window.File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], name, { type: 'image/png' }),
  )
  Object.defineProperty(input, 'files', { value: files, configurable: true })
  input.dispatchEvent(new window.Event('change', { bubbles: true }))
  await settle(window, 80)
  return true
}

function checkStaysOnScreenshotPage(window, errors, label) {
  const text = bodyText(window)
  check(`${label}：仍留在截图导入路由`, window.location.pathname === '/bills/import/screenshots', window.location.pathname)
  check(`${label}：页面还有内容（不是白屏）`, text.length > 200, `只有 ${text.length} 字`)
  check(`${label}：显示「截图导入」标题`, text.includes('截图导入'))
  check(`${label}：没有未捕获异常`, errors.length === 0, errors.join(' | '))
}

async function main() {
  console.log('截图导入回归测试（jsdom + 构建产物）')
  console.log(`入口：${path.relative(FRONTEND, entryFile)}\n`)

  // 1) 未配置视觉模型：明确提示，按钮不可点
  {
    console.log('[1] 未配置图片识别模型')
    const { window, errors } = await open({ status: STATUS_OFF })
    const text = bodyText(window)
    check('提示还没配置图片识别模型', text.includes('还没有配置图片识别模型'), text.slice(0, 120))
    check('提示里给出要配的三项', text.includes('VISION_AI_BASE_URL') && text.includes('VISION_AI_MODEL'))
    const start = Array.from(window.document.querySelectorAll('button')).find((b) =>
      (b.textContent || '').includes('开始识别'),
    )
    check('「开始识别」按钮存在且不可点', Boolean(start) && start.disabled === true)
    checkStaysOnScreenshotPage(window, errors, '未配置模型')
    window.close()
  }

  // 2) 正常渲染 + 选图后显示文件列表
  {
    console.log('[2] 选图后显示文件列表')
    const { window, errors } = await open({})
    const picked = await pickImages(window, ['shot-1.png', 'shot-2.jpg'])
    check('找到文件输入并选了两张', picked)
    const text = bodyText(window)
    check('显示第一张文件名', text.includes('shot-1.png'), text.slice(0, 160))
    check('显示第二张文件名', text.includes('shot-2.jpg'))
    check('显示大小', /KB|MB/.test(text))
    const deleteButtons = Array.from(window.document.querySelectorAll('button')).filter((b) =>
      (b.textContent || '').includes('删除'),
    )
    check('每张图都有删除按钮', deleteButtons.length >= 2, `${deleteButtons.length} 个`)
    check('识别前提示「开始识别」', text.includes('开始识别'))
    checkStaysOnScreenshotPage(window, errors, '选图')
    window.close()
  }

  // 3) 识别中状态
  {
    console.log('[3] 识别中显示进度文案')
    const { window, errors } = await open({ recognizeDelayMs: 400 })
    await pickImages(window, ['shot-1.png'])
    const buttons = Array.from(window.document.querySelectorAll('button'))
    const start = buttons.find((b) => (b.textContent || '').includes('开始识别'))
    start.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
    await sleep(window, 60)
    check('按钮文字变成「正在识别…」', bodyText(window).includes('正在识别'), bodyText(window).slice(0, 120))
    await settle(window, 600)
    checkStaysOnScreenshotPage(window, errors, '识别中')
    window.close()
  }

  // 4) 识别成功：可编辑预览
  {
    console.log('[4] 识别成功显示可编辑预览')
    const { window, errors, requests } = await open({})
    await pickImages(window, ['shot-1.png'])
    const clicked = await clickButton(window, '开始识别')
    check('点击了「开始识别」', clicked)
    check('请求了上传接口', requests.includes('/api/import/images'), requests.join(','))
    check('请求了识别接口', requests.includes('/api/import/images/recognize'))
    check('进入「核对识别结果」', bodyText(window).includes('核对识别结果'))
    check('显示平台来自模型识别', bodyText(window).includes('平台来自模型识别'))
    check('显示识别到的行数', bodyText(window).includes('识别到的行'))
    const values = Array.from(window.document.querySelectorAll('input, select')).map((el) => el.value || '').join(' | ')
    check('能看到商户', values.includes('第一食堂'), values.slice(0, 200))
    check('能看到日期', values.includes('2026-10-20'))
    const editables = Array.from(window.document.querySelectorAll('input.input')).length
    check('每行字段都是可编辑输入框', editables >= 3, `${editables} 个`)
    const confirmButtons = Array.from(window.document.querySelectorAll('button')).filter((b) =>
      (b.textContent || '').includes('确认导入'),
    )
    check('这一步还没有「确认导入」按钮（要先检查）', confirmButtons.length === 0, `${confirmButtons.length} 个`)
    check('有「检查并预览」按钮', bodyText(window).includes('检查并预览'))
    checkStaysOnScreenshotPage(window, errors, '识别成功')
    window.close()
  }

  // 5) 识别失败：留在当前页 + 中文错误
  {
    console.log('[5] 识别失败要留在当前页')
    const { window, errors } = await open({
      recognizeStatus: 502,
      recognize: { detail: '图片识别服务这次没有返回可用的结果，可以再试一次。' },
    })
    await pickImages(window, ['shot-1.png'])
    await clickButton(window, '开始识别')
    const text = bodyText(window)
    check('显示失败原因', text.includes('可以再试一次') || text.includes('没有返回可用'), text.slice(0, 200))
    const activeStep = (window.document.querySelector('.stepper-item.active')?.textContent || '').trim()
    check('步骤条仍停在「选图与识别」', activeStep.includes('选图与识别'), activeStep || '(没有 active 项)')
    check('「开始识别」按钮还在，可以重试', text.includes('开始识别'))
    checkStaysOnScreenshotPage(window, errors, '识别失败')
    window.close()
  }

  // 6) 空结果：留在当前页 + 明确说明
  {
    console.log('[6] 空结果留在当前页')
    const { window, errors } = await open({ recognize: RECOGNIZE_EMPTY })
    await pickImages(window, ['shot-1.png'])
    await clickButton(window, '开始识别')
    const text = bodyText(window)
    check('提示没有读到交易', text.includes('没读到交易') || text.includes('没有读到任何交易'), text.slice(0, 200))
    check('给出下一步建议', text.includes('换一张') || text.includes('Excel'))
    checkStaysOnScreenshotPage(window, errors, '空结果')
    window.close()
  }

  // 7) 缺字段：不白屏，标待处理，且不能勾选
  {
    console.log('[7] 缺字段不白屏、待处理行不能勾选')
    const { window, errors } = await open({ recognize: RECOGNIZE_PARTIAL })
    await pickImages(window, ['shot-1.png'])
    await clickButton(window, '开始识别')
    const text = bodyText(window)
    check('显示「待处理」', text.includes('待处理'))
    check('显示金额缺失的说明', text.includes('看不清金额') || text.includes('金额'))
    check('显示日期缺失的说明', text.includes('日期'))
    const boxes = Array.from(window.document.querySelectorAll('input[type="checkbox"]'))
    check('存在行复选框', boxes.length >= 2, `${boxes.length} 个`)
    check('待处理行的复选框被禁用', boxes.every((box) => box.disabled === true))
    check('可导入计数为 0', text.includes('可以直接导入'))
    checkStaysOnScreenshotPage(window, errors, '缺字段')
    window.close()
  }

  // 8) 手动改平台并识别：请求里带用户选择
  {
    console.log('[8] 手动选平台后请求带上用户选择')
    const { window, errors, requests } = await open({ recognize: RECOGNIZE_PARTIAL })
    const select = window.document.querySelector('select')
    check('有平台下拉框', Boolean(select))
    if (select) {
      select.value = 'wechat'
      select.dispatchEvent(new window.Event('change', { bubbles: true }))
      await settle(window, 40)
    }
    await pickImages(window, ['shot-1.png'])
    await clickButton(window, '开始识别')
    check('识别请求被发出', requests.includes('/api/import/images/recognize'), requests.join(','))
    check('页面显示使用用户选择的平台', bodyText(window).includes('平台来自用户选择'))
    checkStaysOnScreenshotPage(window, errors, '手动选平台')
    window.close()
  }

  // 9) 两种导入模式可以互跳
  {
    console.log('[9] Excel 与截图导入可以互跳')
    const { window, errors } = await open({})
    const text = bodyText(window)
    check('截图页有「改用 Excel 导入」', text.includes('改用 Excel 导入'))
    const link = Array.from(window.document.querySelectorAll('a')).find((a) =>
      (a.textContent || '').includes('改用 Excel 导入'),
    )
    check('那是个真的链接', Boolean(link) && /\/bills\/import$/.test(link.getAttribute('href') || ''), link && link.getAttribute('href'))
    checkStaysOnScreenshotPage(window, errors, '模式互跳')
    window.close()
  }

  // 10) 窄屏（390）下仍然有内容、没有未捕获异常
  {
    console.log('[10] 窄屏 390 下渲染')
    const { window, errors } = await open({})
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    Object.defineProperty(window, 'innerHeight', { value: 844, configurable: true })
    window.dispatchEvent(new window.Event('resize'))
    await settle(window, 60)
    await pickImages(window, ['shot-1.png'])
    checkStaysOnScreenshotPage(window, errors, '窄屏')
    check('窄屏下没有 throw（jsdom 不做布局，横向溢出要在真实浏览器看）', errors.length === 0, errors.join(' | '))
    window.close()
  }

  // 11) 账单页顶部就能直接选两种导入，不用先点进 Excel 导入
  {
    console.log('[11] 账单页顶部有两个导入入口')
    const { window, errors } = await open({ pathName: '/bills' })
    const text = bodyText(window)
    const links = Array.from(window.document.querySelectorAll('a')).map((a) => ({
      text: (a.textContent || '').trim(),
      href: a.getAttribute('href') || '',
    }))
    check('账单页渲染出来了', text.includes('账单记录'), text.slice(0, 80))
    check('顶部有「导入 Excel」', links.some((l) => l.text.includes('导入 Excel')), JSON.stringify(links))
    check('顶部有「导入截图」', links.some((l) => l.text.includes('导入截图')), JSON.stringify(links))
    check(
      '「导入 Excel」指向 /bills/import',
      links.some((l) => l.text.includes('导入 Excel') && /^\/bills\/import$/.test(l.href)),
      JSON.stringify(links),
    )
    check(
      '「导入截图」指向 /bills/import/screenshots',
      links.some((l) => l.text.includes('导入截图') && /^\/bills\/import\/screenshots$/.test(l.href)),
      JSON.stringify(links),
    )
    check('两个入口都是真链接（不是要点进去才出现）', links.filter((l) => /\/bills\/import/.test(l.href)).length >= 2)
    check('没有未捕获异常', errors.length === 0, errors.join(' | '))
    window.close()
  }

  // 12) 没同意「把截图发给服务商」时，按钮禁用且一发请求都不发
  {
    console.log('[12] 未同意图片发送时不能识别')
    const { window, errors, requests } = await open({ status: STATUS_NO_CONSENT })
    await pickImages(window, ['shot-1.png'])
    const text = bodyText(window)
    check('显示同意卡片', text.includes('是否允许把截图发给图片识别服务商'))
    check('写清发出去的是原图', text.includes('原图'))
    check('写清原图怎么处理', text.includes('临时目录') || text.includes('删掉'))
    check('提供撤回/同意入口', text.includes('撤回同意') || text.includes('同意并把截图'))
    const button = Array.from(window.document.querySelectorAll('button')).find((b) =>
      (b.textContent || '').includes('开始识别'),
    )
    check('开始识别按钮被禁用', Boolean(button) && button.disabled === true)
    if (button) {
      button.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
      await settle(window, 60)
    }
    check('没同意时没有上传图片', !requests.includes('/api/import/images'), requests.join(','))
    check('没同意时没有调用识别', !requests.includes('/api/import/images/recognize'), requests.join(','))
    check('未同意用例没有未捕获异常', errors.length === 0, errors.join(' | '))
    window.close()
  }

  // 13) 同意之后按钮可点，请求里带上 request_key
  {
    console.log('[13] 同意后按钮可点，请求带 request_key')
    const { window, errors, requests, bodies } = await open({})
    await pickImages(window, ['shot-1.png'])
    const button = Array.from(window.document.querySelectorAll('button')).find((b) =>
      (b.textContent || '').includes('开始识别'),
    )
    check('同意后按钮可用', Boolean(button) && button.disabled === false)
    check('显示剩余次数', bodyText(window).includes('还剩'))
    await clickButton(window, '开始识别')
    check('发出了识别请求', requests.includes('/api/import/images/recognize'), requests.join(','))
    const body = asBody(bodies['/api/import/images/recognize'])
    check('请求里带 request_key', Boolean(body && body.request_key), JSON.stringify(body))
    check('同意用例没有未捕获异常', errors.length === 0, errors.join(' | '))
    window.close()
  }

  // 14) 分类记忆：标出"按以前的分类预填"，并可以「本次不采用」
  {
    console.log('[14] 分类记忆标签与「本次不采用」')
    const { window, errors } = await open({ recognize: RECOGNIZE_MEMORY })
    await pickImages(window, ['shot-2.png'])
    await clickButton(window, '开始识别')
    const text = bodyText(window)
    check('显示记忆标签', text.includes('按你以前给') && text.includes('定的分类'), text.slice(0, 200))
    check('标签里带商户名', text.includes('第一食堂'))
    check('有「采用」按钮', text.includes('采用'))
    check('有「本次不采用」按钮', text.includes('本次不采用'))
    const skip = Array.from(window.document.querySelectorAll('button')).find((b) =>
      (b.textContent || '').includes('本次不采用'),
    )
    check('「本次不采用」是个真按钮', Boolean(skip))
    if (skip) {
      skip.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
      await settle(window, 80)
    }
    const after = bodyText(window)
    check('不采用后提示已跳过', after.includes('这次没用这条记忆'), after.slice(0, 200))
    const select = Array.from(window.document.querySelectorAll('select')).find((s) => s.value === '餐饮')
    check('不采用后分类被清空', !select, select && select.value)
    check('记忆用例没有未捕获异常', errors.length === 0, errors.join(' | '))
    window.close()
  }

  console.log('')
  if (failures.length) {
    console.log(`失败 ${failures.length} 项：${failures.join(' / ')}`)
    process.exit(1)
  }
  console.log('截图导入回归测试全部通过')
  process.exit(0)
}

main().catch((error) => {
  console.error('测试脚本自己崩了：', error)
  process.exit(2)
})
