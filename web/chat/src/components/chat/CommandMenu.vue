<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { COMMANDS as COMMANDS_ALL, type WorkbenchCommand } from '@/config/commands'

/** 斜杠命令浮层:前缀过滤 + ↑↓ 高亮 + Enter 选中 + Esc 关闭;触屏直接点条目 */
const props = defineProps<{ input: string }>()
const emit = defineEmits<{
  select: [cmd: WorkbenchCommand]
  close: []
}>()

const highlight = ref(0)

const items = computed(() => {
  const kw = props.input.trim().toLowerCase()
  if (!kw.startsWith('/')) return []
  return COMMANDS_ALL.filter((c) => c.cmd.startsWith(kw) || c.desc.toLowerCase().includes(kw.slice(1)))
})

// 输入变化后高亮复位并夹取
watch(items, () => {
  highlight.value = 0
})

function move(delta: number) {
  if (!items.value.length) return
  highlight.value = (highlight.value + delta + items.value.length) % items.value.length
}

function pick(item?: WorkbenchCommand) {
  const target = item ?? items.value[highlight.value]
  if (target) emit('select', target)
}

defineExpose({ items, move, pick })
</script>

<template>
  <div v-if="items.length" class="cmd-menu">
    <div
      v-for="(c, i) in items"
      :key="c.cmd"
      class="cmd-item"
      :class="{ hl: i === highlight, [c.kind]: true }"
      @mouseenter="highlight = i"
      @click="pick(c)"
    >
      <code class="cmd">{{ c.cmd }}</code>
      <span class="desc">{{ c.desc }}</span>
      <span class="kind" :class="c.kind">{{ c.kind === 'card' ? '直出' : '模板' }}</span>
    </div>
  </div>
</template>

<style scoped>
.cmd-menu {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + 8px);
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
  max-height: 240px;
  overflow-y: auto;
  z-index: 20;
  padding: 6px;
}
.cmd-item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 6px 10px;
  border-radius: 8px;
  cursor: pointer;
}
.cmd-item.hl {
  background: var(--surface-2);
}
.cmd {
  font-family: var(--font-mono);
  font-size: 13px;
  color: var(--primary);
  white-space: nowrap;
}
.desc {
  color: var(--muted);
  font-size: 12.5px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kind {
  font-size: 10.5px;
  padding: 1px 7px;
  border-radius: 8px;
  white-space: nowrap;
}
.kind.card {
  background: var(--primary-weak);
  color: var(--primary);
}
.kind.prompt {
  background: var(--surface-2);
  color: var(--muted);
}
</style>
