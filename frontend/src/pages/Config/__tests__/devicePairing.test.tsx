// FR-33 设备配对（T06801）前端测试：桌面生成/撤销 + 移动端兑换跳转
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const mockCreateCode = vi.fn()
const mockListDevices = vi.fn()
const mockRevoke = vi.fn()
const mockConsume = vi.fn()
vi.mock('@/api/pairing', () => ({
  pairingApi: {
    createCode: () => mockCreateCode(),
    listDevices: () => mockListDevices(),
    revokeDevice: (id: number) => mockRevoke(id),
    consume: (p: unknown) => mockConsume(p),
  },
}))

import DevicePairing from '../DevicePairing'
import MobilePair from '@/mobile/pages/Pair'

const codeResult = {
  ok: true, code: 'ABCD-EFGH', expires_in: 300, expires_at: '',
  pairing_urls: ['http://192.168.1.5:8001/xianyu/m/pair?code=ABCD-EFGH'],
  qr_value: 'http://192.168.1.5:8001/xianyu/m/pair?code=ABCD-EFGH', note: null,
}

beforeEach(() => {
  vi.clearAllMocks()
  mockListDevices.mockResolvedValue([])
})

describe('桌面设备配对页', () => {
  it('生成配对码并展示局域网 URL', async () => {
    mockCreateCode.mockResolvedValue(codeResult)
    render(<DevicePairing />)
    fireEvent.click(await screen.findByRole('button', { name: /生成配对码/ }))
    await waitFor(() => expect(mockCreateCode).toHaveBeenCalled())
    const block = await screen.findByTestId('pairing-code-block')
    expect(block.textContent).toContain('ABCD-EFGH')
    expect(block.textContent).toContain('192.168.1.5:8001')
  })

  it('设备列表可撤销', async () => {
    mockListDevices.mockResolvedValue([
      { id: 7, device_name: 'iPhone', platform: 'mobile-web', issued_at: null, last_seen_at: null, active: true },
    ])
    mockRevoke.mockResolvedValue({ ok: true })
    render(<DevicePairing />)
    await screen.findByText('iPhone')
    fireEvent.click(screen.getByRole('button', { name: /撤\s*销/ }))
    // Popconfirm 气泡里的确认按钮同样是「撤 销」，取弹层中的那一个
    await waitFor(() => expect(screen.getAllByRole('button', { name: /撤\s*销/ }).length).toBe(2))
    const popConfirm = screen.getAllByRole('button', { name: /撤\s*销/ }).at(-1)!
    fireEvent.click(popConfirm)
    await waitFor(() => expect(mockRevoke).toHaveBeenCalledWith(7))
  })
})

describe('移动端配对页', () => {
  it('扫码 ?code 自动兑换并写入令牌', async () => {
    mockConsume.mockResolvedValue({ token: 'dev-tok-1', device: { id: 1, user_id: 'default', device_name: 'x', platform: '', issued_at: '', last_seen_at: null, active: true } })
    render(
      <MemoryRouter initialEntries={['/m/pair?code=ABCD-EFGH']}>
        <Routes>
          <Route path="/m/pair" element={<MobilePair />} />
          <Route path="/m/" element={<div>dashboard-probe</div>} />
        </Routes>
      </MemoryRouter>,
    )
    await waitFor(() => expect(mockConsume).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'ABCD-EFGH' }),
    ))
    await waitFor(() => expect(localStorage.getItem('xh_token')).toBe('dev-tok-1'))
    expect(await screen.findByText('配对成功，正在进入仪表盘…')).toBeInTheDocument()
    localStorage.removeItem('xh_token')
  })

  it('兑换失败展示服务端 detail', async () => {
    mockConsume.mockRejectedValue({ response: { data: { detail: '配对码已过期，请在桌面端重新生成' } } })
    render(<MemoryRouter><MobilePair /></MemoryRouter>)
    fireEvent.change(screen.getByTestId('m-pair-code'), { target: { value: 'ZZZZ-ZZZZ' } })
    fireEvent.click(screen.getByTestId('m-pair-submit'))
    expect(await screen.findByText('配对码已过期，请在桌面端重新生成')).toBeInTheDocument()
  })
})
