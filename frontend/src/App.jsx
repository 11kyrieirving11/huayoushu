import { useEffect, useState } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api.js'
import { AuthProvider, useAuth } from './auth.jsx'
import { MetaContext } from './meta.js'
import { Loading, Note } from './components/ui.jsx'
import { NAV_ICONS } from './components/icons.jsx'
import Overview from './pages/Overview.jsx'
import Bills from './pages/Bills.jsx'
import Budget from './pages/Budget.jsx'
import Purchase from './pages/Purchase.jsx'
import Settings from './pages/Settings.jsx'
import ImportPage from './pages/Import.jsx'
import ScreenshotImport from './pages/ScreenshotImport.jsx'
import Login from './pages/Login.jsx'
import AdminInvites from './pages/AdminInvites.jsx'
import AdminPersonas from './pages/AdminPersonas.jsx'

// 导航：icon 指向 components/icons.jsx 里那套自绘 SVG，不再用单个汉字当图标。
const NAV = [
  { path: '/', label: '消费概览', hint: '统计与建议', icon: 'overview' },
  { path: '/bills', label: '账单记录', hint: '录入与核对', icon: 'bills' },
  { path: '/budget', label: '预算计划', hint: '生活费与目标', icon: 'budget' },
  { path: '/purchase', label: '购买分析', hint: '买之前先算', icon: 'purchase' },
  { path: '/settings', label: '数据设置', hint: '模型与清空', icon: 'settings' },
]

const ADMIN_NAV = [
  { path: '/admin/personas', label: 'AI 人设', hint: '口吻与侧重点', icon: 'personas' },
  { path: '/admin/invites', label: '邀请码管理', hint: '管理员', icon: 'invites' },
]

function NavIcon({ name, size = 24 }) {
  const Icon = NAV_ICONS[name]
  return <Icon size={size} />
}

export default function App() {
  return (
    <AuthProvider>
      <Shell />
    </AuthProvider>
  )
}

