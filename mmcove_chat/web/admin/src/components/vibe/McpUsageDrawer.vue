<template>
  <el-drawer :model-value="modelValue" title="MMCove-vibe MCP 使用文档" size="620px" @update:model-value="emit('update:modelValue', $event)">
    <div class="doc-body">
      <el-alert type="info" :closable="false" show-icon>
        <p>把 MMCove-vibe 接入你的 AI 编程工具(Claude Code / Cursor 等),AI 干活就会按本产品线的流水线规范走:先分析、再实现、互审、测试、过门禁,每一步进度和产物都回传服务端,上下文被压缩也能恢复。</p>
      </el-alert>

      <div class="sec-title">① 申请 API Token</div>
      <p>MCP 鉴权用 API Token(<code>sk-</code> 开头)。在管理后台「Token 管理」页创建,建议创建时就绑定本产品线。</p>

      <div class="sec-title">② 配置 MCP 客户端</div>
      <p>服务地址(按当前管理后台地址推断,若后台与后端服务不同源,请替换为后端直连地址,如 <code>http://&lt;your-host&gt;:8808/sse</code>):</p>
      <div class="code-block">
        <pre>{{ sseUrl }}</pre>
        <el-button size="small" text type="primary" class="copy-btn" @click="copy(sseUrl)">复制</el-button>
      </div>
      <p>以下配置中的 <code>X-Product-Line</code> 已自动填好当前产品线「<b>{{ line?.name }}</b>」,复制即可用。</p>

      <div class="sub-title">Claude Code — 命令行添加</div>
      <div class="code-block">
        <pre>{{ claudeCliCmd }}</pre>
        <el-button size="small" text type="primary" class="copy-btn" @click="copy(claudeCliCmd)">复制</el-button>
      </div>

      <div class="sub-title">Claude Code — 项目 .mcp.json</div>
      <div class="code-block">
        <pre>{{ claudeJsonConfig }}</pre>
        <el-button size="small" text type="primary" class="copy-btn" @click="copy(claudeJsonConfig)">复制</el-button>
      </div>

      <div class="sub-title">Cursor — Settings → MCP → Add Server</div>
      <div class="code-block">
        <pre>{{ cursorJsonConfig }}</pre>
        <el-button size="small" text type="primary" class="copy-btn" @click="copy(cursorJsonConfig)">复制</el-button>
      </div>
      <p class="tip-line">把 <code>sk-你的token</code> 换成第一步申请的真实 Token;产品线名填错会在连接时被拒绝并提示原因。</p>

      <div class="sec-title">③ 开始使用</div>
      <p>配置完成后,直接对 AI 派活即可,AI 会自动调用 <code>composeVibePrompt</code> 生成执行提示词并按阶段推进:</p>
      <div class="quote-block">"修复用户登录后偶发 401 的 bug,报错日志在 logs/auth.log"</div>
      <div class="quote-block">"给订单列表加一个按金额区间筛选的功能"</div>
      <p>任务执行过程可在本页「任务执行记录」中逐工序查看。</p>

      <div class="sec-title">工具速查</div>
      <el-table :data="tools" border size="small">
        <el-table-column label="工具" prop="name" width="170" />
        <el-table-column label="作用" prop="desc" />
      </el-table>

      <div class="sec-title">常见问题</div>
      <el-collapse>
        <el-collapse-item title="连接被拒,提示产品线不存在/有歧义?" name="1">
          <p>检查 <code>X-Product-Line</code> 是否为本产品线的准确名称或编码(本产品线:「{{ line?.name }}」/ <code>{{ line?.code }}</code>)。</p>
        </el-collapse-item>
        <el-collapse-item title="AI 干到一半上下文被压缩,任务断了吗?" name="2">
          <p>没有。进度和产物都在服务端,AI 会通过 <code>getRunContext</code> / <code>getRunArtifact</code> 从断点恢复,无需人工干预。</p>
        </el-collapse-item>
        <el-collapse-item title="任务确认无法继续/不想做了?" name="3">
          <p>让 AI 调用 <code>abortRun</code> 中止任务实例;已完成的任务无需中止。</p>
        </el-collapse-item>
      </el-collapse>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed } from 'vue'
import { ElMessage } from 'element-plus'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  line: { type: Object, default: null }
})
const emit = defineEmits(['update:modelValue'])

const sseUrl = computed(() => `${window.location.origin}/sse`)
const lineName = computed(() => props.line?.name || '你的产品线名称')

const claudeCliCmd = computed(() =>
`claude mcp add --transport sse mmcove-vibe ${sseUrl.value} \\
  --header "Authorization: Bearer sk-你的token" \\
  --header "X-Product-Line: ${lineName.value}"`)

const claudeJsonConfig = computed(() =>
JSON.stringify({
  mcpServers: {
    'mmcove-vibe': {
      type: 'sse',
      url: sseUrl.value,
      headers: {
        Authorization: 'Bearer sk-你的token',
        'X-Product-Line': lineName.value
      }
    }
  }
}, null, 2))

const cursorJsonConfig = computed(() =>
JSON.stringify({
  mcpServers: {
    'mmcove-vibe': {
      url: sseUrl.value,
      headers: {
        Authorization: 'Bearer sk-你的token',
        'X-Product-Line': lineName.value
      }
    }
  }
}, null, 2))

// 与后端 McpVibeTools 暴露的 6 个工具保持一致
const tools = [
  { name: 'composeVibePrompt', desc: '生成编码任务执行提示词并创建任务实例(意图分类→选流水线→知识锚点→组装提示词)' },
  { name: 'reportStage', desc: '每阶段开始/完成时上报进度,挂存阶段产物(分析报告/方案/评审清单等)' },
  { name: 'getRunContext', desc: '上下文被压缩或任务中断后,恢复原始执行指令与当前进度,从断点继续' },
  { name: 'getRunArtifact', desc: '取回某阶段产物的全文(服务端存档,恢复场景的权威来源)' },
  { name: 'abortRun', desc: '中止一个任务实例(任务无法继续/用户放弃时的终态出口)' },
  { name: 'getPipelineStage', desc: '查看有哪些流水线、某流水线每阶段的门禁与产物要求' }
]

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制到剪贴板')
  } catch (e) {
    ElMessage.error('复制失败,请手动选择复制')
  }
}
</script>

<style scoped>
.doc-body { font-size: 13px; color: #303133; }
.doc-body p { margin: 8px 0; line-height: 1.7; }
.sec-title { font-size: 14px; font-weight: 600; margin: 20px 0 6px; padding-left: 8px; border-left: 3px solid #409eff; }
.sub-title { font-size: 13px; font-weight: 600; margin: 14px 0 6px; color: #606266; }
.code-block { position: relative; background: #1e1e1e; border-radius: 4px; margin: 6px 0 10px; }
.code-block pre { margin: 0; padding: 10px 12px; color: #d4d4d4; font-size: 12px; line-height: 1.6;
  overflow-x: auto; white-space: pre; }
.copy-btn { position: absolute; top: 4px; right: 4px; }
.quote-block { background: #f4f4f5; border-left: 3px solid #909399; padding: 8px 12px; margin: 6px 0;
  border-radius: 0 4px 4px 0; color: #606266; }
.tip-line { color: #909399; }
code { background: #f4f4f5; padding: 1px 5px; border-radius: 3px; font-size: 12px; color: #c7254e; }
</style>

