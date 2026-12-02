import { localTime } from '../localTime'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Tooltip,
  Alert,
  Input,
  Button,
  Collapse,
  Dropdown,
  Modal,
  Empty,
  Image,
  Space,
  Spin,
  Tag,
  Typography,
  Upload,
} from 'antd'
import { ArrowUpOutlined, CheckOutlined, CloseOutlined, DeleteOutlined, DownOutlined, EditOutlined, EllipsisOutlined, PlusOutlined, PushpinOutlined } from '@ant-design/icons'
import { api } from '../api'
import { LiveDiagnostics, useDiagnosticsAccess } from '../components/InspectionRecord'
import type { Conversation, ConversationSummary, HazardEvent, TaskFrame } from '../types'

function isPhoto(file: File) {
  return file.type.startsWith('image/') || /\.(jpe?g|png|webp|bmp|gif|tiff?)$/i.test(file.name)
}

function ChatUserBubble({ frame, onQuote, admin }: { frame: TaskFrame; onQuote: () => void; admin: boolean }) {
  return (
    <div className="chat-row chat-row-user">
      <div className="chat-bubble chat-bubble-user">
        <Space size={6} wrap style={{ marginBottom: 6 }}>
          <Tag color="blue">上传图片</Tag>
          {admin && frame.model && <Tag>{frame.model}</Tag>}
          <Button size="small" type="text" onClick={onQuote}>引用图片</Button>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {localTime(frame.captured_at)}
          </Typography.Text>
        </Space>
        {frame.url ? (
          <div className="inspection-photo">
          <Image
            src={frame.url}
            width={200}
            style={{ borderRadius: 8, display: 'block' }}
            placeholder
          />
          {frame.region && <span className="inspection-region" aria-label="检查区域" style={{
            left: `${frame.region[0] * 100}%`, top: `${frame.region[1] * 100}%`,
            width: `${(frame.region[2] - frame.region[0]) * 100}%`,
            height: `${(frame.region[3] - frame.region[1]) * 100}%`,
          }} />}
          </div>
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

function EventCard({ event, fallbackImage, admin, onQuote }: { event: HazardEvent; fallbackImage: string | null; admin: boolean; onQuote: (event: HazardEvent) => void }) {
  const reason = event.reason ?? ''
  // 置信度是模型自评，不等于概率：只在「疑似隐患」上显示，且标明来源；
  // 复核否决 / 重复并入的条目不显示百分比，避免把「复核把握 0.85」误读成「隐患 85%」。
  if (!admin) {
    const image = event.evidence_url ?? fallbackImage
    const title = event.check_item_name ?? event.hazard_type ??
      (event.need_manual_review ? '暂无法判定' : '未见明显异常')
    return (
      <div className="verdict-card">
        {image && <Image src={image} width={120} alt="问题图片" />}
        <Typography.Paragraph strong style={{ marginBlock: 6 }}>{title}</Typography.Paragraph>
        <Typography.Paragraph style={{ marginBottom: 0 }}>{reason}</Typography.Paragraph>
      </div>
    )
  }
  const rejected = !event.is_hazard && reason.startsWith('[二次确认未通过]')
  const merged = !event.is_hazard && reason.startsWith('[重复判定')
  const undecidable = !event.is_hazard && (reason.startsWith('[不可判定]') || reason.startsWith('[预筛]'))
  const label = event.is_hazard
    ? '疑似隐患'
    : rejected
      ? '复核未通过'
      : merged
        ? '重复·已并入'
        : undecidable
          ? '不可判定'
          : '未见异常'
  const color = event.is_hazard ? 'red' : rejected ? 'orange' : merged ? 'default' : undecidable ? 'warning' : 'green'

  return (
    <div className={`verdict-card ${event.is_hazard ? 'verdict-hazard' : 'verdict-normal'}`}>
      <Space size={6} wrap>
        <Tag color={color}>{label}</Tag>
        <Tag color="geekblue">{event.check_item_name ?? event.hazard_type ?? '—'}</Tag>
        {event.level && <Tag color="orange">{event.level}</Tag>}
        {event.is_hazard ? (
          <Tag color="red">隐患置信 {((event.confidence ?? 0) * 100).toFixed(0)}%（模型自评）</Tag>
        ) : merged || rejected || undecidable ? null : (
          <Tag>正常把握 {((event.confidence ?? 0) * 100).toFixed(0)}%</Tag>
        )}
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
      <Button size="small" type="text" onClick={() => onQuote(event)}>引用结果</Button>
      {event.is_hazard && (
        <div style={{ marginTop: 4 }}>
          <Link to={`/board?event=${event.event_id}`}>去复核 →</Link>
        </div>
      )}
    </div>
  )
}

function ChatAiBubble({ frame, diagnosticsUnlocked, onQuote }: { frame: TaskFrame; diagnosticsUnlocked: boolean; onQuote: (event: HazardEvent) => void }) {
  const recorded = frame.events ?? (frame.event ? [frame.event] : [])
  const paired = recorded.filter((event) => event.source === 'reference_case')
  const events = paired.length ? paired : recorded
  const hazards = events.filter((event) => event.is_hazard)
  const others = events.filter((e) => !e.is_hazard)
  const rejectedCount = others.filter((e) =>
    (e.reason ?? '').startsWith('[二次确认未通过]'),
  ).length
  const running = frame.status === 'pending' || frame.status === 'running'
  return (
    <div className="chat-row chat-row-ai">
      <div className="chat-bubble chat-bubble-ai">
        <Space size={6} wrap style={{ marginBottom: 8 }}>
          <Tag color={running ? 'processing' : frame.status === 'failed' ? 'error' : 'success'}>
            {running ? (frame.status === 'pending' ? '等待巡检' : '巡检中…') : frame.status === 'failed' ? '已完成（有降级）' : '识别完成'}
          </Tag>
          {diagnosticsUnlocked && !running && hazards.length > 0 && <Tag color="red">{hazards.length} 条疑似隐患</Tag>}
        </Space>

        {diagnosticsUnlocked && <LiveDiagnostics frameId={frame.frame_id} status={frame.status} />}

        {!running && (events.length > 0 ? (
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            {hazards.map((e) => (
              <EventCard key={e.event_id} event={e} fallbackImage={frame.url} admin={diagnosticsUnlocked} onQuote={onQuote} />
            ))}
            {hazards.length === 0 && (diagnosticsUnlocked || !others.some((event) => event.need_manual_review)) && (
              <Typography.Text strong style={{ fontSize: 13 }}>
                {others.some((e) => e.need_manual_review || e.degraded) ? '本帧有待核实结果' : '本帧在检查范围内未发现隐患'}
                {rejectedCount > 0 && `（${rejectedCount} 项复核未通过，已转人工）`}
              </Typography.Text>
            )}
            {!diagnosticsUnlocked && hazards.length === 0 && others
              .filter((event) => event.need_manual_review)
              .slice(0, 1)
              .map((event) => <EventCard key={event.event_id} event={event} fallbackImage={frame.url}
                admin={false} onQuote={onQuote} />)}
            {diagnosticsUnlocked && others.length > 0 && (
              <Collapse
                size="small"
                ghost
                items={[
                  {
                    key: 'others',
                    label: `其余 ${others.length} 项（未见异常 / 复核未通过 / 不可判定）`,
                    children: (
                      <Space direction="vertical" size={8} style={{ width: '100%' }}>
                        {others.map((e) => (
                          <EventCard key={e.event_id} event={e} fallbackImage={frame.url} admin={diagnosticsUnlocked} onQuote={onQuote} />
                        ))}
                      </Space>
                    ),
                  },
                ]}
              />
            )}
          </Space>
        ) : (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {frame.error ?? '本帧没有产生结论'}
          </Typography.Text>
        ))}

      </div>
    </div>
  )
}

export default function ChatPage() {
  const [sessions, setSessions] = useState<ConversationSummary[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [detail, setDetail] = useState<Conversation | null>(null)
  const [draft, setDraft] = useState('')
  const [reference, setReference] = useState<{ id: string; label: string } | null>(null)
  const [pointId, setPointId] = useState('GENERAL')
  const [dragging, setDragging] = useState(false)
  const [model, setModel] = useState('')
  const [defaultModel, setDefaultModel] = useState('')
  const [models, setModels] = useState<string[]>([])
  const [modelMenuOpen, setModelMenuOpen] = useState(false)
  const [modelListStatus, setModelListStatus] = useState<'idle' | 'loading' | 'failed'>('idle')
  const modelRequest = useRef(0)
  const [previewUrls, setPreviewUrls] = useState<string[]>([])
  const [files, setFiles] = useState<File[]>([])
  const [outgoing, setOutgoing] = useState<{
    text: string; photos: string[]; reference?: string
  } | null>(null)
  const sending = outgoing !== null
  const [error, setError] = useState<string | null>(null)
  const diagnosticsUnlocked = useDiagnosticsAccess()
  const [sessionAction, setSessionAction] = useState<{
    kind: 'rename' | 'delete'; session: ConversationSummary
  } | null>(null)
  const [sessionTitle, setSessionTitle] = useState('')
  const [savingSession, setSavingSession] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const refresh = () => api.settings().then((cfg) => {
      setModel(cfg.vision_model)
      setDefaultModel(cfg.vision_model)
      modelRequest.current += 1
      setModelMenuOpen(false)
      setModels([])
      setModelListStatus('idle')
    }).catch((e: unknown) => setError(String(e)))
    void refresh()
    window.addEventListener('api-settings-changed', refresh)
    return () => window.removeEventListener('api-settings-changed', refresh)
  }, [])
  useEffect(() => {
    const urls = files.map((file) => URL.createObjectURL(file))
    setPreviewUrls(urls)
    return () => urls.forEach((url) => URL.revokeObjectURL(url))
  }, [files])

  const openModelMenu = async (open: boolean) => {
    setModelMenuOpen(open)
    if (!open) return
    const requestId = ++modelRequest.current
    setModels([])
    setModelListStatus('loading')
    try {
      const available = await api.models()
      if (requestId === modelRequest.current) {
        setModels(available)
        setModelListStatus('idle')
      }
    } catch {
      if (requestId === modelRequest.current) setModelListStatus('failed')
    }
  }

  const modelOptions = [...new Set([...models, defaultModel].filter(Boolean))]

  const loadSessions = useCallback(() => api.conversations().then(setSessions)
    .catch((e: unknown) => setError(String(e))), [])

  useEffect(() => {
    void api.config().then((cfg) => {
      if (cfg.points.length) {
        setPointId((cur) => (cfg.points.some((p) => p.id === cur) ? cur : cfg.points[0].id))
      }
    }).catch((e: unknown) => setError(String(e)))
    void loadSessions()
  }, [loadSessions])

  useEffect(() => {
    const paste = (event: ClipboardEvent) => {
      const images = Array.from(event.clipboardData?.files ?? []).filter(isPhoto)
      if (!images.length) {
        for (const item of Array.from(event.clipboardData?.items ?? [])) {
          if (item.kind !== 'file') continue
          const file = item.getAsFile()
          if (file && isPhoto(file)) images.push(file)
        }
      }
      if (!images.length) return
      event.preventDefault()
      if (!sending) setFiles((previous) => [...previous, ...images].slice(0, 10))
    }
    window.addEventListener('paste', paste)
    return () => window.removeEventListener('paste', paste)
  }, [sending])

  const pending = detail?.messages.some((m) => m.task?.frames.some(
    (f) => f.status === 'pending' || f.status === 'running',
  ))
  useEffect(() => {
    if (!activeId) return
    let active = true
    const load = () => api.conversation(activeId).then((result) => {
      if (active) setDetail((previous) => previous?.id === result.id
        && previous.messages.length > result.messages.length ? previous : result)
    }).catch((e: unknown) => { if (active) setError(String(e)) })
    void load()
    const timer = pending ? setInterval(() => void load(), 1500) : undefined
    return () => { active = false; clearInterval(timer) }
  }, [activeId, pending])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [detail?.messages.length, outgoing])

  const send = async () => {
    if ((!files.length && !draft.trim()) || sending || savingSession || !model.trim() || (activeId && !detail)) return
    setError(null)
    const data = new FormData()
    data.set('model', diagnosticsUnlocked ? model.trim() : defaultModel)
    data.set('point_id', pointId)
    data.set('text', draft.trim())
    if (activeId) data.set('conversation_id', activeId)
    if (reference) data.set('reference', reference.id)
    files.forEach((file) => data.append('files', file))
    const photos = files.map((file) => URL.createObjectURL(file))
    setOutgoing({ text: draft.trim(), photos, reference: reference?.label })
    setDraft('')
    setFiles([])
    setReference(null)
    try {
      const result = await api.sendMessage(data)
      setDetail((previous) => ({
        id: result.id, title: result.title,
        messages: [...(previous?.id === result.id ? previous.messages : []), result.message],
      }))
      setActiveId(result.id)
      void loadSessions()
    } catch (e) {
      setError(String(e))
      setDraft(data.get('text') as string)
      setFiles(files)
      setReference(reference)
    } finally {
      setOutgoing(null)
      photos.forEach((url) => URL.revokeObjectURL(url))
    }
  }

  const selectConversation = (id: string | null) => {
    setActiveId(id)
    setDetail(null)
    setDraft('')
    setFiles([])
    setReference(null)
    setError(null)
  }

  const changeSession = async (session: ConversationSummary, action: 'rename' | 'delete' | 'pin') => {
    if (sending || savingSession) return
    setSavingSession(true)
    setError(null)
    try {
      if (action === 'delete') {
        await api.deleteConversation(session.id)
        setSessions((previous) => previous.filter((item) => item.id !== session.id))
        if (activeId === session.id) selectConversation(null)
      } else {
        const updated = await api.updateConversation(session.id,
          action === 'rename' ? { title: sessionTitle.trim() } : { pinned: !session.pinned })
        setSessions((previous) => previous.map((item) => item.id === updated.id ? updated : item)
          .sort((first, second) => Number(Boolean(second.pinned)) - Number(Boolean(first.pinned))))
      }
      setSessionAction(null)
      await loadSessions()
    } catch (e) {
      setSessionAction(null)
      setError(String(e))
    } finally {
      setSavingSession(false)
    }
  }

  const addPhoto: NonNullable<React.ComponentProps<typeof Upload>['beforeUpload']> = (file) => {
    if (!isPhoto(file)) {
      setError('请选择图片文件')
      return Upload.LIST_IGNORE
    }
    setFiles((previous) => previous.length < 10 ? [...previous, file] : previous)
    return false
  }

  return (
    <div className="chat-shell">
      <aside className="chat-side">
        <div className="chat-side-head">
          <Button block type="primary" disabled={sending || savingSession} onClick={() => selectConversation(null)}>
            新建巡检会话
          </Button>
        </div>
        <div className="chat-side-list">
          {sessions.length === 0 && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有会话" />
          )}
          {sessions.map((session) => {
            const menu = {
              items: [
                { key: 'rename', label: '重命名', icon: <EditOutlined /> },
                { key: 'pin', label: session.pinned ? '取消置顶' : '置顶', icon: <PushpinOutlined /> },
                { type: 'divider' as const },
                { key: 'delete', label: '删除会话', icon: <DeleteOutlined />, danger: true },
              ],
              onClick: ({ key }: { key: string }) => {
                if (key === 'pin') {
                  void changeSession(session, 'pin')
                } else if (key === 'rename' || key === 'delete') {
                  setSessionTitle(session.title)
                  setSessionAction({ kind: key, session })
                }
              },
            }
            const disabled = sending || savingSession
            return (
              <Dropdown key={session.id} menu={menu} trigger={['contextMenu']} disabled={disabled}>
                <div className={`chat-session-row ${session.id === activeId ? 'active' : ''}`}>
                  <button className="chat-session" disabled={disabled}
                    aria-current={session.id === activeId ? 'true' : undefined}
                    onClick={() => { if (session.id !== activeId) selectConversation(session.id) }}>
                    {session.pinned && <PushpinOutlined className="chat-session-pin" aria-label="已置顶" />}
                    <span className="chat-session-name">{session.title}</span>
                  </button>
                  <Dropdown menu={menu} trigger={['click']} disabled={disabled}>
                    <Button type="text" size="small" className="chat-session-more" icon={<EllipsisOutlined />}
                      aria-label={`${session.title}的会话操作`} disabled={disabled} />
                  </Dropdown>
                </div>
              </Dropdown>
            )
          })}
        </div>
      </aside>

      <section className="chat-main"
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          event.dataTransfer.dropEffect = sending ? 'none' : 'copy'
          setDragging(!sending)
        }}
        onDragLeave={(event) => {
          if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false)
        }}
        onDrop={(event) => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          setDragging(false)
          if (sending) return
          const images = Array.from(event.dataTransfer.files).filter(isPhoto)
          if (images.length) setFiles((previous) => [...previous, ...images].slice(0, 10))
          else setError('请选择图片文件')
        }}>
        {dragging && <div className="chat-drop-highlight" role="status">松开鼠标添加巡检照片</div>}
        <div className="chat-main-head">
          <Space size={8} wrap>
            <Typography.Text strong>隐患识别对话</Typography.Text>
            {detail && <Tag>{sessions.find((session) => session.id === detail.id)?.title ?? detail.title}</Tag>}
          </Space>
        </div>

        <div className="chat-scroll">
          {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

          {!detail && !outgoing && (
            <div className="chat-empty">
              <Typography.Title level={4} style={{ marginBottom: 8 }}>
                上传巡检照片或输入问题
              </Typography.Title>
              <Typography.Text type="secondary">
                图文一起发送时，可以指定要检查的区域或子项。
              </Typography.Text>
            </div>
          )}

          {detail?.messages.map((message) => (
            <div key={message.id}>
              {(message.text || message.reference || message.attachments.length > 0) && (
                <div className="chat-row chat-row-user"><div className="chat-bubble chat-bubble-user">
                  {message.reference && <Tag>引用消息</Tag>}
                  <div className="conversation-text">{message.text}</div>
                  {message.attachments.map((url, index) => (
                    <div key={url}>
                      <Image src={url} width={200} />
                      <Button onClick={() => setReference({ id: `attachment:${message.id}:${index}`, label: '图片' })}>引用图片</Button>
                    </div>
                  ))}
                </div></div>
              )}
              {message.scope && <Tag color="blue">本次检查范围：{message.scope}</Tag>}
              {message.task?.frames.map((frame) => (
                <div key={frame.frame_id}>
                  <ChatUserBubble frame={frame} admin={diagnosticsUnlocked} onQuote={() => setReference({ id: `frame:${frame.frame_id}`, label: '巡检图片' })} />
                  <ChatAiBubble frame={frame} diagnosticsUnlocked={diagnosticsUnlocked}
                    onQuote={(event) => setReference({ id: `event:${event.event_id}`, label: event.check_item_name ?? '巡检结果' })} />
                </div>
              ))}
              {message.reply && <div className="chat-row chat-row-ai"><div className="chat-bubble conversation-text">{message.reply}</div></div>}
            </div>
          ))}
          {outgoing && (
            <>
              <div className="chat-row chat-row-user">
                <div className="chat-bubble chat-bubble-user">
                  {outgoing.reference && <Tag>引用：{outgoing.reference}</Tag>}
                  {outgoing.text && <div className="conversation-text">{outgoing.text}</div>}
                  {outgoing.photos.map((url, index) => (
                    <Image key={url} src={url} width={200} alt={`待提交图片 ${index + 1}`} />
                  ))}
                </div>
              </div>
              <div className="chat-activity" role="status">
                <Spin size="small" />
                <span>{outgoing.photos.length ? '正在提交巡检…' : '正在处理消息…'}</span>
              </div>
            </>
          )}
          <div ref={bottomRef} />
        </div>

        <div className="chat-composer">
          <div className="codex-composer">
            {reference && <Tag closable onClose={() => setReference(null)}>引用：{reference.label}</Tag>}
            {files.length > 0 && <div className="composer-previews">{files.map((file, index) =>
              <div className="composer-preview" key={`${file.name}-${index}`}>
                <img src={previewUrls[index]} alt={file.name} />
                <Tooltip title={file.name}><span>{file.name}</span></Tooltip>
                <Button aria-label={`移除 ${file.name}`} icon={<CloseOutlined />} size="small" type="text"
                  disabled={sending} onClick={() => setFiles((previous) => previous.filter((_, i) => i !== index))} />
              </div>)}</div>}
            <Input.TextArea aria-label="巡检消息" variant="borderless" autoSize={{ minRows: 2, maxRows: 6 }}
              maxLength={4000} value={draft} disabled={sending} onChange={(event) => setDraft(event.target.value)}
              placeholder="输入巡检要求、追问结果，或添加图片"
              onPressEnter={(event) => {
                if (event.shiftKey || event.nativeEvent.isComposing) return
                event.preventDefault()
                void send()
              }} />
            <div className="composer-toolbar">
              <Upload multiple accept="image/*" showUploadList={false} disabled={sending}
                beforeUpload={addPhoto}>
                <Button aria-label="添加图片" title="添加图片" type="text" icon={<PlusOutlined />} disabled={sending} />
              </Upload>
              {diagnosticsUnlocked && <div className="composer-model">
                <Dropdown trigger={['click']} placement="topRight" open={modelMenuOpen && !sending} disabled={sending}
                  onOpenChange={(open) => void openModelMenu(open)}
                  overlayStyle={{ maxHeight: '50vh', overflowY: 'auto' }}
                  menu={{
                    selectable: true,
                    selectedKeys: [`model:${model}`],
                    items: [
                      ...(modelListStatus !== 'idle' || !models.length ? [{
                        key: 'status', disabled: true,
                        label: modelListStatus === 'loading' ? '正在读取 API 模型…'
                          : modelListStatus === 'failed' ? '无法读取 API 模型，请检查设置'
                          : 'API 未返回模型',
                      }] : []),
                      ...modelOptions.map((value) => ({
                        key: `model:${value}`,
                        label: <span className="composer-model-option">
                          <span>{value}</span>
                          {model === value && <CheckOutlined aria-label="当前模型" />}
                        </span>,
                      })),
                    ],
                    onClick: ({ key }) => {
                      setModel(key.slice('model:'.length))
                      setModelMenuOpen(false)
                    },
                  }}>
                  <Button type="text" className="composer-model-trigger" disabled={sending}
                    aria-label={model ? `切换 API 模型，当前：${model}` : '切换 API 模型'}
                    aria-haspopup="menu" aria-expanded={modelMenuOpen && !sending} title={model}>
                    <span className="composer-model-name">{model || '选择模型'}</span>
                    <DownOutlined className="composer-model-arrow" />
                  </Button>
                </Dropdown>
              </div>}
              <Button aria-label="发送消息" title="发送消息" type="primary" shape="circle" icon={<ArrowUpOutlined />}
                loading={sending} disabled={savingSession || Boolean(activeId && !detail) || (!files.length && !draft.trim()) || !model.trim()} onClick={() => void send()} />
            </div>
          </div>
          <div className="composer-note">识别结果需人工确认</div>
        </div>
      </section>

      {sessionAction && (
        <Modal open title={sessionAction.kind === 'rename' ? '重命名会话' : '删除会话'}
          okText={sessionAction.kind === 'rename' ? '保存' : '删除'} cancelText="取消"
          confirmLoading={savingSession}
          okButtonProps={{ danger: sessionAction.kind === 'delete',
            disabled: sessionAction.kind === 'rename' && !sessionTitle.trim() }}
          onCancel={() => { if (!savingSession) setSessionAction(null) }}
          onOk={() => {
            if (sessionAction.kind === 'delete' || sessionTitle.trim()) {
              void changeSession(sessionAction.session, sessionAction.kind)
            }
          }}>
          {sessionAction.kind === 'rename' ? (
            <Input autoFocus aria-label="会话名称" value={sessionTitle} maxLength={100}
              onChange={(event) => setSessionTitle(event.target.value)}
              onPressEnter={() => {
                if (sessionTitle.trim()) void changeSession(sessionAction.session, 'rename')
              }} />
          ) : (
            <p>确定删除「{sessionAction.session.title}」？关联的巡检任务和隐患记录会保留。</p>
          )}
        </Modal>
      )}

    </div>
  )
}

