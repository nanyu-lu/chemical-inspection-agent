import { useDiagnosticsAccess } from './components/InspectionRecord'
import { useEffect, useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { Alert, Layout, Menu, Space, Tag, Typography } from 'antd'
import {
  SettingOutlined,
  AlertOutlined,
  BarChartOutlined,
  CommentOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons'
import { api } from './api'
import type { Health } from './types'
import ChatPage from './pages/ChatPage'
import TasksPage from './pages/TasksPage'
import TaskDetailPage from './pages/TaskDetailPage'
import BoardPage from './pages/BoardPage'
import StatsPage from './pages/StatsPage'
import SettingsPage from './pages/SettingsPage'

const { Header, Content, Sider } = Layout

const NAV = [
  { key: '/', icon: <CommentOutlined />, label: <Link to="/">对话巡检</Link> },
  { key: '/tasks', icon: <UnorderedListOutlined />, label: <Link to="/tasks">巡检任务</Link> },
  { key: '/board', icon: <AlertOutlined />, label: <Link to="/board">隐患看板</Link> },
  { key: '/stats', icon: <BarChartOutlined />, label: <Link to="/stats">统计</Link> },
  { key: '/settings', icon: <SettingOutlined />, label: <Link to="/settings">设置</Link> },
]

export default function App() {
  const diagnosticsUnlocked = useDiagnosticsAccess()
  const location = useLocation()
  const [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const refresh = () => api
      .health()
      .then(setHealth)
      .catch((e: unknown) => setError(String(e)))
    void refresh()
    window.addEventListener('api-settings-changed', refresh)
    return () => window.removeEventListener('api-settings-changed', refresh)
  }, [])

  const selected =
    location.pathname === '/'
      ? '/'
      : (NAV.find((item) => item.key !== '/' && location.pathname.startsWith(item.key))?.key ??
        '/')

  return (
    <Layout className="app-shell">
      <Header
        style={{ display: 'flex', alignItems: 'center', gap: 16, background: '#fafafa', paddingInline: 20 }}
      >
        <Typography.Title level={4} style={{ color: '#202123', margin: 0 }}>
          化工巡检 · 隐患识别
        </Typography.Title>
        <Space wrap>
          {health && (diagnosticsUnlocked || health.mock) && (
            <Tag color={health.mock ? 'orange' : 'green'}>
              {health.mock ? 'Mock 模式（无 Key 演示）' : health.model}
            </Tag>
          )}
          {health && <Tag color="blue">{health.network_mode}</Tag>}
          {health && <Tag>规则 {health.rules_version}</Tag>}
        </Space>
      </Header>
      <Layout className="app-workspace">
        <Sider className="app-nav" width={176} theme="light">
          <Menu
            mode="inline"
            selectedKeys={[selected]}
            items={NAV}
            style={{ height: '100%', paddingTop: 8 }}
          />
        </Sider>
        <Content className="app-content" key={location.pathname}>
          <div className={location.pathname === '/' ? 'page page-flush' : 'page'}>
            {error && (
              <Alert
                type="error"
                showIcon
                message="后端连接失败"
                description={`${error}　请确认已运行 ./产品代码/数据与知识/scripts/dev/dev.sh`}
                style={{ marginBottom: 16 }}
              />
            )}
            <Routes>
              <Route path="/" element={<ChatPage />} />
              <Route path="/upload" element={<Navigate to="/" replace />} />
              <Route path="/tasks" element={<TasksPage />} />
              <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
              <Route path="/board" element={<BoardPage />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="/stats" element={<StatsPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </div>
        </Content>
      </Layout>
    </Layout>
  )
}
