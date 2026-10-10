/**
 * 对话流式通道(Agentic UI 增强版)。
 *
 * GET /api/chat/stream?sessionId=&message=&model=(JWT Bearer,fetch 流式)。
 * 事件语义:message=裸文本增量(直播不落库)、done=轮结束、error=错误、
 * 其余(thinking/task_plan/task_progress/ui_render/image/...)为统一信封 JSON。
 * 原始事件直透 onEvent,由 utils/eventReducer 统一消费(直播与回放同一入口)。
 */
import type { SseEvent } from '@/types/chat'
import { openSse } from './sse'

export interface ChatStreamParams {
  sessionId: string
  message: string
  model?: string
}

export interface ChatStreamHandlers {
  onEvent: (ev: SseEvent) => void
  onDone?: (lastEventId?: string) => void
  onError?: (err: Error) => void
}

/** GET 查询串护栏:中文 percent-encoded 膨胀约 9 倍,浏览器 URL 上限 ~8KB */
const MAX_ENCODED_MESSAGE = 6000

export function streamChat(
  p: ChatStreamParams,
  h: ChatStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  if (encodeURIComponent(p.message).length > MAX_ENCODED_MESSAGE) {
    const err = new Error('消息过长,请精简后重试(流式通道为 GET,超长消息暂不支持)')
    h.onError?.(err)
    return Promise.resolve()
  }
  const qs = new URLSearchParams({ sessionId: p.sessionId, message: p.message })
  if (p.model) qs.set('model', p.model)
  return openSse(`/api/chat/stream?${qs.toString()}`, h, signal)
}

/** 事件重放:恢复会话/断线重连。lastEventId 空 = 全量(上限 500 条,超限取最近)。 */
export function replayChat(
  p: { sessionId: string; lastEventId?: string },
  h: ChatStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const qs = new URLSearchParams({ sessionId: p.sessionId })
  if (p.lastEventId) qs.set('lastEventId', p.lastEventId)
  return openSse(`/api/chat/stream/replay?${qs.toString()}`, h, signal)
}
