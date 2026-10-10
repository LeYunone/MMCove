<script setup lang="ts">
import type { WorkbenchCommand } from '@/config/commands'

/** 空会话快捷入口 chips:prompt 类直发对话,card 类前端直出 */
defineProps<{ commands: WorkbenchCommand[] }>()
const emit = defineEmits<{ pick: [cmd: WorkbenchCommand] }>()
</script>

<template>
  <div class="chips">
    <button
      v-for="c in commands"
      :key="c.cmd"
      class="chip"
      type="button"
      @click="emit('pick', c)"
    >
      {{ c.desc }}<span class="kind">{{ c.kind === 'card' ? '⚡' : '✦' }}</span>
    </button>
  </div>
</template>

<style scoped>
.chips {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  max-width: 480px;
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 38px;
  padding: 8px 16px;
  border-radius: 20px;
  border: 1px solid var(--border);
  background: var(--surface-2);
  color: var(--text);
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.15s, transform 0.15s;
}
.chip:hover {
  border-color: var(--primary);
  transform: translateY(-1px);
}
.kind {
  font-size: 11px;
  opacity: 0.7;
}
</style>
