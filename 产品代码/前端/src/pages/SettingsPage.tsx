import { useEffect, useState } from 'react'
import { Alert, Button, Form, Input, Space, Switch, Typography } from 'antd'
import { useNavigate } from 'react-router-dom'
import { api, type DiagnosticsAccess } from '../api'
import type { APISettingsInput } from '../types'

export default function SettingsPage() {
  const navigate = useNavigate()
  const [form] = Form.useForm<APISettingsInput>()
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<'save' | 'test' | null>(null)
  const [hasKey, setHasKey] = useState(false)
  const [notice, setNotice] = useState<{ ok: boolean; message: string } | null>(null)
  const [diagnostics, setDiagnostics] = useState<DiagnosticsAccess | null>(null)
  const [diagnosticsBusy, setDiagnosticsBusy] = useState(false)
  const [diagnosticsError, setDiagnosticsError] = useState('')
  useEffect(() => {
    let active = true
    void api.diagnosticsAccess().then((access) => { if (active) setDiagnostics(access) })
      .catch(() => { if (active) setDiagnosticsError('无法读取诊断权限状态') })
    return () => { active = false }
  }, [])

  const changeDiagnosticsAccess = async (lock: boolean) => {
    if (diagnosticsBusy) return
    setDiagnosticsBusy(true)
    setDiagnosticsError('')
    try {
      setDiagnostics(await (lock ? api.lockDiagnostics() : api.loginDiagnostics()))
      window.dispatchEvent(new Event('diagnostics-access-changed'))
      if (!lock) navigate('/')
    } catch (e) {
      setDiagnosticsError(String(e))
    } finally {
      setDiagnosticsBusy(false)
    }
  }

  useEffect(() => {
    let active = true
    api.settings().then((value) => {
      if (!active) return
      form.setFieldsValue(value)
      setHasKey(value.has_key)
    }).catch((e: unknown) => { if (active) setNotice({ ok: false, message: String(e) }) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [form])
  const submit = async (mode: 'save' | 'test') => {
    try {
      const values = await form.validateFields()
      setBusy(mode)
      setNotice(null)
      if (mode === 'test') {
        const result = await api.testSettings(values)
        setNotice({ ...result, message: result.message + (result.latency_ms ? ` · ${result.latency_ms} ms` : '') })
      } else {
        const result = await api.saveSettings(values)
        setHasKey(result.has_key)
        form.setFieldValue('api_key', '')
        window.dispatchEvent(new Event('api-settings-changed'))
        setNotice({ ok: true, message: '配置已保存，新提交的识别将使用此配置。' })
      }
    } catch (e) {
      if (e instanceof Error) setNotice({ ok: false, message: e.message })
    } finally { setBusy(null) }
  }
  return <div className="settings-page">
    <Typography.Title level={2}>设置</Typography.Title>
    <Typography.Paragraph type="secondary">连接你的模型服务，配置巡检使用的模型。</Typography.Paragraph>
    {notice && <Alert showIcon type={notice.ok ? 'success' : 'error'} message={notice.message} style={{ marginBottom: 24 }} />}
    <Form form={form} layout="vertical" disabled={loading || Boolean(busy)} onValuesChange={() => setNotice(null)}>
      <Typography.Title level={4}>API 连接</Typography.Title>
      <Form.Item label="API 地址" name="base_url" rules={[{ required: true, whitespace: true, message: '请输入 API 地址' }]} extra="使用 OpenAI 兼容接口的基础地址，例如 https://example.com/v1。">
        <Input placeholder="https://example.com/v1" autoComplete="off" />
      </Form.Item>
      <Form.Item label="API Key" name="api_key" extra={hasKey ? '已保存密钥。留空则保留，输入新密钥即可替换。' : '密钥仅保存在本机服务端，不回传到页面。'}>
        <Input.Password placeholder={hasKey ? '已配置，输入以替换' : '输入 API Key'} autoComplete="new-password" />
      </Form.Item>
      <Typography.Title level={4}>模型</Typography.Title>
      <Form.Item label="默认巡检模型" name="vision_model" rules={[{ required: true, whitespace: true }]} extra="需支持图片输入；也可以在对话发送前临时切换。"><Input /></Form.Item>
      <Form.Item label="OCR 读表模型" name="ocr_model" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
      <Form.Item label="裁剪复核模型" name="verify_model" rules={[{ required: true, whitespace: true }]}><Input /></Form.Item>
      <Form.Item label="启用裁剪复核" name="verify_enabled" valuePropName="checked" extra="替换服务后，如不支持复核模型，可关闭。"><Switch /></Form.Item>
    </Form>
    <Space><Button onClick={() => void submit('test')} loading={busy === 'test'} disabled={loading || busy === 'save'}>测试 API 连接</Button>
      <Button type="primary" onClick={() => void submit('save')} loading={busy === 'save'} disabled={loading || busy === 'test'}>保存配置</Button></Space>
    <Typography.Paragraph type="secondary" style={{ marginTop: 18 }}>测试会向当前填写的地址发送一张内置色块图，验证巡检模型能否回复，可能产生少量调用费用。测试不会保存配置，也不代表其他模型或完整巡检已验证。</Typography.Paragraph>
    <Typography.Title level={4}>管理员诊断</Typography.Title>
    {diagnosticsError && <Alert showIcon type="error" message={diagnosticsError} />}
    {diagnostics?.unlocked ? (
      <Space wrap>
        <Typography.Text>当前使用管理员界面</Typography.Text>
        <Button loading={diagnosticsBusy} onClick={() => void changeDiagnosticsAccess(true)}>退出管理员</Button>
      </Space>
    ) : diagnostics?.can_login ? (
      <Button type="primary" loading={diagnosticsBusy}
        onClick={() => void changeDiagnosticsAccess(false)}>管理员登录</Button>
    ) : diagnostics && (
      <Typography.Text type="secondary">请在本机桌面应用中进入管理员界面。</Typography.Text>
    )}
  </div>
}
