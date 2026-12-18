# MMCove

自托管的 AI Agent 平台 —— 前后端单仓库。基于 Spring AI 的多渠道、可编排、带 RAG 与配额计费的 AI Agent 后端,外加 **Agentic UI 响应式渲染工作台**(桌面三栏 / 移动端自适应)与后台管理两套 Vue 3 SPA。

## 亮点速览

- **Agentic UI(响应式渲染)**:AI 不只回文本——它通过 `renderUi` 工具指令前端在对话中渲染业务卡片(天气/订单/库存/用量看板/知识库/生图),**业务数据不流经 LLM**。
- **对话即 IDE(vibe 流水线)**:对话里说「帮我修一个登录 bug」,AI 生成六段结构化执行提示词并创建执行实例,前端渲染流水线任务卡(阶段地图+进度),提示词一键复制到你的编码 Agent,或让对话 AI 逐阶段执行、实时上报进度。
- **Event-Sourcing 式会话恢复**:12 种 SSE 事件全部落库,刷新页面/换设备后 replay 全量重放 + 消息骨架双源合并,思考链与渲染卡片完整重建。
- **混合驱动**:斜杠命令(`/usage` `/kb`)前端直出卡片,零延迟零 token;自由语义才走 LLM。
- **危险操作令牌化二次确认**:高危工具不直接执行,返回一次性令牌(5 分钟 TTL),前端红按钮倒计时 + 二次确认 + 直连执行,全程不经 AI。
- **MCP Server**:自带 SSE 端点(`/sse`),Claude Code / Cursor 可直接接入本平台的知识库与 vibe 流水线工具。

## Agentic UI 渲染协议

AI 与前端的唯一契约是组件注册表:同一份元数据(`desc + propsSchema`)既拼进 system prompt 告诉 AI 何时渲染,又是前端 `name → 异步组件` 的映射。

```
用户:「看下北京天气」
  └→ LLM(ReAct): 调 queryWeather 工具取数
       └→ LLM: 调 renderUi(component=weather-card, props={city,weather,...}, target=inline)
            └→ ObservableToolCallback 拦截 _uiRenderEvent 标记
                 └→ SSE ui_render 事件(统一信封,落库可重放)
                      └→ 前端 eventReducer 分发:
                          ├─ inline  → 消息流内嵌卡(replace+group 原地更新)
                          └─ panel   → 右栏看板卡片流(组件自取数,如用量/知识库)
```

自取数卡片(usage-chart / kb-explorer)的 props 只带定位参数,组件挂载后自己调 `/api/chat-data/**` 取数——数据不进 LLM 上下文,省 token、防泄露。

## 核心能力

- **多渠道 AI 网关**:OpenAI / Anthropic / OpenAI 兼容(智谱 GLM 等)多渠道负载均衡、优先级 + 权重、熔断。
- **Agent 编排**:ReAct 工具循环、意图路由(关键词+LLM 二段式)、任务拆分、思维链持久化、飘移熔断(参数校验失败累计→只读降级)。
- **工具框架**:`@Tool` 自动扫描、`@ParamSpec` 参数校验、`@DangerousOperation` 风险分级与二次确认、SSE 全事件观测(thought/action/observation 时间线)。
- **RAG 知识库**:产品线→知识库→文档三级体系,Milvus 向量库(每库独立 collection)、BGE-M3/渠道 Embedding、场景路由。
- **Vibe 流水线**:服务端提示词工厂(意图分类→流水线→RAG 锚点→六段提示词,字节预算 60KB),6 张表驱动、YAML 导入导出、管理端可视化编排。
- **配额计费**:API Token(`sk-`)申请审批、按模型计价、分组倍率、用量审计。
- **OpenAI 兼容接口**:`/v1/chat/completions`、`/v1/models`,可当 OneAPI 用。
- **自建用户体系**:注册 / 登录 / JWT 续期、三级角色,不依赖外部用户中心。

## 仓库结构

```
MMCove/
├─ mmcove-*          # 后端 Maven 多模块(com.mmcove.agent)
│  ├─ mmcove-common  # 通用:DTO / 枚举 / SSE 事件契约 / ThreadLocal 上下文
│  ├─ mmcove-infra   # 基础设施:MySQL / Redis / SSE 事件存储与重放
│  ├─ mmcove-llm     # LLM:ChatClient / 网关 / 动态渠道 / ObservableToolCallback
│  ├─ mmcove-tools   # 工具框架:注册表 / 参数校验 / 危险操作装饰器
│  ├─ mmcove-core    # 核心:编排 / 意图路由 / 任务拆分 / 提示词工厂
│  ├─ mmcove-rag     # RAG:Milvus / 入库分块 / 检索 / 场景选库
│  └─ mmcove-app     # 应用入口:控制器 / vibe / MCP Server / 工具
├─ web/
│  ├─ chat/          # Agentic UI 工作台(Vite6 + Vue3.5 + TS,桌面三栏/平板抽屉/手机底部tab)
│  └─ admin/         # 后台管理(渠道/Token/知识库/vibe 流水线编排/用量大屏)
├─ db/               # init.sql + 增量 patch(含 vibe 流水线表与种子)
├─ docker-compose.yml   # MySQL + Redis + Milvus 一键起
└─ build.ps1 / build.sh # 构建两个前端 → 后端 static
```

## 快速开始

详见 `docs/deployment.md`。概要:

```bash
# 1. 起基础设施
docker compose up -d

# 2. 初始化数据库(含 vibe 流水线种子)
mysql -h127.0.0.1 -uroot -p < db/init.sql
mysql -h127.0.0.1 -uroot -p < db/patch-vibe-pipeline.sql
mysql -h127.0.0.1 -uroot -p < db/patch-vibe-seed.sql

# 3. 后端
mvn clean package -DskipTests
MMCOVE_JWT_SECRET=... OPENAI_API_KEY=... java -jar mmcove-app/target/mmcove-app-*.jar

# 4. 前端(开发)
pnpm -C web/chat dev    # http://localhost:4008
pnpm -C web/admin dev   # http://localhost:3000/admin

# 5. 前端构建并接入后端(生产)
./build.ps1             # 产物写入 mmcove-app/src/main/resources/static/{chat,admin}
```

- 工作台:http://localhost:8808/ (登录后试试:「看下北京天气」「我的用量」、输入 `/` 唤起命令、「帮我修一个登录 bug」)
- 后台端:http://localhost:8808/admin (默认管理员 `admin` / `admin123`)
- MCP 接入:`claude mcp add --transport sse mmcove http://<host>:8808/sse --header "Authorization: Bearer sk-your-token"`

## 技术栈

- **后端**:Java 21(虚拟线程)、Spring Boot、Spring AI、MyBatis-Plus、MySQL、Redis、Milvus
- **前端**:Vue 3、Vite 6、TypeScript、Element Plus、Pinia;图表纯 SVG/CSS 手写,零重型依赖
