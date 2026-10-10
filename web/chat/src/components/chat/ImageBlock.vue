<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ImageBlock as ImageBlockData } from '@/types/chat'

/** image 事件渲染块:相对 url 补 /flux-images 静态前缀,点击全屏预览 */
const props = defineProps<{ block: ImageBlockData }>()

const src = computed(() => {
  const u = props.block.url || ''
  if (!u) return ''
  if (/^(https?:)?\/\//.test(u) || u.startsWith('data:')) return u
  return `/flux-images/${u.replace(/^\/+/, '')}`
})

const zoom = ref(false)
</script>

<template>
  <figure v-if="src" class="img-block" :class="{ fail: block.success === false }">
    <img :src="src" :alt="block.prompt || 'AI 生成图片'" loading="lazy" @click="zoom = true" />
    <figcaption v-if="block.prompt || block.size || block.model" class="meta">
      <span v-if="block.prompt" class="prompt">{{ block.prompt }}</span>
      <span v-if="block.size || block.model" class="tags">
        <code v-if="block.size">{{ block.size }}</code>
        <code v-if="block.model">{{ block.model }}</code>
      </span>
    </figcaption>
    <Teleport to="body">
      <div v-if="zoom" class="lightbox" @click="zoom = false">
        <img :src="src" :alt="block.prompt || ''" />
      </div>
    </Teleport>
  </figure>
</template>

<style scoped>
.img-block {
  margin: 10px 0 0;
}
.img-block img {
  max-width: 100%;
  border-radius: 10px;
  border: 1px solid var(--border);
  cursor: zoom-in;
  display: block;
}
.meta {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 6px;
  flex-wrap: wrap;
}
.prompt {
  color: var(--muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.tags {
  display: inline-flex;
  gap: 6px;
  margin-left: auto;
}
.tags code {
  font-size: 11px;
  color: var(--muted);
  background: var(--surface-2);
  border-radius: 4px;
  padding: 1px 6px;
}
.lightbox {
  position: fixed;
  inset: 0;
  z-index: 200;
  background: rgba(0, 0, 0, 0.82);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: zoom-out;
  padding: 24px;
}
.lightbox img {
  max-width: 100%;
  max-height: 100%;
  border-radius: 8px;
}
</style>
