import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Alert,
  Badge,
  Button,
  Collapse,
  Drawer,
  Empty,
  Image,
  Input,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
  Upload,
} from 'antd'
import { PictureOutlined, SendOutlined } from '@ant-design/icons'
import { api } from '../api'
import FrameTrace from '../components/FrameTrace'
import type { HazardEvent, PointInfo, TaskDetail, TaskFrame, TaskSummary } from '../types'

const STATUS_DOT: Record<string, 'success' | 'processing' | 'error' | 'default'> = {
  done: 'success',
  running: 'processing',
  pending: 'default',
  failed: 'error',
}

function ChatUserBubble({ frame }: { frame: TaskFrame }) {
  return (
    <div className="chat-row chat-row-user">
      <div className="chat-bubble chat-bubble-user">
        <Space size={6} wrap style={{ marginBottom: 6 }}>
          <Tag color="blue">上传图片</Tag>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {frame.captured_at?.replace('T', ' ').slice(0, 19)}
          </Typography.Text>
        </Space>
        {frame.url ? (
          <Image
            src={frame.url}
            width={200}
            style={{ borderRadius: 8, display: 'block' }}
            placeholder
          />
        ) : (
          <div style={{ width: 200, height: 120, background: '#eee', borderRadius: 8 }} />
        )}
        <div style={{ fontSize: 12, color: '#8c8c8c', marginTop: 4 }}>
          {frame.width}×{frame.height}
        </div>
      </div>
    </div>
  )
}

function EventCard({ event }: { event: HazardEvent }) {
  return (
    <div className={`verdict-card ${event.is_hazard ? 'verdict-hazard' : 'verdict-normal'}`}>
      <Space size={6} wrap>
        <Tag color={event.is_hazard ? 'red' : 'green'}>
          {event.is_hazard ? '疑似隐患' : '未见异常'}
        </Tag>
        <Tag color="geekblue">{event.check_item_name ?? event.hazard_type ?? '—'}</Tag>
        {event.level && <Tag color="orange">{event.level}</Tag>}
        <Tag>置信 {(event.confidence * 100).toFixed(0)}%</Tag>
        {event.sop_pending && <Tag color="warning">判据待确认</Tag>}
        {event.degraded && <Tag color="error">降级</Tag>}
        {event.need_manual_review && <Tag color="purple">需人工</Tag>}
      </Space>
      <Typography.Paragraph style={{ margin: '6px 0 0', fontSize: 13 }}>
        {event.reason}
      </Typography.Paragraph>
      {event.evidence_url && (
        <Image src={event.evidence_url} width={120} style={{ borderRadius: 6, marginTop: 4 }} />
      )}
      {event.is_hazard && (
        <div style={{ marginTop: 4 }}>
          <Link to={`/board?event=${event.event_id}`}>去复核 →</Link>
        </div>
      )}
    </div>
  )
}

