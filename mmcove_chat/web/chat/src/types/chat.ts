/**
 * 对话领域类型:消息模型 + SSE 契约 + Agentic UI 渲染契约。
 * 与后端契约源:mmcove-common SseEventType / SseEventEnvelope,ChatController /api/chat/stream。
 */

/* ============ SSE 层 ============ */

/** 解析后的单个 SSE 事件(id 行可选,信封事件才有) */
export interface SseEvent {
  id?: string
  event: string
  data: string
}

/** 后端统一事件信封 SseEventEnvelope 的前端形态 */
export interface SseEnvelope {
  eventId: string
  type: string
  timestamp: number
  subTaskId?: string | null
  payload?: unknown
}

/* ============ 结构化消息块 ============ */

/** ReAct 思考轮次:task_progress 的 thought/action/observation 按 key 聚合 */
export interface ThinkingTurn {
  /** `${subTaskId ?? 'main'}#${turnIndex}`,多任务下不串号 */
  key: string
  turnIndex: number
  thought?: string
  action?: { toolName: string; toolArgs?: string }
  observation?: string
  status: 'THINKING' | 'RUNNING' | 'COMPLETED'
}

/** 任务拆分计划:task_plan */
export interface TaskPlan {
  planId: string
  tasks: Array<{ index: number; title: string; parallel: boolean; status?: 'pending' | 'completed' | 'failed' }>
}

/** 消息内嵌卡(target=inline 的 ui_render);id 派生自 eventId 保证 replay 幂等 */
export interface InlineCardBlock {
  id: string
  component: string
  props: Record<string, any>
  title?: string
  /** replace 分组:同 group 的 inline 卡原地替换(如 vibe 进度推进) */
  group?: string
}

/** image 事件渲染块 */
export interface ImageBlock {
  id: string
  url: string
  prompt?: string
  size?: string
  model?: string
  success?: boolean
}

/** 正文下方操作按钮组(danger-confirm 契约/confirmation_required 转换而来) */
export interface GuideAction {
  id: string
  kind: 'danger' | 'light'
  label: string
  confirmationToken?: string
  summary?: string
  expiresAt?: number
  /** 确认执行后置 true,按钮置灰 */
  consumed?: boolean
}

/* ============ 消息模型 ============ */

export interface ChatMsg {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  ts: number
  /* 兼容保留:纯文本思考(thinking 事件累积),有 thinkingTurns 时渲染优先结构化 */
  thinking?: string
  pending?: boolean
  error?: boolean
  /* 结构化块(全部可选,旧渲染路径不破) */
  thinkingTurns?: ThinkingTurn[]
  taskPlan?: TaskPlan
  inlineCards?: InlineCardBlock[]
  images?: ImageBlock[]
  guideActions?: GuideAction[]
  /** 用户主动停止 */
  aborted?: boolean
}

/* ============ Agentic UI 渲染契约(与后端 ui_render 事件对齐) ============ */

export type UiTarget = 'inline' | 'panel' | 'modal'
export type UiMode = 'stack' | 'replace' | 'tab'

export interface UiRenderPayload {
  component: string
  /** reducer 已 parse 后的对象 */
  props: Record<string, any>
  target?: UiTarget
  mode?: UiMode
  group?: string
  title?: string
  reason?: string
}

/** 右栏卡片流存储单元(render store) */
export interface RenderCard extends UiRenderPayload {
  /** `c_${eventId}`,replay 幂等去重 */
  id: string
  ts: number
  folded?: boolean
}
