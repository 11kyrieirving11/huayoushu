// 阶段 3C 前端回归：数据设置页的「访问方式」（本机模式 / 私人网络模式）
//
// 它把 frontend/dist 的构建产物挂进 jsdom，接口用固定假数据（形状按真实 /api/health
// 抄，已脱敏），再真的渲染设置页。覆盖：
//   1) 本机模式：显示「仅本机（127.0.0.1）」与「现在只有本机能访问」；
//   2) 私人网络模式：显示「私人网络试用（Tailscale）」与「这是私人网络，不是公网服务」，
//      并说明仍需邀请码、账号之间互相看不到数据、AI 默认关闭、截图识别未完成；
//   3) 两种模式下页面都不出现本机绝对路径、数据库文件名、密钥样式字符串；
//   4) health 接口失败时给出错误提示，而不是白屏。
//
// 用法：
//   cd frontend
//   npm run build
//   npm run test:remote
//
// 注意：jsdom 不是真实浏览器，也不连真实 Tailscale；真实设备访问要另做。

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
  app: { name: '花有数', version: '0.8.0-stage3c' },
  categories: [{ key: '餐饮', hint: '食堂、外卖' }],
  urgency_options: [{ key: 'high', label: '近期必须用' }],
  data_policy: [],
}

function mePayload(env) {
  // 试用环境要做登录，所以这里给一个「已登录」的试用账号；is_admin=false。
  return {
    ok: true,
    authenticated: true,
    user: { id: 1, username: 'tester', role: 'user' },
    env,
    env_label: env === 'trial' ? '试用' : '开发',
    login_required: env === 'trial',
    registration: { open: false, invite_required: true },
    is_admin: false,
  }
}

function healthPayload(env, access) {
  return {
    ok: true,
    app: '花有数',
    version: '0.8.0-stage3c',
    env,
    env_label: env === 'trial' ? '试用' : '开发',
    database: { configured: true, kind: 'file' },
    access,
  }
}

const LOCAL_ACCESS = { mode: 'local', label: '仅本机' }
const TAILNET_ACCESS = { mode: 'tailnet', label: '私人网络（Tailscale）' }

const AI_STATUS = {
  ok: true,
  ai: {
    configured: false,
    status_text: '未配置模型服务',
    consent: false,
    used_today: 0,
    daily_limit: 20,
    personas: [],
    persona_id: null,
  },
  text: { configured: false, status_text: '未配置模型服务' },
  vision: { configured: false, status_text: '未配置图片识别服务' },
}

function settle(window, ms = 160) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

let caseSeq = 0
async function mount(route, stubs = {}) {
  caseSeq += 1
  const dom = new JSDOM(html.replace(/<script[^>]*src="[^"]*"[^>]*><\/script>/g, ''), {
    url: 'http://127.0.0.1:8000/',
    pretendToBeVisual: true,
    runScripts: 'outside-only',
  })
  const { window } = dom
  const requests = []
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
  window.history.replaceState({}, '', route)

  const env = stubs.env || 'development'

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
    if (pathname === '/api/auth/me') return respond(mePayload(env))
    if (pathname === '/api/ai/status') return respond(AI_STATUS)
    if (pathname === '/api/health') {
      if (stubs.health === null) return respond({ detail: '服务暂时不可用' }, 503)
      return respond(healthPayload(env, stubs.health || LOCAL_ACCESS))
    }
    if (pathname === '/api/category-memory') return respond({ ok: true, rules: [], summary: {}, scope_labels: {}, source_labels: {} })
    if (pathname === '/api/stats') {
      return respond({
        ok: true,
        counts: { transactions: 0, demo_transactions: 0, plans: 0, purchases: 0, expense_cents: 0 },
        storage: { where: '本机', env },
      })
    }
    return respond({ ok: true, items: [] })
  }

  const realError = console.error
  console.error = (...args) => errors.push(args.join(' '))
  try {
    await import(`${pathToFileURL(entryFile).href}?case=${caseSeq}`)
  } catch (error) {
    errors.push(`import 失败: ${error && error.message}`)
  }
  await settle(window, 260)
  console.error = realError
  return { window, errors, requests }
}

