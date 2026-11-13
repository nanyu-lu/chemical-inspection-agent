import { Collapse, Descriptions, Empty, Space, Tag, Timeline, Typography } from 'antd'
import type { TraceStep } from '../types'

const STEP_META: Record<string, { label: string; color: string }> = {
  preprocess: { label: '预处理', color: 'gold' },
  quality_gate: { label: '质量门禁', color: 'orange' },
  dispatch: { label: '判定调度', color: 'blue' },
  roi: { label: 'ROI 裁剪', color: 'purple' },
  judge: { label: '模型判定', color: 'green' },
  verify: { label: '二次确认', color: 'magenta' },
  meter: { label: 'OCR 读表', color: 'cyan' },
}

const num = (v: unknown): number | null => (typeof v === 'number' ? v : null)
const str = (v: unknown): string => (typeof v === 'string' ? v : '')
const obj = (v: unknown): Record<string, unknown> =>
  v && typeof v === 'object' ? (v as Record<string, unknown>) : {}

function CodeBlock({ text }: { text: string }) {
  if (!text) return null
  return (
    <pre
      style={{
        margin: '4px 0 0',
        padding: 8,
        background: '#0f0f0e',
        color: '#d9d7d1',
        borderRadius: 6,
        fontSize: 12,
        lineHeight: 1.55,
        maxHeight: 260,
        overflow: 'auto',
        whiteSpace: 'pre-wrap',
        wordBreak: 'break-word',
      }}
    >
      {text}
    </pre>
  )
}

