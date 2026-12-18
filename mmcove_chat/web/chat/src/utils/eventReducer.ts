/**
 * 事件规约器(eventReducer):SSE 事件流 → 消息/卡片状态。
 *
 * 直播(streamChat)与回放(replayChat)共用同一 applyEvent——「event sourcing 式」
 * 会话重建的正确性前提:任何 UI 状态都只由事件序列推导,回放同一序列得到同一状态。
 * 块 id 派生自 eventId,重复事件(全量重放)幂等。
 *
 * 形态说明(与后端 SseEventStore 实现对齐):
 * - 直播:message/done/error 为裸文本 data,其余事件为统一信封 JSON;
 * - 回放:落库事件(done/error/结构化事件)一律以信封形态重发,replay 尾部补裸 done;
 *   message 增量不落库,正文由会话 messages API 在恢复层合并(见 stores/chat.ts)。
 */
import type { ChatMsg, RenderCard, SseEnvelope, SseEvent } from '@/types/chat'
import { parseProps } from './uiRenderProps'

/** 走信封的事件类型(与后端 SseEventType 对齐;message/done/error 直播为裸文本) */
const KNOWN_TYPES = new Set([
  'thinking', 'task_plan', 'task_start', 'task_progress', 'task_complete',
  'final_answer', 'confirmation_required', 'image', 'ui_render',
])

/** 当前轮草稿:正在构建的 assistant 消息 + 本轮产出的 panel 卡片 */
export interface TurnDraft {
  msg: ChatMsg
  panelCards: RenderCard[]
}

export interface ReduceCtx {
  /** null = 当前不在 assistant 轮内 */
  draft: TurnDraft | null
  /** task_start 记录 subTaskId → 标题(时间线分节) */
  subTaskTitles: Record<string, string>
  /** done 关闭后的完整轮(replay 对齐用) */
  finishedTurns: ChatMsg[]
  lastEventId?: string
  /** replay 幂等去重 */
  seenCardIds: Set<string>
}

export function newReduceCtx(): ReduceCtx {
  return { draft: null, subTaskTitles: {}, finishedTurns: [], seenCardIds: new Set() }
}

function ensureDraft(ctx: ReduceCtx, now: number): TurnDraft {
  if (!ctx.draft) {
    ctx.draft = {
      msg: { id: `a_${now}`, role: 'assistant', content: '', ts: now, pending: true },
      panelCards: [],
    }
  }
  return ctx.draft
}

/** 关闭当前轮(done/收尾):pending 置否、草稿归档 */
function closeTurn(ctx: ReduceCtx): void {
  if (ctx.draft) {
    ctx.draft.msg.pending = false
    ctx.finishedTurns.push(ctx.draft.msg)
    ctx.draft = null
  }
}

function tryParseEnvelope(data: string): SseEnvelope | null {
  if (!data.startsWith('{')) return null
  try {
    const o = JSON.parse(data)
    return typeof o?.type === 'string' && KNOWN_TYPES.has(o.type) ? (o as SseEnvelope) : null
  } catch {
    return null
  }
}

function payloadText(p: unknown): string {
  if (typeof p === 'string') return p
  if (p && typeof p === 'object') {
    const o = p as Record<string, any>
    return String(o.content ?? o.text ?? o.message ?? '')
  }
  return ''
}

/** expiresAt 归一:兼容 epoch 毫秒与 ISO 字符串两种后端形态,解析失败返回 undefined(按钮不倒计时) */
function parseExpires(v: unknown): number | undefined {
  if (v == null) return undefined
  if (typeof v === 'number') return v > 0 ? v : undefined
  const n = Number(v)
  if (!Number.isNaN(n) && n > 0) return n
  const t = Date.parse(String(v))
  return Number.isNaN(t) ? undefined : t
}

/** 单事件规约(纯逻辑,无 I/O 无 store 依赖;只突变传入 ctx) */
export function applyEvent(ctx: ReduceCtx, ev: SseEvent, now: number = Date.now()): void {
  if (ev.id) ctx.lastEventId = ev.id

  if (ev.event === 'message') {
    // 双形态:先试信封(防御未来/回放形态),失败按裸文本 delta
    const env = tryParseEnvelope(ev.data)
    if (env) {
      applyEnvelope(ctx, env, now)
      return
    }
    const d = ensureDraft(ctx, now)
    d.msg.pending = false
    d.msg.content += ev.data
    return
  }
  if (ev.event === 'done') {
    closeTurn(ctx)
    return
  }
  if (ev.event === 'error') {
    const env = tryParseEnvelope(ev.data)
    const text = env ? payloadText(env.payload) : ev.data
    const d = ensureDraft(ctx, now)
    d.msg.error = true
    if (!d.msg.content) d.msg.content = `⚠️ ${text || '流式错误'}`
    closeTurn(ctx)
    return
  }
  const env = tryParseEnvelope(ev.data)
  if (env) applyEnvelope(ctx, env, now)
  // 识别不了的形态静默丢弃(契约漂移由联调期 DEBUG 开关暴露,不白屏)
}

