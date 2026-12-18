<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useChatStore } from '@/stores/chat'
import { useRenderStore } from '@/stores/render'
import RenderCard from './RenderCard.vue'

const chat = useChatStore()
const render = useRenderStore()

const cards = computed(() => render.cardsOf(chat.currentSessionId ?? ''))
const listEl = ref<HTMLElement>()

/* 智能吸底:用户上滑超过阈值则暂停,新卡时给回底浮标 */
const stickBottom = ref(true)
const showJump = ref(false)

function onScroll() {
  const el = listEl.value
  if (!el) return
  stickBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 120
  showJump.value = !stickBottom.value
}

function scrollBottom() {
  nextTick(() => {
    const el = listEl.value
    if (el && stickBottom.value) el.scrollTop = el.scrollHeight
  })
}

watch(() => cards.value.length, scrollBottom)

function jumpBottom() {
  const el = listEl.value
  if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
}

function clearAll() {
  if (chat.currentSessionId) render.clear(chat.currentSessionId)
}
</script>

<template>
  <div class="rpanel">
    <header class="rp-head">
      <span class="lab">响应式看板</span>
      <span class="count">{{ cards.length }} 卡</span>
      <button v-if="cards.length" class="clear" type="button" @click="clearAll">清空</button>
    </header>
    <div ref="listEl" class="rp-list" @scroll.passive="onScroll">
      <div v-if="!cards.length" class="empty">
        <div class="empty-icon">◈</div>
        <div class="empty-txt">AI 渲染的业务卡片会出现在这里</div>
        <div class="empty-sub">试试「看下北京天气」「我的用量」或输入 / 唤起命令</div>
      </div>
      <RenderCard
        v-for="c in cards"
        :key="c.id"
        :card="c"
        :session-id="chat.currentSessionId ?? ''"
        @close="chat.currentSessionId && render.close(chat.currentSessionId, c.id)"
        @fold="chat.currentSessionId && render.fold(chat.currentSessionId, c.id)"
      />
      <transition name="fade">
        <button v-if="showJump" class="jump" type="button" title="回到底部" @click="jumpBottom">↓</button>
      </transition>
    </div>
  </div>
</template>

<style scoped>
.rpanel {
  height: 100%;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--bg);
}
.rp-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 16px 10px;
}
.lab {
  font-weight: 700;
}
.count {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--muted);
}
.clear {
  margin-left: auto;
  border: 0;
  background: none;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
  min-height: 32px;
  padding: 0 6px;
  border-radius: 6px;
}
.clear:hover {
  color: var(--danger);
}
.rp-list {
  flex: 1;
  overflow-y: auto;
  padding: 0 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.empty {
  margin: auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  text-align: center;
  padding: 0 24px;
}
.empty-icon {
  font-size: 40px;
  opacity: 0.4;
  background: linear-gradient(90deg, #6fb0ff, #b18cff);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.empty-sub {
  font-size: 12px;
  opacity: 0.7;
}
.jump {
  position: sticky;
  bottom: 12px;
  align-self: flex-end;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid var(--border);
  background: var(--surface-2);
  color: var(--muted);
  cursor: pointer;
}
.jump:hover {
  color: var(--text);
}
.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.15s;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
