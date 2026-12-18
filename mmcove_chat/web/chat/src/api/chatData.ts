/**
 * 卡片自取数与危险操作确认端点(user 级 JWT,经 http 信封解包)。
 */
import { request } from './http'

/** 危险操作确认执行:一次性令牌(后端 DangerActionStore,TTL 300s)。
 *  成功返回执行结果文本;410=令牌过期/已消费(业务错误抛 BusinessError)。 */
export function dangerConfirm(confirmationToken: string): Promise<string> {
  return request.post<string>('/ai/danger-confirm', { confirmationToken })
}

/** 当前用户用量摘要(usage-chart 自取数):今日/累计 + 近 7 日序列(缺日不出行,前端补零) */
export interface DailyUsage {
  stat_date: string
  tokens: number
  requests: number
}
export interface UsageSummary {
  total_tokens: number
  total_requests: number
  today_tokens: number
  today_requests: number
  daily: DailyUsage[]
}
export function usageSummary(): Promise<UsageSummary> {
  return request.get<UsageSummary>('/chat-data/usage-summary')
}

/** 知识库脱敏列表(kb-explorer 自取数) */
export interface KbBrief {
  id: number
  name: string
  description?: string
  docCount: number
}
export function knowledgeBases(): Promise<KbBrief[]> {
  return request.get<KbBrief[]>('/chat-data/knowledge-bases')
}