function applyEnvelope(ctx: ReduceCtx, env: SseEnvelope, now: number): void {
  // 回放形态:done/error 也以信封重发(payload 为文本)
  if (env.type === 'done') {
    closeTurn(ctx)
    return
  }
  if (env.type === 'error') {
    const d = ensureDraft(ctx, now)
    d.msg.error = true
    if (!d.msg.content) d.msg.content = `⚠️ ${payloadText(env.payload) || '流式错误'}`
    closeTurn(ctx)
    return
  }

  const d = ensureDraft(ctx, now)
  const p = (env.payload ?? {}) as Record<string, any>

  switch (env.type) {
    case 'thinking': {
      // 全量阶段文本,覆盖式按段追加
      const text = payloadText(env.payload)
      if (text) d.msg.thinking = (d.msg.thinking ? d.msg.thinking + '\n' : '') + text
      break
    }
    case 'task_plan': {
      const tasks = Array.isArray(p.tasks) ? p.tasks : []
      d.msg.taskPlan = {
        planId: String(p.planId ?? ''),
        tasks: tasks.map((t: Record<string, any>, i: number) => ({
          index: Number(t.index ?? i),
          title: String(t.title ?? t.name ?? `子任务${i + 1}`),
          parallel: Boolean(t.parallel),
          status: 'pending' as const,
        })),
      }
      break
    }
    case 'task_start': {
      if (env.subTaskId) {
        ctx.subTaskTitles[env.subTaskId] = String(p.title ?? p.taskIndex ?? '')
      }
      break
    }
    case 'task_progress': {
      const turnIndex = Number(p.turnIndex ?? 0)
      const key = `${env.subTaskId ?? 'main'}#${turnIndex}`
      let turn = d.msg.thinkingTurns?.find((t) => t.key === key)
      if (!turn) {
        turn = { key, turnIndex, status: 'THINKING' }
        ;(d.msg.thinkingTurns ??= []).push(turn)
      }
      const step = String(p.step ?? '')
      if (step === 'thought') {
        turn.thought = String(p.content ?? '')
        turn.status = 'RUNNING'
      } else if (step === 'action') {
        turn.action = { toolName: String(p.toolName ?? ''), toolArgs: p.toolArgs }
        turn.status = 'RUNNING'
      } else if (step === 'observation') {
        turn.observation = String(p.content ?? '')
        turn.status = 'COMPLETED'
      }
      break
    }
    case 'task_complete': {
      const idx = Number(p.taskIndex ?? -1)
      const t = d.msg.taskPlan?.tasks.find((x) => x.index === idx)
      if (t) t.status = String(p.status) === 'completed' ? 'completed' : 'failed'
      break
    }
    case 'final_answer':
      // 「正文即将开始」相位标记(当前 payload 为空;防御未来携带全文)
      if (typeof p.content === 'string' && p.content) d.msg.content ||= p.content
      break
    case 'image': {
      const id = `img_${env.eventId}`
      if (!d.msg.images?.some((x) => x.id === id)) {
        ;(d.msg.images ??= []).push({
          id,
          url: String(p.url ?? ''),
          prompt: p.prompt,
          size: p.size,
          model: p.model,
          success: p.success !== false,
        })
      }
      break
    }
    case 'ui_render': {
      applyUiRender(ctx, d, env, p, now)
      break
    }
    case 'confirmation_required': {
      ;(d.msg.guideActions ??= []).push({
        id: `ga_${env.eventId}`,
        kind: 'danger',
        label: '确认执行',
        summary: p.summary,
        confirmationToken: p.confirmationToken,
        expiresAt: parseExpires(p.expiresAt),
      })
      break
    }
  }
}

/** ui_render 分发:契约组件(danger-confirm)拦截转 guideActions;inline 进消息;panel 进卡片流 */
function applyUiRender(
  ctx: ReduceCtx,
  d: TurnDraft,
  env: SseEnvelope,
  p: Record<string, any>,
  now: number,
): void {
  const component = String(p.component ?? '')
  const props = parseProps(p.props)
  const target = String(p.target ?? 'panel')

  // 契约组件:danger-confirm-action(后端 DangerousActionHelper)→ 红色确认按钮组
  if (component === 'danger-confirm-action') {
    ;(d.msg.guideActions ??= []).push({
      id: `ga_${env.eventId}`,
      kind: 'danger',
      label: '确认执行',
      summary: props.summary ?? p.summary,
      confirmationToken: props.confirmationToken ?? p.confirmationToken,
      expiresAt: parseExpires(props.expiresAt ?? p.expiresAt),
    })
    return
  }

  if (target === 'inline') {
    const id = `ic_${env.eventId}`
    // replace+group:同组 inline 卡原地替换(vibe 进度推进只更新一张,id 变化触发重挂载)
    if (String(p.mode ?? 'stack') === 'replace' && p.group) {
      const cards = d.msg.inlineCards ?? (d.msg.inlineCards = [])
      for (let i = cards.length - 1; i >= 0; i--) {
        if (cards[i].group === p.group) {
          cards[i] = { id, component, props, title: p.title, group: p.group }
          return
        }
      }
    }
    if (!d.msg.inlineCards?.some((x) => x.id === id)) {
      ;(d.msg.inlineCards ??= []).push({ id, component, props, title: p.title, group: p.group })
    }
    return
  }

  // panel / modal(暂同 panel)
  const card: RenderCard = {
    id: `c_${env.eventId}`,
    ts: env.timestamp ?? now,
    component,
    props,
    target: 'panel',
    mode: (p.mode as RenderCard['mode']) ?? 'stack',
    group: p.group,
    title: p.title,
    reason: p.reason,
  }
  if (!ctx.seenCardIds.has(card.id)) {
    ctx.seenCardIds.add(card.id)
    d.panelCards.push(card)
  }
}
