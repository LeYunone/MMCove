/**
 * 卡片自取数与危险操作确认端点(user 级 JWT,经 http 信封解包)。
 * usage-summary / knowledge-bases 由 #7 的后端 ChatDataController 提供。
 */
import { request } from './http'

/** 危险操作确认执行:一次性令牌(后端 DangerActionStore,TTL 300s)。
 *  成功返回执行结果文本;410=令牌过期/已消费(业务错误抛 BusinessError)。 */
export function dangerConfirm(confirmationToken: string): Promise<string> {
  return request.post<string>('/ai/danger-confirm', { confirmationToken })
}
