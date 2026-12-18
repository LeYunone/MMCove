import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js'
import DOMPurify from 'dompurify'
import { ref, watch, type Ref } from 'vue'
import 'highlight.js/styles/github-dark.css'

const md: MarkdownIt = new MarkdownIt({
  html: false,
  linkify: true,
  typographer: true,
  breaks: true,
  highlight(str: string, lang: string): string {
    if (lang && hljs.getLanguage(lang)) {
      try {
        return `<pre class="hljs"><code>${hljs.highlight(str, { language: lang }).value}</code></pre>`
      } catch {
        /* fall through */
      }
    }
    return `<pre class="hljs"><code>${md.utils.escapeHtml(str)}</code></pre>`
  },
})

/** Markdown → 经 DOMPurify 清理的安全 HTML。 */
export function renderMarkdown(src: string): string {
  if (!src) return ''
  return DOMPurify.sanitize(md.render(src), { ADD_ATTR: ['target'] })
}

/**
 * 流式消息节流渲染:markdown 全量重渲(md.render + DOMPurify + hljs)是高频 delta 下
 * 的性能热点——流式期间按 intervalMs 节流,isFinal() 为真(轮结束)时立即终渲保证准确。
 * 须在组件 setup 内调用。
 */
export function useThrottledMarkdown(
  getSrc: () => string,
  isFinal: () => boolean,
  intervalMs = 80,
): Readonly<Ref<string>> {
  const html = ref('')
  const flush = () => {
    html.value = renderMarkdown(getSrc())
  }
  let timer: number | null = null
  let pending = false
  watch(
    getSrc,
    () => {
      if (isFinal()) {
        if (timer != null) {
          window.clearTimeout(timer)
          timer = null
        }
        pending = false
        flush()
        return
      }
      pending = true
      if (timer == null) {
        timer = window.setTimeout(() => {
          timer = null
          if (pending) {
            pending = false
            flush()
          }
        }, intervalMs)
      }
    },
    { immediate: true },
  )
  return html as Readonly<Ref<string>>
}
