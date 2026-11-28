// 启动时读一次的元数据（分类清单、紧迫度选项等），放在单独模块里，
// 避免页面组件反过来 import App.jsx 形成循环依赖。
import { createContext, useContext } from 'react'

export const MetaContext = createContext({ categories: [], urgency_options: [], app: {} })

export function useMeta() {
  return useContext(MetaContext)
}