/** 轮询等某段文字出现（接口是异步的，固定 sleep 容易偶发失败）。 */
async function waitFor(window, needle, timeout = 2500) {
  const started = Date.now()
  while (Date.now() - started < timeout) {
    if ((window.document.body.textContent || '').includes(needle)) return true
    await settle(window, 60)
  }
  return (window.document.body.textContent || '').includes(needle)
}

function text(window) {
  return (window.document.body.textContent || '').replace(/\s+/g, ' ')
}

/** 页面上不该出现的东西：本机绝对路径、数据库文件名、密钥样式字符串、公网/内网地址。 */
function leaks(window) {
  const body = text(window)
  const patterns = [
    { name: 'Windows 绝对路径', re: /[A-Za-z]:\\\\|[A-Za-z]:\\/ },
    { name: '数据库文件名', re: /huayoushu[_-]?trial\.db|huayoushu\.db/ },
    { name: '密钥样式', re: /sk-[A-Za-z0-9]{8,}/ },
    { name: 'Tailscale 地址', re: /\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b/ },
    { name: '邮箱/账号样式', re: /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/ },
  ]
  return patterns.filter((item) => item.re.test(body)).map((item) => item.name)
}

async function scenarioLocal() {
  console.log('\n[1] 本机模式（development）：只监听 127.0.0.1')
  const { window, errors, requests } = await mount('/settings', { env: 'development', health: LOCAL_ACCESS })
  await waitFor(window, '访问方式')
  const body = text(window)
  check('设置页有「访问方式」标题', body.includes('访问方式'))
  check('显示「仅本机（127.0.0.1）」', body.includes('仅本机（127.0.0.1）'))
  check('说明现在是本机模式', body.includes('现在只有本机能访问'))
  check('不冒充私人网络模式', !body.includes('私人网络试用（Tailscale）'))
  // 截图识别已经是实现好的功能：设置页不能再写"还没做/不会上传"这种旧话术。
  check('隐私说明与截图功能一致（不再说还没做）', !body.includes('还没做') && !body.includes('还没有实现'))
  check('截图说明写清是原图、要单独同意', body.includes('原图') && body.includes('单独同意'))
  check('文本 AI 与截图识别分别同意', body.includes('文本') && body.includes('截图'))
  check('请求了 /api/health', requests.includes('GET /api/health'))
  check('没有泄露路径/密钥/地址', leaks(window).length === 0, leaks(window).join('、'))
  check('无未捕获异常', errors.length === 0, errors.join(' | '))
}

async function scenarioTailnet() {
  console.log('\n[2] 私人网络模式（trial + Tailscale Serve）')
  const { window, errors, requests } = await mount('/settings', { env: 'trial', health: TAILNET_ACCESS })
  await waitFor(window, '私人网络试用（Tailscale）')
  const body = text(window)
  check('显示「私人网络试用（Tailscale）」', body.includes('私人网络试用（Tailscale）'))
  check('明确「不是公网服务」', body.includes('这是私人网络，不是公网服务'))
  check('说明仍需邀请码', body.includes('邀请码'))
  check('说明账号之间互相看不到', body.includes('互相看不到'))
  check('说明 AI 仍要单独同意', body.includes('同意'))
  check('说明截图识别要单独同意、并会发原图', body.includes('单独同意') && body.includes('原图'))
  check('不再出现「截图识别还没做」这类旧说法', !body.includes('还没做') && !body.includes('还没有实现'))
  check('不泄露路径/密钥/地址', leaks(window).length === 0, leaks(window).join('、'))
  check('无未捕获异常', errors.length === 0, errors.join(' | '))
}

async function scenarioHealthDown() {
  console.log('\n[3] health 接口失败：给提示、不白屏')
  const { window, errors } = await mount('/settings', { env: 'development', health: null })
  await waitFor(window, '读取失败')
  const body = text(window)
  check('页面仍然渲染出来', body.includes('数据设置'))
  check('给出读取失败提示', body.includes('读取失败'))
  check('无未捕获异常', errors.length === 0, errors.join(' | '))
}

console.log('阶段 3C 前端回归（jsdom + 构建产物，不是真实浏览器）')
await scenarioLocal()
await scenarioTailnet()
await scenarioHealthDown()

console.log('')
if (failures.length) {
  console.log(`有 ${failures.length} 项失败：`)
  for (const name of failures) console.log(` - ${name}`)
  process.exit(1)
}
console.log('全部访问方式用例通过')
