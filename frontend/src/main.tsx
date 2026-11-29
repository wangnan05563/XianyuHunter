import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import App from './App'
import { ThemeProvider, useTheme } from './contexts/ThemeContext'
import { createAntdTheme } from './design-system'
import './design-system/tokens.css'
import './index.css'
import './design-system/components.css'

// 顶层 ConfigProvider 根据实际主题生成 token：
// - 浅色：暖白工作区 + 品牌橙
// - 暗色：暖黑表面 + 完整 text/border/table 覆盖
// 旧页面继续消费 --xh-*；四期页面消费 --ds-* 与 AntD token。
function ThemedRoot() {
  const { isDark } = useTheme()
  return (
    <ConfigProvider locale={zhCN} theme={createAntdTheme(isDark)}>
      <BrowserRouter basename="/xianyu">
        <App />
      </BrowserRouter>
    </ConfigProvider>
  )
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ThemeProvider>
      <ThemedRoot />
    </ThemeProvider>
  </React.StrictMode>,
)
