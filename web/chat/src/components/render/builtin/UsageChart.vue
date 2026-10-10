<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import PanelShell from '../PanelShell.vue'
import { usageSummary, type DailyUsage, type UsageSummary } from '@/api/chatData'

/**
 * 用户用量看板(panel,自取数):KPI 行 + 近 7 日纯 SVG 柱状图。
 * 数据不流经 LLM——AI 只决定「渲染这张卡」,组件挂载后自己调 /api/chat-data。
 */
const loading = ref(true)
const error = ref<string | null>(null)
const summary = ref<UsageSummary | null>(null)

const daily = ref<DailyUsage[]>([])

async function load() {
  loading.value = true
  error.value = null
  try {
    const res = await usageSummary()
    summary.value = res
    daily.value = res.daily ?? []
  } catch (e: any) {
    error.value = e?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)

/* 近 7 日补零对齐(后端只返回有数据的天) */
const week = computed(() => {
  const map = new Map(daily.value.map((d) => [String(d.stat_date).slice(0, 10), d]))
  const out: Array<{ date: string; tokens: number; requests: number }> = []
  for (let i = 6; i >= 0; i--) {
    const dt = new Date(Date.now() - i * 86400_000)
    const key = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`
    const hit = map.get(key)
    out.push({ date: key, tokens: Number(hit?.tokens ?? 0), requests: Number(hit?.requests ?? 0) })
  }
  return out
})

const maxTokens = computed(() => Math.max(1, ...week.value.map((d) => d.tokens)))

function barHeight(tokens: number): number {
  return Math.max(3, Math.round((tokens / maxTokens.value) * 88))
}

function fmtNum(n: number | undefined): string {
  const v = Number(n ?? 0)
  if (v >= 1_000_000) return (v / 1_000_000).toFixed(1) + 'M'
  if (v >= 1_000) return (v / 1_000).toFixed(1) + 'k'
  return String(v)
}

function dayLabel(date: string): string {
  return date.slice(5).replace('-', '/')
}
</script>

<template>
  <PanelShell :loading="loading" :error="error" :empty="summary && !week.some((d) => d.tokens) ? '暂无用量数据,先去对话几轮吧' : null" @retry="load">
    <div v-if="summary" class="usage">
      <div class="kpis">
        <div class="kpi">
          <div class="kpi-v">{{ fmtNum(summary.today_tokens) }}</div>
          <div class="kpi-l">今日 tokens</div>
        </div>
        <div class="kpi">
          <div class="kpi-v">{{ fmtNum(summary.today_requests) }}</div>
          <div class="kpi-l">今日请求</div>
        </div>
        <div class="kpi">
          <div class="kpi-v">{{ fmtNum(summary.total_tokens) }}</div>
          <div class="kpi-l">累计 tokens</div>
        </div>
      </div>
      <svg class="chart" viewBox="0 0 320 120" preserveAspectRatio="none" role="img" aria-label="近7日用量">
        <!-- 网格线 -->
        <line v-for="y in [30, 60, 90]" :key="y" x1="0" :y1="y" x2="320" :y2="y" class="grid" />
        <!-- 柱 -->
        <g v-for="(d, i) in week" :key="d.date">
          <rect
            :x="i * 45 + 12"
            :y="100 - barHeight(d.tokens)"
            width="22"
            :height="barHeight(d.tokens)"
            rx="3"
            class="bar"
          ><title>{{ d.date }} · {{ d.tokens }} tokens / {{ d.requests }} 次</title></rect>
          <text :x="i * 45 + 23" y="114" class="lbl" text-anchor="middle">{{ dayLabel(d.date) }}</text>
        </g>
      </svg>
    </div>
  </PanelShell>
</template>

<style scoped>
.usage {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.kpis {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}
.kpi {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--surface-2);
}
.kpi-v {
  font-family: var(--font-mono);
  font-size: 17px;
  font-weight: 700;
  color: var(--primary);
}
.kpi-l {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
}
.chart {
  width: 100%;
  height: auto;
  display: block;
}
.grid {
  stroke: var(--border);
  stroke-width: 0.5;
  stroke-dasharray: 3 3;
}
.bar {
  fill: var(--primary);
  opacity: 0.75;
  transition: opacity 0.15s;
}
.bar:hover {
  opacity: 1;
}
.lbl {
  fill: var(--muted);
  font-size: 9px;
  font-family: var(--font-mono);
}
</style>
