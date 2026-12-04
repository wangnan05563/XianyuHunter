import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../../contexts/ThemeContext'

const wrap = (node: React.ReactNode) => render(
  <ThemeProvider>
    <MemoryRouter>
      <AntApp>{node}</AntApp>
    </MemoryRouter>
  </ThemeProvider>,
)

const mocks = vi.hoisted(() => ({
  aboutGet: vi.fn(),
  listDatasets: vi.fn(),
  exportDownload: vi.fn(),
  taskList: vi.fn(),
  linkList: vi.fn(),
  linkLive: vi.fn(),
  batchStatus: vi.fn(),
  batchPause: vi.fn(),
  batchResume: vi.fn(),
  batchStop: vi.fn(),
  batchPatch: vi.fn(),
  batchPreview: vi.fn(),
  cleanupPreview: vi.fn(),
  cleanupHistory: vi.fn(),
  listHistory: vi.fn(),
  getHistoryDetail: vi.fn(),
  configGet: vi.fn(),
}))

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>()
  return {
    ...actual,
    aboutApi: { ...actual.aboutApi, get: mocks.aboutGet },
    exportApi: { ...actual.exportApi, listDatasets: mocks.listDatasets, downloadFile: mocks.exportDownload },
    taskApi: { ...actual.taskApi, list: mocks.taskList },
    taskLinkApi: { ...actual.taskLinkApi, list: mocks.linkList, live: mocks.linkLive },
    batchRefreshApi: { ...actual.batchRefreshApi, getStatus: mocks.batchStatus, pause: mocks.batchPause, resume: mocks.batchResume, stop: mocks.batchStop, patchConfig: mocks.batchPatch, triggerPreview: mocks.batchPreview, cleanupHistoryPreview: mocks.cleanupPreview, cleanupHistory: mocks.cleanupHistory, listHistory: mocks.listHistory, getHistoryDetail: mocks.getHistoryDetail },
    configApi: { ...actual.configApi, get: mocks.configGet },
  }
})

import Help from '../Help'
import Export from '../Export'
import About from '../About'
import ItemList from '../Items/ItemList'
import BatchRefresh from '../Maintenance/BatchRefresh'
import { useConfigStore } from '../../stores/configStore'
import { makeAppConfig } from '../Config/__tests__/pageFixtures'

const TASK = {
  id: 't1', name: '测试任务', keyword: '相机', min_price: 100, max_price: 900,
  max_publish_days: 7, mode: 'notify', region: null, exclude_words: '',
  search_filters: '', cron: '', use_cron: 0, interval_seconds: 300,
  eval_threshold: 60, ai_prompt: null, notify_bargain_only: 0,
  auto_buy_bargain_only: 0,
}

const LINK = {
  link_key: 'k1',
  item_id: 'i1',
  task_id: 't1',
  display: {
    title: '九成新相机', price: 500, is_sold: false, want_cnt: 12,
    region: '郑州', brand: '索尼', publish_time: '2026-11-26 10:00:00',
    seller_nick: '卖家', pic_url: '',
  },
}

