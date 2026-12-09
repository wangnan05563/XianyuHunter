/**
 * FR-33 设备配对（T06801）桌面页
 *
 * 生成一次性短时配对码（5 分钟）+ 局域网配对二维码，手机扫码即连；
 * 下方列出已配对设备，可随时撤销（撤销后立即失效，服务端锁内清缓存）。
 */
import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Card, Popconfirm, QRCode, Space, Table, Tag, Typography, message,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { pairingApi, type PairedDevice, type PairingCodeResult } from '@/api/pairing'
import { formatShortDateTime } from '@/utils/timeFormat'

export default function DevicePairing() {
  const [pairing, setPairing] = useState<PairingCodeResult | null>(null)
  const [secondsLeft, setSecondsLeft] = useState(0)
  const [creating, setCreating] = useState(false)
  const [devices, setDevices] = useState<PairedDevice[]>([])
  const [loadingDevices, setLoadingDevices] = useState(true)

  const loadDevices = useCallback(async () => {
    setLoadingDevices(true)
    try {
      setDevices(await pairingApi.listDevices())
    } catch (e) {
      message.error(`设备列表加载失败：${String((e as Error)?.message || e)}`)
    } finally {
      setLoadingDevices(false)
    }
  }, [])

  useEffect(() => { void loadDevices() }, [loadDevices])

  // 配对码倒计时（到期后二维码/码自动作废，需重新生成）
  useEffect(() => {
    if (!pairing) return undefined
    const timer = setInterval(() => {
      setSecondsLeft((s) => {
        if (s <= 1) { clearInterval(timer); return 0 }
        return s - 1
      })
    }, 1000)
    return () => clearInterval(timer)
  }, [pairing])

  const createCode = async () => {
    setCreating(true)
    try {
      const res = await pairingApi.createCode()
      setPairing(res)
      setSecondsLeft(res.expires_in)
    } catch (e) {
      message.error(`配对码生成失败：${String((e as Error)?.message || e)}`)
    } finally {
      setCreating(false)
    }
  }

  const revoke = async (id: number) => {
    try {
      await pairingApi.revokeDevice(id)
      message.success('已撤销，该设备令牌立即失效')
      await loadDevices()
    } catch (e) {
      message.error(`撤销失败：${String((e as Error)?.message || e)}`)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card
        title="手机配对"
        extra={<Button icon={<ReloadOutlined />} loading={creating} onClick={() => void createCode()}>生成配对码</Button>}
      >
        {!pairing && (
          <Typography.Text type="secondary">
            点击「生成配对码」，手机在同一局域网（或 Tailscale）内扫码或输入配对码即可连接。
            配对码一次性使用、5 分钟有效。
          </Typography.Text>
        )}
        {pairing && (
          <Space size="large" align="start" wrap data-testid="pairing-code-block">
            <QRCode value={pairing.qr_value} size={180} status={secondsLeft === 0 ? 'expired' : 'active'}
              onRefresh={() => void createCode()} />
            <div>
              <Typography.Text type="secondary">配对码</Typography.Text>
              <div style={{ fontSize: 30, fontWeight: 700, letterSpacing: 2, fontFamily: 'monospace' }}>
                {pairing.code}
              </div>
              <Typography.Text type={secondsLeft > 60 ? 'secondary' : 'warning'}>
                {secondsLeft === 0 ? '已过期，请重新生成' : `剩余 ${secondsLeft} 秒 · 一次性`}
              </Typography.Text>
              {pairing.note && (
                <Alert style={{ marginTop: 8, maxWidth: 360 }} type="warning" showIcon message={pairing.note} />
              )}
              {pairing.pairing_urls.length > 0 && (
                <div style={{ marginTop: 8 }}>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>可手输地址：</Typography.Text>
                  {pairing.pairing_urls.map((u) => (
                    <Typography.Paragraph key={u} copyable style={{ fontSize: 12, margin: '2px  0' }}>
                      {u}
                    </Typography.Paragraph>
                  ))}
                </div>
              )}
            </div>
          </Space>
        )}
      </Card>

      <Card title="已配对设备" extra={<Button size="small" onClick={() => void loadDevices()}>刷新</Button>}>
        <Table<PairedDevice>
          rowKey="id"
          size="small"
          loading={loadingDevices}
          dataSource={devices}
          pagination={false}
          locale={{ emptyText: '暂无配对设备' }}
          columns={[
            { title: '设备', dataIndex: 'device_name' },
            { title: '平台', dataIndex: 'platform', width: 110, render: (p: string) => <Tag>{p || '—'}</Tag> },
            { title: '配对时间', dataIndex: 'issued_at', width: 170, render: (v: string | null) => formatShortDateTime(v, 'date-time') },
            { title: '最近活跃', dataIndex: 'last_seen_at', width: 170, render: (v: string | null) => formatShortDateTime(v, 'month-day-time') },
            {
              title: '状态', dataIndex: 'active', width: 90,
              render: (a: boolean) => (a ? <Tag color="green">活跃</Tag> : <Tag>已撤销</Tag>),
            },
            {
              title: '操作', key: 'ops', width: 90,
              render: (_v, row) => (row.active ? (
                <Popconfirm title="撤销后该设备立即失效" okText="撤销" okButtonProps={{ danger: true }}
                  onConfirm={() => void revoke(row.id)}>
                  <Button size="small" danger>撤销</Button>
                </Popconfirm>
              ) : '—'),
            },
          ]}
        />
      </Card>
    </div>
  )
}
