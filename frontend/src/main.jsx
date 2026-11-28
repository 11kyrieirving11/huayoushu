import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App.jsx'
import './styles.css'
// 新设计系统的令牌与样式放在旧样式之后：同权重时后者生效，
// 未改版的页面只共享颜色/间距/控件，不会被动到布局。
import './ui/tokens.css'
import './ui/ui.css'
// 波普艺术风格层：在最后加载，用同一套 --ui-* 变量覆盖旧配色与几何
import './ui/pop.css'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </React.StrictMode>,
)
