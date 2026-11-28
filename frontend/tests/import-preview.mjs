// Excel 导入预览回归测试（可重复执行，属于项目资产）
//
// 背景：阶段 3B 之后，导入页点「解析并预览」会整页白屏。用户看到的是空白页面，
// 控制台里是一条未捕获的渲染异常——jsdom 六页 smoke 不点按钮，所以没抓到。
// 这个文件专门盯住「解析并预览」这一步：正常、空结果、脏数据、4xx、5xx、
// 文件过期、改映射后重解、翻页后重解，每种都要求仍然留在导入流程里并显示内容。
//
// 它做的是：把 frontend/dist 里的构建产物挂进 jsdom，接口用固定假数据（形状
// 按真实 /api/import/preview 响应抄，已脱敏），然后真的点按钮。
//
// 用法：
//   cd frontend
//   npm run build
//   npm run test:import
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
  console.error('dist/index.html 里没有找到 JS 入口，构建产物可能不完整')
  process.exit(2)
}
const entryFile = path.join(DIST, entryMatch[1].replace(/^assets\//, 'assets' + path.sep))
if (!fs.existsSync(entryFile)) {
  console.error(`构建入口不存在：${entryFile}`)
  process.exit(2)
}

// ---------- 假接口数据（形状与后端一致）----------
const META = {
  ok: true,
  app: { name: '花有数', version: '0.7.0-stage3b' },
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
  urgency_options: [
    { key: 'high', label: '近期必须用' },
    { key: 'medium', label: '早晚要买，但不急' },
    { key: 'low', label: '只是想看看' },
  ],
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

const SAMPLES = {
  ok: true,
  items: [{ name: '模拟账单_内部统一格式.xlsx', size_bytes: 6473, label: '模拟数据' }],
}

const UPLOAD = {
  ok: true,
  file: {
    file_id: 'file-abc123',
    filename: 'synthetic.xlsx',
    size_bytes: 5120,
    sha256: 'a'.repeat(64),
  },
  sheets: [
    {
      name: '账单',
      index: 0,
      max_row: 5,
      max_column: 8,
      header_row: 1,
      columns: [
        { index: 0, letter: 'A', name: '交易时间', samples: ['2025-09-05 12:30:00'] },
        { index: 1, letter: 'B', name: '金额', samples: ['15.50'] },
        { index: 2, letter: 'C', name: '收支方向', samples: ['支出'] },
        { index: 3, letter: 'D', name: '交易状态', samples: ['交易成功'] },
        { index: 4, letter: 'E', name: '商户', samples: ['第一食堂'] },
        { index: 5, letter: 'F', name: '分类', samples: ['餐饮'] },
        { index: 6, letter: 'G', name: '备注', samples: [''] },
        { index: 7, letter: 'H', name: '原始交易号', samples: ['T-1'] },
      ],
      sample_rows: [{ row_no: 2, cells: ['2025-09-05 12:30:00', '15.50', '支出', '交易成功', '第一食堂', '餐饮', '', 'T-1'] }],
      mapping_suggestions: {
        trade_date: 0,
        amount: 1,
        direction: 2,
        status: 3,
        merchant: 4,
        category: 5,
        note: 6,
        external_id: 7,
      },
    },
  ],
  platform: { platform: 'other', label: '其他平台', evidence: '按表头认不出来', score: 0 },
  limits: { max_bytes: 5242880, max_rows: 10000, max_columns: 60 },
  message: '文件读进来了。',
}

function row(rowNo, overrides = {}) {
  return {
    row_no: rowNo,
    action: 'import',
    values: {
      trade_date: '2025-09-05',
      trade_time: '12:30:00',
      amount_cents: 1550,
      direction: 'expense',
      status: 'success',
      nature: null,
      merchant: '第一食堂',
      product: '',
      category: '餐饮',
      category_source: 'platform',
      category_reason: '文件里的分类列写的是「餐饮」',
      note: '',
      external_id: 'T-1',
    },
    issues: [],
    use_defaults: [],
    ...overrides,
  }
}

const PREVIEW_OK = {
  ok: true,
  file: UPLOAD.file,
  sheet: '账单',
  header_row: 1,
  headers: ['交易时间', '金额', '收支方向', '交易状态', '商户', '分类', '备注', '原始交易号'],
  mapping: UPLOAD.sheets[0].mapping_suggestions,
  defaults: { direction: '', status: '', category: '' },
  missing_required: [],
  counts: { parsed: 2, importable: 2, needs_fix: 0, skipped: 0, defaulted: { direction: 0, status: 0, category: 0 } },
  rows: [
    row(2),
    row(3, {
      values: {
        ...row(3).values,
        amount_cents: 2400,
        merchant: '奶茶店',
        category: '其他',
        category_source: 'default',
        category_reason: '没认出关键词',
        external_id: 'T-2',
      },
    }),
  ],
  total_rows: 2,
  offset: 0,
  limit: 50,
  has_more: false,
  writes_ledger: false,
  message: '以上只是预览，还没有写进账单。',
}

// 空工作表 / 零行
const PREVIEW_EMPTY = {
  ...PREVIEW_OK,
  counts: { parsed: 0, importable: 0, needs_fix: 0, skipped: 0, defaulted: { direction: 0, status: 0, category: 0 } },
  rows: [],
  total_rows: 0,
  has_more: false,
}

// 可选字段缺失 / null / 类型不对：前端必须稳健处理，不能崩
const PREVIEW_MESSY = {
  ok: true,
  file: UPLOAD.file,
  sheet: '账单',
  header_row: 1,
  headers: null,
  mapping: null,
  defaults: null,
  missing_required: null,
  counts: null,
  rows: [
    {
      row_no: 2,
      action: 'import',
      values: null,
      issues: null,
      use_defaults: null,
    },
    {
      row_no: 3,
      action: 'needs_fix',
      values: { trade_date: null, amount_cents: null, direction: null, status: null, merchant: null, category: null },
      issues: [{ code: 'amount_missing', level: 'error', field: 'amount', message: '金额这一格是空的' }],
      use_defaults: [],
    },
    null,
  ],
  total_rows: 3,
  offset: 0,
  limit: 50,
  has_more: false,
  writes_ledger: false,
  message: '以上只是预览，还没有写进账单。',
}

let caseSeq = 0
let failures = []

async function settle(window, minLength = 80, timeoutMs = 4000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    await new Promise((resolve) => setTimeout(resolve, 50))
    const text = window.document.body.textContent || ''
    if (text.length >= minLength) {
      await new Promise((resolve) => setTimeout(resolve, 150))
      return
    }
  }
}

function bodyText(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

async function open({ preview }) {
  caseSeq += 1
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: 'http://127.0.0.1:8000/bills/import',
    pretendToBeVisual: true,
  })
  const { window } = dom

  const errors = []
  const requests = []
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
    if (pathnameOnly === '/api/meta') return respond(META)
    if (pathnameOnly === '/api/auth/me') return respond(ME)
    if (pathnameOnly === '/api/import/samples') return respond(SAMPLES)
    if (pathnameOnly === '/api/import/upload') return respond(UPLOAD)
    if (pathnameOnly === '/api/import/columns') {
      return respond({
        ok: true,
        sheet: '账单',
        header_row: 1,
        columns: UPLOAD.sheets[0].columns,
        mapping_suggestions: UPLOAD.sheets[0].mapping_suggestions,
        sample_rows: UPLOAD.sheets[0].sample_rows,
      })
    }
    if (pathnameOnly === '/api/import/preview') {
      if (preview && preview.status && preview.status !== 200) {
        return respond(preview.body || { detail: '出错了' }, preview.status)
      }
      return respond(preview && preview.body ? preview.body : PREVIEW_OK)
    }
    if (pathnameOnly === '/api/transactions') {
      return respond({ ok: true, items: [], total: 0, offset: 0, limit: 50, summary: { expense: 0, refund: 0, income: 0, transfer: 0, count: 0 } })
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
  return { window, errors, requests, dom }
}

/** 上传一个合成文件（不读真实账单）。 */
async function uploadFile(window) {
  const input = window.document.querySelector('input[type="file"]')
  if (!input) return false
  const file = new window.File([new Uint8Array([0x50, 0x4b, 0x03, 0x04])], 'synthetic.xlsx', {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  input.dispatchEvent(new window.Event('change', { bubbles: true }))
  await settle(window, 80)
  return true
}

/** 找到一个文字包含 needle 的按钮并点击。 */
async function clickButton(window, needle) {
  const buttons = Array.from(window.document.querySelectorAll('button'))
  const target = buttons.find((button) => (button.textContent || '').includes(needle))
  if (!target) return false
  target.dispatchEvent(new window.MouseEvent('click', { bubbles: true }))
  await settle(window, 80)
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

/** 每种场景共同的底线：还在导入路由、页面有内容、没有未捕获异常。 */
function checkStaysOnImportPage(window, errors, label) {
  const text = bodyText(window)
  check(`${label}：仍留在导入路由`, window.location.pathname === '/bills/import', window.location.pathname)
  check(`${label}：页面还有内容（不是白屏）`, text.length > 200, `只有 ${text.length} 字`)
  check(`${label}：显示「导入 Excel 账单」标题`, text.includes('导入 Excel 账单'))
  check(`${label}：没有未捕获异常`, errors.length === 0, errors.join(' | '))
}

async function main() {
  console.log('Excel 导入预览回归测试（jsdom + 构建产物）')
  console.log(`入口：${path.relative(FRONTEND, entryFile)}\n`)

  // 1) 正常解析
  {
    console.log('[1] 正常解析并显示预览')
    const { window, errors, requests } = await open({})
    await uploadFile(window)
    const clicked = await clickButton(window, '解析并预览')
    check('找到并点击了「解析并预览」', clicked)
    check('真的请求了 /api/import/preview', requests.includes('/api/import/preview'), requests.join(','))
    check('页面显示预览表头', bodyText(window).includes('逐行核对') || bodyText(window).includes('待处理'))
    const inputValues = Array.from(window.document.querySelectorAll('input'))
      .map((input) => input.value || '')
      .join(' | ')
    check('预览里能看到金额', inputValues.includes('15.50') || bodyText(window).includes('15.50'), inputValues.slice(0, 160))
    checkStaysOnImportPage(window, errors, '正常解析')
    window.close()
  }

  // 2) 零行结果
  {
    console.log('[2] 空工作表 / 零行结果')
    const { window, errors } = await open({ preview: { body: PREVIEW_EMPTY } })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '零行结果')
    window.close()
  }

  // 3) 缺字段 / null / 异常行
  {
    console.log('[3] 响应缺字段、null、异常行')
    const { window, errors } = await open({ preview: { body: PREVIEW_MESSY } })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '脏数据')
    window.close()
  }

  // 4) 4xx
  {
    console.log('[4] /api/import/preview 返回 400')
    const { window, errors } = await open({
      preview: { status: 400, body: { detail: '这份文件里没有可导入的行，请检查表头和字段映射。' } },
    })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '400')
    check('显示了后端给的错误原因', bodyText(window).includes('没有可导入的行'), bodyText(window).slice(-160))
    window.close()
  }

  // 5) 5xx
  {
    console.log('[5] /api/import/preview 返回 500')
    const { window, errors } = await open({
      preview: { status: 500, body: { detail: '服务器内部错误，请稍后再试' } },
    })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '500')
    window.close()
  }

  // 6) 文件过期
  {
    console.log('[6] 暂存文件过期（404）')
    const { window, errors } = await open({
      preview: { status: 404, body: { detail: '这个文件已经过期或后端重启过了，请重新上传一次' } },
    })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '404')
    check('提示文件已过期', bodyText(window).includes('过期'), bodyText(window).slice(-160))
    window.close()
  }

  // 7) 改映射后重新解析
  {
    console.log('[7] 修改列映射后重新解析')
    const { window, errors, requests } = await open({})
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    // 第 3 步没有「解析并预览」按钮，要按真实路径先回上一步再改映射
    await clickButton(window, '返回改映射')
    const selects = Array.from(window.document.querySelectorAll('select'))
    const amountSelect = selects.find((select) =>
      Array.from(select.options || []).some((option) => (option.textContent || '').includes('金额')),
    )
    if (amountSelect) {
      amountSelect.value = '1'
      amountSelect.dispatchEvent(new window.Event('change', { bubbles: true }))
      await settle(window, 80)
    }
    const before = requests.filter((item) => item === '/api/import/preview').length
    await clickButton(window, '解析并预览')
    const after = requests.filter((item) => item === '/api/import/preview').length
    check('重新解析又发了一次预览请求', after > before, `${before} → ${after}`)
    checkStaysOnImportPage(window, errors, '改映射重解')
    window.close()
  }

  // 8) 翻页后重新解析
  {
    console.log('[8] 翻页后再重新解析')
    const { window, errors } = await open({
      preview: { body: { ...PREVIEW_OK, total_rows: 120, has_more: true } },
    })
    await uploadFile(window)
    await clickButton(window, '解析并预览')
    const clickedNext = await clickButton(window, '下一页')
    check('翻页按钮可用', clickedNext)
    await clickButton(window, '解析并预览')
    checkStaysOnImportPage(window, errors, '翻页重解')
    window.close()
  }

  console.log('')
  if (failures.length > 0) {
    console.log(`导入预览回归测试失败：${failures.length} 项`)
    for (const name of failures) console.log(`  - ${name}`)
    process.exit(1)
  }
  console.log('导入预览回归测试全部通过（jsdom，不是真实浏览器）')
}

main().catch((error) => {
  console.error('测试脚本自己崩了：', error)
  process.exit(1)
})
