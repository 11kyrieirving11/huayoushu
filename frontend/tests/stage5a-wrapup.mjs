// 阶段 5A 收尾回归：概览日期范围切换时的旧数据、以及退出登录的成功/失败反馈。
// 用真实构建产物挂进 jsdom，fetch 是可控的假后端（不连真服务）。

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { load, withConsumption } from './fixtures/load.mjs'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND = path.resolve(HERE, '..')
const DIST = path.join(FRONTEND, 'dist')

let failures = 0
let checks = 0

function check(name, ok, detail = '') {
  checks += 1
  if (ok) {
    console.log(`  PASS ${name}`)
  } else {
    failures += 1
    console.log(`  FAIL ${name} ${detail}`)
  }
}

function readAsset(kind) {
  const dir = path.join(DIST, 'assets')
  const file = fs.readdirSync(dir).find((name) => name.startsWith('index-') && name.endsWith(kind))
  if (!file) throw new Error(`找不到构建产物 ${kind}，先执行 npm run build`)
  return path.join(dir, file)
}

function bootstrap(html, win) {
  for (const key of Object.getOwnPropertyNames(win)) {
    if (key in globalThis) continue
    try {
      globalThis[key] = win[key]
    } catch {
      /* 只读属性跳过 */
    }
  }
  globalThis.window = win
  globalThis.document = win.document
  globalThis.HTMLElement = win.HTMLElement
  globalThis.MutationObserver = win.MutationObserver
  globalThis.getComputedStyle = win.getComputedStyle.bind(win)
  globalThis.requestAnimationFrame = (cb) => win.setTimeout(() => cb(Date.now()), 16)
  globalThis.cancelAnimationFrame = (id) => win.clearTimeout(id)
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} })
  // ECharts 需要 canvas 上下文；jsdom 没有，用空壳顶上（这里的断言都不看图形本身）
  const ctxStub = new Proxy(
    {
      measureText: () => ({ width: 10 }),
      getImageData: () => ({ data: [] }),
      createLinearGradient: () => ({ addColorStop() {} }),
      createRadialGradient: () => ({ addColorStop() {} }),
      getLineDash: () => [],
      setLineDash: () => {},
      save: () => {},
      restore: () => {},
      canvas: { width: 600, height: 320 },
    },
    {
      get(target, key) {
        if (key in target) return target[key]
        return () => undefined
      },
      set() {
        return true
      },
    },
  )
  win.HTMLCanvasElement.prototype.getContext = () => ctxStub
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function waitFor(fn, timeout = 3500) {
  const start = Date.now()
  while (Date.now() - start < timeout) {
    const value = fn()
    if (value) return value
    await sleep(50)
  }
  return null
}

function jsonResponse(payload, status = 200) {
  const text = JSON.stringify(payload)
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => 'application/json' },
    async json() {
      return JSON.parse(text)
    },
    async text() {
      return text
    },
  }
}

const META = load('meta.json')
const ME = load('me-anon.json')
const OVERVIEW = load('overview.json')
const STATS_BASE = load('stats-oct.json')
const ME_ADMIN = { ...ME, login_required: true, authenticated: true, user: { id: 1, username: 'admin1', role: 'admin' } }

function statsPayload(start, end, consumption) {
  return withConsumption(STATS_BASE, { start, end, cents: consumption })
}

function mountApp({ routes }) {
  const html = '<!doctype html><html><head><meta charset="utf-8"></head><body><div id="root"></div></body></html>'
  const dom = new JSDOM(html, { url: 'http://127.0.0.1/', pretendToBeVisual: true })
  bootstrap(html, dom.window)
  const win = dom.window
  win.fetch = globalThis.fetch
  globalThis.fetch = async (url) => {
    const target = String(url)
    for (const route of routes) {
      if (target.includes(route.match)) return route.handler(target)
    }
    // 没写到的接口给一份形状安全的空响应，避免页面因为缺字段整页崩
    if (target.includes('/api/ai/status')) {
      return jsonResponse({
        ok: true,
        configured: false,
        status_text: '未配置模型服务',
        text: { configured: false, model: '', base_url: '', consent: false },
        vision: { configured: false, model: '', base_url: '' },
        quota: { used_today: 0, daily_limit: 20, remaining: 20 },
        failed_count: 0,
        last_error: null,
        personas: [],
        prefs: { persona_id: null, consent: false },
        log: [],
      })
    }
    return jsonResponse({ ok: true })
  }
  return { dom, win }
}

