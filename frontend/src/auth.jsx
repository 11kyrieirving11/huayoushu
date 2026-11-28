import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { api } from './api.js'

// 阶段 3A：登录态只放在内存 + 服务端 Cookie 里。
// 这里刻意不碰 localStorage：会话令牌是 HttpOnly Cookie，脚本读不到，也就偷不走。
const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [state, setState] = useState({ loading: true, data: null, error: null })

  const refresh = useCallback(async () => {
    setState((prev) => ({ ...prev, loading: true, error: null }))
    try {
      const data = await api.authMe()
      setState({ loading: false, data, error: null })
      return data
    } catch (err) {
      setState({ loading: false, data: null, error: err.message })
      return null
    }
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  const value = useMemo(
    () => ({
      loading: state.loading,
      error: state.error,
      me: state.data,
      user: state.data?.user || null,
      authenticated: Boolean(state.data?.authenticated),
      loginRequired: Boolean(state.data?.login_required),
      isAdmin: Boolean(state.data?.is_admin),
      refresh,
      async login(username, password) {
        const data = await api.authLogin({ username, password })
        await refresh()
        return data
      },
      async register(payload) {
        const data = await api.authRegister(payload)
        await refresh()
        return data
      },
      async logout() {
        // 只有服务端确认（或会话已经过期）并且本地确实变成未登录，才算退出成功。
        // 网络错误、服务端 5xx 都原样抛给调用方，不能假装退出了。
        let serverError = null
        try {
          await api.authLogout()
        } catch (err) {
          serverError = err
        }
        const me = await refresh()
        if (!me || typeof me.authenticated !== 'boolean') {
          // 连「现在是不是登录」都读不到，就不能说退出成功
          throw new Error('没能确认退出结果，请刷新页面确认一下。')
        }
        if (me.authenticated) {
          throw serverError || new Error('服务端没有确认退出，你仍然是登录状态，请重试。')
        }
        return true
      },
      async deleteAccount(password) {
        const data = await api.deleteAccount({ password, confirm_text: '删除' })
        await refresh()
        return data
      },
    }),
    [state, refresh],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth 必须放在 AuthProvider 里面')
  return context
}
