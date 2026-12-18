<script setup lang="ts">
import { computed } from 'vue'
import type { ThinkingTurn } from '@/types/chat'

const props = defineProps<{ turns: ThinkingTurn[] }>()

/** 折叠状态:流式默认展开,用户点过后尊重用户(done 后由父组件折叠) */
const expanded = defineModel<boolean>({ default: true })

const completedCount = computed(() => props.turns.filter((t) => t.status === 'COMPLETED').length)
</script>

<template>
  <div class="timeline" :class="{ folded: !expanded }">
    <button class="tl-head" type="button" @click="expanded = !expanded">
      <span class="dot" :class="{ run: completedCount < turns.length }"></span>
      <span class="title">思考过程</span>
      <span class="count">{{ completedCount }}/{{ turns.length }} 轮</span>
      <span class="arrow" :class="{ up: expanded }">▾</span>
    </button>
    <div v-show="expanded" class="tl-body">
      <div v-for="t in turns" :key="t.key" class="turn" :data-status="t.status">
        <div class="step thought">
          <span class="lab">想</span>
          <span class="txt">{{ t.thought || '…' }}</span>
        </div>
        <div v-if="t.action" class="step action">
          <span class="lab">做</span>
          <span class="txt">
            <code class="tool">{{ t.action.toolName }}</code>
            <code v-if="t.action.toolArgs" class="args">{{ t.action.toolArgs }}</code>
          </span>
        </div>
        <div v-if="t.observation" class="step obs">
          <span class="lab">看</span>
          <span class="txt">{{ t.observation }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.timeline {
  margin-bottom: 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: color-mix(in srgb, var(--surface) 60%, transparent);
  font-size: 12.5px;
}
.tl-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  background: none;
  color: var(--muted);
  cursor: pointer;
  user-select: none;
  min-height: 44px;
  box-sizing: border-box;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--muted);
}
.dot.run {
  background: var(--primary);
  animation: pulse 1.2s infinite ease-in-out;
}
@keyframes pulse {
  0%, 100% { opacity: 0.4; }
  50% { opacity: 1; }
}
.title {
  color: var(--text);
  font-weight: 600;
}
.count {
  margin-left: auto;
  font-family: var(--font-mono);
}
.arrow {
  transition: transform 0.15s;
}
.arrow.up {
  transform: rotate(180deg);
}
.tl-body {
  padding: 2px 10px 10px;
  max-height: 320px;
  overflow-y: auto;
}
.turn {
  padding: 6px 0;
  border-top: 1px dashed var(--border);
}
.turn:first-child {
  border-top: 0;
}
.step {
  display: flex;
  gap: 8px;
  align-items: baseline;
  padding: 2px 0;
  line-height: 1.5;
}
.lab {
  flex: 0 0 18px;
  height: 18px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;
  font-size: 11px;
  background: var(--surface-2);
  color: var(--muted);
}
.step.action .lab {
  background: var(--primary-weak);
  color: var(--primary);
}
.step.obs .lab {
  background: rgba(139, 92, 255, 0.14);
  color: #b18cff;
}
.txt {
  min-width: 0;
  word-break: break-word;
  color: var(--muted);
  white-space: pre-wrap;
}
.step.action .txt {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: baseline;
}
.tool {
  color: var(--primary);
  font-family: var(--font-mono);
  font-size: 12px;
}
.args {
  color: var(--muted);
  font-family: var(--font-mono);
  font-size: 11px;
  opacity: 0.8;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