async function scenarioOverviewStale() {
  console.log('\n[1] 概览：日期范围切换时不把旧金额标成新范围')

  let releaseFirst = null
  let statsCalls = 0
  const routes = [
    { match: '/api/meta', handler: () => jsonResponse(META) },
    { match: '/api/auth/me', handler: () => jsonResponse(ME) },
    { match: '/api/overview', handler: () => jsonResponse(OVERVIEW) },
    {
      match: '/api/stats/summary',
      handler: (target) => {
        statsCalls += 1
        const isThisMonth = target.includes('start=2026-10-01')
        if (statsCalls === 1) return jsonResponse(statsPayload('2026-10-01', '2026-10-31', 12000))
        if (isThisMonth) return jsonResponse(statsPayload('2026-10-01', '2026-10-31', 12000))
        // 第二次（切到上月）故意挂住，用来观察「更新中」
        return new Promise((resolve) => {
          releaseFirst = () => resolve(jsonResponse(statsPayload('2026-09-01', '2026-09-30', 5850)))
        })
      },
    },
  ]

  const { win } = mountApp({ routes })
  await import(pathToFileURLSafe(readAsset('.js')))
  const text = () => win.document.body.textContent || ''

  const initial = await waitFor(() => (text().includes('120.00') ? text() : null), 5000)
  check('首屏显示本月消费 ¥120.00（不含转账的 ¥300）', Boolean(initial), initial ? '' : text().slice(0, 120))

  const before = text()
  check('切范围之前显示统计范围说明', before.includes('统计范围'))

  // 切到「上月」：请求挂住，此时不能出现「上月 ¥120.00」这种假象
  const monthBtn = Array.from(win.document.querySelectorAll('button')).find((btn) => btn.textContent.trim() === '上月')
  check('能找到「上月」分段按钮', Boolean(monthBtn))
  monthBtn.dispatchEvent(new win.MouseEvent('click', { bubbles: true }))

  const updating = await waitFor(() => (text().includes('正在更新') ? text() : null), 3000)
  check('请求挂住时给出「正在更新」提示', Boolean(updating), updating ? '' : text().slice(0, 160))
  // 只断言「主数字 + 旁边三张卡」这两块：它们直接标着当前统计范围，
  // 切范围后绝不能还挂着上一段的金额。
  const heroNow = () => {
    const hero = win.document.querySelector('.ov-main')
    const side = win.document.querySelector('.ov-side')
    return `${hero ? hero.textContent : ''}||${side ? side.textContent : ''}`
  }
  const heroText = heroNow()
  check('主数字旁边给出「正在更新」而不是旧金额', heroText.includes('正在更新'), heroText.slice(0, 160))
  check(
    '更新期间不把旧金额伪装成新范围',
    !heroText.includes('120.00') && !heroText.includes('¥120'),
    heroText.slice(0, 200),
  )

  if (releaseFirst) releaseFirst()
  const after = await waitFor(() => (text().includes('5,850.00') || text().includes('¥58.50') ? text() : null), 4000)
  check('新数据回来后显示上月的 58.50', Boolean(after), after ? '' : text().slice(0, 200))
}

function pathToFileURLSafe(file) {
  return new URL(`file://${file.replace(/\\/g, '/')}`).href
}

async function scenarioStatsError() {
  console.log('\n[2] 概览：统计失败不显示成 0 元')

  const routes = [
    { match: '/api/meta', handler: () => jsonResponse(META) },
    { match: '/api/auth/me', handler: () => jsonResponse(ME) },
    { match: '/api/overview', handler: () => jsonResponse(OVERVIEW) },
    { match: '/api/stats/summary', handler: () => jsonResponse({ detail: '统计服务暂时不可用' }, 500) },
  ]

  const { win } = mountApp({ routes })
  await import(pathToFileURLSafe(readAsset('.js') + '?err=1'))
  const text = () => win.document.body.textContent || ''

  const shown = await waitFor(() => (text().includes('没有读出来') ? text() : null), 5000)
  check('失败时说明统计没读出来', Boolean(shown), shown ? '' : text().slice(0, 160))
  check('失败时不显示 ¥0.00 当作有效结果', Boolean(shown) && !shown.includes('¥0.00'), shown ? shown.slice(0, 200) : '')
}

