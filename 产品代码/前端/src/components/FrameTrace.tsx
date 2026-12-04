import { Collapse, Descriptions, Empty, Image, Space, Tag, Timeline, Typography } from 'antd'
import type { TraceStep } from '../types'

const STEP_META: Record<string, { label: string; color: string }> = {
  reference_case: { label: '命中已录入样本', color: 'green' },
  catalog: { label: '人、机、料、环与画面重点', color: 'geekblue' },
  dimension_scan: { label: '人、机、料、环对象定位', color: 'geekblue' },
  catalog_group_match: { label: '匹配目录大项', color: 'blue' },
  catalog_candidates: { label: '目录子项分批筛查', color: 'blue' },
  catalog_discovered_groups: { label: '开放检查补发现大类', color: 'blue' },
  catalog_coverage: { label: '目录覆盖核对', color: 'blue' },
  finding_origins: { label: '发现来源', color: 'cyan' },
  public_selection: { label: '用户展示排序', color: 'purple' },
  samples: { label: '参考样本', color: 'purple' },
  open_inspection: { label: '开放识别', color: 'cyan' },
  region_dispatch: { label: '原图裁剪计划', color: 'purple' },
  region_inspection: { label: '原图局部复查', color: 'cyan' },
  judge_conflict: { label: '首判与细查不一致', color: 'orange' },
  preprocess: { label: '预处理', color: 'gold' },
  quality_gate: { label: '质量门禁', color: 'orange' },
  prescreen: { label: '适用性预筛', color: 'geekblue' },
  prescreen_skip: { label: '预筛跳过', color: 'gray' },
  five_way_dispatch: { label: '人、机、料、环与开放检查并行', color: 'blue' },
  dispatch: { label: '判定调度', color: 'blue' },
  arbitrate: { label: '重复判定仲裁', color: 'volcano' },
  roi: { label: 'ROI 裁剪', color: 'purple' },
  judge_error: { label: '子项判定失败', color: 'red' },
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

function ModelPayload({ step }: { step: TraceStep }) {
  const items = [
    { key: 'prompt', label: '提示词', text: str(step.prompt) },
    { key: 'response', label: '模型原始输出', text: str(step.response) },
  ].filter((item) => item.text)
  return items.length > 0 && <Collapse size="small" ghost items={items.map((item) => ({
    key: item.key, label: item.label, children: <CodeBlock text={item.text} />,
  }))} />
}

function StepBody({ step }: { step: TraceStep }) {
  const meta = STEP_META[step.step]
  const title = meta?.label ?? step.step

  if (step.step === 'region_dispatch') {
    return <Typography.Text>局部 {num(step.count) ?? 0} 处，其中分块 {num(step.tiles) ?? 0} 块</Typography.Text>
  }

  if (step.step === 'catalog_coverage') {
    const pending = Array.isArray(step.missing) ? step.missing.join('、') : ''
    const states: Record<string, string> = {
      absent: '排除', not_applicable: '无适用对象', uncertain: '证据不足', hazard: '疑似异常',
    }
    return <div>
      <Space size={6} wrap>
        <Tag color="blue">{title}</Tag>
        <Tag color={step.ok === false ? 'warning' : 'success'}>
          已筛查 {num(step.checked) ?? 0} / {num(step.expected) ?? 0} 项
        </Tag>
        {step.scan_ok === false && <Tag color="warning">首轮观察未完整返回</Tag>}
      </Space>
      {pending && <Typography.Paragraph type="warning">未完成 {pending}</Typography.Paragraph>}
      <Collapse size="small" ghost items={[{
        key: 'status', label: '查看逐项状态',
        children: <CodeBlock text={Object.entries(obj(step.statuses))
          .map(([code, state]) => `${code} · ${states[String(state)] ?? state}`).join('\n')} />,
      }]} />
    </div>
  }

  if (step.step === 'finding_origins') {
    const labels: Record<string, string> = {
      catalog_match: '匹配小项', group_without_subitem: '有大类无匹配小项',
      dimension_without_group: '有维度无匹配大项', outside_catalog: '目录外维度', catalog_unresolved: '归类待核实',
      catalog_incomplete: '目录检查未完成', open_failed: '开放检查失败',
      insufficient_evidence: '照片证据不足', clear: '未见异常',
    }
    return <Space size={6} wrap>
      <Tag color="cyan">{title}</Tag>
      {Array.isArray(step.findings) && step.findings.map((item) => {
        const row = obj(item)
        return <Tag key={String(row.event_id)}>
          {labels[str(row.origin)] ?? str(row.origin)} {str(row.group)} {str(row.sub)}
        </Tag>
      })}
    </Space>
  }

  if (step.step === 'public_selection') {
    const count = Array.isArray(step.selected) ? step.selected.length : 0
    return <Space size={6} wrap>
      <Tag color="purple">{title}</Tag>
      <Typography.Text>展示 {count} 条 / 后台疑似 {num(step.hazards) ?? 0} 条，单图上限 {num(step.limit) ?? 5}</Typography.Text>
    </Space>
  }

  if (step.step === 'judge_conflict') {
    return <div>
      <Tag color="orange">{title} · {str(step.sub)}</Tag>
      <Typography.Text>保留首判，待人工核查</Typography.Text>
      <CodeBlock text={JSON.stringify({ 首判: step.initial, 细查: step.detail }, null, 2)} />
    </div>
  }

  if (['catalog', 'catalog_candidates', 'catalog_discovered_groups', 'samples', 'open_inspection', 'region_inspection'].includes(step.step)) {
    const ids = step.groups ?? step.codes ?? step.refs
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          {step.ok === false && <Tag color="error">未完成</Tag>}
          {typeof step.text_count === 'number' && <Tag>文字 {step.text_count} 处</Tag>}
          {Array.isArray(step.objects) && <Tag>定位 {step.objects.length} 处</Tag>}
          {Array.isArray(step.region) && <Tag>原图区域 {step.region.join(', ')}</Tag>}
          {Array.isArray(ids) && (ids.length ? ids.map((id) => <Tag key={String(id)}>{String(id)}</Tag>)
            : <Typography.Text type="secondary">没有匹配项</Typography.Text>)}
        </Space>
        {step.step === 'catalog' && <Space size={6} wrap style={{ marginTop: 6 }}>
          {Object.entries({ people: '人', equipment: '机', materials: '料', environment: '环' }).map(([key, label]) => {
            const dimension = obj(obj(step.dimensions)[key])
            const status = str(dimension.status)
            if (!status) return null
            const summary = status === 'visible' ? '可见' : status === 'not_visible' ? '未见' : '看不清'
            return <Tag key={key}>{label} · {summary} {str(dimension.observation)}</Tag>
          })}
          {Array.isArray(step.focus_regions) && <Tag>画面重点 {step.focus_regions.length} 处</Tag>}
        </Space>}
        <CodeBlock text={str(step.error)} />
        <ModelPayload step={step} />
      </div>
    )
  }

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

  if (step.step === 'prescreen') {
    const ok = step.ok !== false
    const items = Array.isArray(step.items) ? (step.items as Record<string, unknown>[]) : []
    const kept = Array.isArray(step.kept) ? (step.kept as unknown[]).map(String) : []
    const skipped = Array.isArray(step.skipped) ? (step.skipped as unknown[]).map(String) : []
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag color={ok ? 'success' : 'error'}>
            {ok ? '预筛完成' : '预筛失败·退回全量判定'}
          </Tag>
          {kept.map((code) => (
            <Tag key={code} color="green">
              {code} 在画面中
            </Tag>
          ))}
          {skipped.map((code) => (
            <Tag key={code}>{code} 跳过</Tag>
          ))}
          {typeof step.latency_ms === 'number' ? <Tag>{step.latency_ms} ms</Tag> : null}
        </Space>
        {ok ? (
          <div style={{ marginTop: 6, fontSize: 12 }}>
            {items.map((item) => (
              <div key={String(item.code)}>
                <Typography.Text type="secondary">{String(item.code)}：</Typography.Text>
                {String(item.reason ?? '')}
              </div>
            ))}
          </div>
        ) : (
          <CodeBlock text={str(step.error)} />
        )}
        <ModelPayload step={step} />
      </div>
    )
  }

  if (step.step === 'prescreen_skip') {
    return (
      <Space size={6} wrap>
        <Tag color={meta?.color}>{title}</Tag>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {str(step.reason)}
        </Typography.Text>
      </Space>
    )
  }

  if (step.step === 'arbitrate') {
    const demoted = Array.isArray(step.demoted) ? (step.demoted as unknown[]).map(String) : []
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag>
            隐患 {String(step.hazards_before ?? '-')} → {String(step.hazards_after ?? '-')} 条
          </Tag>
          <Tag>bbox 重合阈值 {String(step.iou_threshold ?? '-')}</Tag>
        </Space>
        {demoted.length ? (
          <div style={{ marginTop: 6, fontSize: 12 }}>
            <Typography.Text type="secondary">并入的重复判定：</Typography.Text>
            {demoted.join('、')}
          </div>
        ) : null}
      </div>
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


  if (step.step === 'judge_error') {
    return (
      <div>
        <Space size={6} wrap>
          <Tag color={meta?.color}>{title}</Tag>
          <Tag>{str(step.sub)} {str(step.name)}</Tag>
          <Tag>{str(step.model)}</Tag>
        </Space>
        <CodeBlock text={str(step.error)} />
        <ModelPayload step={step} />
      </div>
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
          <Tag>模型自评 {((num(decision.confidence) ?? 0) * 100).toFixed(0)}%</Tag>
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
        <Tag>复核把握 {((num(step.confidence) ?? 0) * 100).toFixed(0)}%</Tag>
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

const LANES = [
  ['people', '人'], ['equipment', '机'], ['materials', '料'],
  ['environment', '环'], ['open', '开放检查'],
] as const

const strings = (value: unknown) => Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []

function branchFor(step: TraceStep, groups: Map<string, string>): string {
  const lane = str(step.lane) || str(step.dimension)
  if (lane) return lane
  if (step.step === 'region_inspection') {
    const target = str(step.target)
    if (target === 'person') return 'people'
    if (['equipment', 'pipe', 'safety_facility'].includes(target)) return 'equipment'
    if (target === 'material') return 'materials'
    if (target === 'environment') return 'environment'
  }
  return groups.get(str(step.item) || str(step.group) || strings(step.codes)[0]?.split('/')[0]) ?? 'open'
}

function BranchEvent({ step }: { step: TraceStep }) {
  const image = str(step.evidence_url)
  if (step.step === 'dimension_route') {
    const names = obj(step.group_names)
    const matched = strings(step.groups).map((code) => str(names[code]) || code)
    return <Typography.Text>
      {matched.length ? `匹配大项 · ${matched.join('、')}`
        : step.skipped ? '未见适用对象' : '未匹配大项，转本维度补查'}
    </Typography.Text>
  }
  if (step.step === 'catalog_candidates') {
    const labels: Record<string, string> = {
      hazard: '发现疑点', absent: '未见异常', uncertain: '待核实', not_applicable: '无适用对象',
    }
    const names = obj(step.names)
    const references = obj(step.references)
    const checks = obj(step.checks)
    return <div>
      <Typography.Text strong>{str(step.item_name) || str(step.item) || '清单小项'} · 小项核对</Typography.Text>
      <ul style={{ marginBlock: 4, paddingInlineStart: 20 }}>
        {Object.entries(obj(step.checked)).map(([code, status]) => (
          <li key={code}>
            {str(names[code]) || code} · {labels[String(status)] ?? '待核实'}
            {Boolean(references[code]) && (obj(references[code]).image_position ? ' · 随清单附案例图' : ' · 随清单附案例说明')}
            {Boolean(obj(checks[code]).OCR量程) && ' · 读表'}
            {obj(checks[code]).裁切复核 === true && ' · 疑点裁切复核'}
          </li>
        ))}
        {strings(step.missing).map((code) => <li key={code}>{str(names[code]) || code} · 未完成</li>)}
      </ul>
      {str(step.error) && <Typography.Text type="warning">{str(step.error)}</Typography.Text>}
      <ModelPayload step={step} />
    </div>
  }
  if (step.step === 'catalog') {
    const observation = obj(obj(step.dimensions)[str(step.dimension)])
    const names = obj(step.group_names)
    const groups = strings(step.groups).map((code) => str(names[code]) || code)
    const status = observation.status === 'visible' ? '发现可见对象'
      : observation.status === 'not_visible' ? '未见适用对象' : '证据不足'
    return <div>
      <Typography.Text strong>观察对象与匹配大项</Typography.Text>
      <div>{step.ok === false ? '本次观察未完成' : str(observation.observation) || status}</div>
      {groups.length > 0 && <div>匹配大项 · {groups.join('、')}</div>}
      {str(step.error) && <Typography.Text type="warning">{str(step.error)}</Typography.Text>}
      <ModelPayload step={step} />
    </div>
  }
  if (step.step === 'open_inspection' || step.step === 'region_inspection') {
    const label = step.step === 'region_inspection' ? '原图局部补查' : step.dimension ? '缺项补查' : '开放检查'
    const findings = Array.isArray(step.findings) ? step.findings : []
    return <div>
      <Typography.Text strong>{label}</Typography.Text>
      {findings.map((item, i) => {
        const result = obj(item)
        return <div key={i}>{str(result.title)} · {str(result.evidence)}</div>
      })}
      {step.ok === false && <div>检查未完成 · {str(step.error)}</div>}
      {step.ok !== false && !findings.length && <div>{str(step.limitation) || '检查已返回'}</div>}
      {findings.length > 0 && str(step.limitation) && <div>{str(step.limitation)}</div>}
      <ModelPayload step={step} />
    </div>
  }
  if (step.step === 'meter' || step.step === 'verify') {
    const reading = obj(step.reading)
    const decision = obj(step.decision)
    const title = step.step === 'meter' ? '表盘裁切、OCR 与量程查验' : '原图裁剪复核'
    return <div>
      <Typography.Text strong>{str(step.name) || str(step.sub) || '发现项'} · {title}</Typography.Text>
      {reading.value != null && <div>读数 · {String(reading.value)} {str(reading.unit)}</div>}
      <div>{str(decision.reason) || str(step.reason) || str(step.error)}</div>
      {image && <Image src={image} width={144} alt="小项查验证据" />}
      <ModelPayload step={step} />
    </div>
  }
  if (step.step === 'judge' || step.step === 'judge_error') {
    const decision = obj(step.decision)
    return <div>
      <Typography.Text strong>{str(step.name) || str(step.sub)} · 小项判定</Typography.Text>
      <div>{str(decision.reason) || str(step.error) || '已返回'}</div>
      <ModelPayload step={step} />
    </div>
  }
  return <StepBody step={step} />
}

export default function FrameTrace({ trace, status }: { trace?: TraceStep[]; status?: string }) {
  if (!trace?.length) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="等待运行记录" />
  }
  const scope = trace.find((step) => step.step === 'scope')
  const image = trace.find((step) => step.step === 'preprocess')
  const dispatch = trace.some((step) => step.step === 'five_way_dispatch')
  const blocked = trace.find((step) => step.step === 'quality_gate' && step.passed === false)
  const live = status === 'running' || status === 'pending'
  const selection = trace.find((step) => step.step === 'public_selection')
  const saved = trace.find((step) => step.step === 'inspection_saved')
  const coverage = trace.find((step) => step.step === 'catalog_coverage')
  const groups = new Map<string, string>()
  trace.filter((step) => step.step === 'catalog' || step.step === 'dimension_route').forEach((step) => {
    for (const group of strings(step.groups)) {
      if (!groups.has(group) && str(step.dimension)) groups.set(group, str(step.dimension))
    }
  })
  const branchSteps = new Set([
    'catalog', 'dimension_route', 'catalog_candidates', 'catalog_discovered_groups', 'open_inspection',
    'region_inspection', 'judge', 'judge_error', 'judge_conflict', 'samples', 'verify', 'meter',
  ])
  const order: Record<string, number> = {
    catalog: 0, dimension_route: 0, catalog_discovered_groups: 0, catalog_candidates: 1, samples: 2,
    judge: 2, judge_error: 2, judge_conflict: 2, open_inspection: 3, region_inspection: 3,
    meter: 4, verify: 4,
  }
  const branches = LANES.map(([key, name]) => {
    const steps = trace.filter((step) => branchSteps.has(step.step) && branchFor(step, groups) === key)
      .sort((left, right) => order[left.step] - order[right.step])
    const scan = steps.find((step) => ['catalog', 'dimension_route', 'open_inspection'].includes(step.step))
    const names = obj(scan?.group_names)
    const matched = strings(scan?.groups).map((code) => str(names[code]) || code)
    const failed = steps.some((step) => step.available === false || step.ok === false && (
      step.step !== 'catalog_candidates' || live || strings(step.missing).some((code) =>
        strings(coverage?.missing).includes(code))
    ))
    const pending = steps.some((step) => obj(step.decision).need_review || step.confirmed === false)
    const stage = trace.find((step) => step.step === 'lane_check_done' && step.lane === key)
    const summary = failed ? '有检查未完成' : pending ? '有项目待核实'
      : live && !stage ? '检查中' : steps.length ? '检查已返回' : '无分支记录'
    return <div key={key} style={{ marginBottom: 12 }}>
      <Space wrap>
        <Typography.Text strong>{name}</Typography.Text>
        <Tag color={failed || pending ? 'warning' : live ? 'processing' : 'default'}>{summary}</Tag>
        {matched.length > 0 && <Typography.Text>{matched.join('、')}</Typography.Text>}
      </Space>
      {steps.length > 0 && <Collapse ghost size="small" items={[{
        key, label: '查看对象、小项与查验记录',
        children: <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          {steps.map((step, i) => <BranchEvent key={i} step={step} />)}
        </Space>,
      }]} />}
    </div>
  })
  const items = [{
    key: 'scope', color: 'blue',
    children: <><Typography.Text strong>确定检查范围</Typography.Text><div>{str(scope?.label) || '原记录未注明范围'}</div></>,
  }]
  if (image || blocked) items.push({
    key: 'quality', color: blocked ? 'red' : 'green',
    children: <><Typography.Text strong>图像预处理与质量检查</Typography.Text>
      <div>{blocked ? '质量未通过，请补拍' : '图像已预处理，进入识别'}</div>
      {image && <Collapse ghost size="small" items={[{ key: 'quality-info', label: '查看图像检查详情', children: <StepBody step={image} /> }]} />}</>,
  })
  const routing = trace.filter((step) => step.step === 'dimension_scan' || step.step === 'catalog_group_match')
  for (const step of routing) items.push({
    key: step.step, color: step.ok === false ? 'orange' : 'blue',
    children: <><Typography.Text strong>{STEP_META[step.step].label}</Typography.Text>
      {step.ok === false && <div>{str(step.error) || '识别未完成，已继续开放补查'}</div>}
      <ModelPayload step={step} /></>,
  })
  if (dispatch) items.push({
    key: 'branches', color: 'blue',
    children: <><Typography.Text strong>{routing.length ? '各路小项查验与开放补查' : '五路并行检查'}</Typography.Text><div style={{ marginTop: 8 }}>{branches}</div></>,
  })
  else {
    for (const [index, step] of trace.entries()) {
      if (step === scope || step === image || step === blocked || step === selection || step === saved) continue
      items.push({ key: `previous-${index}`, color: STEP_META[step.step]?.color ?? 'gray', children: <StepBody step={step} /> })
    }
  }
  if (selection || saved || !live && coverage) items.push({
    key: 'summary', color: coverage?.ok === false ? 'orange' : 'green',
    children: <><Typography.Text strong>汇总与排序</Typography.Text>
      <div>{coverage?.ok === false ? '部分检查未完成，已合并可用结果。' : '已汇总各分支结果并合并重复发现。'}</div>
      {coverage && <Collapse ghost size="small" items={[{
        key: 'coverage', label: '查看目录覆盖', children: <StepBody step={coverage} />,
      }]} />}</>,
  })
  if (selection || saved) items.push({
    key: 'output', color: 'green',
    children: <><Typography.Text strong>保存与输出</Typography.Text>
      <div>管理员可查询完整记录。普通用户查看问题图片、问题类型和内容。</div>
      {selection && <StepBody step={selection} />}</>,
  })
  return <Timeline items={items} />
}
