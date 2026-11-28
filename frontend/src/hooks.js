// 极简数据加载 hook：统一 loading / error / 重试，避免每个页面各写一套。
import { useCallback, useEffect, useRef, useState } from 'react'

export function useAsync(fn, deps = []) {
  // stale = 手里还有上一轮的 data、但新的 deps 请求还没回来。
  // 页面要据此避免把旧范围的数字标成新范围（见概览）。
  const [state, setState] = useState({ loading: true, data: null, error: null, stale: false })
  const [nonce, setNonce] = useState(0)
  const fnRef = useRef(fn)
  fnRef.current = fn

  useEffect(() => {
    let alive = true
    setState((prev) => ({ ...prev, loading: true, error: null, stale: prev.data !== null }))
    Promise.resolve()
      .then(() => fnRef.current())
      .then((data) => {
        if (alive) setState({ loading: false, data, error: null, stale: false })
      })
      .catch((error) => {
        if (alive) setState({ loading: false, data: null, error: error.message || '请求失败', stale: false })
      })
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce])

  const reload = useCallback(() => setNonce((value) => value + 1), [])

  return { ...state, reload }
}
