// 管理员路由回归测试（可重复执行，属于项目资产）
//
// 背景：阶段 3B 的 App.jsx 里 AdminRoute 引用了一个不存在的 path 变量，
// 管理员一进 /admin/personas 或 /admin/invites 就整页白屏（ReferenceError）。
// 六页 smoke 只覆盖普通页面，所以没抓到。这个文件把管理员路由单独盯住。
//
// 它做的是：把 frontend/dist 里的**构建产物**挂进 jsdom 执行，接口用固定假数据，
// 逐个场景断言「页面有内容、没有运行时异常、必要时真的发了那个人设/邀请码请求」。
//
// 用法：
//   cd frontend
//   npm run build
//   npm run test:routes
//
// 注意：这里用的是 jsdom，不是真实浏览器。真实浏览器验收要另外做，不能拿这个冒充。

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

// ---------- 假接口数据（形状与后端一致，只覆盖管理员页面需要的部分）----------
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

const PERSONAS = {
  ok: true,
  active_count: 2,
  items: [
    {
      id: 1,
      name: '温和伙伴',
      summary: '语气温和，先肯定再提醒',
      prompt: '你是一位说话温和的伙伴，先回应感受再给建议。',
      is_active: 1,
      is_default: 1,
      sort_order: 10,
      version: 1,
      created_at: '2026-10-27T10:00:00',
      updated_at: '2026-10-27T10:00:00',
    },
    {
      id: 2,
      name: '理性规划师',
      summary: '结构清晰，直接讲数字',
      prompt: '你是一位理性规划师，先讲结构再讲取舍。',
      is_active: 1,
      is_default: 0,
      sort_order: 20,
      version: 1,
      created_at: '2026-10-27T10:00:00',
      updated_at: '2026-10-27T10:00:00',
    },
  ],
}

const TRANSACTIONS = {
  ok: true,
  items: [],
  total: 0,
  offset: 0,
  limit: 50,
  summary: { expense: 0, refund: 0, income: 0, transfer: 0, count: 0 },
}

const INVITES = {
  ok: true,
  invites: [
    {
      id: 1,
      code_hint: '****-AB12',
      max_uses: 3,
      used_count: 1,
      note: '给组员',
      expires_at: '2026-11-03T22:00:00',
      revoked_at: null,
      created_at: '2026-10-27T22:00:00',
      usable: true,
      unusable_reason: '',
      created_by_name: 'demo',
    },
  ],
}

const ADMIN_USERS = {
  ok: true,
  users: [
    { id: 1, username: 'demo', role: 'admin', is_active: 1, created_at: '2026-10-27T21:00:00', last_login_at: '2026-10-28T09:00:00' },
    { id: 2, username: 'teammate', role: 'user', is_active: 1, created_at: '2026-10-27T21:05:00', last_login_at: null },
  ],
}

