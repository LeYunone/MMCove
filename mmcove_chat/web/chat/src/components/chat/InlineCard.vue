<script setup lang="ts">
import { onErrorCaptured, ref } from 'vue'
import type { InlineCardBlock } from '@/types/chat'
import { resolveRenderComponent, componentLabel } from '../render/registry'

const props = defineProps<{ block: InlineCardBlock }>()

const comp = resolveRenderComponent(props.block.component)
const crashed = ref(false)

onErrorCaptured(() => {
  crashed.value = true
  return false
})
</script>

<template>
  <div class="inline-card">
    <div v-if="block.title" class="ic-title">{{ block.title }}</div>
    <div v-if="crashed" class="ic-fallback">组件渲染出错</div>
    <component :is="comp" v-else-if="comp" v-bind="block.props" />
    <div v-else class="ic-fallback">组件「{{ block.component }}」未注册({{ componentLabel(block.component) }})</div>
  </div>
</template>

<style scoped>
.inline-card {
  margin-top: 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 10px 12px;
  max-width: 100%;
}
.ic-title {
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 6px;
}
.ic-fallback {
  color: var(--muted);
  font-size: 12.5px;
}
</style>
