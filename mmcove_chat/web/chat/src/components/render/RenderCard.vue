<script setup lang="ts">
import { onErrorCaptured, ref } from 'vue'
import type { RenderCard as RenderCardData } from '@/types/chat'
import { resolveRenderComponent, componentLabel } from './registry'

const props = defineProps<{ card: RenderCardData; sessionId: string }>()
const emit = defineEmits<{ close: []; fold: [] }>()

const comp = resolveRenderComponent(props.card.component)
const crashed = ref(false)

// Vue3 无内置 ErrorBoundary:onErrorCaptured 捕获子组件异常,降级为错误卡(保留关闭)
onErrorCaptured(() => {
  crashed.value = true
  return false
})

function fmtTime(ts: number): string {
  const d = new Date(ts)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}
</script>

<template>
  <section class="rcard" :class="{ folded: card.folded }">
    <header class="rcard-head">
      <button class="fold-btn" type="button" :title="card.folded ? '展开' : '折叠'" @click="emit('fold')">
        <span class="arrow" :class="{ up: !card.folded }">▾</span>
      </button>
      <div class="head-main">
        <span class="name">{{ card.title || componentLabel(card.component) }}</span>
        <span v-if="card.reason" class="reason" :title="card.reason">{{ card.reason }}</span>
      </div>
      <span class="time">{{ fmtTime(card.ts) }}</span>
      <button class="close-btn" type="button" title="关闭" @click="emit('close')">✕</button>
    </header>
    <div v-show="!card.folded" class="rcard-body">
      <div v-if="crashed" class="crashed">组件渲染出错,请关闭后重试</div>
      <component :is="comp" v-else-if="comp" v-bind="card.props" />
      <div v-else class="unresolved">
        组件「{{ card.component }}」未注册(组件开发中)
      </div>
    </div>
  </section>
</template>

<style scoped>
.rcard {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  overflow: hidden;
}
.rcard-head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 8px 0 0;
  min-height: 44px;
}
.head-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.name {
  font-weight: 600;
  font-size: 13px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.reason {
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.time {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--muted);
}
.fold-btn,
.close-btn {
  flex: 0 0 32px;
  height: 32px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  background: none;
  color: var(--muted);
  cursor: pointer;
  border-radius: 6px;
}
.fold-btn:hover,
.close-btn:hover {
  background: var(--surface-2);
  color: var(--text);
}
.close-btn:hover {
  color: var(--danger);
}
.arrow {
  transition: transform 0.15s;
  display: inline-block;
}
.arrow.up {
  transform: rotate(180deg);
}
.rcard-body {
  border-top: 1px solid var(--border);
  padding: 12px;
  min-height: 56px;
}
.unresolved,
.crashed {
  color: var(--muted);
  font-size: 13px;
  padding: 8px 0;
}
.crashed {
  color: var(--danger);
}
</style>
