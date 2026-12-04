import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../../../contexts/ThemeContext'

const mocks = vi.hoisted(() => ({ getStatus: vi.fn(), getConfig: vi.fn(), cloudflareLoginStatus: vi.fn() }))

vi.mock('../../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api')>()
  return {
    ...actual,
    tunnelApi: { ...actual.tunnelApi, getStatus: mocks.getStatus, getConfig: mocks.getConfig, cloudflareLoginStatus: mocks.cloudflareLoginStatus },
  }
})

import Tunnel from '../Tunnel'

const wrap = (node: React.ReactNode) => render(
  <ThemeProvider><MemoryRouter><AntApp>{node}</AntApp></MemoryRouter></ThemeProvider>,
)

beforeEach(() => {
  mocks.getStatus.mockReset().mockResolvedValue({ status: 'stopped', public_url: null, provider: 'cloudflare' })
  mocks.getConfig.mockReset().mockResolvedValue({
    provider: 'cloudflare', local_port: 8000, cpolar_authtoken_masked: '', cpolar_authtoken_configured: false,
    binary_path: '', auto_start: false, tunnel_mode: 'quick', tunnel_name: 'xianyu', tunnel_id: '',
    credentials_file: '', hostname: '', cert_file: '', cert_file_configured: false,
  })
  mocks.cloudflareLoginStatus.mockReset().mockResolvedValue({ logged_in: true, account: 'test@example.com' })
})

describe('内网穿透页首屏', () => {
  it('渲染运行状态与配置表单', async () => {
    wrap(<Tunnel />)
    await waitFor(() => expect(screen.getByTestId('tunnel-page')).toBeInTheDocument())
    await waitFor(() => expect(mocks.getStatus).toHaveBeenCalled())
    await waitFor(() => expect(mocks.getConfig).toHaveBeenCalled())
  })
})
