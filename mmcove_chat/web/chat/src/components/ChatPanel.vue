<script setup lang="ts">
import { computed, ref, nextTick, watch } from 'vue'
import { useChatStore } from '@/stores/chat'
import { useRenderStore } from '@/stores/render'
import { useViewport } from '@/composables/useViewport'
import { COMMANDS, QUICK_CHIPS, type WorkbenchCommand } from '@/config/commands'
import ChatMessage from './ChatMessage.vue'
import CommandMenu from './chat/CommandMenu.vue'
import QuickChips from './chat/QuickChips.vue'

const chat = useChatStore()
const render = useRenderStore()
const { isMobile, mobileTab } = useViewport()
const input = ref('')
const listEl = ref<HTMLElement>()
const inputEl = ref<{ focus?: () => void }>()
const cmdMenu = ref<InstanceType<typeof CommandMenu>>()

/** 会话恢复提示:restoring 显进度,failed 提示降级 */
const restoreHint = computed(() => {
  const st = chat.restoreState[chat.currentSessionId ?? '']
  if (st === 'restoring') return '正在恢复会话:思考链与渲染卡片重建中…'
  if (st === 'failed') return '会话事件恢复失败,仅显示消息正文'
  return ''
})

/** 菜单激活态本地判定(不依赖子组件 expose——ComputedRef 经模板 ref 不自动解包,曾致 Enter 永不选命令) */
const menuOpen = computed(() => {
  const v = input.value.trim()
  return !chat.streaming && v.startsWith('/') && COMMANDS.some((c) => c.cmd.startsWith(v))
})

async function send() {
  const text = input.value
  if (!text.trim() || chat.streaming) return
  input.value = ''
  await chat.send(text)
}

/** 斜杠命令/快捷入口选中:card=前端直出不调 AI;prompt=话术填入输入框 */
function onCommand(c: WorkbenchCommand, direct = false) {
  if (c.kind === 'card') {
    if (chat.currentSessionId) {
      render.pushLocal(chat.currentSessionId, c.payload, {})
      if (isMobile.value) mobileTab.value = 'board'
    }
    input.value = ''
  } else {
    if (direct) {
      chat.send(c.payload)
    } else {
      input.value = c.payload
      inputEl.value?.focus?.()
    }
  }
}

function onKeydown(e: KeyboardEvent) {
  if (menuOpen.value && cmdMenu.value) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      cmdMenu.value.move(1)
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      cmdMenu.value.move(-1)
      return
    }
    if (e.key === 'Enter') {
      e.preventDefault()
      cmdMenu.value.pick()
      return
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      input.value = ''
      return
    }
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    send()
  }
}

function scrollBottom() {
  nextTick(() => {
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
  })
}

watch(() => chat.currentMessages.length, scrollBottom)
watch(() => chat.currentMessages.at(-1)?.content, scrollBottom)

async function newChat() {
  await chat.newSession()
}
</script>

<template>
  <div class="panel">
    <div ref="listEl" class="msg-list">
      <div v-if="restoreHint" class="restore-hint">{{ restoreHint }}</div>
      <div v-if="!chat.currentMessages.length" class="empty">
        <div class="big">MMCove AI</div>
        <div class="sub">{{ chat.currentSessionId ? '开始输入你的问题' : '点击「新建对话」开始' }}</div>
        <QuickChips v-if="chat.currentSessionId" :commands="QUICK_CHIPS" @pick="(c) => onCommand(c, true)" />
        <el-button v-if="!chat.currentSessionId" type="primary" @click="newChat">新建对话</el-button>
      </div>
      <ChatMessage v-for="(m, i) in chat.currentMessages" :key="m.id || i" :msg="m" />
    </div>
    <div class="input-wrap">
      <CommandMenu ref="cmdMenu" :input="input" @select="(c) => onCommand(c)" />
      <div class="input-bar">
        <el-input
          ref="inputEl"
          v-model="input"
          type="textarea"
          :autosize="{ minRows: 1, maxRows: 6 }"
          resize="none"
          placeholder="输入消息,Enter 发送 / Shift+Enter 换行 / 输入 / 唤起命令"
          :disabled="!chat.currentSessionId"
          @keydown="onKeydown"
        />
        <el-button v-if="chat.streaming" type="danger" plain @click="chat.stop()">停止</el-button>
        <el-button
          v-else
          type="primary"
          :disabled="!input.trim() || !chat.currentSessionId"
          @click="send"
        >
          发送
        </el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}
.msg-list {
  flex: 1;
  overflow-y: auto;
  padding: 12px clamp(16px, 6vw, 64px);
}
.empty {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--muted);
}
.empty .big {
  font-size: 32px;
  font-weight: 800;
  background: linear-gradient(90deg, #6fb0ff, #b18cff);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.empty .sub {
  margin-bottom: 6px;
}
.restore-hint {
  margin: 6px auto;
  padding: 4px 14px;
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 12px;
  width: fit-content;
}
.input-wrap {
  position: relative;
  flex: 0 0 auto;
}
.input-bar {
  display: flex;
  gap: 10px;
  align-items: flex-end;
  padding: 12px clamp(16px, 6vw, 64px) calc(18px + env(safe-area-inset-bottom, 0px));
  border-top: 1px solid var(--border);
  background: var(--surface);
}
</style>
