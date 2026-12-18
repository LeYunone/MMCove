/**
 * Agentic UI 组件注册表:AI 与前端的唯一渲染契约。
 *
 * 同一份元数据双向使用:
 * - 喂 LLM:后端 SystemPromptBuilder.UI_RENDER_COMPONENTS 与此表人工同步
 *   (AI 据此决定何时调 renderUi、props 怎么填);
 * - 喂前端:resolveRenderComponent 按 name 解析异步组件(InlineCard/RenderCard mount)。
 * 新增组件:此处注册 + 后端清单同步追加,两端缺一不可。
 */
import { defineAsyncComponent, type Component } from 'vue'
import type { UiMode, UiTarget } from '@/types/chat'

export interface RenderComponentMeta {
  name: string
  component: () => Promise<Component>
  /** 喂后端组件清单的描述(与 SystemPromptBuilder 同步) */
  desc: string
  propsSchema: Record<string, { type: 'string' | 'number' | 'boolean'; required?: boolean; desc?: string }>
  target?: UiTarget
  defaultMode?: UiMode
}

/** 已注册组件表(与后端 SystemPromptBuilder.UI_RENDER_COMPONENTS 人工同步) */
export const RENDER_COMPONENTS: Record<string, RenderComponentMeta> = {
  'weather-card': {
    name: 'weather-card',
    component: () => import('./builtin/WeatherCard.vue'),
    desc: '天气信息卡,消息内嵌展示。props 由 queryWeather 结果填入',
    propsSchema: {
      city: { type: 'string', required: true, desc: '城市名' },
      weather: { type: 'string', desc: '天气状况' },
      tempLow: { type: 'number', desc: '最低温' },
      tempHigh: { type: 'number', desc: '最高温' },
      humidity: { type: 'number', desc: '湿度%' },
      wind: { type: 'string', desc: '风向' },
      windLevel: { type: 'number', desc: '风力级数' },
    },
    target: 'inline',
  },
  'order-card': {
    name: 'order-card',
    component: () => import('./builtin/OrderCard.vue'),
    desc: '订单信息卡,单订单小卡/多订单表格。props 由 queryOrder 结果填入',
    propsSchema: {
      orderId: { type: 'string', desc: '单订单:订单号' },
      status: { type: 'string', desc: '单订单:状态' },
      amount: { type: 'string', desc: '单订单:金额' },
      item: { type: 'string', desc: '单订单:商品' },
      address: { type: 'string', desc: '单订单:地址' },
      updatedAt: { type: 'string', desc: '单订单:更新时间' },
      orders: { type: 'string', desc: '多订单:上述字段的对象数组' },
    },
  },
  'inventory-card': {
    name: 'inventory-card',
    component: () => import('./builtin/InventoryCard.vue'),
    desc: '库存表格,低库存红色高亮。props 由 queryInventory 结果填入',
    propsSchema: {
      product: { type: 'string', desc: '单商品:名称' },
      stock: { type: 'number', desc: '单商品:库存数' },
      warehouse: { type: 'string', desc: '单商品:仓库' },
      items: { type: 'string', desc: '多商品:上述字段的对象数组' },
      warnLevel: { type: 'number', desc: '低库存阈值(默认80)' },
    },
  },
  'usage-chart': {
    name: 'usage-chart',
    component: () => import('./builtin/UsageChart.vue'),
    desc: '用户用量看板(KPI+近7日柱状图)。组件自取数,props 留空 {}',
    propsSchema: {},
  },
  'kb-explorer': {
    name: 'kb-explorer',
    component: () => import('./builtin/KbExplorer.vue'),
    desc: '知识库浏览器(搜索+列表)。组件自取数,props 可选 {keyword}',
    propsSchema: {
      keyword: { type: 'string', desc: '初始搜索关键词' },
    },
  },
  'vibe-run-card': {
    name: 'vibe-run-card',
    component: () => import('./builtin/VibeRunCard.vue'),
    desc: 'AI 编程流水线任务卡(阶段地图+进度+复制执行提示词)。由 composeVibe/reportVibeStage 自动产生,不要手工调 renderUi 渲染',
    propsSchema: {
      runId: { type: 'number', desc: '执行实例 ID' },
      runCode: { type: 'string', desc: '实例短码' },
      pipelineName: { type: 'string', desc: '流水线名' },
      stages: { type: 'string', desc: '阶段数组[{stageCode,name}]' },
      prompt: { type: 'string', desc: '完整执行提示词' },
      completedStages: { type: 'number', desc: '已完成阶段数' },
      totalStages: { type: 'number', desc: '总阶段数' },
      runCompleted: { type: 'boolean', desc: '是否全部完成' },
    },
    target: 'inline',
    defaultMode: 'replace',
  },
}

const resolved = new Map<string, Component>()

/** name → 异步组件(带缓存);未注册返回 undefined,由卡壳降级「组件开发中」 */
export function resolveRenderComponent(name: string): Component | undefined {
  if (resolved.has(name)) return resolved.get(name)
  const meta = RENDER_COMPONENTS[name]
  if (!meta) return undefined
  const comp = defineAsyncComponent(meta.component)
  resolved.set(name, comp)
  return comp
}

/** 组件名 → 展示标题(卡壳头部用;未注册时给默认) */
export function componentLabel(name: string): string {
  const meta = RENDER_COMPONENTS[name]
  if (meta) return meta.desc.split(/[。;(]/)[0]?.trim() || name
  return name
}

/** 拼组件清单文本(与后端 SystemPromptBuilder 人工对照校验用,dev 排查便利) */
export function buildRenderComponentCatalog(): string {
  return Object.values(RENDER_COMPONENTS)
    .map((m) => {
      const props = Object.entries(m.propsSchema)
        .map(([k, v]) => `${k}:${v.type}${v.required ? '(必填)' : ''}`)
        .join(', ')
      return `- ${m.name}: ${m.desc} | 参数: ${props || '无'}`
    })
    .join('\n')
}