function ChatAiBubble({ frame, onOpenTrace }: { frame: TaskFrame; onOpenTrace: () => void }) {
  const events = frame.events ?? (frame.event ? [frame.event] : [])
  const hazards = events.filter((e) => e.is_hazard)
  const running = frame.status === 'pending' || frame.status === 'running'
  const steps = frame.trace ?? []
  const stepNames: Record<string, string> = {
    preprocess: '预处理',
    quality_gate: '质量门禁',
    dispatch: '判定调度',
    roi: 'ROI 裁剪',
    judge: '模型判定',
    verify: '二次确认',
    meter: 'OCR 读表',
  }

  return (
    <div className="chat-row chat-row-ai">
      <div className="chat-bubble chat-bubble-ai">
        <Space size={6} wrap style={{ marginBottom: 8 }}>
          <Tag color={running ? 'processing' : frame.status === 'failed' ? 'error' : 'success'}>
            {running ? '思考中…' : frame.status === 'failed' ? '已完成（有降级）' : '识别完成'}
          </Tag>
          <Tag>{steps.length} 步</Tag>
          {hazards.length > 0 && <Tag color="red">{hazards.length} 条隐患</Tag>}
        </Space>

        {running && (
          <div style={{ marginBottom: 8 }}>
            <Spin size="small" /> <span style={{ marginLeft: 8, fontSize: 12 }}>正在按子项逐条判定…</span>
            <div style={{ marginTop: 6 }}>
              {steps.map((s, i) => (
                <Tag key={i} style={{ marginBottom: 4 }}>
                  {stepNames[s.step] ?? s.step}
                </Tag>
              ))}
            </div>
          </div>
        )}

        {steps.length > 0 && (
          <Collapse
            size="small"
            ghost
            defaultActiveKey={running ? ['trace'] : []}
            items={[
              {
                key: 'trace',
                label: `思考链路（${steps.length} 步，点击展开看提示词与模型原始输出）`,
                children: <FrameTrace trace={steps} />,
              },
            ]}
          />
        )}

        {events.length > 0 ? (
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            {events.map((e) => (
              <EventCard key={e.event_id} event={e} />
            ))}
          </Space>
        ) : (
          !running && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {frame.error ?? '本帧没有产生结论'}
            </Typography.Text>
          )
        )}

        <div style={{ marginTop: 8 }}>
          <Button size="small" type="link" onClick={onOpenTrace}>
            全屏查看运行链路 →
          </Button>
        </div>
      </div>
    </div>
  )
}

