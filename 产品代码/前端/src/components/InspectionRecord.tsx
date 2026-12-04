import { useEffect, useState } from 'react'
import { Alert, Space, Spin, Tag, Typography } from 'antd'
import { api } from '../api'
import type { TraceStep } from '../types'
import FrameTrace from './FrameTrace'

export function useDiagnosticsAccess() {
  const [unlocked, setUnlocked] = useState(false)
  useEffect(() => {
    let active = true
    const refresh = () => {
      void api.diagnosticsAccess().then((access) => {
        if (active) setUnlocked(access.unlocked)
      }).catch(() => { if (active) setUnlocked(false) })
    }
    refresh()
    window.addEventListener('diagnostics-access-changed', refresh)
    const timer = window.setInterval(refresh, 30_000)
    return () => {
      active = false
      window.clearInterval(timer)
      window.removeEventListener('diagnostics-access-changed', refresh)
    }
  }, [])
  return unlocked
}

export function LiveDiagnostics({ frameId, status }: { frameId: string; status: string }) {
  const [record, setRecord] = useState<{ trace: TraceStep[]; status: string; error: string | null } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    let timer: number | undefined
    const refresh = async () => {
      try {
        const data = await api.frameTrace(frameId)
        if (!active) return
        setRecord(data)
        setError('')
        if (data.status === 'pending' || data.status === 'running') {
          timer = window.setTimeout(() => void refresh(), 900)
        }
      } catch (error) {
        if (!active) return
        if (String(error).startsWith('Error: 403 ')) {
          setRecord(null)
          setError('管理员诊断已锁定。')
          return
        }
        setError('暂时无法读取诊断记录。')
        if (status === 'pending' || status === 'running') {
          timer = window.setTimeout(() => void refresh(), 2000)
        }
      }
    }
    void refresh()
    return () => { active = false; window.clearTimeout(timer) }
  }, [frameId, status])
  const stoppedAtPrescreen = record?.trace.some((step) => step.step === 'prescreen_skip')
  const stoppedAtQuality = record?.trace.some((step) => step.step === 'quality_gate')
  const statusLabel = record?.status === 'done' ? '已结束'
    : record?.status === 'failed' ? '部分检查未完成'
    : record?.status === 'pending' ? '排队中' : '运行中'
  return (
    <section className="live-diagnostics" aria-label="管理员诊断">
      <Typography.Text strong>管理员诊断</Typography.Text>
      {error ? <Alert type="error" showIcon message={error} /> : record ? (
        <>
          <Space wrap style={{ display: 'flex', marginBlock: '8px 12px' }}>
            <Tag>{statusLabel}</Tag>
            <Tag>帧 {frameId.slice(0, 8)}</Tag>
          </Space>
          {stoppedAtPrescreen && <Alert showIcon type="info" style={{ marginBottom: 16 }}
            message="预筛未找到可检查设备，流程在此结束"
            description="本帧未执行后续子项判定、二次确认和 OCR 读表。" />}
          {stoppedAtQuality && <Alert showIcon type="warning" style={{ marginBottom: 16 }}
            message="图片质量检查未通过，流程在此结束" />}
          {record.error && <Alert showIcon type="warning" style={{ marginBottom: 16 }}
            message="部分检查未完成" description={[...new Set(record.error.split(/[;；]/).map((part) => part.trim()).filter(Boolean))].join("。")} />}
          {record.trace.length || record.status === 'done' || record.status === 'failed'
            ? <FrameTrace trace={record.trace} status={record.status} />
            : <Typography.Text type="secondary">等待首条运行记录…</Typography.Text>}
        </>
      ) : <Spin />}
    </section>
  )
}
