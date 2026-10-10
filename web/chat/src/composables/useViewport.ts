/**
 * 视口断点(三档)与工作台布局状态(模块级单例,跨组件共享)。
 *
 * 断点与 CSS media query 双轨一致(常量同源,见 styles/global.scss 的 --awb-* 注释):
 * - ≥1024 三栏并排(左会话/中对话/右看板)
 * - 768–1023 两栏(中栏全宽 + 左右抽屉)
 * - <768 单栏(底部 tab:对话|看板 + 会话抽屉)
 */
import { ref, watch } from 'vue'
import { useMediaQuery } from '@vueuse/core'

/** 断点像素值(与组件内 media query 字符串保持同源) */
export const BREAKPOINT_TABLET = 768
export const BREAKPOINT_WIDE = 1024

const isWide = useMediaQuery(`(min-width: ${BREAKPOINT_WIDE}px)`)
const isTablet = useMediaQuery(
  `(min-width: ${BREAKPOINT_TABLET}px) and (max-width: ${BREAKPOINT_WIDE - 0.02}px)`,
)
const isMobile = useMediaQuery(`(max-width: ${BREAKPOINT_TABLET - 0.02}px)`)

const leftDrawerOpen = ref(false)
const rightDrawerOpen = ref(false)
const mobileTab = ref<'chat' | 'board'>('chat')

/** 桌面右栏(看板)折叠偏好,localStorage 持久化 */
const PANEL_FOLD_KEY = 'mmcove_panel_folded'
const panelFolded = ref(localStorage.getItem(PANEL_FOLD_KEY) === '1')
watch(panelFolded, (v) => localStorage.setItem(PANEL_FOLD_KEY, v ? '1' : '0'))

/** 看板有新卡(非三栏形态时 TopBar 徽标/移动端 tab 红点),打开看板后清除 */
const boardBadge = ref(false)

export function useViewport() {
  return {
    isWide, isTablet, isMobile,
    leftDrawerOpen, rightDrawerOpen, mobileTab, boardBadge,
    panelFolded,
  }
}
