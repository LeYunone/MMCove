import { defineStore } from 'pinia'
import type { RenderCard } from '@/types/chat'
import { useViewport } from '@/composables/useViewport'

/**
 * 右栏(看板)卡片流,按会话隔离:切会话卡片流随之切换,与会话恢复(replay 重建)天然对齐。
 * mode 编排:replace + 同 group → 倒序找组内最后一张原地替换;stack/tab → 追加。
 */
interface State {
  cardsBySession: Record<string, RenderCard[]>
}

export const useRenderStore = defineStore('render', {
  state: (): State => ({
    cardsBySession: {},
  }),
  actions: {
    /** 当前会话卡片流(sessionId 由视图层从 chat store 传入,避免 store 互相耦合) */
    cardsOf(sessionId: string): RenderCard[] {
      return this.cardsBySession[sessionId] ?? []
    },
    /** 追加/替换一张卡(ui_render panel 或前端直出)。返回卡片 id。 */
    push(sessionId: string, card: RenderCard): string {
      if (!this.cardsBySession[sessionId]) this.cardsBySession[sessionId] = []
      const list = this.cardsBySession[sessionId]
      if (card.mode === 'replace' && card.group) {
        for (let i = list.length - 1; i >= 0; i--) {
          if (list[i].group === card.group) {
            // 原地替换:保折叠偏好,换内容(id 变化触发组件重挂载,符合 replace 语义)
            list[i] = { ...card, folded: list[i].folded }
            this.notifyNewCard()
            return card.id
          }
        }
      }
      // 移动端全屏看板信息密度高:新卡默认折叠,用户手动展开后 replace 不重置
      const { isMobile } = useViewport()
      if (isMobile.value) card.folded = true
      list.push(card)
      this.notifyNewCard()
      return card.id
    },
    /** 前端直出卡(斜杠命令/快捷入口,不调 AI):本地生成 id */
    pushLocal(sessionId: string, component: string, props: Record<string, any>, title?: string): string {
      return this.push(sessionId, {
        id: `lc_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
        ts: Date.now(),
        component,
        props,
        target: 'panel',
        mode: 'stack',
        title,
      })
    },
    close(sessionId: string, id: string) {
      const list = this.cardsBySession[sessionId]
      if (!list) return
      const i = list.findIndex((c) => c.id === id)
      if (i >= 0) list.splice(i, 1)
    },
    fold(sessionId: string, id: string, folded?: boolean) {
      const card = this.cardsBySession[sessionId]?.find((c) => c.id === id)
      if (card) card.folded = folded ?? !card.folded
    },
    clear(sessionId: string) {
      this.cardsBySession[sessionId] = []
    },
    dropSession(sessionId: string) {
      delete this.cardsBySession[sessionId]
    },
    /** 非三栏形态下提示新卡(看板徽标);正在看板视图时不打扰 */
    notifyNewCard() {
      const { isWide, mobileTab, boardBadge } = useViewport()
      if (!isWide.value && mobileTab.value !== 'board') {
        boardBadge.value = true
      }
    },
  },
})
