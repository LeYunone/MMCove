<script setup lang="ts">
import type { TaskPlan } from '@/types/chat'

defineProps<{ plan: TaskPlan }>()
</script>

<template>
  <div class="plan">
    <div class="plan-head">
      <span class="lab">任务计划</span>
      <span class="count">
        {{ plan.tasks.filter((t) => t.status === 'completed').length }}/{{ plan.tasks.length }}
      </span>
    </div>
    <div class="steps">
      <div
        v-for="t in plan.tasks"
        :key="t.index"
        class="step"
        :data-status="t.status ?? 'pending'"
      >
        <span class="mark"></span>
        <span class="idx">{{ t.index + 1 }}</span>
        <span class="name">{{ t.title }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.plan {
  margin-bottom: 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12.5px;
  background: color-mix(in srgb, var(--surface) 60%, transparent);
}
.plan-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.lab {
  font-weight: 600;
  color: var(--text);
}
.count {
  margin-left: auto;
  font-family: var(--font-mono);
  color: var(--muted);
}
.steps {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.step {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 3px 0;
  color: var(--muted);
}
.step .mark {
  flex: 0 0 8px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1.5px solid var(--border);
}
.step[data-status='pending'] .mark {
  background: none;
}
.step[data-status='completed'] .mark {
  background: var(--primary);
  border-color: var(--primary);
}
.step[data-status='failed'] .mark {
  background: var(--danger);
  border-color: var(--danger);
}
.step[data-status='completed'] .name {
  color: var(--text);
  text-decoration: line-through;
  text-decoration-color: var(--border);
}
.step[data-status='failed'] .name {
  color: var(--danger);
}
.idx {
  font-family: var(--font-mono);
  font-size: 11px;
  opacity: 0.7;
}
.name {
  min-width: 0;
  word-break: break-word;
}
</style>
