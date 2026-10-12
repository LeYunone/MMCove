<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useViewport } from '@/composables/useViewport'

const auth = useAuthStore()
const router = useRouter()
const { isWide, isTablet, leftDrawerOpen, rightDrawerOpen, panelFolded, boardBadge } = useViewport()

async function logout() {
  await auth.logout()
  router.push('/login')
}
</script>

<template>
  <header class="topbar">
    <div class="left">
      <!-- 非三栏形态:左抽屉(会话)开关 -->
      <button
        v-if="!isWide"
        class="icon-btn"
        type="button"
        title="会话列表"
        @click="leftDrawerOpen = true"
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <line x1="3" y1="6" x2="21" y2="6" /><line x1="3" y1="12" x2="21" y2="12" />
          <line x1="3" y1="18" x2="21" y2="18" />
        </svg>
      </button>
      <span class="title">MMCove AI</span>
    </div>
    <div class="right">
      <!-- 三栏形态:右栏(看板)折叠开关 -->
      <button
        v-if="isWide"
        class="icon-btn"
        :class="{ active: !panelFolded }"
        type="button"
        title="响应式看板"
        @click="panelFolded = !panelFolded"
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="3" y="4" width="18" height="16" rx="2" /><line x1="15" y1="4" x2="15" y2="20" />
        </svg>
      </button>
      <!-- 平板形态:右抽屉(看板)开关,带新卡徽标(手机走底部 tab,不显示此按钮) -->
      <button
        v-else-if="isTablet"
        class="icon-btn badge-host"
        type="button"
        title="响应式看板"
        @click="rightDrawerOpen = true; boardBadge = false"
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="3" y="4" width="18" height="16" rx="2" /><line x1="15" y1="4" x2="15" y2="20" />
        </svg>
        <span v-if="boardBadge" class="badge"></span>
      </button>
      <el-dropdown>
        <span class="user">{{ auth.user?.username }} <small>▾</small></span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item @click="logout">退出登录</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>

<style scoped>
.topbar {
  height: 52px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 12px 0 16px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
}
.left,
.right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.title {
  font-weight: 700;
  letter-spacing: 0.5px;
}
.icon-btn {
  position: relative;
  width: 36px;
  height: 36px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--muted);
  cursor: pointer;
}
.icon-btn:hover,
.icon-btn.active {
  background: var(--surface-2);
  color: var(--text);
}
.icon-btn.active {
  color: var(--primary);
}
.badge {
  position: absolute;
  top: 7px;
  right: 7px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--danger);
}
.user {
  cursor: pointer;
  color: var(--muted);
  display: inline-flex;
  align-items: center;
  min-height: 36px;
  padding: 0 6px;
}
</style>
