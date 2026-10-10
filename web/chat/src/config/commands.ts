/**
 * 斜杠命令与快捷入口(混合驱动):
 * - kind=card:前端直出渲染卡,不调 AI(零延迟、零 token);
 * - kind=prompt:话术模板,填入输入框由用户补充后走正常对话。
 */
export interface WorkbenchCommand {
  cmd: string
  desc: string
  kind: 'card' | 'prompt'
  /** card:要直出的组件名;prompt:填入输入框的话术模板(: 后待补) */
  payload: string
}

export const COMMANDS: WorkbenchCommand[] = [
  { cmd: '/usage', desc: '打开我的用量看板(不调用 AI)', kind: 'card', payload: 'usage-chart' },
  { cmd: '/kb', desc: '浏览知识库(不调用 AI)', kind: 'card', payload: 'kb-explorer' },
  { cmd: '/weather', desc: '查天气(对话模板)', kind: 'prompt', payload: '帮我查一下这个城市的天气:' },
  { cmd: '/order', desc: '查订单(对话模板)', kind: 'prompt', payload: '帮我查询订单:' },
  { cmd: '/image', desc: '生成图片(对话模板)', kind: 'prompt', payload: '帮我画一张:' },
]

/** 空会话快捷 chips(与斜杠命令同源) */
export const QUICK_CHIPS: WorkbenchCommand[] = [
  { cmd: '/weather', desc: '查天气', kind: 'prompt', payload: '帮我查一下天气,城市:北京' },
  { cmd: '/order', desc: '查订单', kind: 'prompt', payload: '帮我查询最近的订单' },
  { cmd: '/usage', desc: '我的用量', kind: 'card', payload: 'usage-chart' },
  { cmd: '/kb', desc: '知识库', kind: 'card', payload: 'kb-explorer' },
]