async function scenarioLogout() {
  console.log('\n[3] 退出登录：只有真的退了才说成功')

  const loggedIn = ME_ADMIN

  // 3a 成功：服务端返回 ok，随后 /auth/me 变成未登录
  {
    let loggedOut = false
    const routes = [
      { match: '/api/meta', handler: () => jsonResponse(META) },
      { match: '/api/auth/me', handler: () => jsonResponse(loggedOut ? { ...loggedIn, authenticated: false, user: null } : loggedIn) },
      { match: '/api/auth/logout', handler: () => { loggedOut = true; return jsonResponse({ ok: true }) } },
      { match: '/api/data/scopes', handler: () => jsonResponse({ ok: true, scopes: [] }) },
      { match: '/api/ai/status', handler: () => jsonResponse({ ok: true, configured: false, text: {}, vision: {} }) },
      { match: '/api/stats', handler: () => jsonResponse({ ok: true }) },
    ]
    const { win } = mountApp({ routes })
    await import(pathToFileURLSafe(readAsset('.js') + '?lo=ok'))
    await waitFor(() => (win.document.body.textContent || '').includes('admin1'), 4000)
    win.history.pushState({}, '', '/settings')
    win.dispatchEvent(new win.PopStateEvent('popstate'))
    const btn = await waitFor(() => Array.from(win.document.querySelectorAll('button')).find((b) => b.textContent.trim() === '退出登录'), 4000)
    check('设置页有「退出登录」按钮', Boolean(btn))
    btn.dispatchEvent(new win.MouseEvent('click', { bubbles: true }))
    const done = await waitFor(() => ((win.document.body.textContent || '').includes('已经退出登录') ? true : null), 4000)
    check('成功时提示已经退出', Boolean(done))
  }

  // 3b 失败：服务端 500，会话其实还在
  {
    const routes = [
      { match: '/api/meta', handler: () => jsonResponse(META) },
      { match: '/api/auth/me', handler: () => jsonResponse(loggedIn) },
      { match: '/api/auth/logout', handler: () => jsonResponse({ detail: '会话服务暂时不可用' }, 500) },
      { match: '/api/data/scopes', handler: () => jsonResponse({ ok: true, scopes: [] }) },
      { match: '/api/ai/status', handler: () => jsonResponse({ ok: true, configured: false, text: {}, vision: {} }) },
      { match: '/api/stats', handler: () => jsonResponse({ ok: true }) },
    ]
    const { win } = mountApp({ routes })
    await import(pathToFileURLSafe(readAsset('.js') + '?lo=fail'))
    await waitFor(() => (win.document.body.textContent || '').includes('admin1'), 4000)
    win.history.pushState({}, '', '/settings')
    win.dispatchEvent(new win.PopStateEvent('popstate'))
    const btn = await waitFor(() => Array.from(win.document.querySelectorAll('button')).find((b) => b.textContent.trim() === '退出登录'), 4000)
    if (btn) btn.dispatchEvent(new win.MouseEvent('click', { bubbles: true }))
    const failed = await waitFor(() => ((win.document.body.textContent || '').includes('没有退出成功') ? true : null), 4000)
    check('失败时明确说没退出成功', Boolean(failed), (win.document.body.textContent || '').slice(0, 200))
    check('失败时仍然是登录状态（侧栏还能看到账号）', (win.document.body.textContent || '').includes('admin1'))
    check('失败时没有出现「已经退出登录」', !(win.document.body.textContent || '').includes('已经退出登录'))
  }
}

async function main() {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) {
    console.error('先执行 npm run build 再跑这个测试')
    process.exit(1)
  }
  await scenarioOverviewStale()
  await scenarioStatsError()
  await scenarioLogout()

  console.log(`\n共 ${checks} 项断言，失败 ${failures} 项`)
  if (failures > 0) {
    console.error('阶段 5A 收尾回归测试有失败项')
    process.exit(1)
  }
  console.log('阶段 5A 收尾回归测试全部通过')
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
