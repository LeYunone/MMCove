<script setup lang="ts">
import { useViewport } from '@/composables/useViewport'

/** 移动端底部 tab(对话|看板):56px + 安全区,44px 触摸目标,v-show 保持两栏状态不丢 */
const { mobileTab, boardBadge } = useViewport()

function to(tab: 'chat' | 'board') {
  mobileTab.value = tab
  if (tab === 'board') boardBadge.value = false
}
</script>

<template>
  <nav class="tabbar">
    <button class="tab" type="button" :class="{ on: mobileTab === 'chat' }" @click="to('chat')">
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
      </svg>
      <span>对话</span>
    </button>
    <button class="tab badge-host" type="button" :class="{ on: mobileTab === 'board' }" @click="to('board')">
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
        <rect x="3" y="4" width="18" height="16" rx="2" /><line x1="15" y1="4" x2="15" y2="20" />
      </svg>
      <span>看板</span>
      <span v-if="boardBadge && mobileTab !== 'board'" class="badge"></span>
    </button>
  </nav>
</template>

<style scoped>
.tabbar {
  flex: 0 0 auto;
  display: flex;
  border-top: 1px solid var(--border);
  background: var(--surface);
  padding-bottom: env(safe-area-inset-bottom, 0px);
}
.tab {
  position: relative;
  flex: 1;
  min-height: 52px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  border: 0;
  background: none;
  color: var(--muted);
  font-size: 11px;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.tab.on {
  color: var(--primary);
}
.badge-host .badge {
  position: absolute;
  top: 8px;
  right: calc(50% - 20px);
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--danger);
}
</style>