function StepBody({ step }: { step: TraceStep }) {
  const meta = STEP_META[step.step]
  const title = meta?.label ?? step.step

  if (step.step === 'preprocess') {
    const q = obj(step.quality)
    const reasons = (q.reasons as string[] | undefined) ?? []
    const inp = (step.input_size as number[] | undefined) ?? []
    const work = (step.work_size as number[] | undefined) ?? []
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag>原图 {inp[0]}×{inp[1]}</Tag>
          <Tag>长边 {String(step.long_side ?? '-')}</Tag>
          <Tag>工作图 {work[0]}×{work[1]}</Tag>
          <Tag color={q.ok ? 'success' : 'error'}>{q.ok ? '质量合格' : '质量不合格'}</Tag>
        </Space>
        <Descriptions size="small" column={3} style={{ marginTop: 8 }}>
          <Descriptions.Item label="边缘强度">{String(q.edge_mean ?? '-')}</Descriptions.Item>
          <Descriptions.Item label="亮度">{String(q.brightness ?? '-')}</Descriptions.Item>
          <Descriptions.Item label="对比度">{String(q.contrast ?? '-')}</Descriptions.Item>
        </Descriptions>
        {reasons.length > 0 && (
          <Typography.Text type="danger" style={{ fontSize: 12 }}>
            {reasons.join('；')}
          </Typography.Text>
        )}
      </div>
    )
  }

  if (step.step === 'quality_gate') {
    return (
      <Space size={6} wrap>
        <Tag color={meta?.color}>{title}</Tag>
        <Tag color="error">未通过</Tag>
        <Tag>模型调用 {String(step.model_calls ?? 0)} 次</Tag>
        <Typography.Text type="danger" style={{ fontSize: 12 }}>
          {((step.reasons as string[] | undefined) ?? []).join('；')}
        </Typography.Text>
      </Space>
    )
  }

  if (step.step === 'dispatch') {
    const subs = (step.sub_items as string[] | undefined) ?? []
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag>{subs.length} 个子项</Tag>
          <Tag>提示词 {str(step.prompt_version)}</Tag>
          <Tag>并发 {String(step.concurrency ?? '-')}</Tag>
          {step.verify_model ? <Tag color="magenta">复核 {str(step.verify_model)}</Tag> : null}
        </Space>
        <div style={{ marginTop: 6 }}>
          {subs.map((s) => (
            <Tag key={s} style={{ marginBottom: 4 }}>
              {s}
            </Tag>
          ))}
        </div>
      </div>
    )
  }

  if (step.step === 'roi') {
    const rect = (step.rect as number[] | undefined) ?? []
    return (
      <Space size={6} wrap>
        <Tag color={meta?.color}>{title}</Tag>
        <Tag>子项 {str(step.sub)}</Tag>
        <Tag>矩形 {rect.join(', ')}</Tag>
      </Space>
    )
  }


  if (step.step === 'judge') {
    const decision = obj(step.decision)
    const isHazard = Boolean(decision.is_hazard)
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag color="geekblue">
            {str(step.sub)} {str(step.name)}
          </Tag>
          <Tag>{str(step.model)}</Tag>
          <Tag>{String(num(step.latency_ms) ?? '-')} ms</Tag>
          <Tag>
            token {String(num(step.prompt_tokens) ?? 0)}/{String(num(step.completion_tokens) ?? 0)}
          </Tag>
          <Tag color={isHazard ? 'red' : 'default'}>{isHazard ? '判隐患' : '未判隐患'}</Tag>
          <Tag>置信 {((num(decision.confidence) ?? 0) * 100).toFixed(0)}%</Tag>
          {decision.need_review ? <Tag color="warning">需人工</Tag> : null}
        </Space>
        <div style={{ marginTop: 6, fontSize: 12 }}>
          <Typography.Text type="secondary">规则裁决：</Typography.Text>
          {str(decision.reason)}
        </div>
        <Collapse
          size="small"
          ghost
          items={[
            {
              key: 'prompt',
              label: '看提示词（模型收到什么）',
              children: <CodeBlock text={str(step.prompt)} />,
            },
            {
              key: 'raw',
              label: '看模型原始输出（JSON）',
              children: <CodeBlock text={str(step.response)} />,
            },
          ]}
        />
      </div>
    )
  }

  if (step.step === 'verify') {
    const ok = Boolean(step.confirmed)
    const available = step.available !== false
    return (
      <Space size={6} wrap>
        <Tag color={meta?.color}>{title}</Tag>
        <Tag>子项 {str(step.sub)}</Tag>
        <Tag>{str(step.model)}</Tag>
        <Tag color={available ? (ok ? 'success' : 'error') : 'warning'}>
          {available ? (ok ? '复核通过' : '复核不通过') : '复核不可用'}
        </Tag>
        <Tag>置信 {((num(step.confidence) ?? 0) * 100).toFixed(0)}%</Tag>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {str(step.reason)}
        </Typography.Text>
      </Space>
    )
  }

  if (step.step === 'meter') {
    const reading = obj(step.reading)
    const decision = obj(step.decision)
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag>{str(step.model)}</Tag>
          <Tag>
            读数 {String(reading.value ?? '-')} {str(reading.unit)}
          </Tag>
          <Tag>置信 {((num(reading.confidence) ?? 0) * 100).toFixed(0)}%</Tag>
          <Tag color={decision.is_hazard ? 'red' : 'default'}>
            {decision.is_hazard ? '超限' : '未超限'}
          </Tag>
          {decision.need_review ? <Tag color="warning">需人工</Tag> : null}
        </Space>
        <div style={{ marginTop: 6, fontSize: 12 }}>
          <Typography.Text type="secondary">量程判定：</Typography.Text>
          {str(decision.reason)}
        </div>
      </div>
    )
  }

  return (
    <Space size={6} wrap>
      <Tag>{title}</Tag>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {JSON.stringify(step).slice(0, 300)}
      </Typography.Text>
    </Space>
  )
}

export default function FrameTrace({ trace }: { trace?: TraceStep[] }) {
  if (!trace || trace.length === 0) {
    return (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="该帧没有运行链路记录（旧数据或未经过 worker）"
      />
    )
  }
  return (
    <Timeline
      items={trace.map((step, index) => ({
        key: `${step.step}-${index}`,
        color: STEP_META[step.step]?.color ?? 'gray',
        children: <StepBody step={step} />,
      }))}
    />
  )
}

