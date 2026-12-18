/**
 * ui_render props 宽松解析(与后端 UiRenderTools.normalizeProps 双端同规则兜底)。
 *
 * 后端已做三级修复,这里兜住仍漏网的形态:
 * ① 合法 JSON 字符串(主流);② Java Map.toString 文本({k=v, k2=v2},Spring AI 把对象
 * 形参绑到 String 时的退化形态);③ 全部失败返回 {}(不丢整张卡,仅丢 props)。
 */

/** 深度感知切分:忽略 {[( 括号内的分隔符 */
function splitTopLevel(s: string, sep: string): string[] {
  const parts: string[] = []
  let cur = ''
  let depth = 0
  for (const c of s) {
    if (c === '{' || c === '[' || c === '(') depth++
    else if (c === '}' || c === ']' || c === ')') depth = Math.max(0, depth - 1)
    if (c === sep && depth === 0) {
      parts.push(cur)
      cur = ''
      continue
    }
    cur += c
  }
  parts.push(cur)
  return parts
}

function parseLooseValue(v: string): unknown {
  const t = v.trim()
  if (!t) return ''
  // 内嵌合法 JSON 优先精确解析
  if (/^[[{]/.test(t)) {
    try {
      return JSON.parse(t)
    } catch {
      /* 落宽松递归 */
    }
  }
  if (t.startsWith('{') && t.endsWith('}')) return parseLooseObject(t.slice(1, -1))
  if (t.startsWith('[') && t.endsWith(']')) {
    return splitTopLevel(t.slice(1, -1), ',')
      .map((x) => x.trim())
      .filter(Boolean)
      .map(parseLooseValue)
  }
  if (t.startsWith('"') && t.endsWith('"') && t.length >= 2) return t.slice(1, -1)
  if (t === 'true') return true
  if (t === 'false') return false
  if (t === 'null') return null
  if (/^-?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(t)) return Number(t)
  return t
}

function parseLooseObject(inner: string): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const entry of splitTopLevel(inner, ',')) {
    const eq = entry.indexOf('=')
    if (eq <= 0) continue
    const key = entry.slice(0, eq).trim().replace(/^"|"$/g, '')
    if (key) out[key] = parseLooseValue(entry.slice(eq + 1))
  }
  return out
}

/** props(any 形态)→ 对象。永不抛错。 */
export function parseProps(props: unknown): Record<string, any> {
  if (props == null) return {}
  if (typeof props === 'object') return props as Record<string, any>
  const s = String(props).trim()
  if (!s || s === '{}') return {}
  try {
    const parsed = JSON.parse(s)
    return typeof parsed === 'object' && parsed !== null ? parsed : {}
  } catch {
    /* 落宽松修复 */
  }
  if (s.startsWith('{') && s.endsWith('}')) {
    try {
      return parseLooseObject(s.slice(1, -1))
    } catch {
      /* 兜底空对象 */
    }
  }
  return {}
}