function Shell() {
  const auth = useAuth()
  const location = useLocation()
  const [meta, setMeta] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const loadMeta = async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await api.meta()
      setMeta(data)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadMeta()
  }, [])

  if (loading || auth.loading) {
    return (
      <div className="shell">
        <main className="main">
          <div className="page">
            <Loading label="正在连接本地后端…" />
            <div className="skeleton" style={{ width: '60%' }} />
            <div className="skeleton" style={{ width: '40%' }} />
          </div>
        </main>
      </div>
    )
  }

  if (error) {
    return (
      <div className="shell">
        <main className="main">
          <div className="page">
            <h1 className="page-title">连不上后端</h1>
            <p className="page-lede">{error}</p>
            <Note tone="error" title="后端没有启动">
              后端没有启动时，页面只能显示这一屏。请在项目根目录运行 <code>.\start.ps1</code>
              ，或者分两个窗口分别启动后端与前端。
            </Note>
            <div className="btn-row">
              <button className="btn" onClick={loadMeta}>
                重试
              </button>
            </div>
          </div>
        </main>
      </div>
    )
  }

  const needLogin = auth.loginRequired && !auth.authenticated
  const onLoginPage = location.pathname === '/login'

  // 试用环境必须登录：未登录访问财务页面先跳登录，登录后回到原页面
  if (needLogin && !onLoginPage) {
    const next = `${location.pathname}${location.search}`
    return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />
  }

  const nav = auth.isAdmin ? [...NAV, ...ADMIN_NAV] : NAV

  return (
    <MetaContext.Provider value={meta}>
      <div className={`app ${needLogin ? 'app-plain' : ''}`}>
        {needLogin ? null : (
          <aside className="app-rail">
            <div className="brand">
              <span className="brand-mark" aria-hidden="true">
                花
              </span>
              <span className="brand-text">
                <span className="brand-name">花有数</span>
                <span className="brand-sub">大学生消费账本 · 本地原型</span>
              </span>
            </div>

            <nav className="nav-group" aria-label="主导航">
              {NAV.map((item) => (
                <NavLink
                  key={item.path}
                  to={item.path}
                  end={item.path === '/'}
                  aria-current={undefined}
                  className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                >
                  <span className="nav-icon">
                    <NavIcon name={item.icon} />
                  </span>
                  <span className="nav-text">
                    <span className="nav-label">{item.label}</span>
                    <span className="nav-hint">{item.hint}</span>
                  </span>
                </NavLink>
              ))}
            </nav>

            {auth.isAdmin ? (
              <nav className="nav-group" aria-label="管理员导航">
                <span className="nav-group-title">管理员</span>
                {ADMIN_NAV.map((item) => (
                  <NavLink
                    key={item.path}
                    to={item.path}
                    className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                  >
                    <span className="nav-icon">
                      <NavIcon name={item.icon} />
                    </span>
                    <span className="nav-text">
                      <span className="nav-label">{item.label}</span>
                      <span className="nav-hint">{item.hint}</span>
                    </span>
                  </NavLink>
                ))}
              </nav>
            ) : null}

            <div className="nav-foot">
              {auth.authenticated ? (
                <div className="nav-user">
                  <strong>{auth.user?.username}</strong>
                  {auth.isAdmin ? <span className="nav-role">管理员</span> : null}
                  <button className="btn btn-quiet btn-sm" onClick={() => auth.logout()}>
                    退出
                  </button>
                </div>
              ) : (
                <div>本机单人模式 · 不用登录</div>
              )}
              <div className="nav-fine">
                数据只存在这台电脑上
                <br />
                {meta.app.name} · {meta.app.version}
              </div>
            </div>
          </aside>
        )}

        <main className="app-main">
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/admin/personas" element={<AdminRoute page="personas" />} />
            <Route path="/admin/invites" element={<AdminRoute page="invites" />} />
            <Route path="/" element={<Overview />} />
            <Route path="/bills" element={<Bills />} />
            <Route path="/bills/import" element={<ImportPage />} />
            <Route path="/bills/import/screenshots" element={<ScreenshotImport />} />
            <Route path="/budget" element={<Budget />} />
            <Route path="/purchase" element={<Purchase />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </main>

        {needLogin ? null : (
          <nav className="app-tabbar" aria-label="底部导航">
            {NAV.map((item) => (
              <NavLink
                key={item.path}
                to={item.path}
                end={item.path === '/'}
                className={({ isActive }) => `tab-item ${isActive ? 'active' : ''}`}
              >
                <span className="tab-icon">
                  <NavIcon name={item.icon} size={22} />
                </span>
                <span className="tab-label">{item.label}</span>
              </NavLink>
            ))}
          </nav>
        )}
      </div>
    </MetaContext.Provider>
  )
}

// 管理员页面共用同一层权限判断。页面类型由路由显式传入（page="personas" / "invites"），
// 不再从 location 猜——之前这里引用了一个不存在的 path 变量，管理员一进页面就整页白屏。
const ADMIN_PAGES = {
  personas: AdminPersonas,
  invites: AdminInvites,
}

function AdminRoute({ page }) {
  const auth = useAuth()
  if (!auth.isAdmin) {
    return (
      <div className="page">
        <h1 className="page-title">这一页只有管理员能进</h1>
        <p className="page-lede">这个页面只有管理员能进。</p>
        <div className="btn-row">
          <a className="btn btn-ghost" href="/">
            回到消费概览
          </a>
        </div>
      </div>
    )
  }
  const Page = ADMIN_PAGES[page]
  if (!Page) {
    // 兜底：路由配错时给一句人话，而不是 ReferenceError 白屏
    return (
      <div className="page">
        <h1 className="page-title">这个管理页面还没做</h1>
        <p className="page-lede">传进来的页面类型是「{String(page) || '空'}」，程序不认识。</p>
        <div className="btn-row">
          <a className="btn btn-ghost" href="/">
            回到消费概览
          </a>
        </div>
      </div>
    )
  }
  return <Page />
}

function NotFound() {
  return (
    <div className="page">
      <h1 className="page-title">这个地址没有页面</h1>
      <p className="page-lede">请从左侧导航进入各个功能页。</p>
      <Note tone="info" title="提示">
        手机上是底部导航条。
      </Note>
      <div className="btn-row">
        <a className="btn btn-ghost" href="/">
          回到消费概览
        </a>
      </div>
    </div>
  )
}
