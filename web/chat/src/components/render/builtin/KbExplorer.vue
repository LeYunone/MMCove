<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import PanelShell from '../PanelShell.vue'
import { knowledgeBases, type KbBrief } from '@/api/chatData'

/** 知识库浏览器(panel,自取数):搜索框 + 脱敏列表(name/description/docCount) */
const props = defineProps<{ keyword?: string }>()

const loading = ref(true)
const error = ref<string | null>(null)
const list = ref<KbBrief[]>([])
const keyword = ref(props.keyword ?? '')

async function load() {
  loading.value = true
  error.value = null
  try {
    list.value = (await knowledgeBases()) ?? []
  } catch (e: any) {
    error.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return list.value
  return list.value.filter(
    (kb) => kb.name?.toLowerCase().includes(kw) || kb.description?.toLowerCase().includes(kw),
  )
})
</script>

<template>
  <PanelShell :loading="loading" :error="error" :empty="!list.length ? '还没有知识库,去管理端创建一个吧' : null" @retry="load">
    <div class="kb">
      <el-input
        v-model="keyword"
        placeholder="搜索知识库…"
        clearable
        size="small"
        class="search"
      />
      <div v-if="list.length && !filtered.length" class="no-hit">没有匹配「{{ keyword }}」的知识库</div>
      <div v-for="kb in filtered" :key="kb.id" class="kb-item">
        <div class="kb-head">
          <span class="kb-name">{{ kb.name }}</span>
          <span class="kb-docs">{{ kb.docCount }} 篇文档</span>
        </div>
        <div v-if="kb.description" class="kb-desc">{{ kb.description }}</div>
      </div>
    </div>
  </PanelShell>
</template>

<style scoped>
.kb {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.search {
  max-width: 280px;
}
.no-hit {
  color: var(--muted);
  font-size: 13px;
  padding: 8px 0;
}
.kb-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 12px;
  background: var(--surface-2);
}
.kb-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.kb-name {
  font-weight: 600;
  font-size: 13.5px;
}
.kb-docs {
  margin-left: auto;
  font-size: 11.5px;
  color: var(--primary);
  font-family: var(--font-mono);
  white-space: nowrap;
}
.kb-desc {
  margin-top: 4px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.5;
}
</style>
