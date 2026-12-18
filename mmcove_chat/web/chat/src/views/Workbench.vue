<script setup lang="ts">
import { onMounted } from 'vue'
import { useChatStore } from '@/stores/chat'
import SessionSidebar from '@/components/SessionSidebar.vue'
import ChatPanel from '@/components/ChatPanel.vue'
import RenderPanel from '@/components/render/RenderPanel.vue'
import TopBar from '@/components/layout/TopBar.vue'
import SideDrawer from '@/components/layout/SideDrawer.vue'
import MobileTabBar from '@/components/layout/MobileTabBar.vue'
import { useViewport } from '@/composables/useViewport'

const chat = useChatStore()
const { isWide, isMobile, mobileTab, panelFolded, leftDrawerOpen, rightDrawerOpen } = useViewport()

onMounted(() => chat.loadSessions())
</script>

<template>
  <div class="wb" :class="{ 'right-folded': isWide && panelFolded, narrow: !isWide, mobile: isMobile }">
    <div class="topbar-slot"><TopBar /></div>

    <template v-if="isWide">
      <SessionSidebar class="col-side" />
      <div class="col-main"><ChatPanel /></div>
      <div v-if="!panelFolded" class="col-board"><RenderPanel /></div>
    </template>
    <template v-else>
      <!-- <768:v-show 双栏切换(状态与滚动不丢);768-1023:仅对话,看板走右抽屉 -->
      <div v-show="!isMobile || mobileTab === 'chat'" class="col-main"><ChatPanel /></div>
      <div v-if="isMobile" v-show="mobileTab === 'board'" class="col-board"><RenderPanel /></div>
      <MobileTabBar v-if="isMobile" class="col-tabbar" />
      <SideDrawer v-model="leftDrawerOpen" side="left" title="会话" width="min(320px, 86vw)">
        <SessionSidebar drawer @close="leftDrawerOpen = false" />
      </SideDrawer>
      <SideDrawer v-if="!isMobile" v-model="rightDrawerOpen" side="right" title="响应式看板">
        <RenderPanel />
      </SideDrawer>
    </template>
  </div>
</template>

<style scoped>
.wb {
  height: 100%;
  display: grid;
  grid-template-rows: 52px 1fr;
  grid-template-columns: 264px minmax(400px, 1fr) minmax(380px, 40%);
}
.topbar-slot {
  grid-column: 1 / -1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.col-side {
  min-height: 0;
}
.col-main {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--border);
}
.col-board {
  min-height: 0;
  min-width: 0;
}
.col-tabbar {
  grid-column: 1 / -1;
}
.wb.right-folded {
  grid-template-columns: 264px 1fr 0;
}
.wb.right-folded .col-main {
  border-right: 0;
}
.wb.narrow {
  grid-template-columns: 1fr;
}
.wb.narrow .col-main {
  border-right: 0;
}
.wb.mobile {
  grid-template-rows: 52px 1fr auto;
}
</style>