function mePayload(isAdmin) {
  return {
    ok: true,
    authenticated: true,
    is_admin: isAdmin,
    login_required: true,
    env: 'trial',
    env_label: '试用环境',
    user: { id: isAdmin ? 1 : 2, username: isAdmin ? 'demo' : 'teammate', role: isAdmin ? 'admin' : 'user' },
    registration: { open: false, invite_required: true },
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

/**
 * 起一个干净的 jsdom 环境，按 pathname 打开页面。
 * 每个场景都新建 JSDOM + 重新 import 构建产物（相当于用户刷新浏览器）。
 */
async function open({ pathname, isAdmin }) {
  caseSeq += 1
  const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
    url: `http://127.0.0.1:8000${pathname}`,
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

  // jsdom 的 performance.now() 与 Node 全局 performance 会互相递归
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

  globalThis.fetch = async (input) => {
    const url = typeof input === 'string' ? input : input?.url || String(input)
    const pathnameOnly = url.replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    requests.push(pathnameOnly)
    if (pathnameOnly === '/api/meta') return makeResponse(META)
    if (pathnameOnly === '/api/auth/me') return makeResponse(mePayload(isAdmin))
    if (pathnameOnly === '/api/transactions') return makeResponse(TRANSACTIONS)
    if (pathnameOnly === '/api/admin/personas') return makeResponse(PERSONAS)
    if (pathnameOnly === '/api/admin/invites') return makeResponse(INVITES)
    if (pathnameOnly === '/api/admin/users') return makeResponse(ADMIN_USERS)
    return makeResponse({ ok: true, items: [] })
  }

  // 每次都用不同的 query，绕开 ESM 模块缓存，等于重新加载一次应用
  const url = `${pathToFileURL(entryFile).href}?case=${caseSeq}`
  try {
    await import(url)
  } catch (error) {
    errors.push(`import 失败: ${error && error.message}`)
  }
  await settle(window)
  console.error = realConsoleError
  return { window, errors, requests }
}

async function settle(window, minLength = 120, timeoutMs = 4000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    await new Promise((resolve) => setTimeout(resolve, 50))
    const text = window.document.body.textContent || ''
    if (text.length >= minLength) {
      // 再多等一拍，让 useEffect 里的请求发出去
      await new Promise((resolve) => setTimeout(resolve, 120))
      return
    }
  }
}

function bodyText(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

function check(name, condition, detail) {
  if (condition) {
    console.log(`  PASS ${name}`)
  } else {
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`)
    failures.push(name)
  }
}

async function main() {
  console.log('管理员路由回归测试（jsdom + 构建产物）')
  console.log(`入口：${path.relative(FRONTEND, entryFile)}\n`)

  // 1) 管理员打开 /admin/personas
  {
    console.log('[1] 管理员打开 /admin/personas')
    const { window, errors, requests } = await open({ pathname: '/admin/personas', isAdmin: true })
    const text = bodyText(window)
    check('页面有内容', text.length > 200, `只有 ${text.length} 字`)
    check('显示「AI 人设」标题', text.includes('AI 人设'))
    check('显示人设列表内容', text.includes('温和伙伴'))
    check('真的请求了人设列表', requests.includes('/api/admin/personas'), requests.join(','))
    check('没有运行时异常', errors.length === 0, errors.join(' | '))
  }

  // 2) 管理员打开 /admin/invites
  {
    console.log('[2] 管理员打开 /admin/invites')
    const { window, errors, requests } = await open({ pathname: '/admin/invites', isAdmin: true })
    const text = bodyText(window)
    check('页面有内容', text.length > 200, `只有 ${text.length} 字`)
    check('显示「邀请码管理」标题', text.includes('邀请码管理'))
    check('显示邀请码列表内容', text.includes('AB12'))
    check('真的请求了邀请码列表', requests.includes('/api/admin/invites'), requests.join(','))
    check('没有运行时异常', errors.length === 0, errors.join(' | '))
  }

  // 3) 非管理员打开两个管理页
  for (const pathname of ['/admin/personas', '/admin/invites']) {
    console.log(`[3] 非管理员打开 ${pathname}`)
    const { window, errors } = await open({ pathname, isAdmin: false })
    const text = bodyText(window)
    check('显示权限提示', text.includes('只有管理员能进'), text.slice(0, 120))
    check('没有渲染管理内容', !text.includes('现在的人设') && !text.includes('生成邀请码'))
    check('没有运行时异常', errors.length === 0, errors.join(' | '))
  }

  // 4) 从界面点导航进人设页
  {
    console.log('[4] 在账单页点「AI 人设」导航')
    const { window, errors } = await open({ pathname: '/bills', isAdmin: true })
    const links = Array.from(window.document.querySelectorAll('a')).filter((a) =>
      (a.textContent || '').includes('AI 人设'),
    )
    check('导航里有「AI 人设」', links.length > 0)
    if (links.length > 0) {
      links[0].dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true, button: 0 }))
      await settle(window, 200)
      const text = bodyText(window)
      check('点击后地址变成 /admin/personas', window.location.pathname === '/admin/personas', window.location.pathname)
      check('点击后显示人设页内容', text.includes('AI 人设') && text.includes('现在的人设'))
      check('点击后没有运行时异常', errors.length === 0, errors.join(' | '))
    }
  }

  // 5) 直接刷新 /admin/personas（新开环境 = 用户按 F5）
  {
    console.log('[5] 直接刷新 /admin/personas')
    const { window, errors, requests } = await open({ pathname: '/admin/personas', isAdmin: true })
    const text = bodyText(window)
    check('刷新后仍显示人设页', text.includes('AI 人设') && text.includes('现在的人设'))
    check('刷新后重新请求了人设列表', requests.filter((r) => r === '/api/admin/personas').length === 1)
    check('没有运行时异常', errors.length === 0, errors.join(' | '))
  }

  if (failures.length > 0) {
    console.log(`\n${failures.length} 项失败：${failures.join('；')}`)
    process.exit(1)
  }
  console.log('\n管理员路由回归测试全部通过')
}

main().catch((error) => {
  console.error('测试本身出错：', error)
  process.exit(1)
})
