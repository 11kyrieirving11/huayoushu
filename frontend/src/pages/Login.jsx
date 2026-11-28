import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../auth.jsx'
import { Note } from '../components/ui.jsx'

// 登录 / 邀请码注册。两个模式共用一个页面，避免新手在两个地址之间来回找。
export default function Login() {
  const auth = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [mode, setMode] = useState('login')
  const [form, setForm] = useState({ username: '', password: '', invite_code: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  // 从「数据设置 → 退出登录」回来时带一句提示：确认退出之后才写进去的。
  const [notice, setNotice] = useState(() => {
    try {
      const text = window.sessionStorage.getItem('huayoushu.logoutNotice')
      if (text) window.sessionStorage.removeItem('huayoushu.logoutNotice')
      return text
    } catch {
      return null
    }
  })

  const next = new URLSearchParams(location.search).get('next') || '/'

  useEffect(() => {
    document.title = mode === 'login' ? '登录 · 花有数' : '用邀请码注册 · 花有数'
  }, [mode])

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setError(null)
    if (!form.username.trim()) return setError('请填用户名')
    if (!form.password) return setError('请填密码')
    if (mode === 'register' && !form.invite_code.trim()) return setError('请填邀请码')
    setBusy(true)
    try {
      if (mode === 'login') {
        await auth.login(form.username.trim(), form.password)
      } else {
        await auth.register({
          username: form.username.trim(),
          password: form.password,
          invite_code: form.invite_code.trim().toUpperCase(),
        })
      }
      navigate(next, { replace: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const switchMode = (value) => {
    setMode(value)
    setError(null)
  }

  return (
    <div className="auth-wrap">
      <div className="auth-card">
        <div className="auth-brand">
          <span className="brand-mark" aria-hidden="true">
            花
          </span>
          <span>
            <span className="auth-name">花有数</span>
            <span className="auth-sub">大学生消费账本 · 邀请制试用</span>
          </span>
        </div>

        <div className="segment" role="tablist" aria-label="登录或注册">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={mode === 'login' ? 'active' : ''}
            onClick={() => switchMode('login')}
          >
            登录
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={mode === 'register' ? 'active' : ''}
            onClick={() => switchMode('register')}
          >
            用邀请码注册
          </button>
        </div>

        <form onSubmit={submit} noValidate>
          <div className="field">
            <label className="field-label" htmlFor="username">
              用户名
            </label>
            <input
              id="username"
              autoComplete="username"
              value={form.username}
              onChange={(event) => setField('username', event.target.value)}
              placeholder="字母、数字、下划线或短横线"
              maxLength={32}
            />
          </div>

          <div className="field">
            <label className="field-label" htmlFor="password">
              密码
            </label>
            <input
              id="password"
              type="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              value={form.password}
              onChange={(event) => setField('password', event.target.value)}
              placeholder="至少 8 位"
              maxLength={200}
            />
          </div>

          {mode === 'register' ? (
            <div className="field">
              <label className="field-label" htmlFor="invite">
                邀请码
              </label>
              <input
                id="invite"
                value={form.invite_code}
                onChange={(event) => setField('invite_code', event.target.value)}
                placeholder="HYS-XXXX-XXXX-XXXX"
                maxLength={64}
                autoCapitalize="characters"
              />
              <div className="field-hint">没有邀请码不能注册。问一下发你链接的同学或组织者。</div>
            </div>
          ) : null}

          {notice ? (
            <Note tone="info" title="刚才的操作">
              {notice}
            </Note>
          ) : null}

          {error ? (
            <Note tone="error" title="没能完成">
              {error}
            </Note>
          ) : null}

          <div className="auth-actions">
            <button className="btn" type="submit" disabled={busy}>
              {busy ? '正在处理…' : mode === 'login' ? '登录' : '创建账号'}
            </button>
            <button
              className="btn btn-quiet"
              type="button"
              disabled={busy}
              onClick={() => switchMode(mode === 'login' ? 'register' : 'login')}
            >
              {mode === 'login' ? '我有邀请码' : '已经有账号了'}
            </button>
          </div>
        </form>

        <div className="auth-foot">
          <p>
            这是试用环境：账单存在运行服务的这台电脑上，主机管理员在技术上可以打开数据库文件。
            AI 建议是可选功能：默认关闭，只有你在「数据设置 → AI 建议与隐私」里明确同意之后，
            才会把该功能需要的有限字段发给配置的模型服务商。
          </p>
          <p>
            忘记密码？<Link to="/login">目前没有自助找回</Link>，请联系组织者重置。
          </p>
        </div>
      </div>
    </div>
  )
}
