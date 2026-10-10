import { defineStore } from 'pinia'
import { sessionApi, type Session, type SessionMessage } from '@/api/sessions'
import { streamChat } from '@/api/chat'
import type { ChatMsg } from '@/types/chat'
import { applyEvent, newReduceCtx } from '@/utils/eventReducer'
import { useRenderStore } from './render'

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
        try {
          const msgs = (await sessionApi.messages(id)) || []
          this.messagesBySession[id] = msgs.map((m: SessionMessage, i: number) => ({
            id: `ar_${i}`,
            role: m.role,
            content: m.content,
            ts: m.createdAt ? Date.parse(m.createdAt) || Date.now() : Date.now(),
          }))
        } catch {
          this.messagesBySession[id] = []
        }
      }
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
      // 直接持有 state 内 reactive 对象引用,reducer 原地突变即视图响应(消除旧闭包突变隐患)
      const assistant: ChatMsg = { id: `a_${now}`, role: 'assistant', content: '', ts: now, pending: true }
      this.pushLocal(sessionId, assistant)

      const ctx = newReduceCtx()
      ctx.draft = { msg: assistant, panelCards: [] }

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
            assistant.error = true
            assistant.content = assistant.content || `⚠️ ${e.message}`
          },
        },
        this.abortCtrl.signal,
      )

      assistant.pending = false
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
