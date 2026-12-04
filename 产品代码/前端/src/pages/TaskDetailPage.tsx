import { localTime } from '../localTime'
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  Alert,
  Badge,
  Card,
  Col,
  Descriptions,
  Empty,
  Image,
  Progress,
  Row,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import { api } from '../api'
import { LiveDiagnostics, useDiagnosticsAccess } from '../components/InspectionRecord'
import type { TaskDetail } from '../types'

const STATUS_TEXT: Record<string, string> = {
  pending: '排队中',
  running: '识别中',
  done: '已完成',
  failed: '失败',
}

export default function TaskDetailPage() {
  const { taskId = '' } = useParams()
  const [task, setTask] = useState<TaskDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const diagnosticsUnlocked = useDiagnosticsAccess()

  const load = useCallback(async () => {
    try {
      setTask(await api.task(taskId))
      setError(null)
    } catch (e) {
      setError(String(e))
    }
  }, [taskId])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!task || task.status === 'done' || task.status === 'failed') return
    const timer = setInterval(() => void load(), 2000)
    return () => clearInterval(timer)
  }, [task, load])

  if (error) {
    return <Alert type="error" showIcon message="加载任务失败" description={error} />
  }

  if (!task) {
    return (
      <Card>
        <Spin /> <Typography.Text style={{ marginLeft: 8 }}>加载中…</Typography.Text>
      </Card>
    )
  }

  const hazards = task.frames.reduce((sum, frame) => {
    const events = frame.events ?? (frame.event ? [frame.event] : [])
    return sum + events.filter((event) => event.is_hazard).length
  }, 0)

  return (
    <>
      <Card
        title={
          <Space>
            <span>任务 {task.task_id.slice(0, 8)}</span>
            <Tag color={task.status === 'done' ? 'success' : task.status === 'failed' ? 'error' : 'processing'}>
              {STATUS_TEXT[task.status] ?? task.status}
            </Tag>
          </Space>
        }
        extra={<Link to="/tasks">返回列表</Link>}
        style={{ marginBottom: 16 }}
      >
        <Descriptions column={4} size="small">
          <Descriptions.Item label="来源">{task.source}</Descriptions.Item>
          <Descriptions.Item label="识别隐患">{hazards} 条</Descriptions.Item>
          <Descriptions.Item label="创建时间">{localTime(task.created_at)}</Descriptions.Item>
        </Descriptions>
        <Progress
          percent={task.total_frames ? Math.round((task.done_frames / task.total_frames) * 100) : 0}
          status={task.status === 'failed' ? 'exception' : undefined}
        />
      </Card>

      {task.frames.length === 0 ? (
        <Card>
          <Empty description="该任务还没有帧数据" />
        </Card>
      ) : (
        <Row gutter={[16, 16]}>
          {task.frames.map((frame) => {
            const events = frame.events ?? (frame.event ? [frame.event] : [])
            const hazardEvents = events.filter((event) => event.is_hazard)
            const primary = hazardEvents[0] ?? events[0]
            const finished = frame.status === 'done' || frame.status === 'failed'
            return (
              <Col key={frame.frame_id} xs={24} sm={12} lg={8} xl={6}>
                <Card
                  size="small"
                  title={
                    <Badge
                      status={frame.status === 'done' ? 'success' : frame.status === 'failed' ? 'error' : 'processing'}
                      text={frame.status === 'done' ? '已识别' : frame.status === 'failed' ? '失败' : '处理中'}
                    />
                  }
                  extra={diagnosticsUnlocked && finished && (
                    hazardEvents.length ? (
                      <Space size={2} wrap>
                        {hazardEvents.map((event) => (
                          <Tag key={event.event_id} color="red">
                            {event.hazard_type}
                          </Tag>
                        ))}
                      </Space>
                    ) : primary ? (
                      <Tag color={events.some((event) => event.need_manual_review || event.degraded) ? 'warning' : 'green'}>
                        {events.some((event) => event.need_manual_review || event.degraded) ? '待核实' : '未见隐患'}
                      </Tag>
                    ) : null
                  )}
                >
                  {frame.url ? (
                    <Image
                      src={frame.url}
                      width="100%"
                      style={{ height: 150, objectFit: 'cover', borderRadius: 4 }}
                      placeholder
                    />
                  ) : (
                    <div style={{ height: 150, background: '#f0f0f0', borderRadius: 4 }} />
                  )}

                  {finished && (hazardEvents.length ? (
                    <Space direction="vertical" size={8} style={{ marginTop: 8 }}>
                      {hazardEvents.map((event) => (
                        <Space key={event.event_id} direction="vertical" size={4}>
                          {diagnosticsUnlocked && <Space size={4} wrap>
                            <Tag color="geekblue">{event.check_item_name ?? event.hazard_type}</Tag>
                            {diagnosticsUnlocked && <Tag color="orange">{event.level ?? '未定级'}</Tag>}
                            {diagnosticsUnlocked && event.confidence !== undefined && <Tag color="red">
                              隐患置信 {(event.confidence * 100).toFixed(0)}%（模型自评）
                            </Tag>}
                            {diagnosticsUnlocked && event.sop_pending && <Tag color="warning">判据待确认</Tag>}
                          </Space>}
                          {!diagnosticsUnlocked && event.evidence_url && <Image src={event.evidence_url} width={120} alt="问题图片" />}
                          <Typography.Paragraph
                            style={{ marginBottom: 0, fontSize: 12 }}
                            ellipsis={{ rows: 3 }}
                          >
                            {diagnosticsUnlocked ? event.reason : event.conclusion}
                          </Typography.Paragraph>
                          {diagnosticsUnlocked && <Link to={`/board?event=${event.event_id}`}>去复核 →</Link>}
                        </Space>
                      ))}
                    </Space>
                  ) : (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {diagnosticsUnlocked
                        ? frame.error ?? primary?.reason ?? '本帧没有产生结论'
                        : primary?.conclusion ?? '本帧没有产生结论'}
                    </Typography.Text>
                  ))}

                  {diagnosticsUnlocked && (
                    <LiveDiagnostics frameId={frame.frame_id} status={frame.status} />
                  )}
                </Card>
              </Col>
            )
          })}
        </Row>
      )}

    </>
  )
}
