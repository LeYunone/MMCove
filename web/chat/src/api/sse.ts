/**
 * 通用 SSE over fetch 解析器。
 *
 * 不用原生 EventSource:本端 SSE 端点需带 JWT Authorization 头(EventSource 不支持自定义头)。
 * 兼容 \n\n / \r\n\r\n / \r\r 三种事件分隔;读尽后冲刷残留缓冲(修「最后一个事件丢失」);
 * Abort 视为正常收尾(onDone 静默,不报错——停止按钮语义);握手 401 走单飞续期重试一次。
 */
import type { SseEvent } from '@/types/chat'
import { ACCESS_KEY, tryRefreshToken } from './http'

export interface OpenSseHandlers {
  /** 每个解析出的 SSE 事件(id 行仅信封事件携带) */
  onEvent: (ev: SseEvent) => void
  /** 流正常读尽或被 abort;lastEventId 为流中最后见到的 id(游标,供 replay 增量) */
  onDone?: (lastEventId: string | undefined) => void
  /** 网络/HTTP/握手级错误(abort 不算) */
  onError?: (err: Error) => void
}

/** 事件分隔符:空行,容忍 CRLF/CR 形态 */
const SEP_RE = /\r\n\r\n|\n\n|\r\r/

/** 解析单个事件块为 SseEvent(剥离行尾 \r;多行 data 以 \n join;冒号后容忍一个空格) */
function parseBlock(raw: string): SseEvent | null {
  let event = 'message'
  let id: string | undefined
  const dataLines: string[] = []
  for (const rawLine of raw.split('\n')) {
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('event:')) event = line.slice(6).trimStart()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''))
    else if (line.startsWith('id:')) id = line.slice(3).trim()
  }
  if (dataLines.length === 0 && id === undefined) return null
  return { id, event, data: dataLines.join('\n') }
}

/** 握手失败(HTTP 层),携带状态码供 401 续期重试判定 */
export class HttpSseError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function doOpen(url: string, h: OpenSseHandlers, signal: AbortSignal | undefined): Promise<void> {
  const token = localStorage.getItem(ACCESS_KEY)
  const resp = await fetch(url, {
    headers: { Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    signal,
  })
  if (!resp.ok || !resp.body) {
    let msg = `HTTP ${resp.status}`
    try {
      const t = await resp.text()
      msg = JSON.parse(t)?.message || msg
    } catch {
      /* 非 JSON body,保留状态码信息 */
    }
    throw new HttpSseError(resp.status, msg)
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let lastEventId: string | undefined
  const dispatch = (block: string) => {
    const ev = parseBlock(block)
    if (!ev) return
    if (ev.id) lastEventId = ev.id
    h.onEvent(ev)
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    SEP_RE.lastIndex = 0
    let m: RegExpExecArray | null
    while ((m = SEP_RE.exec(buffer)) !== null) {
      dispatch(buffer.slice(0, m.index))
      buffer = buffer.slice(m.index + m[0].length)
      SEP_RE.lastIndex = 0
    }
  }
  // 读尽后冲刷:尾字节 + 无尾分隔符的残留块(replay 尾事件依赖此路径)
  buffer += decoder.decode()
  if (buffer.trim()) dispatch(buffer)

  h.onDone?.(lastEventId)
}

/** 打开 SSE 流。abort → onDone 静默收尾;握手 401 → 续期重试一次,再失败 → onError。 */
export async function openSse(url: string, h: OpenSseHandlers, signal?: AbortSignal): Promise<void> {
  try {
    try {
      await doOpen(url, h, signal)
    } catch (e) {
      // 仅握手段(尚未进入流读取)可重试:401 续期后重发一次
      if (e instanceof HttpSseError && e.status === 401) {
        const token = await tryRefreshToken()
        if (token) {
          await doOpen(url, h, signal)
          return
        }
        throw new Error('登录已过期,请重新登录')
      }
      throw e
    }
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') {
      h.onDone?.(undefined)
      return
    }
    const err = e instanceof Error ? e : new Error(String(e))
    h.onError?.(err)
  }
}
