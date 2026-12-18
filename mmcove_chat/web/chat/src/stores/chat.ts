import { defineStore } from 'pinia'
import { sessionApi, type Session, type SessionMessage } from '@/api/sessions'
import { streamChat, replayChat } from '@/api/chat'
import type { ChatMsg } from '@/types/chat'
import { applyEvent, newReduceCtx } from '@/utils/eventReducer'
import { useRenderStore } from './render'

/** 会话恢复状态:restoring 中 UI 可显示骨架屏;failed 时仅显示 messages 骨架 */
type RestoreState = 'restoring' | 'done' | 'failed'

interface State {
  sessions: Session[]
  currentSessionId: string | null
  messagesBySession: Record<string, ChatMsg[]>
  loading: boolean
  streaming: boolean
  abortCtrl: AbortController | null
  /** SSE 事件游标(sessionId → lastEventId)。仅同页会话内的断线增量重连用;
   *  刷新不持久化(后端 500ms 批量刷盘,增量可能漏),恢复一律全量重放。 */
  lastEventIdBySession: Record<string, string | undefined>
  restoreState: Record<string, RestoreState>
}

export const useChatStore = defineStore('chat', {
  state: (): State => ({
    sessions: [],
    currentSessionId: null,
    messagesBySession: {},
    loading: false,
    streaming: false,
    abortCtrl: null,
    lastEventIdBySession: {},
    restoreState: {},
  }),
  getters: {
    currentMessages(s): ChatMsg[] {
      return s.currentSessionId ? s.messagesBySession[s.currentSessionId] ?? [] : []
    },
  },
  actions: {
    async loadSessions() {
      this.loading = true
      try {
        this.sessions = (await sessionApi.list()) || []
        if (this.sessions.length && !this.currentSessionId) this.selectSession(this.sessions[0].sessionId)
      } finally {
        this.loading = false
      }
    },
    async selectSession(id: string) {
      this.currentSessionId = id
      if (!this.messagesBySession[id]) {
        await this.restoreSession(id)
      }
    },
    /**
     * 会话恢复(event sourcing 式双源合并):
     * ① GET messages 拿骨架(正文全文——message 增量不落库,replay 里没有正文);
     * ② GET replay 全量重放事件,喂与直播同一个 applyEvent 重建结构化轮
     *    (思考链/任务计划/inline 卡/看板卡),eventId 幂等;
     * ③ zip 合并:骨架序为权威(user/assistant 穿插),结构化轮继承骨架正文,
     *    双向残差保留(rebuilt 多出的纯结构轮追加,骨架多出的普通轮原样)。
     */
    async restoreSession(id: string) {
      this.restoreState[id] = 'restoring'
      // ① 骨架
      let skeleton: ChatMsg[] = []
      try {
        const msgs = (await sessionApi.messages(id)) || []
        skeleton = msgs.map((m: SessionMessage, i: number) => ({
          id: `ar_${i}`,
          role: m.role,
          content: m.content,
          ts: m.createdAt ? Date.parse(m.createdAt) || Date.now() : Date.now(),
        }))
      } catch {
        /* 骨架失败仍尝试 replay */
      }

      // ② replay 重建
      const ctx = newReduceCtx()
      let replayOk = true
      try {
        await replayChat({ sessionId: id }, {
          onEvent: (ev) => {
            applyEvent(ctx, ev)
            const pending = ctx.draft?.panelCards
            if (pending?.length) {
              const render = useRenderStore()
              for (const card of pending.splice(0)) render.push(id, card)
            }
          },
        })
        this.lastEventIdBySession[id] = ctx.lastEventId
      } catch {
        replayOk = false
      }
      if (ctx.draft) {
        // 流未闭合(异常截断):保留为已完成的轮
        ctx.draft.msg.pending = false
        ctx.finishedTurns.push(ctx.draft.msg)
        ctx.draft = null
      }

      // ③ 合并
      const merged: ChatMsg[] = []
      let ri = 0
      for (const m of skeleton) {
        if (m.role !== 'assistant') {
          merged.push(m)
          continue
        }
        const turn = ctx.finishedTurns[ri]
        if (turn) {
          if (!turn.content && m.content) turn.content = m.content
          merged.push(turn)
          ri++
        } else {
          merged.push(m)
        }
      }
      for (; ri < ctx.finishedTurns.length; ri++) merged.push(ctx.finishedTurns[ri])
      this.messagesBySession[id] = merged
      this.restoreState[id] = !replayOk && !skeleton.length ? 'failed' : 'done'
    },
    async newSession(): Promise<string> {
      const s = await sessionApi.create('新对话')
      this.sessions.unshift(s)
      this.messagesBySession[s.sessionId] = []
      this.currentSessionId = s.sessionId
      return s.sessionId
    },
    async deleteSession(id: string) {
      await sessionApi.remove(id)
      this.sessions = this.sessions.filter((s) => s.sessionId !== id)
      delete this.messagesBySession[id]
      delete this.lastEventIdBySession[id]
      useRenderStore().dropSession(id)
      if (this.currentSessionId === id) this.currentSessionId = this.sessions[0]?.sessionId ?? null
    },
    pushLocal(id: string, msg: ChatMsg) {
      if (!this.messagesBySession[id]) this.messagesBySession[id] = []
      this.messagesBySession[id].push(msg)
    },
    /** 停止生成:abort 流 + 当前轮标记 aborted(后端虚拟线程会继续跑完,游标不用于增量) */
    stop() {
      this.abortCtrl?.abort()
      const arr = this.currentSessionId ? this.messagesBySession[this.currentSessionId] : null
      const last = arr?.at(-1)
      if (last && last.role === 'assistant' && last.pending) {
        last.pending = false
        last.aborted = true
      }
      this.streaming = false
      this.abortCtrl = null
    },
    async send(text: string) {
      const content = text.trim()
      if (!content || this.streaming) return

      let sessionId = this.currentSessionId
      if (!sessionId) sessionId = await this.newSession()

      const now = Date.now()
      this.pushLocal(sessionId, { id: `u_${now}`, role: 'user', content, ts: now })
      const assistant: ChatMsg = { id: `a_${now}`, role: 'assistant', content: '', ts: now, pending: true }
      this.pushLocal(sessionId, assistant)
      // 关键:push 后从 reactive 数组取回代理引用。Vue3 直接改原始对象不经过 Proxy,
      // 流式回调里逐字段突变(闭包持有的原始对象)不会触发渲染——必须改代理。
      const live = this.messagesBySession[sessionId]!.at(-1)!

      const ctx = newReduceCtx()
      ctx.draft = { msg: live, panelCards: [] }

      this.streaming = true
      this.abortCtrl = new AbortController()
      await streamChat(
        { sessionId, message: content },
        {
          onEvent: (ev) => {
            applyEvent(ctx, ev)
            // ui_render panel 卡即时转交看板流(replace/group 编排在 render store)
            const pending = ctx.draft?.panelCards
            if (pending?.length) {
              const render = useRenderStore()
              for (const card of pending.splice(0)) render.push(sessionId!, card)
            }
          },
          onDone: (lastId) => {
            this.lastEventIdBySession[sessionId!] = lastId ?? ctx.lastEventId
          },
          onError: (e) => {
            live.error = true
            live.content = live.content || `⚠️ ${e.message}`
          },
        },
        this.abortCtrl.signal,
      )

      live.pending = false
      this.streaming = false
      this.abortCtrl = null

      // 用首条消息更新会话标题
      if (this.sessions.find((s) => s.sessionId === sessionId)?.title === '新对话') {
        try {
          await sessionApi.rename(sessionId!, content.slice(0, 20))
          const t = this.sessions.find((s) => s.sessionId === sessionId)
          if (t) t.title = content.slice(0, 20)
        } catch {
          /* ignore */
        }
      }
    },
  },
})
