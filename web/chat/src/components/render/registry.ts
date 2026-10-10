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

/** 已注册组件表(#4 起逐个填充) */
export const RENDER_COMPONENTS: Record<string, RenderComponentMeta> = {
  // 'weather-card': { name: 'weather-card', component: () => import('./builtin/WeatherCard.vue'), ... }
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
