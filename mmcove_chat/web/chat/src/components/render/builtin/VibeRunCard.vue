<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'

/**
 * vibe 流水线任务卡(inline 契约组件):
 * 阶段地图 + 进度条 + 完整提示词(可折叠/复制)+ 最近阶段状态。
 * 由 VibeTools 的 composeVibe/reportVibeStage 经 ui_render(replace+group=vibe_{runId})驱动原地推进。
 */
interface VibeStage {
  stageCode: string
  name: string
}

const props = defineProps<{
  runId?: number | string
  runCode?: string
  pipelineName?: string
  stageCount?: number
  stages?: VibeStage[]
  intentType?: string
  degraded?: boolean
  prompt?: string
  completedStages?: number
  totalStages?: number
  runCompleted?: boolean
  artifactWarning?: string
  lastStage?: { stageCode?: string; status?: string; summary?: string }
}>()

const showPrompt = ref(false)
const copied = ref(false)

const done = computed(() => Number(props.completedStages ?? 0))
const total = computed(() => Number(props.totalStages ?? props.stageCount ?? 0))
const percent = computed(() => (total.value > 0 ? Math.round((done.value / total.value) * 100) : 0))

/** 阶段点亮:按 lastStage 定位最近完成位(精确阶段状态在服务端,卡片只做进度可视化) */
const activeIndex = computed(() => {
  const code = props.lastStage?.stageCode
  if (!code || !props.stages?.length) return -1
  return props.stages.findIndex((s) => s.stageCode === code)
})

async function copyPrompt() {
  const text = props.prompt ?? ''
  if (!text) return
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      // 非安全上下文(http)兜底
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    copied.value = true
    ElMessage.success('提示词已复制,粘贴到 IDE 的编码 Agent 即可执行')
    setTimeout(() => (copied.value = false), 2500)
  } catch {
    ElMessage.error('复制失败,请展开提示词手动复制')
    showPrompt.value = true
  }
}
</script>

<template>
  <div class="vibe">
    <div class="v-head">
      <span class="v-pipeline">{{ pipelineName || 'AI 编程流水线' }}</span>
      <span v-if="runCode" class="v-code">{{ runCode }}</span>
      <span class="v-state" :class="{ ok: runCompleted }">
        {{ runCompleted ? '✓ 已完成' : `${done}/${total} 阶段` }}
      </span>
    </div>

    <div class="v-bar">
      <div class="v-bar-fill" :class="{ done: runCompleted }" :style="{ width: percent + '%' }"></div>
    </div>

    <!-- 阶段地图 -->
    <div v-if="stages?.length" class="v-stages">
      <div
        v-for="(s, i) in stages"
        :key="s.stageCode"
        class="v-stage"
        :data-state="i < done ? 'done' : i === activeIndex ? 'active' : 'todo'"
      >
        <span class="v-dot"></span>
        <span class="v-name">{{ s.name }}</span>
        <code class="v-code-s">{{ s.stageCode }}</code>
      </div>
    </div>

    <div v-if="lastStage?.summary" class="v-last">
      <span class="v-last-tag" :data-s="lastStage.status">{{ lastStage.status }}</span>
      <span class="v-last-txt">{{ lastStage.summary }}</span>
    </div>
    <div v-if="artifactWarning" class="v-warn">⚠ {{ artifactWarning }}</div>

    <div class="v-actions">
      <button class="v-btn primary" type="button" :disabled="!prompt" @click="copyPrompt">
        {{ copied ? '✓ 已复制' : '复制执行提示词' }}
      </button>
      <button class="v-btn" type="button" @click="showPrompt = !showPrompt">
        {{ showPrompt ? '收起提示词' : '查看提示词' }}
      </button>
    </div>

    <pre v-if="showPrompt && prompt" class="v-prompt">{{ prompt }}</pre>

    <div v-if="degraded" class="v-degraded">知识锚点降级(检索超时或无知识库),提示词仅含任务与阶段指令</div>
  </div>
</template>

<style scoped>
.vibe {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.v-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.v-pipeline {
  font-weight: 700;
  font-size: 14px;
}
.v-code {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--muted);
}
.v-state {
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--primary);
}
.v-state.ok {
  color: #34d399;
}
.v-bar {
  height: 6px;
  border-radius: 3px;
  background: var(--surface-2);
  overflow: hidden;
}
.v-bar-fill {
  height: 100%;
  border-radius: 3px;
  background: linear-gradient(90deg, #4f8cff, #8b5cff);
  transition: width 0.3s ease;
}
.v-bar-fill.done {
  background: #34d399;
}
.v-stages {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.v-stage {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--muted);
}
.v-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1.5px solid var(--border);
}
.v-stage[data-state='done'] .v-dot {
  background: var(--primary);
  border-color: var(--primary);
}
.v-stage[data-state='done'] .v-name {
  color: var(--text);
}
.v-stage[data-state='active'] .v-dot {
  border-color: var(--primary);
  animation: pulse 1.2s infinite ease-in-out;
}
@keyframes pulse {
  0%, 100% { opacity: 0.4; }
  50% { opacity: 1; }
}
.v-code-s {
  font-family: var(--font-mono);
  font-size: 10px;
  opacity: 0.55;
}
.v-last {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12.5px;
}
.v-last-tag {
  flex: 0 0 auto;
  font-size: 10.5px;
  padding: 1px 7px;
  border-radius: 8px;
  background: var(--surface-2);
  color: var(--muted);
  font-family: var(--font-mono);
}
.v-last-tag[data-s='completed'] {
  background: var(--primary-weak);
  color: var(--primary);
}
.v-last-tag[data-s='failed'] {
  background: rgba(239, 68, 68, 0.12);
  color: var(--danger);
}
.v-last-txt {
  color: var(--muted);
  min-width: 0;
}
.v-warn {
  font-size: 12px;
  color: #f59e0b;
}
.v-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.v-btn {
  min-height: 34px;
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: none;
  color: var(--text);
  font-size: 12.5px;
  cursor: pointer;
}
.v-btn:hover:not(:disabled) {
  border-color: var(--muted);
}
.v-btn.primary {
  background: linear-gradient(90deg, #4f8cff, #8b5cff);
  border: 0;
  color: #fff;
  font-weight: 600;
}
.v-btn.primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.v-prompt {
  max-height: 320px;
  overflow-y: auto;
  margin: 0;
  padding: 12px;
  border-radius: 8px;
  border: 1px dashed var(--border);
  background: #0b0e14;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--font-mono);
}
.v-degraded {
  font-size: 11.5px;
  color: var(--muted);
}
</style>
