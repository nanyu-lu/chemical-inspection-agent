// 与后端 JSON 一致的契约类型（后端 schemas 是唯一事实来源，这里只做镜像）

export type EventStatus = 'draft' | 'confirmed' | 'rejected'

export interface Category {
  id: string
  name: string
  in_mvp: boolean
  vision_detectable?: string | null
  level?: string | null
}

export interface PointInfo {
  id: string
  name: string
  zone?: string
  location_hint?: string
  facilities?: string[]
  focus?: string[]
}

export interface CheckItemSubItem {
  code: string
  name: string
}

export interface CheckItem {
  code: string
  name: string
  group: string
  detection_mode: string
  enabled: boolean
  sub_items: CheckItemSubItem[]
}

export interface CheckItemsConfig {
  enabled: boolean
  version?: string
  prompt_version?: string
  max_calls_per_frame?: number
  items: CheckItem[]
}

export interface AppConfig {
  categories: Category[]
  points: PointInfo[]
  thresholds: { conf_drop: number; conf_review: number }
  criteria_confirmed: boolean
  check_items?: CheckItemsConfig
}

export interface Detection {
  hazard_type: string
  score: number
  bbox: number[] | null
  source: string
  bbox_space: string
}

export interface HazardEvent {
  event_id: string
  task_id: string
  point_id: string
  hazard_type: string | null
  check_item_code?: string | null
  sub_item_code?: string | null
  check_item_name?: string | null
  detection_mode?: string | null
  source?: 'reference_case' | 'inspection'
  is_hazard: boolean
  level?: string | null
  confidence?: number
  reason: string
  sop_ref?: string | null
  sop_pending?: boolean
  action?: string | null
  status: EventStatus
  need_manual_review: boolean
  degraded: boolean
  duplicate_of?: string | null
  evidence_url: string | null
  detections?: Detection[]
  engine?: { model_id: string; prompt_version: string; rule_version: string }
  created_at: string
}

export interface TraceStep {
  step: 'preprocess' | 'quality_gate' | 'dispatch' | 'roi' | 'judge' | 'verify' | 'meter' | string
  [key: string]: unknown
}

export interface TaskFrame {
  region?: [number, number, number, number] | null
  model?: string | null
  frame_id: string
  status: string
  error: string | null
  url: string | null
  width: number
  height: number
  captured_at: string
  event: HazardEvent | null
  events?: HazardEvent[]
}

export interface TaskSummary {
  task_id: string
  point_id: string
  route_id: string | null
  robot_id: string
  source: string
  status: string
  total_frames: number
  done_frames: number
  created_at: string
  finished_at: string | null
}

export interface TaskDetail extends TaskSummary {
  frames: TaskFrame[]
}

export interface Stats {
  frames: number
  events: number
  hazards: number
  need_review: number
  degraded: number
  by_hazard_type: Record<string, number>
  by_point: Record<string, number>
  usage: { prompt_tokens: number; completion_tokens: number; avg_latency_ms: number }
}

export interface Health {
  status: string
  network_mode: string
  model: string
  client: string
  mock: boolean
  rules_version: string
  points: string[]
}

export interface ReviewItem {
  action: string
  reason_code: string | null
  note: string
  reviewer: string
  created_at: string
}

export interface EventDetail extends HazardEvent {
  reviews: ReviewItem[]
}

export const REJECT_REASONS: { value: string; label: string }[] = [
  { value: 'false_positive', label: '误报：画面里没有该隐患' },
  { value: 'not_hazard', label: '有该现象但依标准不算隐患' },
  { value: 'unclear', label: '看不清，无法判定' },
  { value: 'wrong_category', label: '类别判错' },
  { value: 'already_handled', label: '已整改 / 已闭环' },
  { value: 'other', label: '其他（请备注）' },
]

export interface APISettings {
  base_url: string
  has_key: boolean
  vision_model: string
  ocr_model: string
  verify_model: string
  verify_enabled: boolean
}
export type APISettingsInput = Omit<APISettings, 'has_key'> & { api_key?: string }

export interface ConversationSummary {
  id: string
  title: string
  pinned?: boolean
}

export interface ConversationMessage {
  id: number
  text: string
  reply: string
  scope: string
  reference: string | null
  attachments: string[]
  task: TaskDetail | null
}

export interface Conversation extends ConversationSummary {
  messages: ConversationMessage[]
}
