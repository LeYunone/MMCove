<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { GuideAction } from '@/types/chat'
import { dangerConfirm } from '@/api/chatData'

/**
 * 正文下方操作按钮组:
 * - danger:危险操作二次确认(红按钮+剩余秒数,点击弹确认框→POST /danger-confirm,不经 AI)
 * - light:轻量操作(预留,点击 emit)
 */
const props = defineProps<{ actions: GuideAction[] }>()
const emit = defineEmits<{ action: [a: GuideAction] }>()

const busy = ref(false)
const nowTs = ref(Date.now())
let timer: number | null = null

// 倒计时刷新(有未消费的 danger 按钮时才走)
const hasPendingDanger = computed(() =>
  props.actions.some((a) => a.kind === 'danger' && !a.consumed && a.expiresAt),
)
if (typeof window !== 'undefined') {
  // 组件创建时先对齐一次,挂载后按需启动秒级刷新
  const start = () => {
    if (timer == null && hasPendingDanger.value) timer = window.setInterval(() => {
      nowTs.value = Date.now()
    }, 1000)
  }
  start()
  onBeforeUnmount(() => {
    if (timer != null) window.clearInterval(timer)
  })
}

function remainSec(a: GuideAction): number | undefined {
  if (!a.expiresAt) return undefined
  return Math.max(0, Math.floor((a.expiresAt - nowTs.value) / 1000))
}

function expired(a: GuideAction): boolean {
  const s = remainSec(a)
  return s !== undefined && s <= 0
}

async function onDanger(a: GuideAction) {
  if (busy.value || a.consumed || expired(a) || !a.confirmationToken) return
  try {
    await ElMessageBox.confirm(
      a.summary || '该操作不可撤销,确认执行?',
      '危险操作确认',
      { type: 'warning', confirmButtonText: '确认执行', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const result: any = await dangerConfirm(a.confirmationToken)
    a.consumed = true
    const text = typeof result === 'string' ? result : result?.message || result?.result
    ElMessage.success(String(text || '操作已执行'))
  } catch (e: any) {
    // 410=令牌过期(BusinessError.code),其余为执行失败
    ElMessage.error(e?.message || '执行失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="guide-actions">
    <template v-for="a in actions" :key="a.id">
      <button
        v-if="a.kind === 'danger'"
        class="ga danger"
        type="button"
        :disabled="a.consumed || expired(a) || busy"
        :title="a.summary"
        @click="onDanger(a)"
      >
        <template v-if="a.consumed">✓ 已执行</template>
        <template v-else-if="expired(a)">已过期,请重新发起</template>
        <template v-else>
          ⚠ {{ a.label }}
          <span v-if="remainSec(a) !== undefined" class="cd">{{ remainSec(a) }}s</span>
        </template>
      </button>
      <button v-else class="ga light" type="button" @click="emit('action', a)">{{ a.label }}</button>
    </template>
  </div>
</template>

<style scoped>
.guide-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}
.ga {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  font-size: 13px;
  cursor: pointer;
}
.ga.danger {
  border-color: var(--danger);
  color: var(--danger);
}
.ga.danger:hover:not(:disabled) {
  background: rgba(239, 68, 68, 0.12);
}
.ga.light:hover:not(:disabled) {
  border-color: var(--primary);
  color: var(--primary);
}
.ga:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.cd {
  font-family: var(--font-mono);
  font-size: 11px;
  opacity: 0.8;
}
</style>