export default function ChatPage() {
  const [sessions, setSessions] = useState<TaskSummary[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [points, setPoints] = useState<PointInfo[]>([])
  const [pointId, setPointId] = useState('WH-A-03')
  const [files, setFiles] = useState<File[]>([])
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [traceFrame, setTraceFrame] = useState<TaskFrame | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)

  const loadSessions = useCallback(async () => {
    try {
      const list = await api.tasks()
      setSessions(list)
      setActiveId((current) => current ?? list[0]?.task_id ?? null)
    } catch (e) {
      setError(String(e))
    }
  }, [])

  const loadDetail = useCallback(async (taskId: string) => {
    try {
      setDetail(await api.task(taskId))
    } catch (e) {
      setError(String(e))
    }
  }, [])

  useEffect(() => {
    void api.config().then((cfg) => {
      setPoints(cfg.points)
      if (cfg.points.length) {
        setPointId((cur) => (cfg.points.some((p) => p.id === cur) ? cur : cfg.points[0].id))
      }
    })
    void loadSessions()
  }, [loadSessions])

  useEffect(() => {
    if (!activeId) return
    void loadDetail(activeId)
  }, [activeId, loadDetail])

  // 轮询：任务未完成时每 1.5s 拉一次；链路是逐步写入的，所以能看到"边跑边看"
  useEffect(() => {
    if (!activeId || !detail) return
    if (detail.status === 'done' || detail.status === 'failed') return
    const timer = setInterval(() => {
      void loadDetail(activeId)
      void loadSessions()
    }, 1500)
    return () => clearInterval(timer)
  }, [activeId, detail, loadDetail, loadSessions])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [detail?.frames.length])

  const send = async () => {
    if (!files.length || sending) return
    setSending(true)
    setError(null)
    try {
      const task = await api.createTask({ point_id: pointId, source: 'image' })
      await api.uploadFrames(task.task_id, files)
      setFiles([])
      await loadSessions()
      setActiveId(task.task_id)
      await loadDetail(task.task_id)
    } catch (e) {
      setError(String(e))
    } finally {
      setSending(false)
    }
  }

  const frames = detail?.frames ?? []
  const totalHazards = frames.reduce(
    (sum, f) => sum + (f.events ?? []).filter((e) => e.is_hazard).length,
    0,
  )


  return (
    <div className="chat-shell">
      <aside className="chat-side">
        <div className="chat-side-head">
          <Button block type="primary" onClick={() => setActiveId(null)}>
            新建巡检会话
          </Button>
        </div>
        <div className="chat-side-list">
          {sessions.length === 0 && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有会话" />
          )}
          {sessions.map((s) => (
            <button
              key={s.task_id}
              className={`chat-session ${s.task_id === activeId ? 'active' : ''}`}
              onClick={() => setActiveId(s.task_id)}
            >
              <Space size={6}>
                <Badge status={STATUS_DOT[s.status] ?? 'default'} />
                <span className="chat-session-name">{s.point_id}</span>
              </Space>
              <div className="chat-session-meta">
                {s.created_at?.replace('T', ' ').slice(5, 16)} · {s.done_frames}/{s.total_frames} 帧
              </div>
            </button>
          ))}
        </div>
      </aside>

      <section className="chat-main">
        <div className="chat-main-head">
          <Space size={8} wrap>
            <Typography.Text strong>隐患识别对话</Typography.Text>
            {detail && <Tag color="blue">{detail.point_id}</Tag>}
            {detail && <Tag>{detail.status}</Tag>}
            {detail && <Tag color={totalHazards ? 'red' : 'green'}>隐患 {totalHazards} 条</Tag>}
            <Tag>每张图 9 个子项</Tag>
          </Space>
        </div>

        <div className="chat-scroll">
          {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

          {!detail && (
            <div className="chat-empty">
              <Typography.Title level={4} style={{ marginBottom: 8 }}>
                上传一张巡检照片，开始一次识别
              </Typography.Title>
              <Typography.Text type="secondary">
                模型会逐个子项判定，并把提示词、原始输出、规则裁决全部记在「思考链路」里。
              </Typography.Text>
            </div>
          )}

          {frames.map((frame) => (
            <div key={frame.frame_id}>
              <ChatUserBubble frame={frame} />
              <ChatAiBubble frame={frame} onOpenTrace={() => setTraceFrame(frame)} />
            </div>
          ))}
          <div ref={bottomRef} />
        </div>

        <div className="chat-composer">
          <Upload.Dragger
            multiple
            accept="image/*"
            showUploadList={false}
            beforeUpload={(file) => {
              setFiles((prev) => [...prev, file as File])
              return false
            }}
            style={{ background: '#fafafa' }}
          >
            <p className="ant-upload-drag-icon" style={{ marginBottom: 4 }}>
              <PictureOutlined style={{ fontSize: 26, color: '#1677ff' }} />
            </p>
            <p className="ant-upload-text" style={{ marginBottom: 2 }}>
              拖拽巡检图片到这里，或点击选择
            </p>
            <p className="ant-upload-hint" style={{ marginBottom: 0 }}>
              支持多张；每张会跑 9 个子项
            </p>
          </Upload.Dragger>

          <Space.Compact style={{ width: '100%', marginTop: 8 }}>
            <Select
              value={pointId}
              onChange={setPointId}
              style={{ width: 240 }}
              options={points.map((p) => ({ value: p.id, label: `${p.id} · ${p.name}` }))}
            />
            <Input
              readOnly
              value={
                files.length
                  ? `已选 ${files.length} 张：${files.map((f) => f.name).join('、')}`
                  : '尚未选择图片'
              }
              style={{ flex: 1 }}
            />
            {files.length > 0 && <Button onClick={() => setFiles([])}>清空</Button>}
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={sending}
              disabled={!files.length}
              onClick={() => void send()}
            >
              发送识别
            </Button>
          </Space.Compact>

          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            每张图约 9 次模型调用、8~15 秒；判为隐患会再追加一次换模型复核。
          </Typography.Text>
        </div>
      </section>

      <Drawer
        title="运行链路 · 完整思考过程"
        width={840}
        open={Boolean(traceFrame)}
        onClose={() => setTraceFrame(null)}
        destroyOnClose
      >
        {traceFrame?.url && (
          <Image
            src={traceFrame.url}
            width="100%"
            style={{ maxHeight: 240, objectFit: 'contain', marginBottom: 12 }}
          />
        )}
        <FrameTrace trace={traceFrame?.trace} />
      </Drawer>
    </div>
  )
}

