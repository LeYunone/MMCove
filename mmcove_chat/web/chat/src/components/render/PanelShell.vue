<script setup lang="ts">
/**
 * 自取数面板卡通用壳:统一 loading 骨架 / error+重试 / 空态。
 * 用法:自取数组件(UsageChart/KbExplorer)内部包住自己的展示区。
 */
defineProps<{
  loading?: boolean
  error?: string | null
  empty?: string | null
}>()

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <div class="shell">
    <div v-if="loading" class="skeleton">
      <div class="sk-line w60"></div>
      <div class="sk-line w90"></div>
      <div class="sk-line w40"></div>
    </div>
    <div v-else-if="error" class="error-box">
      <span class="err-txt">⚠️ {{ error }}</span>
      <button class="retry" type="button" @click="emit('retry')">重试</button>
    </div>
    <div v-else-if="empty" class="empty-box">{{ empty }}</div>
    <slot v-else />
  </div>
</template>

<style scoped>
.shell {
  min-height: 72px;
}
.skeleton {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 0;
}
.sk-line {
  height: 14px;
  border-radius: 6px;
  background: linear-gradient(90deg, var(--surface-2) 25%, var(--border) 50%, var(--surface-2) 75%);
  background-size: 200% 100%;
  animation: shimmer 1.4s infinite;
}
.w40 { width: 40%; }
.w60 { width: 60%; }
.w90 { width: 90%; }
@keyframes shimmer {
  0% { background-position: 200% 0; }
  100% { background-position: -200% 0; }
}
.error-box {
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--danger);
  font-size: 13px;
}
.retry {
  border: 1px solid var(--border);
  background: none;
  color: var(--muted);
  border-radius: 6px;
  padding: 4px 12px;
  min-height: 30px;
  cursor: pointer;
}
.retry:hover {
  color: var(--text);
  border-color: var(--muted);
}
.empty-box {
  color: var(--muted);
  font-size: 13px;
  padding: 12px 0;
}
</style>