beforeEach(() => {
  const config = makeAppConfig()
  mocks.aboutGet.mockReset().mockResolvedValue({
    version: '0.4.20261127.1', build_date: '2026-11-27', git_sha: '7606beb0',
    browser: { active: 'Chrome 159' },
  })
  mocks.exportDownload.mockReset().mockResolvedValue({ rows: 3, filename: 'items.xlsx' })
  mocks.listDatasets.mockReset().mockResolvedValue({ datasets: [
    { key: 'items', columns: ['id', 'title'], description: '商品数据' },
    { key: 'orders', columns: ['id', 'status'], description: '订单数据' },
  ] })
  mocks.taskList.mockReset().mockResolvedValue({ items: [TASK], total: 1 })
  mocks.linkList.mockReset().mockResolvedValue({ items: [LINK], total: 1 })
  mocks.linkLive.mockReset().mockResolvedValue({ items: [LINK], total: 1 })
  mocks.batchStatus.mockReset().mockResolvedValue({
    status: 'idle', last_run_at: '2026-11-27 04:00:00',
    last_result: { success: 3, failed: 1, skipped: 0 },
    change_log: [], enabled: false, interval_minutes: 60,
    batch_size: 20, max_items_per_run: 100, history_retention_days: 7,
    progress: null, control_available: true,
  })
  mocks.batchPause.mockReset().mockResolvedValue({ ok: true, message: '已暂停' })
  mocks.batchResume.mockReset().mockResolvedValue({ ok: true, message: '已继续' })
  mocks.batchStop.mockReset().mockResolvedValue({ ok: true, message: '已停止' })
  mocks.batchPatch.mockReset().mockResolvedValue({ ok: true, message: '已保存' })
  mocks.batchPreview.mockReset().mockResolvedValue({ ok: true, count: 0, items: [] })
  mocks.cleanupPreview.mockReset().mockResolvedValue({ matched: 3 })
  mocks.cleanupHistory.mockReset().mockResolvedValue({ ok: true, deleted: 3 })
  mocks.listHistory.mockReset().mockResolvedValue({ items: [{
    id: 1, task_id: 7, trigger_source: 'manual', started_at: '2026-11-27 04:00:00', completed_at: '2026-11-27 04:02:00',
    total: 5, success: 4, failed: 1, skipped: 0, status: 'partial', error_messages: [{ message: '超时', count: 1 }], consecutive_failures: 0,
  }], total: 1 })
  mocks.getHistoryDetail.mockReset().mockResolvedValue({
    id: 1, task_id: 7, trigger_source: 'manual', started_at: '2026-11-27 04:00:00', completed_at: '2026-11-27 04:02:00',
    total: 5, success: 4, failed: 1, skipped: 0, status: 'partial', error_messages: [{ message: '超时', count: 1 }], consecutive_failures: 0,
  })
  mocks.configGet.mockReset().mockResolvedValue(config)
  useConfigStore.setState({ config, original: structuredClone(config), loading: false, error: null })
})

describe('桌面功能页首屏渲染', () => {
  it('帮助页渲染目录与问答', async () => {
    wrap(<Help />)
    await waitFor(() => expect(screen.getAllByText(/帮助|常见问题|使用/).length).toBeGreaterThan(0))
  })

  it('导出页渲染数据集卡', async () => {
    wrap(<Export />)
    await waitFor(() => expect(mocks.listDatasets).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByTestId('export-page')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByText('商品数据')).toBeInTheDocument())
    fireEvent.click(screen.getAllByText('导出 CSV')[0])
    await waitFor(() => expect(mocks.exportDownload).toHaveBeenCalled())
  })

  it('关于页渲染版本信息', async () => {
    wrap(<About />)
    await waitFor(() => expect(mocks.aboutGet).toHaveBeenCalled())
    await waitFor(() => expect(screen.getAllByText(/0\.4\.20261127\.1/).length).toBeGreaterThan(0))
  })

  it('商品列表页加载任务与链接', async () => {
    wrap(<ItemList />)
    await waitFor(() => expect(mocks.taskList).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByText(/九成新相机/)).toBeInTheDocument())
  })

  it('批量刷新页渲染状态与控制', async () => {
    wrap(<BatchRefresh />)
    await waitFor(() => expect(mocks.batchStatus).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByTestId('batch-refresh-page')).toBeInTheDocument())
  })

  it('批量刷新运行中可暂停与继续', async () => {
    mocks.batchStatus.mockResolvedValue({
      status: 'running', last_run_at: null, last_result: null, change_log: [], enabled: true,
      interval_minutes: 60, batch_size: 20, max_items_per_run: 100, history_retention_days: 7,
      progress: { current: 1, total: 3, success: 1, failed: 0, skipped: 0 }, control_available: true,
    })
    wrap(<BatchRefresh />)
    await waitFor(() => expect(screen.getByTestId('batch-refresh-page')).toBeInTheDocument())
    await waitFor(() => expect(mocks.batchStatus).toHaveBeenCalled())
    fireEvent.click(screen.getByText('暂停'))
    await waitFor(() => expect(mocks.batchPause).toHaveBeenCalled())
    fireEvent.click(screen.getByText('保存'))
    await waitFor(() => expect(mocks.batchPatch).toHaveBeenCalled())
  })
})
