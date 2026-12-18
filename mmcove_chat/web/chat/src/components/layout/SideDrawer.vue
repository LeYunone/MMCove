<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'

/**
 * 通用抽屉壳:Teleport 到 body + 遮罩 + 左/右滑出。
 * Esc / 点遮罩关闭;适配移动端安全区(横屏左右 inset)。
 */
withDefaults(defineProps<{
  modelValue: boolean
  side?: 'left' | 'right'
  title?: string
  /** 抽屉宽度(CSS 宽度值) */
  width?: string
}>(), {
  side: 'left',
  width: 'min(420px, 92vw)',
})

const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

function close() {
  emit('update:modelValue', false)
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') close()
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <Teleport to="body">
    <Transition name="drawer">
      <div v-if="modelValue" class="drawer-root" :data-side="side">
        <div class="mask" @click="close"></div>
        <aside class="drawer" :style="{ width }">
          <header class="drawer-head">
            <span class="drawer-title">{{ title }}</span>
            <button class="drawer-close" type="button" title="关闭" @click="close">✕</button>
          </header>
          <div class="drawer-body">
            <slot />
          </div>
        </aside>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.drawer-root {
  position: fixed;
  inset: 0;
  z-index: 100;
}
.mask {
  position: absolute;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
}
.drawer {
  position: absolute;
  top: 0;
  bottom: 0;
  max-width: 92vw;
  display: flex;
  flex-direction: column;
  background: var(--surface);
  box-shadow: 0 0 40px rgba(0, 0, 0, 0.5);
}
.drawer-root[data-side='left'] .drawer {
  left: 0;
  border-right: 1px solid var(--border);
  padding-left: env(safe-area-inset-left, 0px);
}
.drawer-root[data-side='right'] .drawer {
  right: 0;
  border-left: 1px solid var(--border);
  padding-right: env(safe-area-inset-right, 0px);
}
.drawer-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border);
}
.drawer-title {
  font-weight: 700;
}
.drawer-close {
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--muted);
  cursor: pointer;
}
.drawer-close:hover {
  background: var(--surface-2);
  color: var(--text);
}
.drawer-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* 进出场:遮罩淡入 + 面板滑入 */
.drawer-enter-active,
.drawer-leave-active {
  transition: opacity 0.2s ease;
}
.drawer-enter-active .drawer,
.drawer-leave-active .drawer {
  transition: transform 0.22s ease;
}
.drawer-enter-from,
.drawer-leave-to {
  opacity: 0;
}
.drawer-root[data-side='left'] .drawer {
  --slide-from: translateX(-100%);
}
.drawer-root[data-side='right'] .drawer {
  --slide-from: translateX(100%);
}
.drawer-enter-from .drawer,
.drawer-leave-to .drawer {
  transform: var(--slide-from);
}
</style>
